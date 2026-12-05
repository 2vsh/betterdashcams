"""A small, dependency-free bar chart (QPainter) for one series.

Thin bars with rounded data ends on a zero baseline, a recessive grid, an
optional dashed average line, x labels thinned to fit, a hover tooltip per
bar and a click signal. One hue (the series is named by the chart title),
light/dark steps picked from the window palette.
"""

from __future__ import annotations

import math
from typing import Callable, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import QSizePolicy, QToolTip, QWidget

LIGHT_BAR, DARK_BAR = QColor("#257de0"), QColor("#338ced")


def nice_ticks(top: float, n: int = 4) -> list[float]:
    if top <= 0:
        return [0.0, 1.0]
    raw = top / n
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    return [i * step for i in range(int(math.ceil(top / step - 1e-9)) + 1)]


class BarChart(QWidget):
    clicked = Signal(int)

    def __init__(self, title: str = "", parent=None):
        super().__init__(parent)
        self.title = title
        self.labels: list[str] = []
        self.values: list[float] = []
        self.tips: list[str] = []
        self.fmt: Callable[[float], str] = lambda v: f"{v:,.0f}"
        self.show_avg = False
        self.selected: int | None = None
        self.hover: int | None = None
        self.empty_text = "No data"
        self._bars: list[QRectF] = []
        self.setMouseTracking(True)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_data(self, labels: Sequence[str], values: Sequence[float], tips: Sequence[str] | None = None,
                 *, title: str | None = None, fmt: Callable[[float], str] | None = None,
                 show_avg: bool | None = None) -> None:
        self.labels = list(labels)
        self.values = [float(v or 0.0) for v in values]
        self.tips = list(tips) if tips is not None else [f"{l}: {self.fmt(v)}" for l, v in zip(labels, values)]
        if title is not None:
            self.title = title
        if fmt is not None:
            self.fmt = fmt
        if show_avg is not None:
            self.show_avg = show_avg
        if self.selected is not None and self.selected >= len(self.values):
            self.selected = None
        self.hover = None
        self.update()

    def set_selected(self, i: int | None) -> None:
        self.selected = i
        self.update()

    # ------------------------------------------------------------ painting
    def _dark(self) -> bool:
        return self.palette().color(QPalette.Window).lightness() < 128

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        pal = self.palette()
        text = pal.color(QPalette.WindowText)
        muted = QColor(text)
        muted.setAlpha(150)
        grid = QColor(text)
        grid.setAlpha(35)
        font = QFont(self.font())
        font.setPointSizeF(max(7.0, font.pointSizeF() - 1))
        p.setFont(font)
        fm = QFontMetrics(font)
        bold = QFont(self.font())
        bold.setBold(True)

        w, h = self.width(), self.height()
        p.setFont(bold)
        p.setPen(text)
        p.drawText(QRectF(4, 2, w - 8, fm.height() + 4), Qt.AlignLeft | Qt.AlignVCenter, self.title)
        p.setFont(font)
        top_pad = fm.height() + 10
        self._bars = []
        if not self.values or not any(self.values):
            p.setPen(muted)
            p.drawText(self.rect(), Qt.AlignCenter, self.empty_text)
            return

        vmax = max(self.values)
        ticks = nice_ticks(vmax)
        ymax = ticks[-1] or 1.0
        left = max(fm.horizontalAdvance(self.fmt(t)) for t in ticks) + 10
        bottom = fm.height() + 8
        plot = QRectF(left, top_pad, max(10, w - left - 8), max(10, h - top_pad - bottom))

        # grid + y labels
        for t in ticks:
            y = plot.bottom() - t / ymax * plot.height()
            p.setPen(QPen(grid, 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(muted)
            p.drawText(QRectF(0, y - fm.height() / 2, left - 6, fm.height()),
                       Qt.AlignRight | Qt.AlignVCenter, self.fmt(t))

        n = len(self.values)
        slot = plot.width() / n
        gap = 2.0 if slot > 4 else 0.0
        bw = max(1.0, min(slot - gap, 48.0))
        color = DARK_BAR if self._dark() else LIGHT_BAR
        faded = QColor(color)
        faded.setAlpha(90)
        for i, v in enumerate(self.values):
            x = plot.left() + i * slot + (slot - bw) / 2
            bh = v / ymax * plot.height()
            r = QRectF(x, plot.bottom() - bh, bw, bh)
            self._bars.append(QRectF(plot.left() + i * slot, plot.top(), slot, plot.height()))
            if bh <= 0:
                continue
            c = faded if self.selected is not None and i != self.selected else color
            if i == self.hover:
                c = c.darker(120) if not self._dark() else c.lighter(125)
            rad = min(4.0, bw / 2, bh)
            path = QPainterPath()
            path.moveTo(r.left(), r.bottom())
            path.lineTo(r.left(), r.top() + rad)
            path.quadTo(r.left(), r.top(), r.left() + rad, r.top())
            path.lineTo(r.right() - rad, r.top())
            path.quadTo(r.right(), r.top(), r.right(), r.top() + rad)
            path.lineTo(r.right(), r.bottom())
            path.closeSubpath()
            p.fillPath(path, c)

        # baseline
        p.setPen(QPen(muted, 1))
        p.drawLine(QPointF(plot.left(), plot.bottom()), QPointF(plot.right(), plot.bottom()))

        # average line over periods that have data
        if self.show_avg:
            nz = [v for v in self.values if v > 0]
            if len(nz) > 1:
                avg = sum(nz) / len(nz)
                y = plot.bottom() - avg / ymax * plot.height()
                p.setPen(QPen(text, 1, Qt.DashLine))
                p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
                lab = f"avg {self.fmt(avg)}"
                p.setPen(text)
                p.drawText(QRectF(plot.right() - fm.horizontalAdvance(lab) - 4, y - fm.height() - 1,
                                  fm.horizontalAdvance(lab) + 4, fm.height()), Qt.AlignRight, lab)

        # x labels, thinned so they don't collide
        p.setPen(muted)
        widest = max(fm.horizontalAdvance(l) for l in self.labels) + 8
        every = max(1, math.ceil(widest / slot))
        for i, lab in enumerate(self.labels):
            if i % every:
                continue
            cx = plot.left() + (i + 0.5) * slot
            p.drawText(QRectF(cx - widest / 2, plot.bottom() + 3, widest, fm.height()),
                       Qt.AlignHCenter | Qt.AlignTop, lab)

    # ------------------------------------------------------------ interaction
    def _index_at(self, pos) -> int | None:
        for i, r in enumerate(self._bars):
            if r.left() <= pos.x() < r.right() and pos.y() >= r.top() - 10:
                return i
        return None

    def mouseMoveEvent(self, e) -> None:
        i = self._index_at(e.position())
        if i != self.hover:
            self.hover = i
            self.update()
        if i is not None and i < len(self.tips):
            QToolTip.showText(e.globalPosition().toPoint(), self.tips[i], self)
        else:
            QToolTip.hideText()

    def leaveEvent(self, _e) -> None:
        self.hover = None
        self.update()

    def mousePressEvent(self, e) -> None:
        i = self._index_at(e.position())
        if i is not None and e.button() == Qt.LeftButton:
            self.clicked.emit(i)
