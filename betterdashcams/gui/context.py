"""State shared by every page: the selected card, its scan, settings and jobs."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Signal

from ..clips import Clip, scan_card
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


def scan(root: str | Path) -> CardScan:
    t0 = time.monotonic()
    clips = scan_card(root, photos=True)
    sizes = {}
    for c in clips:
        try:
            sizes[c.path] = os.stat(c.path).st_size
        except OSError:
            sizes[c.path] = 0
    return CardScan(Path(root), clips, sizes, time.monotonic() - t0)


class AppContext(QObject):
    """Passed to every page. Pages talk to each other only through this."""

    card_changed = Signal(str)  # new card path, before the scan finishes
    card_scanned = Signal(object)  # CardScan
    status = Signal(str)  # one-line message for the status bar

    def __init__(self, jobs: JobManager | None = None, parent=None):
        super().__init__(parent)
        self.jobs = jobs or JobManager(self)
        self.card: str = str(QSettings().value("card", "") or "")
        self.scan: CardScan | None = None
        self.scanning = False

    @property
    def settings(self) -> QSettings:
        # A fresh object each time: cheap, and never outlives the app at shutdown.
        return QSettings()

    def set_card(self, path: str) -> None:
        path = path.strip()
        if path == self.card and self.scan is not None:
            return
        self.card = path
        self.settings.setValue("card", path)
        self.scan = None
        self.card_changed.emit(path)
        self.rescan()

    def rescan(self) -> None:
        if not self.card:
            return
        if not Path(self.card).exists():
            self.status.emit(f"Card folder not found: {self.card}")
            return
        self.scanning = True
        self.status.emit(f"Scanning {self.card}…")
        card = self.card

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
            self.scanning = False
            self.status.emit(f"Scan failed: {msg.splitlines()[0]}")

        run_bg(lambda: scan(card), done, fail)
