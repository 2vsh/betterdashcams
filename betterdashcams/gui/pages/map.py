"""Map: every trip's GPS route on one map, filtered by date, kind, place or a
drawn area, with highlight, hard-brake, locked-clip and search-hit pins.
Double-click anything to open the Trip Viewer at that moment."""

from __future__ import annotations

import dataclasses
import json
from datetime import date, timedelta

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDoubleSpinBox, QHBoxLayout, QInputDialog, QLabel,
    QProgressBar, QPushButton, QSizePolicy, QSplitter, QTabWidget, QVBoxLayout, QWidget,
)

from ...combine.trips import DEFAULT_GAP_SECONDS
from ...eta import Eta
from ...mapview.filters import MapFilter
from ...mapview.places import Place, frequent_stops, nearest_place
from ...mapview.routes import MapEvent, TripRoute, build_routes
from ...viewer.markers import LANE_LABELS, fmt_clock
from ..context import CardScan
from ..jobs import fmt_secs
from ..map_canvas import SPEED_STOPS, MapCanvas, Pick
from ..tiles import TileCache
from ..timeline_bar import LANE_COLORS, lane_color
from ..widgets import DataTable, PathPicker, StatGrid, colored_checkbox, human_size
from .base import Page

MAP_LANES = ["moment", "brake", "locked", "search"]
QUICK_RANGES = [("All", None), ("7 days", 7), ("30 days", 30), ("90 days", 90), ("1 year", 365)]


def empty_map_text(routes, no_gps: int) -> str:
    """Why the map has nothing to draw: no card, trips without GPS (an Insta360
    without its GPS remote), or filters that hide every route."""
    if not routes:
        return "No routes to show.\nPick the card at the top, or loosen the filters."
    if no_gps < len(routes):
        return "No routes to show.\nLoosen the filters (dates, Drive / Parking, Near)."
    text = (f"None of the {len(routes)} trips has GPS, so there are no routes to draw."
            if len(routes) > 1 else "This trip has no GPS, so there is no route to draw.")
    if any(c.path.suffix.lower() == ".insv" for r in routes for c in r.clips):
        text += ("\nInsta360 cameras save GPS only while the GPS remote or the phone app is "
                 "connected during recording.")
    return text


def map_eta_text(eta: Eta) -> str:
    """' · 359 to read · about 3:10 left' for the Reading GPS card: clips
    already in the library/cache take no time, so only the ones still to be
    read off the card are priced (see betterdashcams.eta)."""
    left = eta.left
    text = ""
    to_read = int(left.get("read", 0))
    if to_read and left.get("cached", 0):
        text += f" · {to_read:,} to read"
    secs = eta.seconds_left()
    if secs is not None:
        text += f" · about {fmt_secs(max(1.0, secs))} left"
    elif to_read or left.get("cached", 0):
        text += " · estimating time left…"
    return text


