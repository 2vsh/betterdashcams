"""State shared by every page: the selected card, its scan, settings and jobs."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QSettings, QThreadPool, QTimer, Signal

from ..clips import Clip, scan_card
from ..importer import volumes
from .jobs import JobManager
from .tasks import run_bg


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
    # Result of each look for plugged-in cards (volumes.Detection). The card
    # bar and the Import page both listen: one detector for the whole app.
    cards_detected = Signal(object)
    # The footage library changed (an import, or a follow-up combine /
    # highlights run, finished). Pages that read the library (Map, Stats)
    # mark themselves stale and re-read when shown. Arg: library root.
    library_changed = Signal(str)

    CARD_POLL_MS = 3000

    def __init__(self, jobs: JobManager | None = None, parent=None):
        super().__init__(parent)
        self.jobs = jobs or JobManager(self)
        self.card: str = str(QSettings().value("card", "") or "")
        self.scan: CardScan | None = None
        self.scanning = False
        self.timeline_markers: list[dict] = []
        # Card detection (see poll_cards).
        self.detected: volumes.Detection | None = None
        self.polling_cards = False
        self._force_pick = False
        self._present: set[str] | None = None  # card ids seen at the last look
        self._card_pool = QThreadPool(self)  # never queued behind long reads
        self._card_pool.setMaxThreadCount(2)
        self._card_timer = QTimer(self, interval=self.CARD_POLL_MS)
        self._card_timer.timeout.connect(self.poll_cards)

    def add_timeline_markers(self, markers: list[dict]) -> None:
        markers = list(markers)
        self.timeline_markers.extend(markers)
        self.timeline_markers_added.emit(markers)

    def open_in_viewer(self, request: dict) -> None:
        self.page_requested.emit("Trip Viewer")
        self.viewer_requested.emit(request)

    def open_clip(self, path, offset: float = 0.0, *, combined=None,
                  combined_offset: float | None = None) -> None:
        """Play one clip in the Trip Viewer, ``offset`` seconds in, inside the
        card trip it belongs to (just that clip when it isn't on the card).
        ``combined``: a combined trip video to open instead, at
        ``combined_offset`` (used when the clip itself is gone)."""
        req: dict = {"source": str(path) if path else "", "offset": float(offset or 0.0)}
        if combined:
            req["combined"] = str(combined)
            req["combined_offset"] = float(combined_offset or 0.0)
        self.open_in_viewer(req)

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

    # ------------------------------------------------------------ card detection
    def start_card_watch(self) -> None:
        """Look for cards now and every few seconds from then on."""
        self._card_timer.start()
        QTimer.singleShot(0, self.poll_cards)

    def stop_card_watch(self) -> None:
        self._card_timer.stop()

    def poll_cards(self, force: bool = False) -> None:
        """Look for plugged-in dashcam cards (any supported camera) off the UI
        thread, then switch the app to one when ``volumes.choose_card`` says
        so. ``force``: the user asked (Detect button)."""
        self._force_pick = self._force_pick or force
        if self.polling_cards:
            return
        self.polling_cards = True
        current = self.card

        def done(det: volumes.Detection):
            self.polling_cards = False
            self._cards_found(det)

        def fail(msg: str):
            self.polling_cards = False
            self._force_pick = False
            self.status.emit(f"Card detection failed: {msg.splitlines()[0]}")

        run_bg(lambda: volumes.detect(current), done, fail, pool=self._card_pool)

    def _cards_found(self, det: volumes.Detection) -> None:
        force, self._force_pick = self._force_pick, False
        ids = {c.card_id for c in det.cards}
        first = self._present is None
        if first:  # cards plugged in last session don't count as just plugged in
            seen = self.settings.value("card/present", []) or []
            self._present = set([seen] if isinstance(seen, str) else seen)
        arrived = [c for c in det.cards if c.card_id not in self._present]
        changed = first or bool(arrived) or bool(self._present - ids)
        if ids != self._present:
            self.settings.setValue("card/present", sorted(ids))
        self._present = ids
        self.detected = det
        for c in arrived:
            self.status.emit(f"Dashcam card found: {c.root} ({c.brand or c.label or 'empty'})")
        pick = None
        # Only act when something changed (or the user asked), so a folder the
        # user just typed isn't replaced behind their back.
        if (changed or force) and det.current == self.card:
            pick = volumes.choose_card(det, arrived, force=force)
        if pick is not None:
            self.status.emit(f"Showing card {pick.root} ({pick.brand or pick.label or 'card'})")
            self.set_card(str(pick.root))
        elif force:
            self.status.emit("No dashcam card found. Plug it in, or pick its folder (Browse…)."
                             if not det.cards else f"Already showing the card {self.card}.")
        self.cards_detected.emit(det)

    def rescan(self) -> None:
        card = self.card
        if not card:
            self._fail("No card found. Plug in the card (it is picked up on its own), "
                       "or pick its folder at the top (Browse…).")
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
