"""The scrubbable trip timeline: ruler, speed curve, one lane per event type,
and the clip strip. Click or drag anywhere to seek; wheel zooms, Shift+wheel
pans; hover shows what is under the mouse."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

from ..viewer.markers import LANE_LABELS, LANES, Marker, TripData, fmt_clock
from ..viewer.timeline import Timeline

LANE_COLORS = {
    "search": "#0ca678",
    "moment": "#e6a700", "brake": "#8a0303", "loud": "#ae3ec9", "words": "#1c7ed6",
    "speech": "#74b9ff", "locked": "#c92a2a", "gap": "#868e96",
}
# Blood-red brake marks (and the locked red) read well on light backgrounds but are
# too dim on a dark window, so dark palettes swap in lighter shades (>= 4.5:1) for
# text and thin marks. Locked goes coral so it stays apart from the brake red.
LANE_COLORS_DARK = {"brake": "#ff7373", "locked": "#ff8a65"}


def is_dark(palette: QPalette | None = None) -> bool:
    pal = palette if palette is not None else QGuiApplication.palette()
    return pal.color(QPalette.Window).lightness() < 128


def lane_color(lane: str, palette: QPalette | None = None) -> str:
    """The lane's colour, readable against ``palette``'s window (app palette by default)."""
    if is_dark(palette):
        return LANE_COLORS_DARK.get(lane, LANE_COLORS[lane])
    return LANE_COLORS[lane]

LABEL_W = 78
RULER_H = 18
SPEED_H = 46
LANE_H = 13
CLIP_H = 14
NICE_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200]


class TimelineBar(QWidget):
    seek = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tl: Timeline | None = None
        self.data = TripData()
        self.lanes = list(LANES)
        self.t = 0.0
        self.v0, self.v1 = 0.0, 1.0  # visible range, trip seconds
        self.follow = True
        self._dragging = False
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._fit_height()

    # ------------------------------------------------------------- data
    def set_timeline(self, tl: Timeline | None) -> None:
        self.tl = tl
        self.data = TripData()
        self.t = 0.0
        self.zoom_fit()

    def set_data(self, data: TripData) -> None:
        self.data = data
        self.update()

    def set_lanes(self, lanes: list[str]) -> None:
        self.lanes = [l for l in LANES if l in lanes]
        self._fit_height()
        self.update()

    def set_position(self, t: float) -> None:
        self.t = t
        span = self.v1 - self.v0
        if self.follow and not self._dragging and (t < self.v0 or t > self.v1) and self.duration:
            self.v0 = max(0.0, min(t - span * 0.1, self.duration - span))
            self.v1 = self.v0 + span
        self.update()

    @property
    def duration(self) -> float:
        return self.tl.duration if self.tl else 0.0

    def zoom_fit(self) -> None:
        self.v0, self.v1 = 0.0, max(self.duration, 1.0)
        self.update()

    def zoom(self, factor: float, around: float | None = None) -> None:
        if not self.duration:
            return
        around = self.t if around is None else around
        span = min(max((self.v1 - self.v0) * factor, 10.0), self.duration)
        frac = (around - self.v0) / max(self.v1 - self.v0, 1e-9)
        v0 = around - span * frac
        self.v0 = min(max(v0, 0.0), self.duration - span)
        self.v1 = self.v0 + span
        self.update()

    def _fit_height(self) -> None:
        self.setFixedHeight(RULER_H + SPEED_H + LANE_H * len(self.lanes) + CLIP_H + 6)

    # ---------------------------------------------------------- geometry
    def _plot_w(self) -> float:
        return max(self.width() - LABEL_W - 4, 10)

    def x_of(self, t: float) -> float:
        return LABEL_W + (t - self.v0) / max(self.v1 - self.v0, 1e-9) * self._plot_w()

    def t_of(self, x: float) -> float:
        t = self.v0 + (x - LABEL_W) / self._plot_w() * (self.v1 - self.v0)
        return min(max(t, 0.0), self.duration)

    def _lane_y(self, lane: str) -> float:
        return RULER_H + SPEED_H + self.lanes.index(lane) * LANE_H

    # ------------------------------------------------------------- paint
    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, False)
        pal = self.palette()
        text = pal.windowText().color()
        dim = QColor(text)
        dim.setAlpha(110)
        faint = QColor(text)
        faint.setAlpha(28)
        p.fillRect(self.rect(), pal.base())
        small = QFont(self.font())
        small.setPointSizeF(max(small.pointSizeF() - 2, 7))
        p.setFont(small)
        w, h = self.width(), self.height()
        if not self.tl or not self.duration:
            p.setPen(dim)
            p.drawText(self.rect(), Qt.AlignCenter, "Pick a trip or open a combined video")
            return

        # ---- lane labels and stripes
        p.setPen(dim)
        p.drawText(QRectF(2, RULER_H, LABEL_W - 6, SPEED_H), Qt.AlignRight | Qt.AlignVCenter,
                   "Speed")
        for i, lane in enumerate(self.lanes):
            y = self._lane_y(lane)
            if i % 2 == 0:
                p.fillRect(QRectF(LABEL_W, y, w - LABEL_W, LANE_H), faint)
            p.setPen(QColor(lane_color(lane, pal)))
            p.drawText(QRectF(2, y, LABEL_W - 6, LANE_H), Qt.AlignRight | Qt.AlignVCenter,
                       LANE_LABELS[lane])
        clip_y = RULER_H + SPEED_H + LANE_H * len(self.lanes) + 2
        p.setPen(dim)
        p.drawText(QRectF(2, clip_y, LABEL_W - 6, CLIP_H), Qt.AlignRight | Qt.AlignVCenter,
                   "Clips")

        p.setClipRect(QRectF(LABEL_W, 0, w - LABEL_W, h))
        # ---- ruler with trip time and wall clock
        span = self.v1 - self.v0
        step = next((s for s in NICE_STEPS if s / span * self._plot_w() >= 110), NICE_STEPS[-1])
        first = int(self.v0 // step) * step
        p.setPen(dim)
        t = first
        while t <= self.v1:
            x = self.x_of(t)
            p.drawLine(QPointF(x, RULER_H - 5), QPointF(x, h))
            wall = self.tl.wall_at(t)
            label = fmt_clock(t) + (f"  {wall:%H:%M:%S}" if wall else "")
            p.drawText(QPointF(x + 3, RULER_H - 6), label)
            t += step
        p.setPen(QPen(faint))

        # ---- clips strip
        for i, seg in enumerate(self.tl.segments):
            x0, x1 = self.x_of(seg.offset), self.x_of(seg.end)
            if x1 < LABEL_W or x0 > w:
                continue
            col = QColor(lane_color("locked", pal)) if seg.locked else QColor(text)
            col.setAlpha(150 if seg.locked else (55 if i % 2 else 30))
            p.fillRect(QRectF(x0, clip_y, max(x1 - x0, 1), CLIP_H), col)
            if x1 - x0 > 46:
                p.setPen(dim)
                lbl = f"{seg.start:%H:%M:%S}" if seg.start else seg.name
                p.drawText(QRectF(x0 + 2, clip_y, x1 - x0 - 4, CLIP_H),
                           Qt.AlignLeft | Qt.AlignVCenter, lbl)

        # ---- speed curve
        top = RULER_H + 2
        sh = SPEED_H - 4
        if self.data.speed:
            vmax = max(60.0, (self.data.top_speed or 0.0) * 1.1)  # cached: repaints 25/s
            p.setPen(QPen(faint, 1, Qt.DotLine))
            for mark in (50, 100, 150):
                if mark < vmax:
                    y = top + sh - mark / vmax * sh
                    p.drawLine(QPointF(LABEL_W, y), QPointF(w, y))
                    p.setPen(dim)
                    p.drawText(QPointF(w - 52, y - 1), f"{mark} km/h")
                    p.setPen(QPen(faint, 1, Qt.DotLine))
            path = QPainterPath()
            started = False
            prev_t = None
            for st, v in self.data.speed:
                if st < self.v0 - 2 or st > self.v1 + 2:
                    prev_t = None
                    continue
                pt = QPointF(self.x_of(st), top + sh - v / vmax * sh)
                if not started or prev_t is None or st - prev_t > 2.5:
                    path.moveTo(pt)
                    started = True
                else:
                    path.lineTo(pt)
                prev_t = st
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setPen(QPen(QColor("#2f9e44"), 1.4))
            p.drawPath(path)
            p.setRenderHint(QPainter.Antialiasing, False)
        else:
            p.setPen(dim)
            p.drawText(QRectF(LABEL_W, top, w - LABEL_W, sh), Qt.AlignCenter, "no GPS speed")

        # ---- markers
        px_per_s = self._plot_w() / max(span, 1e-9)
        for m in self.data.markers:
            if m.lane not in self.lanes:
                continue
            end = m.end if m.end is not None else m.t
            if end < self.v0 or m.t > self.v1:
                continue
            y = self._lane_y(m.lane) + 2
            col = QColor(lane_color(m.lane, pal))
            x0 = self.x_of(m.t)
            if m.end is not None and (m.end - m.t) * px_per_s >= 3:
                col.setAlpha(150 if m.lane != "speech" else 120)
                p.fillRect(QRectF(x0, y, (m.end - m.t) * px_per_s, LANE_H - 4), col)
                if m.lane == "moment":
                    p.fillRect(QRectF(x0 - 1, y - 1, 3, LANE_H - 2), QColor(lane_color(m.lane, pal)))
            else:
                p.fillRect(QRectF(x0 - 1, y - 1, 3, LANE_H - 2), col)

        # ---- playhead
        x = self.x_of(self.t)
        p.setPen(QPen(QColor("#fa5252"), 2))
        p.drawLine(QPointF(x, 0), QPointF(x, h))
        p.setPen(Qt.NoPen)

    # ------------------------------------------------------------- mouse
    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton and ev.position().x() >= LABEL_W and self.duration:
            self._dragging = True
            self._scrub(ev.position().x())

    def mouseMoveEvent(self, ev) -> None:
        x = ev.position().x()
        if self._dragging:
            self._scrub(x)
            return
        if x < LABEL_W or not self.duration:
            return
        QToolTip.showText(ev.globalPosition().toPoint(), self._tooltip(x, ev.position().y()), self)

    def mouseReleaseEvent(self, ev) -> None:
        if self._dragging:
            self._dragging = False
            self._scrub(ev.position().x())

    def _scrub(self, x: float) -> None:
        self.t = self.t_of(x)
        self.seek.emit(self.t)
        self.update()

    def wheelEvent(self, ev) -> None:
        dy = ev.angleDelta().y() or ev.angleDelta().x()
        if not dy or not self.duration:
            return
        if ev.modifiers() & Qt.ShiftModifier or ev.angleDelta().x():
            span = self.v1 - self.v0
            shift = -dy / 120 * span * 0.15
            self.v0 = min(max(self.v0 + shift, 0.0), self.duration - span)
            self.v1 = self.v0 + span
            self.update()
        else:
            self.zoom(0.8 if dy > 0 else 1.25, self.t_of(ev.position().x()))
        ev.accept()

    def markers_near(self, x: float, lane: str | None = None, px: float = 4) -> list[Marker]:
        t = self.t_of(x)
        slack = px / self._plot_w() * (self.v1 - self.v0)
        out = []
        for m in self.data.markers:
            if m.lane not in self.lanes or (lane and m.lane != lane):
                continue
            end = m.end if m.end is not None else m.t
            if m.t - slack <= t <= end + slack:
                out.append(m)
        return out

    def _tooltip(self, x: float, y: float) -> str:
        t = self.t_of(x)
        lane = None
        for ln in self.lanes:
            ly = self._lane_y(ln)
            if ly <= y < ly + LANE_H:
                lane = ln
        lines = []
        wall = self.tl.wall_at(t) if self.tl else None
        seg, into = self.tl.locate(t)
        head = f"<b>{fmt_clock(t)}</b>"
        if wall:
            head += f" · {wall:%Y-%m-%d %H:%M:%S}"
        head += f"<br>{seg.name} @ {fmt_clock(into)}"
        v = self.data.speed_at(t)
        if v is not None:
            head += f" · {v:.0f} km/h"
        lines.append(head)
        for m in self.markers_near(x, lane)[:8]:
            col = lane_color(m.lane, self.palette())
            det = m.detail if m.detail and m.detail != m.label else ""
            lines.append(f"<span style='color:{col}'>■</span> <b>{fmt_clock(m.t)}</b> "
                         f"{_esc(m.label)}{' – ' + _esc(det[:160]) if det else ''}")
        return "<br>".join(lines)


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


__all__ = ["TimelineBar", "LANE_COLORS", "LANE_COLORS_DARK", "is_dark", "lane_color"]
