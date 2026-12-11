"""Stats page: distance, driving time, speeds, hard brakes and locked clips per
day, week, month or trip, from the footage library, with charts.

The numbers come from ``betterdashcams.stats`` (same as ``bdc stats``). Every
trip in the library is computed once in the background; grouping, units and
the date range are then applied in-process, so switching them is instant.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton,
                               QSplitter, QTabWidget, QVBoxLayout, QWidget)

from ...stats import core
from ..bar_chart import BarChart
from ..widgets import DataTable, StatGrid
from .base import Page

RANGES = {
    "All time": None, "Last 7 days": 7, "Last 30 days": 30, "Last 90 days": 90,
    "Last 365 days": 365, "This year": "year",
}
BY = {"Day": "day", "Week": "week", "Month": "month", "Trip": "trip"}
UNITS = ["km / km/h", "mi / mph"]


def _metrics(u: core.Units) -> dict:
    """name -> (value(period), axis/label format)."""
    d = lambda v: f"{v:,.0f}" if v >= 10 or v == 0 else f"{v:,.1f}"
    hours = lambda v: f"{v:.0f}h" if v >= 10 or v == 0 else f"{v:.1f}h"
    return {
        f"Distance ({u.dist})": (lambda p: u.d(p.distance_km), d),
        "Driving time (h)": (lambda p: p.duration_s / 3600, hours),
        "Moving time (h)": (lambda p: p.moving_s / 3600, hours),
        f"Average speed ({u.speed})": (lambda p: u.v(p.avg_kmh) or 0, d),
        f"Top speed ({u.speed})": (lambda p: u.v(p.top_kmh) or 0, d),
        "Hard brakes": (lambda p: p.hard_brakes, d),
        f"Hard brakes per 100 {u.dist}": (
            lambda p: (p.brakes_per_100km or 0) * (core.KM_PER_MI if u.miles else 1), d),
        "Locked clips": (lambda p: p.locked_clips, d),
        "Trips": (lambda p: len(p.trips), d),
    }


class StatsPage(Page):
    title = "Stats"
    description = ("Distance, driving time, speeds, hard brakes and locked clips per day, week, "
                   "month or trip, from your footage library. GPS glitches are filtered; "
                   "parking-mode clips don't count.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        s = ctx.settings
        self.trips: list[core.TripStats] | None = None
        self.periods: list[core.PeriodStats] = []
        self.shown_trips: list[core.TripStats] = []
        self._loading = False
        self._lib_stamp = None
        self._selected: int | None = None

        # ------------------------------------------------------------ controls
        row = QHBoxLayout()
        row.addWidget(QLabel("Group by"))
        self.by_box = QComboBox()
        self.by_box.addItems(list(BY))
        self.by_box.setCurrentText(str(s.value("stats/by", "Day")))
        row.addWidget(self.by_box)
        row.addWidget(QLabel("Range"))
        self.range_box = QComboBox()
        self.range_box.addItems(list(RANGES))
        self.range_box.setCurrentText(str(s.value("stats/range", "Last 90 days")))
        row.addWidget(self.range_box)
        row.addWidget(QLabel("Units"))
        self.units_box = QComboBox()
        self.units_box.addItems(UNITS)
        self.units_box.setCurrentText(str(s.value("stats/units", UNITS[0])))
        row.addWidget(self.units_box)
        row.addWidget(QLabel("Hard brake ≥"))
        self.brake_spin = QDoubleSpinBox()
        self.brake_spin.setRange(0.15, 1.0)
        self.brake_spin.setSingleStep(0.05)
        self.brake_spin.setDecimals(2)
        self.brake_spin.setSuffix(" g")
        self.brake_spin.setValue(float(s.value("stats/brake_g", core.HARD_BRAKE_G)))
        self.brake_spin.setToolTip("Deceleration (from GPS speed, over 2 s, from 20 km/h or more) "
                                   "that counts as a hard brake. Below 0.45 g is a firm stop; 0.6 g+ "
                                   "is an emergency stop.")
        row.addWidget(self.brake_spin)
        self.reload_btn = QPushButton("Reload")
        self.reload_btn.setToolTip("Re-read the library (it reloads by itself when clips are imported)")
        self.reload_btn.clicked.connect(self.reload)
        row.addWidget(self.reload_btn)
        self.status = QLabel()
        self.status.setStyleSheet("color: gray;")
        row.addWidget(self.status, 1)
        self.layout_.addLayout(row)

        self.summary = StatGrid(columns=4, wrap=True)
        self.layout_.addWidget(self.summary)

        # ------------------------------------------------------------ charts
        crow = QHBoxLayout()
        crow.addWidget(QLabel("Chart"))
        self.metric_box = QComboBox()
        crow.addWidget(self.metric_box)
        hint = QLabel("Click a bar to list its trips; click it again to show all.")
        hint.setStyleSheet("color: gray;")
        crow.addWidget(hint, 1)
        self.main_chart = BarChart()
        self.main_chart.clicked.connect(self._bar_clicked)
        self.speed_chart = BarChart("Time at speed")
        self.hour_chart = BarChart("Moving time by hour of day")
        self.charts = [self.main_chart, self.speed_chart, self.hour_chart]

        chart_box = QWidget()
        cl = QVBoxLayout(chart_box)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addLayout(crow)
        cl.addWidget(self.main_chart, 3)
        small = QHBoxLayout()
        small.addWidget(self.speed_chart)
        small.addWidget(self.hour_chart)
        cl.addLayout(small, 2)

        # ------------------------------------------------------------ tables
        self.period_table = DataTable(["Period"], stretch_last=False)
        self.period_table.itemSelectionChanged.connect(self._period_row_selected)
        self.trip_table = DataTable(["Trip"], stretch_last=False)
        self.trip_table.doubleClicked.connect(lambda i: self._open_trip(self.trip_table.payload(i.row())))
        self.trip_table.setToolTip("Double-click to open the trip in the Trip Viewer")
        self.brake_table = DataTable(["When", "Trip", "g", "Speed", "Clip"], stretch_last=True)
        self.brake_table.doubleClicked.connect(lambda i: self._open_brake(self.brake_table.payload(i.row())))
        self.brake_table.setToolTip("Double-click to watch it in the Trip Viewer")
        self.detail_tabs = QTabWidget()
        self.detail_tabs.addTab(self.trip_table, "Trips")
        self.detail_tabs.addTab(self.brake_table, "Hard brakes")
        open_row = QHBoxLayout()
        self.open_btn = QPushButton("Open trip in viewer")
        self.open_btn.clicked.connect(lambda: self._open_selected())
        self.top_btn = QPushButton("Open at top speed")
        self.top_btn.clicked.connect(lambda: self._open_selected(at_top=True))
        self.sel_label = QLabel()
        self.sel_label.setStyleSheet("color: gray;")
        open_row.addWidget(self.open_btn)
        open_row.addWidget(self.top_btn)
        open_row.addWidget(self.sel_label, 1)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addLayout(open_row)
        rl.addWidget(self.detail_tabs, 1)
        tables = QSplitter(Qt.Horizontal)
        tables.addWidget(self.period_table)
        tables.addWidget(right)
        tables.setSizes([500, 700])

        split = QSplitter(Qt.Vertical)
        split.addWidget(chart_box)
        split.addWidget(tables)
        split.setSizes([420, 300])
        self.layout_.addWidget(split, 1)

        self._fill_metrics()
        self.metric_box.setCurrentText(str(s.value("stats/metric", self.metric_box.itemText(0))))
        self.by_box.currentTextChanged.connect(lambda _: self._changed("by"))
        self.range_box.currentTextChanged.connect(lambda _: self._changed("range"))
        self.units_box.currentTextChanged.connect(lambda _: self._changed("units"))
        self.metric_box.currentTextChanged.connect(lambda _: self._changed("metric"))
        self.brake_spin.editingFinished.connect(self._brake_changed)
        self._show_empty("Open this page to read your library.")
        ctx.library_changed.connect(self._library_changed)

    # ------------------------------------------------------------ helpers
    @property
    def units(self) -> core.Units:
        return core.Units(self.units_box.currentText() == UNITS[1])

    def _fill_metrics(self) -> None:
        i = self.metric_box.currentIndex()
        self.metric_box.blockSignals(True)
        self.metric_box.clear()
        self.metric_box.addItems(list(_metrics(self.units)))
        self.metric_box.setCurrentIndex(max(0, i))
        self.metric_box.blockSignals(False)

    @staticmethod
    def _library():
        try:
            from ...library import Library, default_library
            root = default_library()
            lib = Library(root) if root else None
            return lib if lib is not None and lib.exists else None
        except Exception:
            return None

    @staticmethod
    def _stamp(lib):
        try:
            return tuple(p.stat().st_mtime_ns if p.exists() else 0
                         for p in (lib.db_path, lib.db_path.with_name("library.db-wal")))
        except OSError:
            return None

    def _show_empty(self, why: str) -> None:
        self.status.setText(why)
        for c in self.charts:
            c.empty_text = why
            c.set_data([], [])

    def _library_changed(self, _root: str = "") -> None:
        # Hidden: on_shown re-reads when the library's stamp changed.
        if self.isVisible() and not getattr(self, "_loading", False):
            self.on_shown()

    # ------------------------------------------------------------ loading
    def on_shown(self) -> None:
        lib = self._library()
        if lib is None:
            self.trips = None
            self._show_empty("No footage library set up: import a card first (Card page or `bdc import`).")
            return
        if self.trips is None or self._stamp(lib) != self._lib_stamp:
            self.reload()

    def reload(self) -> None:
        lib = self._library()
        if lib is None:
            self.on_shown()
            return
        # A change of scope mid-read (hard-brake threshold) replaces the running
        # read (same job key) rather than being ignored.
        self._gen = getattr(self, "_gen", 0) + 1
        gen = self._gen
        self._loading = True
        self.reload_btn.setEnabled(False)
        self.status.setText("Reading the library…")
        g = self.brake_spin.value()
        stamp = self._stamp(lib)

        def work(task):
            return core.compute_trips(lib, brake_g=g, progress=task.progress)

        def done(trips):
            if gen != self._gen:
                return
            self._loading = False
            self.reload_btn.setEnabled(True)
            self._lib_stamp = stamp
            self.trips = trips
            self._refresh()

        def fail(msg):
            if gen != self._gen:
                return
            self._loading = False
            self.reload_btn.setEnabled(True)
            self.status.setText(f"Could not read the library: {msg.splitlines()[0]}")

        def cancelled():
            if gen != self._gen:
                return
            self._loading = False
            self.reload_btn.setEnabled(True)
            self.status.setText("Reading the library was cancelled. Reload to try again.")

        self.ctx.jobs.run_task("Library stats", work, done, fail, key="stats",
                               on_cancel=cancelled)

    def _brake_changed(self) -> None:
        self.ctx.settings.setValue("stats/brake_g", self.brake_spin.value())
        self.reload()

    def _changed(self, what: str) -> None:
        s = self.ctx.settings
        s.setValue("stats/by", self.by_box.currentText())
        s.setValue("stats/range", self.range_box.currentText())
        s.setValue("stats/units", self.units_box.currentText())
        if what == "units":
            self._fill_metrics()
        s.setValue("stats/metric", self.metric_box.currentText())
        if what != "metric":
            self._selected = None
        self._refresh()

    # ------------------------------------------------------------ showing
    def _in_range(self) -> list[core.TripStats]:
        r = RANGES.get(self.range_box.currentText())
        trips = self.trips or []
        if r is None:
            return trips
        today = date.today()
        first = date(today.year, 1, 1) if r == "year" else today - timedelta(days=r - 1)
        return [t for t in trips if t.start.date() >= first]

    def _refresh(self) -> None:
        if self.trips is None:
            return
        u = self.units
        trips = self._in_range()
        by = BY[self.by_box.currentText()]
        self.periods = core.group(trips, by)
        tot = core.total(trips)
        n_all = len(self.trips)
        if not trips:
            self._show_empty(f"No drive trips in this range ({n_all} in the library)." if n_all
                             else "No drive trips in the library yet.")
            self.summary.set_items([])
            self.period_table.set_rows([])
            self.trip_table.set_rows([])
            self.brake_table.set_rows([])
            return
        self.status.setText(f"{len(trips)} of {n_all} trips · {trips[0].start:%Y-%m-%d} to "
                            f"{trips[-1].start:%Y-%m-%d}"
                            + (f" · {tot.unindexed} clip(s) without GPS read yet (bdc library-index)"
                               if tot.unindexed else ""))
        self._summary(tot, u)
        self._charts(u)
        self._period_rows(u, by)
        self._show_trips()

    def _summary(self, t: core.PeriodStats, u: core.Units) -> None:
        top, longest = t.top_trip, t.longest_trip
        active = [p for p in self.periods if p.trips]
        per = {"day": "day", "week": "week", "month": "month", "trip": "trip"}[BY[self.by_box.currentText()]]
        avg_per = t.distance_km / len(active) if active else None
        bp = t.brakes_per_100km
        busiest = max(active, key=lambda p: p.distance_km, default=None)
        self._summary_items = [
            ("Trips", f"{len(t.trips)} on {t.days} day(s)"),
            ("Distance", u.fd(t.distance_km)),
            (f"Per active {per}", u.fd(avg_per)),
            (f"Busiest {per}", f"{u.fd(busiest.distance_km)} · {busiest.key}" if busiest else "–"),
            ("Driving time", f"{core.fmt_duration(t.duration_s)} recorded"),
            ("Moving", f"{core.fmt_duration(t.moving_s)} ({t.moving_s / t.duration_s:.0%})"
             if t.duration_s else "–"),
            ("Average speed", f"{u.fv(t.avg_kmh)} moving"),
            ("Top speed", u.fv(t.top_kmh) + (f" · #{top.index} {top.start:%b %d %H:%M}" if top else "")),
            ("Longest trip", f"{u.fd(longest.distance_km)} · #{longest.index} {longest.start:%b %d %H:%M}"
             if longest else "–"),
            ("Hard brakes", f"{t.hard_brakes}" + (
                f" · {bp * (core.KM_PER_MI if u.miles else 1):.1f}/100 {u.dist}" if bp is not None else "")),
            ("Locked clips", str(t.locked_clips)),
            ("GPS coverage", f"{t.gps_coverage:.0%} · {t.dropped:,} glitches dropped"),
        ]
        self.summary.set_items(self._summary_items)

    def summary_text(self) -> str:
        return " | ".join(f"{k}: {v}" for k, v in getattr(self, "_summary_items", []))

    def _charts(self, u: core.Units) -> None:
        metrics = _metrics(u)
        name = self.metric_box.currentText() or next(iter(metrics))
        value, fmt = metrics.get(name, next(iter(metrics.values())))
        vals = [float(value(p) or 0) for p in self.periods]
        tips = []
        for p, v in zip(self.periods, vals):
            tips.append(f"<b>{p.key}</b> ({len(p.trips)} trip(s))<br>{name}: {fmt(v)}<br>"
                        f"{u.fd(p.distance_km)} · {core.fmt_duration(p.duration_s)} · "
                        f"avg {u.fv(p.avg_kmh)} · top {u.fv(p.top_kmh)}<br>"
                        f"{p.hard_brakes} hard brake(s) · {p.locked_clips} locked")
        self.main_chart.set_data([p.label for p in self.periods], vals, tips,
                                 title=f"{name} per {self.by_box.currentText().lower()}", fmt=fmt,
                                 show_avg=True)
        self.main_chart.set_selected(self._selected)

        src = self._selection()
        hist = core.total(src).speed_hist
        step = core.SPEED_BUCKET_KMH
        labels, h_tips = [], []
        mins = [v / 60 for v in hist]
        for i, m in enumerate(mins):
            lo, hi = i * step, (i + 1) * step
            if u.miles:
                rng = f"{lo / core.KM_PER_MI:.0f}–{hi / core.KM_PER_MI:.0f}" if i < len(mins) - 1 \
                    else f"{lo / core.KM_PER_MI:.0f}+"
            else:
                rng = f"{lo}–{hi}" if i < len(mins) - 1 else f"{lo}+"
            labels.append(rng.split("–")[0] if "–" in rng else rng)
            share = m / (sum(mins) or 1)
            h_tips.append(f"{rng} {u.speed}: {core.fmt_duration(m * 60)} ({share:.0%} of moving time)")
        scope = "" if self._selected is None else f" · {self.periods[self._selected].key}"
        self.speed_chart.set_data(labels, mins, h_tips, title=f"Minutes at speed ({u.speed}){scope}",
                                  fmt=lambda v: f"{v:,.0f}")
        hours = [v / 60 for v in core.total(src).hour_s]
        self.hour_chart.set_data([f"{h:02d}" for h in range(24)], hours,
                                 [f"{h:02d}:00–{h:02d}:59: {core.fmt_duration(m * 60)} moving"
                                  for h, m in enumerate(hours)],
                                 title=f"Minutes moving by hour of day{scope}", fmt=lambda v: f"{v:,.0f}")

    def _period_rows(self, u: core.Units, by: str) -> None:
        heads = ["Trip" if by == "trip" else "Period", "Trips", f"Dist {u.dist}", "Driving", "Moving",
                 f"Avg {u.speed}", f"Top {u.speed}", "Brakes", "Locked", "GPS"]
        self.period_table.setColumnCount(len(heads))
        self.period_table.setHorizontalHeaderLabels(heads)
        rows = []
        for i, p in enumerate(self.periods):
            first = (f"#{p.trips[0].index} {p.trips[0].start:%Y-%m-%d %H:%M}" if by == "trip" else
                     f"{p.key} {p.start:%a}" if by == "day" else
                     f"{p.key} ({p.start:%b} {p.start.day})" if by == "week" else p.key)
            rows.append([(first, p.start.isoformat() + p.key), len(p.trips),
                         (f"{u.d(p.distance_km):,.1f}", p.distance_km),
                         (core.fmt_duration(p.duration_s), p.duration_s),
                         (core.fmt_duration(p.moving_s), p.moving_s),
                         ("–" if p.avg_kmh is None else f"{u.v(p.avg_kmh):.0f}", p.avg_kmh or 0.0),
                         ("–" if p.top_kmh is None else f"{u.v(p.top_kmh):.0f}", p.top_kmh or 0.0),
                         p.hard_brakes, p.locked_clips,
                         (f"{p.gps_coverage:.0%}" if p.trips else "", p.gps_coverage)])
        self.period_table.blockSignals(True)
        self.period_table.set_rows(rows, list(range(len(self.periods))))
        self.period_table.blockSignals(False)

    def _selection(self) -> list[core.TripStats]:
        if self._selected is not None and self._selected < len(self.periods):
            return self.periods[self._selected].trips
        return self._in_range()

    def _show_trips(self) -> None:
        u = self.units
        trips = self._selection()
        self.shown_trips = trips
        heads = ["Trip", "Start", "End", "Driving", "Moving", f"Dist {u.dist}", f"Avg {u.speed}",
                 f"Top {u.speed}", "Brakes", "Locked", "Clips", "GPS", "Glitches", "Cam"]
        self.trip_table.setColumnCount(len(heads))
        self.trip_table.setHorizontalHeaderLabels(heads)
        rows = []
        for t in trips:
            rows.append([t.index, (f"{t.start:%Y-%m-%d %a %H:%M}", t.start.isoformat()),
                         (f"{t.end:%H:%M}", t.end.isoformat()),
                         (core.fmt_duration(t.duration_s), t.duration_s),
                         (core.fmt_duration(t.moving_s), t.moving_s),
                         (f"{u.d(t.distance_km):,.1f}", t.distance_km),
                         ("–" if t.avg_kmh is None else f"{u.v(t.avg_kmh):.0f}", t.avg_kmh or 0.0),
                         ("–" if t.top_kmh is None else f"{u.v(t.top_kmh):.0f}", t.top_kmh or 0.0),
                         t.hard_brakes, t.locked_clips, len(t.clips),
                         (f"{t.gps_coverage:.0%}", t.gps_coverage), t.dropped, t.camera])
        self.trip_table.set_rows(rows, trips)
        brows, bpay = [], []
        for t in trips:
            for b in t.brakes:
                when = t.start + timedelta(seconds=b.trip_t)
                brows.append([(f"{when:%Y-%m-%d %H:%M:%S}", when.isoformat()), t.index,
                              (f"{b.g:.2f}", b.g), b.detail.split(", ")[-1].replace("km/h", "km/h"),
                              f"{b.clip_id} @ {b.into:.0f}s"])
                bpay.append((t, b))
        self.brake_table.set_rows(brows, bpay)
        self.detail_tabs.setTabText(0, f"Trips ({len(trips)})")
        self.detail_tabs.setTabText(1, f"Hard brakes ({len(brows)})")
        scope = "all trips in range" if self._selected is None else self.periods[self._selected].key
        self.sel_label.setText(f"Showing {scope}")

    # ------------------------------------------------------------ selection
    def _bar_clicked(self, i: int) -> None:
        self.select_period(None if self._selected == i else i)

    def select_period(self, i: int | None) -> None:
        self._selected = i
        self.main_chart.set_selected(i)
        self.period_table.blockSignals(True)
        self.period_table.clearSelection()
        if i is not None:
            for r in range(self.period_table.rowCount()):
                if self.period_table.payload(r) == i:
                    self.period_table.selectRow(r)
                    self.period_table.scrollToItem(self.period_table.item(r, 0))
        self.period_table.blockSignals(False)
        self._charts(self.units)
        self._show_trips()

    def _period_row_selected(self) -> None:
        sel = self.period_table.selected_payloads()
        self.select_period(sel[0] if sel else None)

    # ------------------------------------------------------------ viewer
    def _open(self, t: core.TripStats, clip_id: str | None = None, into: float = 0.0) -> None:
        clips = [c.as_clip() for c in t.clips]
        ids = [c.id for c in t.clips]
        ci = ids.index(clip_id) if clip_id in ids else 0
        self.ctx.open_in_viewer({
            "key": t.key, "clips": clips, "source": str(t.clips[ci].path), "offset": into,
            "title": f"Trip #{t.index} {t.start:%Y-%m-%d %H:%M} [{t.camera}]"})

    def _open_trip(self, t) -> None:
        if t is not None:
            self._open(t)

    def _open_brake(self, payload) -> None:
        if payload:
            t, b = payload
            self._open(t, b.clip_id, max(0.0, b.into - 5))

    def _open_selected(self, at_top: bool = False) -> None:
        sel = self.trip_table.selected_payloads()
        t = sel[0] if sel else (self.shown_trips[0] if len(self.shown_trips) == 1 else None)
        if t is None:
            self.sel_label.setText("Pick a trip in the Trips list first")
            return
        if at_top and t.top_at:
            self._open(t, t.top_at[0], max(0.0, t.top_at[1] - 5))
        else:
            self._open(t)
