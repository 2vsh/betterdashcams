"""A small slippy map: OSM tiles (when allowed), every trip's route, event pins
and named places. Drag to pan, wheel to zoom, Shift+drag to draw an area
filter, click to pick, double-click to open that moment in the Trip Viewer."""

from __future__ import annotations

import colorsys
import math
import weakref
from dataclasses import dataclass
from datetime import timedelta

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QMenu, QToolTip, QWidget

from ..mapview.geo import from_unit, meters_per_pixel, to_unit
from ..mapview.places import Place
from ..mapview.routes import MapEvent, RoutePoint, TripRoute
from ..viewer.markers import LANE_LABELS
from .tiles import TileCache
from .timeline_bar import LANE_COLORS, lane_color

MIN_Z, MAX_Z = 2, 19
SPEED_STOPS = [(0, "#2b8a3e"), (30, "#94d82d"), (60, "#fab005"), (90, "#f76707"),
               (120, "#e03131"), (150, "#862e9c")]  # km/h -> colour (speed colouring)
SELECTED = QColor("#1c7ed6")


@dataclass
class Pick:
    """What a click or hover landed on."""
    route: TripRoute
    point: RoutePoint | None = None
    event: MapEvent | None = None

    @property
    def clip(self) -> int:
        return self.event.clip if self.event else self.point.clip

    @property
    def into(self) -> float:
        return self.event.into if self.event else self.point.into

    @property
    def lat(self) -> float:
        return self.event.lat if self.event else self.point.lat

    @property
    def lon(self) -> float:
        return self.event.lon if self.event else self.point.lon


def trip_color(i: int) -> QColor:
    h = (i * 0.618033988749895) % 1.0
    r, g, b = colorsys.hsv_to_rgb(h, 0.75, 0.80)
    return QColor.fromRgbF(r, g, b)


def speed_color(kmh: float | None) -> QColor:
    if kmh is None:
        return QColor("#868e96")
    color = SPEED_STOPS[0][1]
    for v, c in SPEED_STOPS:
        if kmh >= v:
            color = c
    return QColor(color)


