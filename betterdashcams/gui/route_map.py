"""A small offline map of the trip's GPS path: no tiles, just the route shape,
event dots and where the car is now. Click the route to jump there."""

from __future__ import annotations

import bisect
import math

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from ..viewer.markers import TripData
from .timeline_bar import lane_color


class RouteMap(QWidget):
    seek = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.data = TripData()
        self.t = 0.0
        self.lanes: list[str] = []
        self.setMinimumSize(160, 140)
        self._pts: list[tuple[float, QPointF]] = []
        self._ts: list[float] = []

    def set_data(self, data: TripData) -> None:
        self.data = data
        self._pts = []
        self.update()

    def set_lanes(self, lanes: list[str]) -> None:
        self.lanes = lanes
        self.update()

    def set_position(self, t: float) -> None:
        self.t = t
        self.update()

    def _project(self) -> None:
        fixes = self.data.fixes
        self._pts = []
        if not fixes:
            return
        lat0 = sum(f.lat for f in fixes) / len(fixes)
        k = math.cos(math.radians(lat0))
        xs = [f.lon * k for f in fixes]
        ys = [f.lat for f in fixes]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        span = max(x1 - x0, y1 - y0, 1e-5)
        pad = 10
        side = min(self.width(), self.height()) - 2 * pad
        ox = (self.width() - side * (x1 - x0) / span) / 2
        oy = (self.height() + side * (y1 - y0) / span) / 2
        for f, x, y in zip(fixes, xs, ys):
            self._pts.append((f.t, QPointF(ox + (x - x0) / span * side,
                                           oy - (y - y0) / span * side)))
        self._pts.sort(key=lambda p: p[0])  # already sorted after TripData.finish()
        self._ts = [t for t, _ in self._pts]
        self._size = (self.width(), self.height())

    def _point_at(self, t: float) -> QPointF | None:
        if not self._pts:
            return None
        # Binary search: this runs for every pin on every repaint, 25 times a
        # second while playing; a scan of the whole route each time froze the
        # player on long trips with many events.
        i = bisect.bisect_left(self._ts, t)
        near = [j for j in (i - 1, i) if 0 <= j < len(self._pts)]
        best = min((self._pts[j] for j in near), key=lambda p: abs(p[0] - t))
        return best[1] if abs(best[0] - t) <= 3 else None

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().base())
        if not self._pts or getattr(self, "_size", None) != (self.width(), self.height()):
            self._project()
        dim = QColor(self.palette().windowText().color())
        dim.setAlpha(120)
        if not self._pts:
            p.setPen(dim)
            p.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, "No GPS route\n(no fix, or the\n"
                       "original clips\naren't reachable)")
            return
        p.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        prev = None
        for t, pt in self._pts:
            if prev is None or t - prev > 5:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
            prev = t
        p.setPen(QPen(dim, 2))
        p.drawPath(path)
        # Already driven part, brighter.
        done = QPainterPath()
        prev = None
        for t, pt in self._pts:
            if t > self.t:
                break
            if prev is None or t - prev > 5:
                done.moveTo(pt)
            else:
                done.lineTo(pt)
            prev = t
        p.setPen(QPen(QColor("#2f9e44"), 2.5))
        p.drawPath(done)
        for m in self.data.markers:
            if m.lane in ("speech", "gap") or m.lane not in self.lanes:
                continue
            pt = self._point_at(m.t)
            if pt is not None:
                p.setPen(QPen(self.palette().base().color(), 1))  # keeps dark reds visible
                p.setBrush(QColor(lane_color(m.lane, self.palette())))
                p.drawEllipse(pt, 3.5, 3.5)
        start, end = self._pts[0][1], self._pts[-1][1]
        p.setPen(QPen(dim, 1))
        p.setBrush(Qt.NoBrush)
        p.drawText(start + QPointF(5, -4), "start")
        p.drawText(end + QPointF(5, 10), "end")
        now = self._point_at(self.t)
        if now is not None:
            p.setPen(QPen(QColor("white"), 2))
            p.setBrush(QColor("#fa5252"))
            p.drawEllipse(now, 6, 6)

    def mousePressEvent(self, ev) -> None:
        if not self._pts:
            return
        pos = ev.position()
        t, pt = min(self._pts, key=lambda p: (p[1].x() - pos.x()) ** 2 + (p[1].y() - pos.y()) ** 2)
        if (pt.x() - pos.x()) ** 2 + (pt.y() - pos.y()) ** 2 < 15 ** 2:
            self.seek.emit(t)


__all__ = ["RouteMap"]
