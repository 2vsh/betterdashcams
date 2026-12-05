"""Map tiles for the Map page, fetched politely and cached on disk.

OpenStreetMap's tile servers are free but ask apps to: send a User-Agent that
names the app, keep tiles cached (here on disk, for 30 days, and in memory),
never bulk-download areas, and show "© OpenStreetMap contributors". So only the
tiles on screen are fetched, two at a time, and nothing is prefetched. With
tiles turned off, or offline, the map still draws routes on a plain grid, and
tiles already on disk keep working.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .. import __version__
from ..mapview.geo import cache_dir

SOURCES = {
    "OpenStreetMap": ("https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                      "© OpenStreetMap contributors"),
}
MAX_AGE_S = 30 * 24 * 3600
MAX_PARALLEL = 2
MEMORY_TILES = 400
RETRY_AFTER_S = 60.0  # after a failure, leave that tile alone for a while


class TileCache(QObject):
    """``get(z, x, y)`` returns a cached QPixmap or None (and fetches it in the
    background when online); ``tile_ready`` fires when a fetch lands."""

    tile_ready = Signal()
    status = Signal(str)

    def __init__(self, source: str = "OpenStreetMap", folder: Path | None = None, parent=None):
        super().__init__(parent)
        self.source = source if source in SOURCES else "OpenStreetMap"
        self.folder = folder or cache_dir() / "tiles" / self.source.lower()
        self.online = True
        self._mem: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._queue: list[tuple] = []
        self._inflight: dict[QNetworkReply, tuple] = {}
        self._failed: dict[tuple, float] = {}
        self._nam: QNetworkAccessManager | None = None
        self.fetched = self.errors = 0
        self.last_error = ""

    @property
    def attribution(self) -> str:
        return SOURCES[self.source][1]

    def path_for(self, z: int, x: int, y: int) -> Path:
        return self.folder / str(z) / str(x) / f"{y}.png"

    def get(self, z: int, x: int, y: int) -> QPixmap | None:
        key = (z, x, y)
        pm = self._mem.get(key)
        if pm is not None:
            self._mem.move_to_end(key)
            return pm
        path = self.path_for(z, x, y)
        stale = True
        if path.is_file():
            pm = QPixmap(str(path))
            if not pm.isNull():
                self._remember(key, pm)
                stale = time.time() - path.stat().st_mtime > MAX_AGE_S
        if stale and self.online:
            self._want(key)
        return pm if pm is not None and not pm.isNull() else None

    def cached(self, z: int, x: int, y: int) -> QPixmap | None:
        """Memory only, never fetches (for scaling a parent tile up as a stand-in)."""
        return self._mem.get((z, x, y))

    def set_visible(self, keys: set[tuple]) -> None:
        """Drop queued fetches for tiles that scrolled out of view."""
        self._queue = [k for k in self._queue if k in keys]

    def _remember(self, key: tuple, pm: QPixmap) -> None:
        self._mem[key] = pm
        self._mem.move_to_end(key)
        while len(self._mem) > MEMORY_TILES:
            self._mem.popitem(last=False)

    def _want(self, key: tuple) -> None:
        if key in self._queue or key in self._inflight.values():
            return
        if time.monotonic() - self._failed.get(key, -1e9) < RETRY_AFTER_S:
            return
        self._queue.append(key)
        self._pump()

    def _pump(self) -> None:
        if self._nam is None:
            self._nam = QNetworkAccessManager(self)
            self._nam.finished.connect(self._done)
        while self._queue and len(self._inflight) < MAX_PARALLEL:
            key = self._queue.pop()  # newest request first: what's on screen now
            z, x, y = key
            req = QNetworkRequest(QUrl(SOURCES[self.source][0].format(z=z, x=x, y=y)))
            req.setRawHeader(b"User-Agent", f"betterdashcams/{__version__} (desktop dashcam "
                             "footage viewer)".encode())
            req.setTransferTimeout(20000)
            self._inflight[self._nam.get(req)] = key

    def _done(self, reply: QNetworkReply) -> None:
        key = self._inflight.pop(reply, None)
        reply.deleteLater()
        if key is not None:
            data = bytes(reply.readAll())
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            pm = QPixmap()
            if reply.error() == QNetworkReply.NoError and data and pm.loadFromData(data):
                path = self.path_for(*key)
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
                except OSError:
                    pass
                self._remember(key, pm)
                self.fetched += 1
                self.tile_ready.emit()
            else:
                self.errors += 1
                self._failed[key] = time.monotonic()
                self.last_error = f"HTTP {status}" if status else reply.errorString()
                self.status.emit(f"Map tiles: {self.last_error}")
        self._pump()

    def disk_usage(self) -> tuple[int, int]:
        """(files, bytes) of tiles on disk."""
        n = b = 0
        if self.folder.is_dir():
            for f in self.folder.rglob("*.png"):
                n += 1
                b += f.stat().st_size
        return n, b


__all__ = ["SOURCES", "TileCache"]