class MapCanvas(QWidget):
    picked = Signal(object)  # Pick or None (clicked on nothing)
    open_requested = Signal(object)  # Pick: open it in the Trip Viewer
    add_place_requested = Signal(float, float)
    area_selected = Signal(object)  # (lat0, lon0, lat1, lon1) or None
    filter_near_requested = Signal(float, float)
    cursor_moved = Signal(str)  # "lat, lon · zoom" for the status line

    def __init__(self, tiles: TileCache | None = None, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumSize(300, 240)
        self.tiles = tiles
        self.show_tiles = True
        if tiles is not None:
            tiles.tile_ready.connect(self.update)
        self.zoom = 4
        self.cx, self.cy = to_unit(39.0, -96.0)  # somewhere until data arrives
        self.routes: list[TripRoute] = []
        self.events: list[MapEvent] = []
        self.places: list[Place] = []
        self.selected: TripRoute | None = None
        self.cursor: Pick | None = None
        self.area: tuple[float, float, float, float] | None = None
        self.color_mode = "trip"  # or "speed"
        # While the page reads GPS: (title, detail, fraction 0..1 or None).
        # Drawn as a small card instead of the "no routes" hint.
        self.busy: tuple[str, str, float | None] | None = None
        # Projected points per route. Weak keys: an entry goes when its route
        # does (a reload makes new ones), so old reloads don't pile up and a
        # reused id() can't draw another trip's line.
        self._unit: weakref.WeakKeyDictionary[TripRoute, list[tuple[float, float]]] = \
            weakref.WeakKeyDictionary()
        self._screen: list[tuple[float, float, TripRoute, RoutePoint]] = []
        self._drag_from: QPointF | None = None
        self._drag_center = (self.cx, self.cy)
        self._dragged = False
        self._area_from: QPointF | None = None
        self._area_to: QPointF | None = None

    # ---------------------------------------------------------------- data
    def set_routes(self, routes: list[TripRoute], events: list[MapEvent]) -> None:
        self.routes = routes
        self.events = events
        for r in routes:
            if r not in self._unit:
                self._unit[r] = [to_unit(p.lat, p.lon) for p in r.points]
        if self.selected is not None and self.selected not in routes:
            self.selected = None
            self.cursor = None
        self.update()

    def set_places(self, places: list[Place]) -> None:
        self.places = places
        self.update()

    def set_selected(self, route: TripRoute | None, cursor: Pick | None = None) -> None:
        self.selected = route
        self.cursor = cursor
        self.update()

    def set_area(self, area) -> None:
        self.area = area
        self.update()

    # ---------------------------------------------------------------- view
    @property
    def world(self) -> float:
        return 256.0 * 2 ** self.zoom

    def to_screen(self, ux: float, uy: float) -> QPointF:
        w = self.world
        return QPointF((ux - self.cx) * w + self.width() / 2, (uy - self.cy) * w + self.height() / 2)

    def to_unit_xy(self, pos: QPointF) -> tuple[float, float]:
        w = self.world
        return (self.cx + (pos.x() - self.width() / 2) / w, self.cy + (pos.y() - self.height() / 2) / w)

    def latlon_at(self, pos: QPointF) -> tuple[float, float]:
        return from_unit(*self.to_unit_xy(pos))

    def center_on(self, lat: float, lon: float, zoom: int | None = None) -> None:
        self.cx, self.cy = to_unit(lat, lon)
        if zoom is not None:
            self.zoom = max(MIN_Z, min(MAX_Z, zoom))
        self.update()

    def fit(self, bbox: tuple[float, float, float, float] | None, max_zoom: int = 16) -> None:
        if bbox is None:
            return
        lat0, lon0, lat1, lon1 = bbox
        x0, y1 = to_unit(lat0, lon0)
        x1, y0 = to_unit(lat1, lon1)
        self.cx, self.cy = (x0 + x1) / 2, (y0 + y1) / 2
        w, h = max(self.width() - 40, 100), max(self.height() - 40, 100)
        z = max_zoom
        while z > MIN_Z and ((x1 - x0) * 256 * 2 ** z > w or (y1 - y0) * 256 * 2 ** z > h):
            z -= 1
        self.zoom = z
        self.update()

    def zoom_by(self, step: int, around: QPointF | None = None) -> None:
        nz = max(MIN_Z, min(MAX_Z, self.zoom + step))
        if nz == self.zoom:
            return
        if around is not None:
            ux, uy = self.to_unit_xy(around)
            self.zoom = nz
            w = self.world
            self.cx = ux - (around.x() - self.width() / 2) / w
            self.cy = uy - (around.y() - self.height() / 2) / w
        else:
            self.zoom = nz
        self.update()

    # ---------------------------------------------------------------- paint
    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#e9ecef"))
        self._paint_tiles(p)
        p.setRenderHint(QPainter.Antialiasing, True)
        self._paint_places(p)
        self._paint_routes(p)
        self._paint_events(p)
        self._paint_area(p)
        self._paint_overlay(p)

    def _paint_tiles(self, p: QPainter) -> None:
        n = 2 ** self.zoom
        w = self.world
        x0 = self.cx * w - self.width() / 2
        y0 = self.cy * w - self.height() / 2
        tx0, ty0 = math.floor(x0 / 256), math.floor(y0 / 256)
        tx1, ty1 = math.floor((x0 + self.width()) / 256), math.floor((y0 + self.height()) / 256)
        use = self.tiles is not None and self.show_tiles
        visible = set()
        grid = QPen(QColor("#ced4da"), 1)
        for ty in range(ty0, ty1 + 1):
            if ty < 0 or ty >= n:
                continue
            for tx in range(tx0, tx1 + 1):
                x = tx % n
                rect = QRectF(tx * 256 - x0, ty * 256 - y0, 256, 256)
                pm = None
                if use:
                    visible.add((self.zoom, x, ty))
                    pm = self.tiles.get(self.zoom, x, ty)
                if pm is not None:
                    p.drawPixmap(rect, pm, QRectF(pm.rect()))
                    continue
                if use and self._paint_parent(p, rect, self.zoom, x, ty):
                    continue
                p.setPen(grid)
                p.drawRect(rect)
        if use:
            self.tiles.set_visible(visible)
            # Fade the map a little so routes stand out.
            p.fillRect(self.rect(), QColor(255, 255, 255, 70))

    def _paint_parent(self, p: QPainter, rect: QRectF, z: int, x: int, y: int) -> bool:
        for up in range(1, 4):
            pz = z - up
            if pz < 0:
                return False
            pm = self.tiles.cached(pz, x >> up, y >> up)
            if pm is not None:
                k = 2 ** up
                size = pm.width() / k
                src = QRectF((x % k) * size, (y % k) * size, size, size)
                p.drawPixmap(rect, pm, src)
                return True
        return False

    def _route_path(self, r: TripRoute) -> list[list[tuple[QPointF, RoutePoint]]]:
        """Screen-space runs of points for one route (pen lifted at gaps),
        thinned to one point per ~2 px."""
        runs: list[list[tuple[QPointF, RoutePoint]]] = []
        units = self._unit.get(r) or []
        last_t = None
        last_pt = None
        cur: list = []
        for (ux, uy), pt in zip(units, r.points):
            sp = self.to_screen(ux, uy)
            if last_t is None or pt.t - last_t > 5.0:
                if len(cur) > 0:
                    runs.append(cur)
                cur = [(sp, pt)]
                last_pt = sp
            elif abs(sp.x() - last_pt.x()) + abs(sp.y() - last_pt.y()) >= 2:
                cur.append((sp, pt))
                last_pt = sp
            last_t = pt.t
        if cur:
            runs.append(cur)
        return runs

    def _on_screen(self, r: TripRoute) -> bool:
        if r.bbox is None:
            return False
        lat0, lon0, lat1, lon1 = r.bbox
        a = self.to_screen(*to_unit(lat1, lon0))
        b = self.to_screen(*to_unit(lat0, lon1))
        return not (b.x() < -10 or a.x() > self.width() + 10 or b.y() < -10 or a.y() > self.height() + 10)

    def _paint_routes(self, p: QPainter) -> None:
        self._screen = []
        halo = QPen(QColor(255, 255, 255, 190), 5.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        ordered = [r for r in self.routes if r is not self.selected]
        if self.selected is not None and self.selected in self.routes:
            ordered.append(self.selected)
        for r in ordered:
            if not self._on_screen(r):
                continue
            sel = r is self.selected
            runs = self._route_path(r)
            for run in runs:
                for sp, pt in run:
                    self._screen.append((sp.x(), sp.y(), r, pt))
            width = 5.0 if sel else 2.6
            p.setPen(QPen(QColor(20, 20, 20, 200) if sel else halo.color(), width + 3, Qt.SolidLine,
                          Qt.RoundCap, Qt.RoundJoin))
            for run in runs:
                p.drawPath(self._path(run))
            if self.color_mode == "speed":
                for run in runs:
                    for (a, pa), (b, _pb) in zip(run, run[1:]):
                        p.setPen(QPen(speed_color(pa.kmh), width, Qt.SolidLine, Qt.RoundCap))
                        p.drawLine(a, b)
            else:
                color = SELECTED if sel else trip_color(r.index)
                p.setPen(QPen(color, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                for run in runs:
                    p.drawPath(self._path(run))
            if sel and runs:
                self._end_marker(p, runs[0][0][0], QColor("#2f9e44"), "start")
                self._end_marker(p, runs[-1][-1][0], QColor("#212529"), "end")
        if self.cursor is not None:
            sp = self.to_screen(*to_unit(self.cursor.lat, self.cursor.lon))
            p.setPen(QPen(QColor("white"), 2.5))
            p.setBrush(QColor("#fa5252"))
            p.drawEllipse(sp, 7, 7)
            p.setBrush(Qt.NoBrush)

    @staticmethod
    def _path(run) -> QPainterPath:
        path = QPainterPath(run[0][0])
        for sp, _ in run[1:]:
            path.lineTo(sp)
        return path

    def _end_marker(self, p: QPainter, at: QPointF, color: QColor, text: str) -> None:
        p.setPen(QPen(QColor("white"), 2))
        p.setBrush(color)
        p.drawEllipse(at, 6, 6)
        p.setBrush(Qt.NoBrush)
        self._label(p, at + QPointF(8, 4), text)

    def _label(self, p: QPainter, at: QPointF, text: str, bold: bool = False) -> None:
        f = QFont(self.font())
        f.setBold(bold)
        p.setFont(f)
        r = p.fontMetrics().boundingRect(text)
        box = QRectF(at.x() - 2, at.y() - r.height() + 2, r.width() + 6, r.height() + 2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 215))
        p.drawRoundedRect(box, 3, 3)
        p.setBrush(Qt.NoBrush)
        p.setPen(QColor("#212529"))
        p.drawText(at + QPointF(1, 0), text)

    def _paint_events(self, p: QPainter) -> None:
        sel = self.selected
        for ev in sorted(self.events, key=lambda e: (e.route is sel, e.score)):
            sp = self.to_screen(*to_unit(ev.lat, ev.lon))
            if not (-10 <= sp.x() <= self.width() + 10 and -10 <= sp.y() <= self.height() + 10):
                continue
            r = 3.5 + min(max(ev.score, 0.0), 6.0) * 0.6
            p.setPen(QPen(QColor("white"), 1.5))
            p.setBrush(QColor(LANE_COLORS.get(ev.lane, "#495057")))
            if ev.lane == "moment":
                path = QPainterPath()  # diamond for scored highlight moments
                path.moveTo(sp + QPointF(0, -r - 1.5))
                path.lineTo(sp + QPointF(r + 1.5, 0))
                path.lineTo(sp + QPointF(0, r + 1.5))
                path.lineTo(sp + QPointF(-r - 1.5, 0))
                path.closeSubpath()
                p.drawPath(path)
            elif ev.lane == "locked":  # square, so it doesn't read as a hard brake
                p.drawRect(QRectF(sp.x() - r, sp.y() - r, 2 * r, 2 * r))
            else:
                p.drawEllipse(sp, r, r)
        p.setBrush(Qt.NoBrush)

    def _paint_places(self, p: QPainter) -> None:
        for pl in self.places:
            sp = self.to_screen(*to_unit(pl.lat, pl.lon))
            rad = pl.radius_m / meters_per_pixel(pl.lat, self.zoom)
            p.setPen(QPen(QColor("#5f3dc4"), 1.5, Qt.DashLine))
            p.setBrush(QColor(95, 61, 196, 35))
            p.drawEllipse(sp, max(rad, 4), max(rad, 4))
            p.setBrush(Qt.NoBrush)
            self._label(p, sp + QPointF(max(rad, 4) * 0.7 + 3, -max(rad, 4) * 0.7), pl.name, True)

    def _paint_area(self, p: QPainter) -> None:
        rect = None
        if self._area_from is not None and self._area_to is not None:
            rect = QRectF(self._area_from, self._area_to).normalized()
        elif self.area is not None:
            lat0, lon0, lat1, lon1 = self.area
            rect = QRectF(self.to_screen(*to_unit(lat0, lon0)),
                          self.to_screen(*to_unit(lat1, lon1))).normalized()
        if rect is None:
            return
        p.setPen(QPen(QColor("#e8590c"), 2, Qt.DashLine))
        p.setBrush(QColor(232, 89, 12, 25))
        p.drawRect(rect)
        p.setBrush(Qt.NoBrush)

    def _paint_overlay(self, p: QPainter) -> None:
        # Scale bar, bottom left.
        lat, _ = from_unit(self.cx, self.cy)
        mpp = meters_per_pixel(lat, self.zoom)
        target = 120 * mpp
        nice = 1.0
        for s in [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000,
                  100000, 200000, 500000, 1000000, 2000000]:
            if s <= target:
                nice = s
        px = nice / mpp
        y = self.height() - 12
        p.setPen(QPen(QColor("#212529"), 2))
        p.drawLine(QPointF(10, y), QPointF(10 + px, y))
        p.drawLine(QPointF(10, y - 4), QPointF(10, y))
        p.drawLine(QPointF(10 + px, y - 4), QPointF(10 + px, y))
        text = f"{nice / 1000:g} km" if nice >= 1000 else f"{nice:g} m"
        miles = nice / 1609.344
        text += f"  ({miles:.2g} mi)" if miles < 10 else f"  ({miles:.0f} mi)"
        self._label(p, QPointF(14 + px, y + 2), text)
        # Attribution (required by OSM) bottom right.
        if self.tiles is not None and self.show_tiles:
            t = self.tiles.attribution
            w = p.fontMetrics().horizontalAdvance(t)
            self._label(p, QPointF(self.width() - w - 8, self.height() - 4), t)
        self._label(p, QPointF(8, 16), f"zoom {self.zoom}")
        if self.busy is not None:
            self._paint_busy(p)
        elif not self.routes:
            p.setPen(QColor("#495057"))
            p.drawText(self.rect().adjusted(20, 0, -20, 0), Qt.AlignCenter | Qt.TextWordWrap,
                       self.empty_text)

    empty_text = "No routes to show.\nPick the card at the top, or loosen the filters."

    def set_empty_text(self, text: str) -> None:
        """What the map says when there are no routes to draw."""
        if text != self.empty_text:
            self.empty_text = text
            self.update()

    def set_busy(self, busy: tuple[str, str, float | None] | None) -> None:
        if busy != self.busy:
            self.busy = busy
            self.update()

    def _paint_busy(self, p: QPainter) -> None:
        """A quiet status card: centred on an empty map, at the top otherwise
        (a reload keeps the old routes visible underneath)."""
        title, detail, frac = self.busy
        bold = QFont(self.font())
        bold.setBold(True)
        fm_b = QFontMetrics(bold)
        fm = QFontMetrics(self.font())
        pad = 12
        w = max(fm_b.horizontalAdvance(title), fm.horizontalAdvance(detail), 220) + 2 * pad
        w = min(w, self.width() - 20)
        h = pad + fm_b.height() + (4 + fm.height() if detail else 0) + 10 + 4 + pad
        x = (self.width() - w) / 2
        y = (self.height() - h) / 2 if not self.routes else 34
        box = QRectF(x, y, w, h)
        p.setPen(QPen(QColor(0, 0, 0, 40), 1))
        p.setBrush(QColor(255, 255, 255, 235))
        p.drawRoundedRect(box, 6, 6)
        ty = y + pad
        p.setFont(bold)
        p.setPen(QColor("#212529"))
        p.drawText(QRectF(x + pad, ty, w - 2 * pad, fm_b.height()), Qt.AlignLeft, title)
        ty += fm_b.height()
        if detail:
            ty += 4
            p.setFont(self.font())
            p.setPen(QColor("#495057"))
            p.drawText(QRectF(x + pad, ty, w - 2 * pad, fm.height()), Qt.AlignLeft,
                       fm.elidedText(detail, Qt.ElideRight, int(w - 2 * pad)))
            ty += fm.height()
        # Thin bar: filled share when the total is known, a short sliding
        # segment while it isn't (repainted by each progress update).
        ty += 10
        track = QRectF(x + pad, ty, w - 2 * pad, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#dee2e6"))
        p.drawRoundedRect(track, 2, 2)
        p.setBrush(QColor("#1c7ed6"))
        if frac is not None:
            p.drawRoundedRect(QRectF(track.x(), ty, track.width() * max(0.0, min(1.0, frac)), 4),
                              2, 2)
        else:
            seg = track.width() / 4
            p.drawRoundedRect(QRectF(track.x(), ty, seg, 4), 2, 2)

    # ---------------------------------------------------------------- picking
    def pick_at(self, pos: QPointF, radius: float = 8.0) -> Pick | None:
        best, best_d = None, radius * radius
        for ev in self.events:
            sp = self.to_screen(*to_unit(ev.lat, ev.lon))
            d = (sp.x() - pos.x()) ** 2 + (sp.y() - pos.y()) ** 2
            if d <= best_d:
                best, best_d = Pick(ev.route, None, ev), d
        if best is not None:
            return best
        best_d = (radius * 0.8) ** 2
        for x, y, r, pt in self._screen:
            d = (x - pos.x()) ** 2 + (y - pos.y()) ** 2
            # Prefer the selected trip where routes overlap.
            if r is self.selected:
                d *= 0.5
            if d <= best_d:
                best, best_d = Pick(r, pt), d
        return best

    def describe(self, pick: Pick) -> str:
        r = pick.route
        clip = r.clips[pick.clip]
        when = clip.start + timedelta(seconds=pick.into)
        lines = [f"<b>Trip #{r.index}</b> {r.start:%a %Y-%m-%d %H:%M} · {r.distance_km:.1f} km"]
        if pick.event:
            ev = pick.event
            col = lane_color(ev.lane) if ev.lane in LANE_COLORS else "#000"
            lines.append(f"<b style='color:{col}'>"
                         f"{LANE_LABELS.get(ev.lane, ev.lane)}</b>: {ev.label}")
            if ev.detail and ev.detail != ev.label:
                lines.append(ev.detail[:160])
        lines.append(f"{when:%H:%M:%S} · {clip.path.name} @ {pick.into:.0f} s")
        if pick.point and pick.point.kmh is not None:
            lines.append(f"{pick.point.kmh:.0f} km/h ({pick.point.kmh / 1.609:.0f} mph)")
        lines.append("<span style='color:gray'>double-click: open in Trip Viewer</span>")
        return "<br>".join(lines)

    # ---------------------------------------------------------------- input
    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            if ev.modifiers() & Qt.ShiftModifier:
                self._area_from = self._area_to = ev.position()
            else:
                self._drag_from = ev.position()
                self._drag_center = (self.cx, self.cy)
                self._dragged = False
                self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, ev) -> None:
        pos = ev.position()
        lat, lon = self.latlon_at(pos)
        self.cursor_moved.emit(f"{lat:.5f}, {lon:.5f} · zoom {self.zoom}")
        if self._area_from is not None:
            self._area_to = pos
            self.update()
            return
        if self._drag_from is not None:
            d = pos - self._drag_from
            if abs(d.x()) + abs(d.y()) > 3:
                self._dragged = True
            w = self.world
            self.cx = self._drag_center[0] - d.x() / w
            self.cy = self._drag_center[1] - d.y() / w
            self.update()
            return
        pick = self.pick_at(pos)
        if pick is not None:
            QToolTip.showText(ev.globalPosition().toPoint(), self.describe(pick), self)
        else:
            QToolTip.hideText()

    def mouseReleaseEvent(self, ev) -> None:
        if self._area_from is not None:
            a, b = self._area_from, ev.position()
            self._area_from = self._area_to = None
            if abs(a.x() - b.x()) > 4 and abs(a.y() - b.y()) > 4:
                lat0, lon0 = self.latlon_at(a)
                lat1, lon1 = self.latlon_at(b)
                self.area = (min(lat0, lat1), min(lon0, lon1), max(lat0, lat1), max(lon0, lon1))
                self.area_selected.emit(self.area)
            self.update()
            return
        if self._drag_from is not None:
            self._drag_from = None
            self.unsetCursor()
            if not self._dragged and ev.button() == Qt.LeftButton:
                self.picked.emit(self.pick_at(ev.position()))

    def mouseDoubleClickEvent(self, ev) -> None:
        pick = self.pick_at(ev.position())
        if pick is not None:
            self.open_requested.emit(pick)
        else:
            self.zoom_by(1, ev.position())

    def wheelEvent(self, ev) -> None:
        dy = ev.angleDelta().y()
        if dy:
            self.zoom_by(1 if dy > 0 else -1, ev.position())

    def keyPressEvent(self, ev) -> None:
        step = 80 / self.world
        k = ev.key()
        if k in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom_by(1)
        elif k == Qt.Key_Minus:
            self.zoom_by(-1)
        elif k == Qt.Key_Left:
            self.cx -= step
        elif k == Qt.Key_Right:
            self.cx += step
        elif k == Qt.Key_Up:
            self.cy -= step
        elif k == Qt.Key_Down:
            self.cy += step
        else:
            super().keyPressEvent(ev)
            return
        self.update()

    def contextMenuEvent(self, ev) -> None:
        pos = QPointF(ev.pos())
        lat, lon = self.latlon_at(pos)
        pick = self.pick_at(pos)
        menu = QMenu(self)
        if pick is not None:
            a = QAction("Open in Trip Viewer at this moment", menu)
            a.triggered.connect(lambda: self.open_requested.emit(pick))
            menu.addAction(a)
            s = QAction(f"Select trip #{pick.route.index}", menu)
            s.triggered.connect(lambda: self.picked.emit(pick))
            menu.addAction(s)
            menu.addSeparator()
        for text, fn in ((f"Add a place here ({lat:.5f}, {lon:.5f})…",
                          lambda: self.add_place_requested.emit(lat, lon)),
                         ("Show only trips near here", lambda: self.filter_near_requested.emit(lat, lon)),
                         ("Clear area filter", lambda: (self.set_area(None), self.area_selected.emit(None))),
                         ("Copy coordinates", lambda: _copy(f"{lat:.6f}, {lon:.6f}"))):
            a = QAction(text, menu)
            a.triggered.connect(fn)
            menu.addAction(a)
        menu.exec(ev.globalPos())


def _copy(text: str) -> None:
    from .widgets import copy_to_clipboard
    copy_to_clipboard(text)


__all__ = ["MapCanvas", "Pick", "speed_color", "trip_color", "SPEED_STOPS"]