class MapPage(Page):
    title = "Map"
    description = ("Every trip's GPS route on one map. Filter by date, place (e.g. near Home) "
                   "or a drawn area (Shift+drag). Pins: highlights ◆, hard brakes ●, locked clips ■, "
                   "search hits ●. Double-click a route or pin to open the Trip Viewer there.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self._ready = False  # widgets fire change signals while being built
        s = ctx.settings
        self.routes: list[TripRoute] = []
        self.shown: list[TripRoute] = []
        self.shown_events: list[MapEvent] = []
        self.places: list[Place] = self._load_places()
        self.area = None
        self.near_point: Place | None = None  # "trips near here" from the map's menu
        self._dirty = True
        self._building = False
        self._gen = 0
        self._fitted = False
        self._stats = ""
        self._partial: list[TripRoute] = []  # trips read so far by the running read
        self._want = MapFilter()  # what's on screen; the GPS read does these trips first
        self._eta = Eta()
        self._gps_count = ""  # "120 / 450" while reading GPS
        self._ev_ids: set[int] = set()

        # ------------------------------------------------------------ filters
        self.since = QDateEdit(calendarPopup=True)
        self.until = QDateEdit(calendarPopup=True)
        for w in (self.since, self.until):
            w.setDisplayFormat("yyyy-MM-dd")
            w.dateChanged.connect(self._refilter)
        self.since.setDate(QDate(2000, 1, 1))
        self.until.setDate(QDate.currentDate())
        f1 = QHBoxLayout()
        f1.addWidget(QLabel("From"))
        f1.addWidget(self.since)
        f1.addWidget(QLabel("to"))
        f1.addWidget(self.until)
        for text, days in QUICK_RANGES:
            b = QPushButton(text)
            b.setMaximumWidth(60)
            b.setToolTip("Trips from the last N days of footage on the card" if days else
                         "Every trip on the card")
            b.clicked.connect(lambda _=False, d=days: self._quick_range(d))
            f1.addWidget(b)
        f1.addSpacing(12)
        self.kind_boxes = {}
        for kind in ("drive", "parking"):
            cb = QCheckBox(kind.capitalize())
            cb.setChecked(kind == "drive" or s.value("map/parking", "false") == "true")
            cb.toggled.connect(self._refilter)
            self.kind_boxes[kind] = cb
            f1.addWidget(cb)
        f1.addSpacing(12)
        f1.addWidget(QLabel("Near"))
        self.near_box = QComboBox()
        self.near_box.setMinimumWidth(120)
        self.near_box.setToolTip("Only trips whose route passes through this place's circle "
                                 "(add places on the Places tab or by right-clicking the map)")
        self.near_box.currentIndexChanged.connect(self._near_changed)
        f1.addWidget(self.near_box)
        self.with_events = QCheckBox("Only trips with pins")
        self.with_events.toggled.connect(self._refilter)
        f1.addWidget(self.with_events)
        self.area_label = QLabel()
        self.clear_area = QPushButton("Clear area")
        self.clear_area.clicked.connect(lambda: self._set_area(None))
        f1.addStretch(1)
        self.layout_.addLayout(f1)

        f2 = QHBoxLayout()
        f2.addWidget(QLabel("Highlights"))
        self.highlights = PathPicker("highlights/out", "Highlights folder (highlights.json)")
        self.highlights.setMinimumWidth(220)
        self.highlights.changed.connect(lambda _p: self.rebuild())
        f2.addWidget(self.highlights, 1)
        f3 = QHBoxLayout()
        f3.addWidget(QLabel("Show"))
        hidden = str(s.value("map/hidden_lanes", "")).split(",")
        self.lane_boxes: dict[str, QCheckBox] = {}
        for lane in MAP_LANES:
            cb = colored_checkbox(LANE_LABELS[lane], lane_color(lane))
            cb.setChecked(lane not in hidden)
            cb.toggled.connect(self._refilter)
            self.lane_boxes[lane] = cb
            f3.addSpacing(8)
            f3.addWidget(cb)
        f2.addWidget(QLabel("Colour"))
        self.color_box = QComboBox()
        self.color_box.addItems(["by trip", "by speed"])
        self.color_box.setCurrentText(str(s.value("map/color", "by trip")))
        self.color_box.currentTextChanged.connect(self._color_changed)
        f2.addWidget(self.color_box)
        self.tiles_box = QCheckBox("Map tiles (OpenStreetMap)")
        self.tiles_box.setToolTip("Download the street map under the routes from "
                                  "openstreetmap.org, only for what's on screen, cached on disk "
                                  "for 30 days. Off: plain grid, nothing leaves your computer.")
        self.tiles_box.setChecked(s.value("map/tiles", "true") == "true")
        self.tiles_box.toggled.connect(self._tiles_toggled)
        f2.addWidget(self.tiles_box)
        f3.addStretch(1)
        f3.addWidget(self.area_label)
        f3.addWidget(self.clear_area)
        fit = QPushButton("Fit")
        fit.setToolTip("Zoom to every trip shown")
        fit.clicked.connect(self._fit_shown)
        f3.addWidget(fit)
        f2.addWidget(QLabel("Footage"))
        self.source_box = QComboBox()
        self.source_box.addItems(["card + library", "card only", "library only"])
        self.source_box.setToolTip("Library = clips imported with `bdc import` (all your past "
                                   "trips, GPS already indexed). Card = what's on the SD card now.")
        self.source_box.setCurrentText(str(s.value("map/source", "card + library")))
        self.source_box.currentTextChanged.connect(self._source_changed)
        f2.addWidget(self.source_box)
        self.rebuild_btn = QPushButton("Reload")
        self.rebuild_btn.setToolTip("Re-read the card's GPS and highlights.json "
                                    "(GPS is cached, so only new clips are read)")
        self.rebuild_btn.clicked.connect(self.rebuild)
        f2.addWidget(self.rebuild_btn)
        self.layout_.addLayout(f2)

        # Progress: macOS draws no text inside a QProgressBar, so the count and
        # time left go in a label beside it (and on the map, see _set_busy).
        bar_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setMaximumHeight(16)
        self.progress.setTextVisible(False)
        self.progress_label = QLabel()
        self.progress_label.setStyleSheet("color: gray")
        self.progress_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.progress_label.setMinimumWidth(1)
        bar_row.addWidget(self.progress, 1)
        bar_row.addWidget(self.progress_label, 2)
        self.layout_.addLayout(bar_row)
        # Trips drawn while the read runs, a batch at a time (not per trip).
        self._partial_timer = QTimer(self, singleShot=True, interval=700)
        self._partial_timer.timeout.connect(self._show_partial)
        self._set_busy(None)

        # ------------------------------------------------------------ map
        self.tiles = TileCache(parent=self)
        self.tiles.online = self.tiles_box.isChecked()
        self.tiles.status.connect(self._tile_status)
        self.canvas = MapCanvas(self.tiles)
        self.canvas.show_tiles = self.tiles_box.isChecked()
        self.canvas.color_mode = "speed" if self.color_box.currentText() == "by speed" else "trip"
        self.canvas.picked.connect(self._picked)
        self.canvas.open_requested.connect(self._open_pick)
        self.canvas.add_place_requested.connect(self._add_place_at)
        self.canvas.area_selected.connect(self._set_area)
        self.canvas.filter_near_requested.connect(self._near_here)
        self.canvas.cursor_moved.connect(lambda t: self.cursor_label.setText(t))
        self.legend = QLabel()
        self.legend.setWordWrap(True)
        self.cursor_label = QLabel()
        self.cursor_label.setStyleSheet("font-family: monospace; color: gray;")
        self.tile_label = QLabel()
        self.tile_label.setStyleSheet("color: gray;")
        mapw = QWidget()
        ml = QVBoxLayout(mapw)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(2)
        ml.addLayout(f3)
        ml.addWidget(self.canvas, 1)
        lrow = QHBoxLayout()
        lrow.addWidget(self.legend, 1)
        lrow.addWidget(self.tile_label)
        lrow.addWidget(self.cursor_label)
        ml.addLayout(lrow)

        # ------------------------------------------------------------ right side
        self.summary = StatGrid(columns=2, wrap=True)
        self.summary.setToolTip("Where the GPS came from is in the status bar after each load")
        self.selection = StatGrid(columns=2, wrap=True)
        self.open_btn = QPushButton("Open in Trip Viewer")
        self.open_btn.clicked.connect(self._open_selected)
        self.open_btn.setEnabled(False)
        sel_row = QHBoxLayout()
        self.sel_title = QLabel("<b>Selection</b> <span style='color:gray'>click a route or pin"
                                "</span>")
        sel_row.addWidget(self.sel_title, 1)
        sel_row.addWidget(self.open_btn)

        self.trip_table = DataTable(["#", "Date", "Start", "Length", "km", "Max km/h", "Pins",
                                     "From", "To", "GPS clips", "Locked"])
        self.trip_table.setToolTip("Click to select and zoom · double-click to open in the "
                                   "Trip Viewer")
        self.trip_table.itemSelectionChanged.connect(self._trip_row_selected)
        self.trip_table.doubleClicked.connect(
            lambda idx: (r := self.trip_table.payload(idx.row())) and self._open(r, 0, 0.0))
        self.event_table = DataTable(["When", "Type", "What", "Score", "Trip", "Near", "Detail"])
        self.event_table.setToolTip("Click to show on the map · double-click to open in the "
                                    "Trip Viewer")
        self.event_table.itemSelectionChanged.connect(self._event_row_selected)
        self.event_table.doubleClicked.connect(
            lambda idx: (e := self.event_table.payload(idx.row())) and self._open_pick(
                Pick(e.route, None, e)))

        places = QWidget()
        pl = QVBoxLayout(places)
        pl.setContentsMargins(0, 0, 0, 0)
        self.place_table = DataTable(["Place", "Lat", "Lon", "Radius m", "Trips through", "Starts",
                                      "Ends"])
        self.place_table.setToolTip("Double-click to centre the map there")
        self.place_table.itemSelectionChanged.connect(
            lambda: (p := self._selected_place()) and self.radius.setValue(p.radius_m))
        self.place_table.doubleClicked.connect(
            lambda idx: (p := self.place_table.payload(idx.row())) and self.canvas.center_on(
                p.lat, p.lon, 15))
        prow = QHBoxLayout()
        for text, fn in (("Add at map centre…", self._add_place_centre),
                         ("Rename…", self._rename_place), ("Remove", self._remove_place)):
            b = QPushButton(text)
            b.clicked.connect(fn)
            prow.addWidget(b)
        prow.addWidget(QLabel("Radius"))
        self.radius = QDoubleSpinBox()
        self.radius.setRange(25, 20000)
        self.radius.setSingleStep(50)
        self.radius.setSuffix(" m")
        self.radius.setValue(300)
        self.radius.setToolTip("Radius of the selected place (what counts as 'near')")
        self.radius.editingFinished.connect(self._radius_changed)
        prow.addWidget(self.radius)
        prow.addStretch(1)
        self.stop_table = DataTable(["Frequent stop", "Visits", "Starts", "Ends", "Known as"])
        self.stop_table.setToolTip("Where trips most often start or end (first/last GPS fix, "
                                   "250 m clusters). Double-click to name it as a place.")
        self.stop_table.doubleClicked.connect(
            lambda idx: (st := self.stop_table.payload(idx.row())) and self._add_place_at(
                st.lat, st.lon))
        pl.addWidget(self.place_table, 2)
        pl.addLayout(prow)
        pl.addWidget(QLabel("<b>Frequent stops</b> <span style='color:gray'>double-click to "
                            "name one (e.g. Home)</span>"))
        pl.addWidget(self.stop_table, 2)

        self.tabs = QTabWidget()
        self.tabs.addTab(self.trip_table, "Trips")
        self.tabs.addTab(self.event_table, "Pins")
        self.tabs.addTab(places, "Places")
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.summary)
        rl.addLayout(sel_row)
        rl.addWidget(self.selection)
        rl.addWidget(self.tabs, 1)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(mapw)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([700, 520])
        self.layout_.addWidget(split, 1)

        self.selected: TripRoute | None = None
        self.pick: Pick | None = None
        ctx.timeline_markers_added.connect(lambda _m: self._dirty_rebuild())
        ctx.scan_progress.connect(self._card_scan_progress)
        ctx.library_changed.connect(self._library_changed)
        ctx.scan_failed.connect(lambda _m: None if self._building else self._set_busy(None))
        self._ready = True
        self._refresh_places()
        self._refilter()

    # ------------------------------------------------------------ building
    def on_card_scanned(self, scan: CardScan) -> None:
        if not self._building:
            self._set_busy(None)  # the card-scan card; rebuild() shows its own
        self._dirty_rebuild()

    def on_card_changed(self, path: str) -> None:
        self.routes = []
        self._stats = ""
        self._fitted = False
        self._refilter()

    def on_shown(self) -> None:
        if self._dirty and (self.ctx.scan is not None or self._library() is not None):
            self.rebuild()
        self.canvas.setFocus()

    def _library_changed(self, _root: str = "") -> None:
        """An import (or its follow-ups) changed the library: new clips and
        highlight pins. Re-read now if on screen, else when next shown."""
        if self.source_box.currentText() != "card only":
            self._dirty_rebuild()

    def _dirty_rebuild(self) -> None:
        self._dirty = True
        if self.isVisible():
            self.rebuild()

    @staticmethod
    def _library():
        """The footage library, if one is set up and exists."""
        try:
            from ...library import Library, default_library
            root = default_library()
            lib = Library(root) if root else None
            return lib if lib is not None and lib.exists else None
        except Exception:
            return None

    def _source_changed(self, text: str) -> None:
        self.ctx.settings.setValue("map/source", text)
        self._fitted = False
        self.rebuild()

    def rebuild(self) -> None:
        mode = self.source_box.currentText()
        scan = self.ctx.scan if mode != "library only" else None
        lib = self._library() if mode != "card only" else None
        if scan is None and lib is None:
            self.routes = []
            self._stats = ("no footage: pick the card at the top" if mode != "library only" else
                           "no library set up (bdc import)")
            self._set_busy(None)
            self._refilter()
            return
        self._dirty = False
        self._gen += 1
        gen = self._gen
        gap = float(self.ctx.settings.value("combine/gap", DEFAULT_GAP_SECONDS))
        hl = [self.highlights.path()] if self.highlights.path() else []
        if lib is not None:
            hl.append(str(lib.highlights))
        extra = list(self.ctx.timeline_markers)
        card_clips = list(scan.videos) if scan is not None else []
        self._building = True
        self._partial = []
        self.rebuild_btn.setEnabled(False)
        eta = self._eta = Eta()  # priced per kind: library/cache hits vs clips to read
        self._set_busy("Reading GPS", "Looking for clips…")
        def work(task):
            from ...library import clip_id
            from ...mapview.routes import CachedGpsReader, LibraryGpsSource
            clips = {}
            if lib is not None:
                task.progress(0, 0, "Reading the footage library…")
                for lc in lib.clips():
                    try:
                        c = lc.as_clip()
                    except Exception:
                        c = None
                    if c is not None:
                        clips[lc.id] = c
            in_lib = len(clips)
            for c in card_clips:
                clips.setdefault(clip_id(c.path.name), c)
            src = LibraryGpsSource(lib) if lib is not None else CachedGpsReader()
            # Trips matching the filters on screen go first; asked again per trip,
            # so changing the dates or Parking mid-read retargets it without a restart.
            routes = build_routes(
                clips.values(), gap=gap, highlights=hl, extra_markers=extra, source=src,
                progress=task.progress, eta=eta,
                first=lambda t: self._want.wants(t.start.date(), t.kind),
                # A copy: the worker still adds highlight pins to the original.
                on_route=lambda r: task.partial(dataclasses.replace(r, events=list(r.events))))
            return routes, src, in_lib, len(clips) - in_lib

        def done(result):
            if gen != self._gen:
                return
            routes, src, in_lib, card_only = result
            self._building = False
            self.rebuild_btn.setEnabled(True)
            self._set_busy(None)
            self._partial_timer.stop()
            self._keep_selection(routes)
            self.routes = routes
            gps = sum(r.gps_clips for r in routes)
            n = sum(len(r.clips) for r in routes)
            where = []
            if lib is not None:
                where.append(f"{in_lib:,} library clips")
            if scan is not None:
                where.append(f"{card_only:,} card-only clips")
            bad = sum(r.dropped for r in routes)
            self._stats = (f"{gps:,}/{n:,} clips have GPS ({', '.join(where)}) · "
                           + (f"{bad:,} glitch fixes dropped · " if bad else "")
                           + f"{src.misses:,} parsed now, {src.hits:,} from "
                           + ("library/cache" if lib is not None else "cache"))
            self._refilter()
            if not self._fitted:
                self._fitted = True
                self._fit_shown()
            self.ctx.status.emit(f"Map: {len(routes)} trips, {self._stats}")

        def fail(err):
            if gen != self._gen:
                return
            self._building = False
            self.rebuild_btn.setEnabled(True)
            self._set_busy(None)
            self.ctx.status.emit(f"Map: could not read routes: {err.splitlines()[0]}")

        def cancelled():
            if gen != self._gen:
                return  # replaced by a newer read
            self._building = False
            self.rebuild_btn.setEnabled(True)
            self._set_busy(None)
            self._stats = "reading cancelled (Reload to finish; what was read is kept)"
            self._refilter()

        def partial(route):
            if gen != self._gen:
                return
            self._partial.append(route)
            if not self._partial_timer.isActive():
                self._partial_timer.start()

        def progress(done_n, total, msg):
            if gen == self._gen:
                self._on_progress(done_n, total, msg)

        # A global job: keeps going on other pages, shows in the Jobs dock with
        # Cancel. One at a time: a new read replaces a running one.
        job = self.ctx.jobs.run_task("Reading GPS for the Map", work, done, fail, key="map-gps",
                                     on_progress=progress, on_cancel=cancelled, on_partial=partial)
        job.estimator = eta  # the Jobs dock and status bar show the same time left

    def _show_partial(self) -> None:
        """Draw the trips read so far; filters apply to them as usual."""
        if not self._building:
            return
        self._keep_selection(self._partial)
        self.routes = sorted(self._partial, key=lambda r: r.index)
        self._refilter()
        if not self._fitted and self.shown:
            self._fitted = True
            self._fit_shown()

    def _keep_selection(self, routes: list[TripRoute]) -> None:
        """Routes are swapped for new objects (partial -> final): keep the selected trip."""
        if self.selected is None:
            return
        key = (self.selected.index, self.selected.camera)
        same = next((r for r in routes if (r.index, r.camera) == key), None)
        if same is not None:
            self.selected, self.pick = same, None

    def _on_progress(self, done: int, total: int, msg: str) -> None:
        if not self._building:
            return
        if not total:
            self._set_busy("Reading GPS", msg)
            return
        detail = f"{done:,} / {total:,} clips"
        if 0 < done < total:
            detail += map_eta_text(self._eta)
        self._set_busy("Reading GPS", detail, done / total)

    def _set_busy(self, title: str | None, detail: str = "",
                  frac: float | None = None) -> None:
        """One place for 'something is loading': the thin bar + label under the
        filters, the card on the map, and the GPS line of the summary."""
        if title is None:
            self.progress.hide()
            self.progress_label.hide()
            self.canvas_busy(None)
            self._gps_count = ""
            return
        if frac is None:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(frac * 1000))
        self.progress.show()
        self.progress_label.setText(f"{title}: {detail}" if detail else title)
        self.progress_label.show()
        self.canvas_busy((title + "…", detail, frac))
        self._gps_count = detail.split(" · ")[0] if frac is not None else ""
        if self._ready:
            self._show_summary()

    def canvas_busy(self, busy) -> None:
        canvas = getattr(self, "canvas", None)  # the bar is built before the map
        if canvas is not None:
            canvas.set_busy(busy)

    def _card_scan_progress(self, done: int, total: int, msg: str) -> None:
        # The map can't read GPS until the card scan lists the clips; say so
        # instead of showing "No routes" meanwhile.
        if self._building or self.source_box.currentText() == "library only":
            return
        self._set_busy("Scanning the card", msg, done / total if total else None)

    # ------------------------------------------------------------ filtering
    def _filter(self) -> MapFilter:
        near = self.near_point
        if near is None:
            i = self.near_box.currentIndex() - 1
            near = self.places[i] if 0 <= i < len(self.places) else None
        return MapFilter(
            since=self.since.date().toPython(), until=self.until.date().toPython(),
            kinds={k for k, cb in self.kind_boxes.items() if cb.isChecked()},
            near=near, area=self.area,
            lanes={l for l, cb in self.lane_boxes.items() if cb.isChecked()},
            with_events=self.with_events.isChecked())

    def _refilter(self, *_):
        if not self._ready:
            return
        self._want = self._filter()
        s = self.ctx.settings
        s.setValue("map/hidden_lanes", ",".join(l for l, cb in self.lane_boxes.items()
                                                 if not cb.isChecked()))
        s.setValue("map/parking", "true" if self.kind_boxes["parking"].isChecked() else "false")
        flt = self._want
        self.shown = flt.apply(self.routes)
        self.shown_events = [e for r in self.shown for e in flt.events(r)]
        self._ev_ids = set(map(id, self.shown_events))
        if self.selected is not None and self.selected not in self.shown:
            self.selected, self.pick = None, None
        self.canvas.set_routes(self.shown, self.shown_events)
        self.canvas.set_selected(self.selected, self.pick)
        self._fill_trips()
        self._fill_events()
        self._refresh_place_stats()
        self._show_summary()
        self._show_selection()
        self._update_legend()
        self.area_label.setText(
            f"Area: {self.area[0]:.3f},{self.area[1]:.3f} → {self.area[2]:.3f},{self.area[3]:.3f}"
            if self.area else "<span style='color:gray'>Shift+drag: area filter</span>")
        self.clear_area.setVisible(self.area is not None)

    def _quick_range(self, days: int | None) -> None:
        latest = max((r.start.date() for r in self.routes), default=date.today())
        self.until.blockSignals(True)
        self.until.setDate(QDate(latest.year, latest.month, latest.day)
                           if days else QDate.currentDate())
        self.until.blockSignals(False)
        first = (latest - timedelta(days=days - 1)) if days else date(2000, 1, 1)
        self.since.setDate(QDate(first.year, first.month, first.day))
        self._refilter()

    def _near_changed(self, *_):
        if self.near_box.currentIndex() != self.near_box.count() - 1 or self.near_point is None:
            self.near_point = None
        self._refilter()

    def _near_here(self, lat: float, lon: float) -> None:
        self.near_point = Place("here", lat, lon, self.radius.value())
        self._refresh_places(select_here=True)
        self._refilter()

    def _set_area(self, area) -> None:
        self.area = area
        self.canvas.set_area(area)
        self._refilter()

    def _color_changed(self, text: str) -> None:
        self.ctx.settings.setValue("map/color", text)
        self.canvas.color_mode = "speed" if text == "by speed" else "trip"
        self.canvas.update()
        self._update_legend()

    def _tiles_toggled(self, on: bool) -> None:
        self.ctx.settings.setValue("map/tiles", "true" if on else "false")
        self.tiles.online = on
        self.canvas.show_tiles = on
        self.canvas.update()
        self._update_legend()

    def _tile_status(self, msg: str) -> None:
        self.tile_label.setText(f"{msg} (offline? showing cached tiles)")

    def _fit_shown(self) -> None:
        boxes = [r.bbox for r in (self.shown or self.routes) if r.bbox]
        if boxes:
            self.canvas.fit((min(b[0] for b in boxes), min(b[1] for b in boxes),
                             max(b[2] for b in boxes), max(b[3] for b in boxes)))

    # ------------------------------------------------------------ tables
    def _place_name(self, lat: float, lon: float) -> str:
        p = nearest_place(lat, lon, self.places)
        return p.name if p else f"{lat:.4f}, {lon:.4f}"

    def _fill_trips(self) -> None:
        rows = []
        for r in self.shown:
            pins = sum(1 for e in r.events if id(e) in self._ev_ids)
            a, b = (r.points[0], r.points[-1]) if r.points else (None, None)
            rows.append([
                (f"{r.index}", r.index), (f"{r.start:%a %Y-%m-%d}", r.start),
                (f"{r.start:%H:%M}", r.start.time()), (fmt_clock(r.duration_s), r.duration_s),
                (f"{r.distance_km:.1f}", r.distance_km),
                (f"{r.max_kmh:.0f}" if r.max_kmh is not None else "", r.max_kmh or 0.0),
                (pins, pins), self._place_name(a.lat, a.lon) if a else "",
                self._place_name(b.lat, b.lon) if b else "",
                (f"{r.gps_clips}/{len(r.clips)}", r.gps_clips / max(len(r.clips), 1)),
                (r.locked or "", r.locked)])
        self.trip_table.blockSignals(True)
        self.trip_table.set_rows(rows, self.shown)
        self.trip_table.blockSignals(False)
        self.tabs.setTabText(0, f"Trips ({len(self.shown)})")

    def _fill_events(self) -> None:
        rows = []
        for e in self.shown_events:
            rows.append([(f"{e.when:%Y-%m-%d %H:%M:%S}", e.when), LANE_LABELS.get(e.lane, e.lane),
                         e.label, (f"{e.score:g}", e.score), (f"#{e.route.index}", e.route.index),
                         self._place_name(e.lat, e.lon), e.detail if e.detail != e.label else ""])
        self.event_table.blockSignals(True)
        self.event_table.set_rows(rows, self.shown_events)
        self.event_table.blockSignals(False)
        self.tabs.setTabText(1, f"Pins ({len(self.shown_events)})")

    def _trip_row_selected(self) -> None:
        sel = self.trip_table.selected_payloads()
        if sel:
            self._select(sel[0], None)
            self.canvas.fit(sel[0].bbox)

    def _event_row_selected(self) -> None:
        sel = self.event_table.selected_payloads()
        if sel:
            e = sel[0]
            self._select(e.route, Pick(e.route, None, e))
            self.canvas.center_on(e.lat, e.lon, max(self.canvas.zoom, 15))

    # ------------------------------------------------------------ selection
    def _picked(self, pick: Pick | None) -> None:
        if pick is None:
            self._select(None, None)
        else:
            self._select(pick.route, pick)

    def _select(self, route: TripRoute | None, pick: Pick | None) -> None:
        self.selected, self.pick = route, pick
        self.canvas.set_selected(route, pick)
        self.open_btn.setEnabled(route is not None)
        self._show_selection()

    def _show_selection(self) -> None:
        r = self.selected
        if r is None:
            self.selection.set_items([("Trip", "none selected"), ("", "")])
            self.sel_title.setText("<b>Selection</b> <span style='color:gray'>click a route or "
                                   "pin · double-click opens the Trip Viewer</span>")
            return
        counts: dict[str, int] = {}
        for e in r.events:
            counts[e.lane] = counts.get(e.lane, 0) + 1
        a, b = (r.points[0], r.points[-1]) if r.points else (None, None)
        avg = r.distance_km / (r.moving_s / 3600) if r.moving_s > 60 else None
        items = [
            ("Trip", f"#{r.index} [{r.camera}] {r.kind}"),
            ("When", f"{r.start:%a %Y-%m-%d %H:%M} → {r.end:%H:%M}"),
            ("Length", f"{fmt_clock(r.duration_s)} · {len(r.clips)} clips"),
            ("Distance", f"{r.distance_km:.1f} km ({r.distance_km / 1.609:.1f} mi)"),
            ("Max speed", f"{r.max_kmh:.0f} km/h ({r.max_kmh / 1.609:.0f} mph)"
                          if r.max_kmh is not None else "—"),
            ("Avg moving", f"{avg:.0f} km/h" if avg else "—"),
            ("From", self._place_name(a.lat, a.lon) if a else "—"),
            ("To", self._place_name(b.lat, b.lon) if b else "—"),
            ("GPS", f"{r.gps_clips}/{len(r.clips)} clips, {len(r.points):,} fixes"
                    + (f", {r.dropped} glitches dropped" if r.dropped else "")),
            ("Pins", ", ".join(f"{LANE_LABELS.get(k, k)} {v}" for k, v in counts.items()) or "none"),
        ]
        p = self.pick
        if p is not None:
            clip = r.clips[p.clip]
            when = clip.start + timedelta(seconds=p.into)
            what = (f"{LANE_LABELS.get(p.event.lane, p.event.lane)}: {p.event.label}"
                    if p.event else (f"{p.point.kmh:.0f} km/h" if p.point.kmh is not None else
                                     "on route"))
            items += [("Picked", f"{when:%H:%M:%S} · {what}"),
                      ("Clip", f"{clip.path.name} @ {p.into:.0f} s"),
                      ("Position", f"{p.lat:.5f}, {p.lon:.5f}"),
                      ("Trip time", fmt_clock(r.offsets[p.clip] + p.into))]
        self.selection.set_items(items)
        self.sel_title.setText(f"<b>Selection</b> trip #{r.index}"
                               + (" at the picked moment" if p else " from its start"))

    def _open_selected(self) -> None:
        if self.pick is not None:
            self._open_pick(self.pick)
        elif self.selected is not None:
            self._open(self.selected, 0, 0.0)

    def _open_pick(self, pick: Pick) -> None:
        self._open(pick.route, pick.clip, pick.into)

    def _open(self, route: TripRoute, ci: int, into: float) -> None:
        self.ctx.open_in_viewer({
            "key": route.key, "clips": route.clips, "source": str(route.clips[ci].path),
            "offset": into,
            "title": f"Trip #{route.index} {route.start:%Y-%m-%d %H:%M} [{route.camera}]"})

    # ------------------------------------------------------------ summary
    def _show_summary(self) -> None:
        shown, all_ = self.shown, self.routes
        km = sum(r.distance_km for r in shown)
        secs = sum(r.duration_s for r in shown)
        counts: dict[str, int] = {}
        for e in self.shown_events:
            counts[e.lane] = counts.get(e.lane, 0) + 1
        first = min((r.start for r in shown), default=None)
        last = max((r.start for r in shown), default=None)
        files, size = self.tiles.disk_usage() if self.tiles_box.isChecked() else (0, 0)
        no_gps = sum(1 for r in all_ if not r.points)
        self.canvas.set_empty_text(empty_map_text(all_, no_gps))
        self.summary.set_items([
            ("Trips shown", f"{len(shown)} of {len(all_)}" + (f" ({no_gps} without GPS)"
                                                              if no_gps else "")),
            ("Distance", f"{km:,.1f} km ({km / 1.609:,.1f} mi)"),
            ("Recorded", fmt_clock(secs)),
            ("Dates", f"{first:%Y-%m-%d} → {last:%Y-%m-%d}" if first else "—"),
            ("Pins", ", ".join(f"{LANE_LABELS.get(k, k)} {v}" for k, v in counts.items()) or "none"),
            ("GPS", self._stats.split(" (")[0] if self._stats and not self._building else
             (f"reading {self._gps_count}…" if self._building and self._gps_count else
              "reading…" if self._building else
              "waiting for the card scan…" if self.ctx.scanning else "not read yet")),
            ("Tiles", f"{files:,} cached ({human_size(size)})" if self.tiles_box.isChecked()
             else "off (offline grid)"),
            ("Places", f"{len(self.places)}"),
        ])

    def _update_legend(self) -> None:
        bits = []
        if self.canvas.color_mode == "speed":
            bits.append(" ".join(f"<span style='color:{c}'>■</span>&nbsp;{v}+" for v, c in SPEED_STOPS)
                        + " km/h")
        else:
            bits.append("each trip its own colour; selected trip "
                        "<span style='color:#1c7ed6'>■</span>")
        bits.append(" ".join(f"<span style='color:{lane_color(l)}'>{'◆' if l == 'moment' else '■' if l == 'locked' else '●'}"
                             f"</span>&nbsp;{LANE_LABELS[l]}"
                             for l, cb in self.lane_boxes.items() if cb.isChecked()))
        bits.append("<span style='color:gray'>drag pan · wheel zoom · Shift+drag area · "
                    "right-click for more</span>")
        self.legend.setText(" &nbsp;·&nbsp; ".join(bits))

    # ------------------------------------------------------------ places
    def _load_places(self) -> list[Place]:
        try:
            raw = json.loads(str(self.ctx.settings.value("map/places", "[]") or "[]"))
            return [Place.from_dict(d) for d in raw]
        except (ValueError, KeyError, TypeError):
            return []

    def _save_places(self) -> None:
        self.ctx.settings.setValue("map/places", json.dumps([p.to_dict() for p in self.places]))
        self._refresh_places()
        self._refilter()

    def _refresh_places(self, select_here: bool = False) -> None:
        cur = self.near_box.currentText()
        self.near_box.blockSignals(True)
        self.near_box.clear()
        self.near_box.addItem("anywhere")
        for p in self.places:
            self.near_box.addItem(f"{p.name} ({p.radius_m:.0f} m)")
        if self.near_point is not None:
            self.near_box.addItem(f"right-clicked spot ({self.near_point.radius_m:.0f} m)")
        if select_here:
            self.near_box.setCurrentIndex(self.near_box.count() - 1)
        else:
            i = self.near_box.findText(cur)
            self.near_box.setCurrentIndex(max(i, 0))
        self.near_box.blockSignals(False)
        self.canvas.set_places(self.places)

    def _refresh_place_stats(self) -> None:
        rows = []
        for p in self.places:
            through = sum(1 for r in self.shown if r.passes_within(p.lat, p.lon, p.radius_m))
            starts = sum(1 for r in self.shown if r.points and p.contains(r.points[0].lat,
                                                                           r.points[0].lon))
            ends = sum(1 for r in self.shown if r.points and p.contains(r.points[-1].lat,
                                                                         r.points[-1].lon))
            rows.append([p.name, f"{p.lat:.5f}", f"{p.lon:.5f}", (f"{p.radius_m:.0f}", p.radius_m),
                         (through, through), (starts, starts), (ends, ends)])
        self.place_table.set_rows(rows, self.places)
        stops = frequent_stops(self.shown)[:30]
        srows = []
        for st in stops:
            known = nearest_place(st.lat, st.lon, self.places)
            srows.append([f"{st.lat:.5f}, {st.lon:.5f}", (st.count, st.count),
                          (st.starts, st.starts), (st.ends, st.ends), known.name if known else ""])
        self.stop_table.set_rows(srows, stops)
        self.tabs.setTabText(2, f"Places ({len(self.places)})")

    def _add_place_at(self, lat: float, lon: float) -> None:
        name, ok = QInputDialog.getText(self, "Add place", f"Name for {lat:.5f}, {lon:.5f}:",
                                        text="Home" if not self.places else "")
        if ok and name.strip():
            self.places.append(Place(name.strip(), lat, lon, self.radius.value()))
            self._save_places()

    def _add_place_centre(self) -> None:
        from ...mapview.geo import from_unit
        self._add_place_at(*from_unit(self.canvas.cx, self.canvas.cy))

    def _selected_place(self) -> Place | None:
        sel = self.place_table.selected_payloads()
        return sel[0] if sel else None

    def _rename_place(self) -> None:
        p = self._selected_place()
        if p is None:
            return
        name, ok = QInputDialog.getText(self, "Rename place", "Name:", text=p.name)
        if ok and name.strip():
            p.name = name.strip()
            self._save_places()

    def _remove_place(self) -> None:
        p = self._selected_place()
        if p is not None:
            self.places.remove(p)
            self._save_places()

    def _radius_changed(self) -> None:
        p = self._selected_place()
        if p is not None:
            p.radius_m = self.radius.value()
            self._save_places()


__all__ = ["MapPage"]
