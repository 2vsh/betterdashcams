"""State shared by every page: the selected card, its scan, settings and jobs."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QSettings, Signal

from ..clips import Clip, scan_card
from .jobs import JobManager


@dataclass
class CardScan:
    root: Path
    clips: list[Clip]  # videos and photos, sorted by start time
    sizes: dict[Path, int] = field(default_factory=dict)
    seconds: float = 0.0  # how long the scan took

    @property
    def videos(self) -> list[Clip]:
        return [c for c in self.clips if not c.is_photo]

    @property
    def photos(self) -> list[Clip]:
        return [c for c in self.clips if c.is_photo]

    def size(self, clip: Clip) -> int:
        return self.sizes.get(clip.path, 0)


ProgressFn = Callable[[int, int, str], None]  # done, total (0 = unknown yet), message


def scan(root: str | Path, progress: ProgressFn | None = None) -> CardScan:
    """Scan a card in two steps, reporting progress for each:
    list the folders (total unknown), then read every file's size (i of n)."""
    t0 = time.monotonic()
    report = progress or (lambda *_: None)
    report(0, 0, "Listing files…")
    clips = scan_card(root, photos=True,
                      progress=lambda seen, folder: report(
                          seen, 0, f"Listing files: {seen:,} found ({Path(folder).name})"))
    sizes = {}
    n = len(clips)
    for i, c in enumerate(clips, 1):
        try:
            sizes[c.path] = os.stat(c.path).st_size
        except OSError:
            sizes[c.path] = 0
        report(i, n, f"Reading file info: {i:,} / {n:,} clips and photos")
    return CardScan(Path(root), clips, sizes, time.monotonic() - t0)


class _NotFound(Exception):
    """The card folder isn't there (message is shown as is)."""


class AppContext(QObject):
    """Passed to every page. Pages talk to each other only through this."""

    card_changed = Signal(str)  # new card path, before the scan finishes
    card_scanned = Signal(object)  # CardScan
    # Scan progress: done, total (0 while the total is unknown), message.
    scan_progress = Signal(int, int, str)
    scan_failed = Signal(str)  # why there is no scan (no card, not found, error)
    status = Signal(str)  # one-line message for the status bar
    # Extra markers other pages put on the Trip Viewer's timeline (e.g. search
    # hits). Emits the list just added. Each marker is a dict:
    # {"kind": "search", "label": str, "time": ISO camera-clock str,
    #  "source": clip path str, "offset": s into that clip, "duration": s,
    #  "score": float, "note": str}. Only time or source+offset is required.
    timeline_markers_added = Signal(object)
    # Ask the main window to show a page (by its title).
    page_requested = Signal(str)
    # Show the Help page at the topic for this page title (see show_help).
    help_requested = Signal(str)
    # Open a trip in the Trip Viewer at a moment. The dict holds:
    # {"key": (trip label, camera) as in the viewer's trip list,
    #  "clips": [Clip, ...] (used when the key isn't in that list), "title": str,
    #  "source": clip path str, "offset": seconds into that clip}.
    viewer_requested = Signal(object)
    # One line about an available/installed update (Updates page); the main
    # window shows it as a status-bar button that opens that page.
    update_notice = Signal(str)

    def __init__(self, jobs: JobManager | None = None, parent=None):
        super().__init__(parent)
        self.jobs = jobs or JobManager(self)
        self.card: str = str(QSettings().value("card", "") or "")
        self.scan: CardScan | None = None
        self.scanning = False
        self.timeline_markers: list[dict] = []

    def add_timeline_markers(self, markers: list[dict]) -> None:
        markers = list(markers)
        self.timeline_markers.extend(markers)
        self.timeline_markers_added.emit(markers)

    def open_in_viewer(self, request: dict) -> None:
        self.page_requested.emit("Trip Viewer")
        self.viewer_requested.emit(request)

    def show_help(self, page_title: str = "") -> None:
        """Switch to the Help page at the topic for ``page_title``."""
        self.page_requested.emit("Help")
        self.help_requested.emit(page_title)

    def clear_timeline_markers(self) -> None:
        self.timeline_markers.clear()
        self.timeline_markers_added.emit([])

    @property
    def settings(self) -> QSettings:
        # A fresh object each time: cheap, and never outlives the app at shutdown.
        return QSettings()

    def set_card(self, path: str) -> None:
        path = path.strip()
        if path == self.card and (self.scan is not None or self.scanning):
            return
        self.card = path
        self.settings.setValue("card", path)
        self.scan = None
        self.card_changed.emit(path)
        self.rescan()

    def rescan(self) -> None:
        card = self.card
        if not card:
            self._fail("No card selected. Pick the card folder at the top (Browse…).")
            return
        # Even "is it there?" runs on the worker: on a stuck card or a dead
        # network share a stat can block for minutes and would freeze the window.
        self.scanning = True
        self.status.emit(f"Scanning {card}…")
        self.scan_progress.emit(0, 0, "Listing files…")

        def work(task):
            if not Path(card).is_dir():
                raise _NotFound(f"Card folder not found: {card}. Is the card plugged in?")
            # Raises TaskCancelled out of the scan when the user cancels it.
            return scan(card, task.progress)

        def progress(done: int, total: int, message: str) -> None:
            if card == self.card:
                self.scan_progress.emit(done, total, message)

        def done(result: CardScan):
            if card != self.card:  # user picked another card meanwhile; its scan is still running
                return
            self.scanning = False
            self.scan = result
            self.status.emit(f"Scanned {card}: {len(result.videos)} clips, "
                             f"{len(result.photos)} photos in {result.seconds:.1f}s")
            self.card_scanned.emit(result)

        def fail(msg: str):
            if card != self.card:
                return
            first = msg.splitlines()[0]
            self._fail(first if first.startswith("Card folder not found") else
                       f"Scan failed: {first}")

        def cancelled():
            # A newer scan of the same card replaced this one: say nothing.
            if card == self.card and not self.jobs.tasks("card-scan"):
                self._fail("Card scan cancelled. Rescan to read the card again.")

        # One scan at a time: a rescan replaces the running one.
        self.jobs.run_task(f"Scan card {Path(card).name or card}", work, done, fail,
                           key="card-scan", on_progress=progress, on_cancel=cancelled)

    def _fail(self, message: str) -> None:
        self.scanning = False
        self.status.emit(message)
        self.scan_failed.emit(message)
