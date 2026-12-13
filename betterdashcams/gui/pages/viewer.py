"""Trip viewer: play a whole trip as one scrubbable video with its events marked.

Works on either the raw 1-minute clips of a trip from the card (played back to
back as one timeline) or a combined trip video from Trips & Combine (its
``.json`` sidecar says which clip each stretch came from, so events and GPS
still line up).
"""

from __future__ import annotations

import bisect
from datetime import timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QSplitter, QVBoxLayout,
    QWidget,
)

from ...clips import filter_clips
from ...combine.trips import DEFAULT_GAP_SECONDS, Trip, group_trips
from ...viewer.markers import (
    LANE_LABELS, LANES, Marker, TripData, external_markers, fmt_clock, load_trip_data,
)
from ...viewer.timeline import (
    Timeline, from_clips, from_combined, make_view_chunk, missing_chunks, next_chunk, spherical_media,
    with_view,
)
from ..context import CardScan
from ..tasks import run_bg
from ..widgets import DataTable, PathPicker, StatGrid, colored_checkbox, open_path
from .base import Page

try:  # QtMultimedia ships in PySide6-Addons
    from ..player import TripPlayer
    MULTIMEDIA_ERROR = ""
except ImportError as e:  # pragma: no cover - depends on the install
    TripPlayer = None
    MULTIMEDIA_ERROR = str(e)

from ..route_map import RouteMap
from ..timeline_bar import LANE_COLORS, TimelineBar, lane_color

PREROLL = 3.0  # jumping to an event starts this many seconds before it (a guess)
RATES = ["0.25", "0.5", "1", "1.5", "2", "4", "8"]
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


class ViewerPage(Page):
    title = "Trip Viewer"
    description = ("Scrub a whole trip as one video, from the raw clips or a combined video. "
                   "The timeline marks hard brakes, loud moments, keywords, speech, locked "
                   "clips and recording gaps; click anywhere to jump.")
    scrolls = False  # the video stays out of a scroll area; the page keeps its minimum small

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.tl: Timeline | None = None
        self.data = TripData()
        self.trips: list[tuple[Trip, str]] = []
        self.visible: list[Marker] = []
        self._speech: list[Marker] = []
        self._speech_t: list[float] = []
        self._gen = 0
        self._events_loading = False  # GPS/transcripts/highlights still being read
        self._pending_seek: tuple[str, float] | None = None  # (clip, offset) once loaded
        s = ctx.settings

        # ---------------------------------------------------------- source
        self.trip_box = QComboBox()
        self.trip_box.setMinimumWidth(360)
        self.trip_box.setToolTip("Trips found on the card (gap setting from Trips & Combine), "
                                 "newest first")
        self.trip_box.activated.connect(self._trip_chosen)
        open_btn = QPushButton("Open combined video…")
        open_btn.setToolTip("A trip_….mp4 written by Trips & Combine (its .json sidecar is used "
                            "for clip times, GPS and transcripts)")
        open_btn.clicked.connect(self._open_combined)
        self.reload_btn = QPushButton("Reload events")
        self.reload_btn.clicked.connect(self._load_data)
        self.find_btn = QPushButton("Find highlights for this trip")
        self.find_btn.setToolTip("Runs `bdc highlights` on just this trip's clips (no video "
                                 "cutting). Needed for loud spikes; takes 1-2 s per clip.")
        self.find_btn.clicked.connect(self._find_highlights)
        self.source_label = QLabel()
        # Wraps: a long trip line (360 footage adds "front view (3/105 pieces
        # ready)") must never widen the window past a laptop screen.
        self.source_label.setWordWrap(True)
        self.source_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        # 360 footage (Insta360): played as a flat view, reframed by FFmpeg.
        self._raw_tl: Timeline | None = None  # the 360 timeline before reframing
        self.view_label = QLabel("360 view")
        self.view_box = QComboBox()
        self.view_box.addItems(["front", "rear", "left", "right"])
        self.view_box.setCurrentText(str(s.value("viewer/view360", "front")))
        self.view_box.setToolTip("360 clips are shown as a flat view in this direction, levelled "
                                 "with the camera's own tilt sensor. FFmpeg makes each view in "
                                 "30-second pieces (around where you watch first) and keeps them "
                                 "in the cache; playback starts as soon as the first piece is ready.")
        self.view_box.activated.connect(self._view_changed)
        self._not_ready: set[Path] = set()  # 360 pieces still being made
        self._view_job = None
        self._view_want = {"t": 0.0, "seek": 0}  # what the piece maker should make first
        # 360 piece-making status (progress, ETA, waiting, errors); hidden otherwise.
        self.view_status = QLabel()
        self.view_status.setWordWrap(True)
        self.view_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        for w in (self.view_label, self.view_box, self.view_status):
            w.setVisible(False)
        src = QHBoxLayout()
        src.addWidget(QLabel("Trip"))
        src.addWidget(self.trip_box, 1)
        src.addWidget(self.view_label)
        src.addWidget(self.view_box)
        src.addWidget(open_btn)
        src.addWidget(self.reload_btn)
        src.addWidget(self.find_btn)

        self.transcripts = PathPicker("transcribe/out", "Transcripts folder (from Transcribe)",
                                      default=str(Path.home() / "dashcam" / "transcripts"))
        self.highlights = PathPicker("highlights/out", "Highlights folder",
                                     default=str(Path.home() / "dashcam" / "highlights"))
        self.transcripts.changed.connect(lambda _: self._load_data())
        self.highlights.changed.connect(lambda _: self._load_data())
        paths = QHBoxLayout()
        paths.addWidget(QLabel("Transcripts"))
        paths.addWidget(self.transcripts, 1)
        paths.addWidget(QLabel("Highlights"))
        paths.addWidget(self.highlights, 1)
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow(src)
        form.addRow(paths)
        # Event search inside this trip (see pages/search.py; needs an index).
        self.find_query = QLineEdit(placeholderText="Find moments in this trip, e.g. 'a cyclist', "
                                                    "'stopped at a red light' (Event Search index)")
        self.find_query.returnPressed.connect(self._find_moments)
        self.find_top = QSpinBox(minimum=1, maximum=200, value=15)
        self.find_top.setToolTip("How many moments to mark")
        find_go = QPushButton("Find moments")
        find_go.clicked.connect(self._find_moments)
        self.find_status = QLabel()
        frow_ = QHBoxLayout()
        frow_.addWidget(self.find_query, 1)
        frow_.addWidget(QLabel("Top"))
        frow_.addWidget(self.find_top)
        frow_.addWidget(find_go)
        frow_.addWidget(self.find_status)
        form.addRow(frow_)
        form.addRow(self.source_label)
        form.addRow(self.view_status)
        self.layout_.addLayout(form)

        # ---------------------------------------------------------- video
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(3)
        if TripPlayer is not None:
            self.player = TripPlayer(self)
            self.player.position.connect(self._on_position)
            self.player.playing_changed.connect(self._on_playing)
            self.player.error.connect(lambda m: self.ctx.status.emit(m))
            self.player.waiting.connect(self._waiting_for_piece)
            ll.addWidget(self.player.view, 1)
        else:
            self.player = None
            msg = QLabel("Video playback needs Qt Multimedia (PySide6-Addons), which isn't "
                         "installed:<br><code>pip install PySide6-Addons</code> or re-run the "
                         f"installer.<br><span style='color:gray'>{MULTIMEDIA_ERROR}</span>")
            msg.setAlignment(Qt.AlignCenter)
            msg.setWordWrap(True)
            ll.addWidget(msg, 1)
        self.now_text = QLabel(" ")
        self.now_text.setWordWrap(True)
        self.now_text.setMinimumHeight(34)
        self.now_text.setStyleSheet(f"color: {LANE_COLORS['speech']}; font-size: 12pt;")
        ll.addWidget(self.now_text)

        # transport
        self.play_btn = QPushButton("▶ Play")
        self.play_btn.setMinimumWidth(80)
        self.play_btn.clicked.connect(self._toggle)
        buttons = [("⏮ Event", "Previous event ([)", lambda: self._jump_event(-1)),
                   ("−10 s", "Back 10 s (J)", lambda: self._nudge(-10)),
                   (None, None, None),
                   ("+10 s", "Forward 10 s (L)", lambda: self._nudge(10)),
                   ("Event ⏭", "Next event (])", lambda: self._jump_event(1)),
                   ("◀ Clip", "Start of this / previous clip", lambda: self._jump_clip(-1)),
                   ("Clip ▶", "Start of next clip", lambda: self._jump_clip(1))]
        tr = QHBoxLayout()
        for text, tip, fn in buttons:
            if text is None:
                tr.addWidget(self.play_btn)
                continue
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            tr.addWidget(b)
        self.rate = QComboBox()
        self.rate.addItems([f"{r}×" for r in RATES])
        self.rate.setCurrentText("1×")
        self.rate.currentTextChanged.connect(
            lambda t: self.player and self.player.set_rate(float(t.rstrip("×"))))
        self.mute = QCheckBox("Mute")
        self.mute.setChecked(s.value("viewer/mute", "false") == "true")
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(int(s.value("viewer/volume", 80)))
        self.volume.setMaximumWidth(90)
        self.mute.toggled.connect(self._apply_volume)
        self.volume.valueChanged.connect(self._apply_volume)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setStyleSheet("font-family: monospace;")
        self.report_btn = QPushButton("Incident report")
        self.report_btn.setToolTip(
            "Make a PDF incident report for insurance at the current moment: stills before, "
            "during and after, map, speed graph, GPS position, local + UTC time, transcript, "
            "SHA-256 of the original clips, plus the exported clip (runs `bdc report`)")
        self.report_btn.clicked.connect(self._incident_report)
        tr.addWidget(self.report_btn)
        tr.addWidget(QLabel("Speed"))
        tr.addWidget(self.rate)
        tr.addWidget(self.mute)
        tr.addWidget(self.volume)
        tr.addStretch(1)
        tr.addWidget(self.time_label)

        # ---------------------------------------------------------- right side
        self.info = StatGrid(columns=2)
        self.map_link = QLabel()
        self.map_link.setOpenExternalLinks(True)
        self.route = RouteMap()
        self.route.setMaximumHeight(220)
        self.route.setMinimumHeight(90)  # leaves the events list room on small screens
        self.route.seek.connect(self._seek)
        info_box = QWidget()
        il = QVBoxLayout(info_box)
        il.setContentsMargins(0, 0, 0, 0)
        il.addWidget(self.info)
        il.addWidget(self.map_link)
        il.addWidget(self.route, 1)

        self.table = DataTable(["Time", "Clock", "Type", "What", "Detail", "Clip"])
        self.table.setToolTip("Double-click to jump there")
        self.table.doubleClicked.connect(
            lambda idx: (m := self.table.payload(idx.row())) and self._seek(m.t - PREROLL))
        self.table_label = QLabel()
        tbl = QWidget()
        tl_ = QVBoxLayout(tbl)
        tl_.setContentsMargins(0, 0, 0, 0)
        tl_.addWidget(self.table_label)
        tl_.addWidget(self.table, 1)

        # The trip facts grow with the trip (360 view, GPS, brakes...): let them
        # scroll rather than raise the page's minimum height past a laptop screen.
        info_scroll = QScrollArea()
        info_scroll.setWidget(info_box)
        info_scroll.setWidgetResizable(True)
        info_scroll.setFrameShape(QFrame.NoFrame)
        right = QSplitter(Qt.Vertical)
        right.addWidget(info_scroll)
        right.addWidget(tbl)
        right.setStretchFactor(0, 0)  # extra height goes to the events list, not the mini-map
        right.setStretchFactor(1, 1)
        right.setSizes([260, 400])

        split = QSplitter(Qt.Horizontal)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([700, 430])
        self.layout_.addWidget(split, 1)
        # Under the video and side panel, full width: on the left alone this row
        # made the page (and the window) about 1600 px wide minimum.
        self.layout_.addLayout(tr)

        # ---------------------------------------------------------- timeline
        hidden = str(s.value("viewer/hidden_lanes", "")).split(",")
        self.lane_boxes: dict[str, QCheckBox] = {}
        frow = QHBoxLayout()
        frow.addWidget(QLabel("Show"))
        for lane in LANES:
            cb = colored_checkbox(LANE_LABELS[lane], lane_color(lane))
            cb.setChecked(lane not in hidden)
            cb.toggled.connect(self._lanes_changed)
            self.lane_boxes[lane] = cb
            frow.addWidget(cb)
        frow.addStretch(1)
        for text, tip, fn in (("−", "Zoom out (-)", lambda: self.bar.zoom(1.5)),
                              ("+", "Zoom in (+)", lambda: self.bar.zoom(1 / 1.5)),
                              ("Fit", "Whole trip (F)", lambda: self.bar.zoom_fit())):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setMaximumWidth(40)
            b.clicked.connect(fn)
            frow.addWidget(b)
        keys = "wheel = zoom, Shift+wheel = pan · Space play · ←/→ 5 s · J/L 10 s · [ ] events"
        hint = QLabel(keys)
        hint.setStyleSheet("color: gray;")
        hint.setToolTip(keys)
        # Clipped rather than widening the window when there isn't room.
        hint.setMinimumWidth(1)  # 0 would mean 'no minimum set' to Qt
        hint.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        frow.addWidget(hint)
        self.layout_.addLayout(frow)
        self.bar = TimelineBar()
        self.bar.seek.connect(self._seek)
        self.layout_.addWidget(self.bar)

        for keys, fn in (("Space", self._toggle), ("K", self._toggle),
                         ("Left", lambda: self._nudge(-5)), ("Right", lambda: self._nudge(5)),
                         ("Shift+Left", lambda: self._nudge(-1)),
                         ("Shift+Right", lambda: self._nudge(1)),
                         ("J", lambda: self._nudge(-10)), ("L", lambda: self._nudge(10)),
                         ("[", lambda: self._jump_event(-1)), ("]", lambda: self._jump_event(1)),
                         ("+", lambda: self.bar.zoom(1 / 1.5)), ("=", lambda: self.bar.zoom(1 / 1.5)),
                         ("-", lambda: self.bar.zoom(1.5)), ("F", self.bar.zoom_fit)):
            sc = QShortcut(QKeySequence(keys), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(fn)

        ctx.timeline_markers_added.connect(lambda _m: self._merge_external())
        ctx.viewer_requested.connect(self.open_request)

        self._apply_volume()
        self._lanes_changed()
        self._show_info(0.0)
        self._update_buttons()

    # ------------------------------------------------------------ sources
    def on_card_scanned(self, scan: CardScan) -> None:
        gap = float(self.ctx.settings.value("combine/gap", DEFAULT_GAP_SECONDS))
        clips = filter_clips(scan.videos, kinds=("drive", "parking"))
        trips = group_trips(clips, gap=gap)
        current = self.trip_box.currentData()
        self.trips = []
        self.trip_box.clear()
        self.trip_box.addItem("— pick a trip from the card —", None)
        for t in reversed(trips):
            for cam in t.cameras:
                cl = t.clips_for(cam)
                mins = (t.end - t.start).total_seconds() / 60
                locked = sum(c.locked for c in cl)
                label = (f"#{t.index}  {t.start:%a %Y-%m-%d %H:%M}  {mins:.0f} min  "
                         f"{len(cl)} clips  [{cam}] {t.kind}" + (f"  {locked} locked" if locked else ""))
                key = (t.label, cam)
                self.trips.append((t, cam))
                self.trip_box.addItem(label, key)
        if current:
            i = self._trip_index(current)
            if i >= 0:
                self.trip_box.setCurrentIndex(i)

    def on_card_changed(self, path: str) -> None:
        self.trip_box.clear()

    def open_request(self, req: dict) -> None:
        """Open a trip at a moment (from the Map page and other pages).

        With only ``source`` (a clip path) and ``offset``, the clip's card trip
        is found here, so pages can open any clip without knowing the trips;
        a clip that isn't on the card opens on its own. ``combined`` (+
        ``combined_offset``) opens a combined trip video instead."""
        if self.ctx.scan and self.trip_box.count() == 0:
            self.on_card_scanned(self.ctx.scan)
        src = req.get("source")
        off = float(req.get("offset") or 0.0)
        self._pending_seek = (str(src), off) if src else None
        if req.get("combined") and not (src and self.trip_of(src)):
            # The clip is no longer on the card: play the combined video.
            self.open_combined(req["combined"], seek=(str(src or ""), off,
                                                      req.get("combined_offset")))
            return
        key = tuple(req["key"]) if req.get("key") else None
        if key is None and src and not req.get("clips"):
            key = self.trip_of(src)
        i = self._trip_index(key) if key else -1
        if i >= 0:
            self.trip_box.setCurrentIndex(i)
            self._trip_chosen()
        elif req.get("clips") or src:
            clips = list(req.get("clips") or [])
            if not clips:
                from ...clips import parse_name
                clip = parse_name(src)
                if clip is None:  # not a camera file name: a combined trip video
                    self.open_combined(src, seek=("", 0.0, off))
                    return
                clips = [clip]
            self.trip_box.setCurrentIndex(0 if self.trip_box.count() else -1)
            self._open_clips(clips, str(req.get("title") or Path(str(src or "")).name or "Trip"))

    def _trip_index(self, key) -> int:
        """Row of ``key`` in the trip list. (QComboBox.findData can't match
        Python tuples, so trips opened from other pages never got selected.)"""
        key = tuple(key) if key else None
        for i in range(self.trip_box.count()):
            data = self.trip_box.itemData(i)
            if data is not None and tuple(data) == key:
                return i
        return -1

    def trip_of(self, path) -> tuple | None:
        """The trip-list key of the card trip holding the clip at ``path``."""
        name = Path(str(path)).name.upper()
        for t, cam in self.trips:
            for c in t.clips_for(cam):
                if c.path.name.upper() == name:
                    return (t.label, cam)
        return None

    def _trip_chosen(self, _i: int = 0) -> None:
        key = self.trip_box.currentData()
        if not key:
            return
        trip, cam = next(((t, c) for t, c in self.trips if (t.label, c) == key), (None, None))
        if trip is None:
            return
        self._open_clips(trip.clips_for(cam),
                         f"Trip #{trip.index} {trip.start:%Y-%m-%d %H:%M} [{cam}]")

    def _open_clips(self, clips, title: str) -> None:
        self._loading(f"Reading {len(clips)} clips…")
        gen = self._next_gen()
        self.ctx.jobs.run_task(f"Open {title} in the Trip Viewer",
                               lambda _t: _with_360(from_clips(clips, title)),
                               lambda r: gen == self._gen and self._loaded(gen, *r),
                               lambda err: self._failed(gen, err), key="viewer-open",
                               on_cancel=lambda: self._failed(gen, "Cancelled"))

    def _open_combined(self) -> None:
        start = str(self.ctx.settings.value("combine/output", "") or Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Open combined trip video", start,
                                              "Videos (*.mp4 *.MP4 *.mov);;All files (*)")
        if path:
            self.open_combined(path)

    def open_combined(self, path: str | Path, seek: tuple | None = None) -> None:
        """``seek``: (clip name, seconds into it, combined-video time to use
        when that clip isn't in the sidecar) to jump to once it is open."""
        self._pending_seek = seek
        self.trip_box.setCurrentIndex(0 if self.trip_box.count() else -1)
        self._loading(f"Opening {Path(path).name}…")
        gen = self._next_gen()
        self.ctx.jobs.run_task(f"Open {Path(path).name} in the Trip Viewer",
                               lambda _t: _with_360(from_combined(path)),
                               lambda r: gen == self._gen and self._loaded(gen, *r),
                               lambda err: self._failed(gen, err), key="viewer-open",
                               on_cancel=lambda: self._failed(gen, "Cancelled"))

    # ------------------------------------------------------------ 360 views
    def _loaded(self, gen: int, tl: Timeline, is360: bool) -> None:
        self._stop_view_job()
        for w in (self.view_label, self.view_box, self.view_status):
            w.setVisible(is360)
        if not is360:
            self._raw_tl = None
            self._not_ready = set()
            self.set_timeline(tl)
            return
        self._raw_tl = tl
        self._apply_view(gen)

    def _stop_view_job(self) -> None:
        if self._view_job is not None:
            self.ctx.jobs.cancel(self._view_job)
            self._view_job = None

    def _apply_view(self, gen: int) -> None:
        """Plan the flat pieces of the chosen view (quick: reads each clip's
        layout and tilt), show the trip at once, then make the missing pieces
        as a visible job, the ones around the playhead first."""
        tl, view = self._raw_tl, self.view_box.currentText()
        if tl is None:
            return
        self._stop_view_job()
        self._loading(f"Reading the 360 clips for the {view} view…")
        self._set_view_status(f"Reading the 360 clips for the {view} view…")

        def plan(_task):
            ntl = with_view(tl, view)
            return ntl, missing_chunks(ntl)

        def planned(r):
            if gen != self._gen:
                return
            ntl, missing = r
            self._not_ready = set(missing)
            self.set_timeline(ntl)
            if missing:
                self._start_view_job(gen, ntl, missing)
            else:
                self._set_view_status(f"{view.capitalize()} view: all {len(ntl.chunk_files)} pieces "
                                      "are cached.")

        self.ctx.jobs.run_task(f"Read 360 clips for the {view} view", plan, planned,
                               lambda err: self._view_failed(gen, err), key="viewer-open",
                               on_cancel=lambda: self._failed(gen, "Cancelled"))

    def _start_view_job(self, gen: int, ntl: Timeline, missing: list[Path]) -> None:
        from ...cameras.spherical import ChunkCancelled
        from ..tasks import TaskCancelled
        view = ntl.view or "front"
        want = self._view_want = {"t": self._now(), "seek": 0}
        total_secs = sum(b - a for a, b in map(ntl.chunk_span, missing)) or 1.0
        n_all, n_missing = len(ntl.chunk_files), len(missing)
        clock = {"t0": 0.0, "done": 0.0}
        import time as _time

        def work(task):
            left = list(missing)
            done_secs, made = 0.0, 0
            clock["t0"] = _time.monotonic()
            while left:
                piece = next_chunk(ntl, want["t"], left)
                a, b = ntl.chunk_span(piece)
                seek0 = want["seek"]
                msg = (f"{view} view: piece {made + 1} of {n_missing} "
                       f"({fmt_clock(a)}–{fmt_clock(b)} of the trip)")

                def prog(sec, base=done_secs, msg=msg):
                    clock["done"] = base + sec
                    task.progress(int(base + sec), int(total_secs), msg)

                def stop(piece=piece, seek0=seek0):
                    if task.cancelled:
                        return True
                    # The user jumped elsewhere: switch to the piece there now.
                    return want["seek"] != seek0 and next_chunk(ntl, want["t"], left) != piece

                task.progress(int(done_secs), int(total_secs), msg)
                try:
                    make_view_chunk(ntl, piece, progress=prog, cancelled=stop)
                except ChunkCancelled:
                    if task.cancelled:
                        raise TaskCancelled()
                    continue
                left.remove(piece)
                made += 1
                done_secs += b - a
                task.partial(piece)
            return made

        def progress(done, total, msg):
            if gen != self._gen:
                return
            el = _time.monotonic() - clock["t0"]
            speed = clock["done"] / el if el > 2 and clock["done"] > 0 else 0.0
            eta = f", about {fmt_clock((total_secs - clock['done']) / speed)} left" if speed else ""
            rate = f" at {speed:.1f}× real time" if speed else ""
            ready = n_all - len(self._not_ready)
            self._set_view_status(
                f"Making the {msg}. {ready} of {n_all} pieces ready; "
                f"{fmt_clock(clock['done'])} of {fmt_clock(total_secs)} still to make done{rate}{eta}. "
                "Plays as soon as the piece you're at is ready.")

        def piece_ready(piece):
            if gen != self._gen:
                return
            self._not_ready.discard(piece)
            if self.player:
                self.player.media_ready(piece)
            self._show_source()

        def done(made):
            self._view_job = None
            if gen == self._gen:
                el = _time.monotonic() - clock["t0"]
                self._set_view_status(f"{view.capitalize()} view ready for the whole trip "
                                      f"({made} pieces made in {fmt_clock(el)}, cached for next time).")
                self._show_source()

        def cancelled():
            self._view_job = None
            if gen == self._gen:
                self._set_view_status(
                    f"Stopped making the {view} view: {n_all - len(self._not_ready)} of {n_all} "
                    "pieces ready. Pick the view again to carry on.", warn=True)

        self._view_job = self.ctx.jobs.run_task(
            f"Make the {view} view of 360 footage ({ntl.title})", work, done,
            lambda err: self._view_failed(gen, err), key="viewer-360", on_progress=progress,
            on_partial=piece_ready, on_cancel=cancelled, quiet_for=0.0)

    def _set_view_status(self, text: str, warn: bool = False) -> None:
        self.view_status.setText(f"<span style='color:#c33'>{text}</span>" if warn else text)

    def _view_failed(self, gen: int, err: str) -> None:
        self._view_job = None
        if gen != self._gen:
            return
        line = err.strip().splitlines()[0] if err.strip() else "unknown error"
        self._set_view_status(f"Couldn't make the 360 view: {line}", warn=True)
        if self.tl is None or self.tl.view is None:
            self._failed(gen, err)
        else:
            self._show_source()
        self.ctx.status.emit(f"360 view failed: {line}")

    def _waiting_for_piece(self, piece) -> None:
        if piece is None or not self.tl or piece not in self.tl.chunk_files:
            return
        a, b = self.tl.chunk_span(piece)
        if self._view_job is None:
            self._set_view_status(f"The {self.tl.view} view of {fmt_clock(a)}–{fmt_clock(b)} isn't "
                                  "made. Pick the view again to make it.", warn=True)
        else:
            self._view_want["t"] = a
            self._view_want["seek"] += 1
            self._set_view_status(f"Waiting for the {self.tl.view} view of {fmt_clock(a)}–"
                                  f"{fmt_clock(b)}: it's being made now and plays as soon as it's ready.")

    def _view_changed(self, _i: int = 0) -> None:
        self.ctx.settings.setValue("viewer/view360", self.view_box.currentText())
        if self._raw_tl is None:
            return
        if self.tl and self.tl.segments:
            seg, into = self.tl.locate(self._now())
            self._pending_seek = (seg.name, into + PREROLL)  # stay at the same moment
        self._apply_view(self._next_gen())

    def set_timeline(self, tl: Timeline) -> None:
        self.tl = tl
        self.set_nav_status(f"{tl.start:%a %m-%d %H:%M} · {fmt_clock(tl.duration)}" if tl.start
                            else tl.combined.name if tl.combined else "")
        self.data = TripData()
        self.bar.set_timeline(tl)
        self.bar.set_data(self.data)
        self.route.set_data(self.data)
        if self.player:
            self.player.set_timeline(tl, self._not_ready if tl.chunks else ())
        self._refresh_table()
        self._show_source()
        self._update_buttons()
        self._on_position(0.0)
        if self._pending_seek:
            src, off, *fallback = self._pending_seek
            self._pending_seek = None
            seg = tl.find(src) if src else None
            if seg is not None:
                self._seek(max(0.0, seg.offset + off - PREROLL))
            elif fallback and fallback[0] is not None:
                self._seek(max(0.0, float(fallback[0]) - PREROLL))
        self._load_data()

    def _next_gen(self) -> int:
        self._gen += 1
        return self._gen

    def _loading(self, msg: str) -> None:
        self.source_label.setText(f"<i>{msg}</i>")

    def _failed(self, gen: int, err: str) -> None:
        if gen == self._gen:
            self.source_label.setText(f"<span style='color:#c33'>{err.splitlines()[0]}</span>")

    def _show_source(self, extra: str = "") -> None:
        tl = self.tl
        if not tl:
            self.source_label.setText("")
            return
        what = (f"Combined video <b>{tl.combined.name}</b>"
                + (" (with clip sidecar)" if len(tl.segments) > 1 or tl.segments[0].source else
                   " (no .json sidecar: no clip times, GPS or transcripts)")
                if tl.combined else f"<b>{tl.title}</b>, raw clips played back to back")
        locked = sum(s.locked for s in tl.segments)
        gaps = sum(1 for s in tl.segments if (s.gap_before or 0) > 2)
        bits = [what, f"{len(tl.segments)} clips", f"{fmt_clock(tl.duration)} of video"]
        if tl.start:
            end = tl.wall_at(tl.duration)
            bits.append(f"{tl.start:%Y-%m-%d %H:%M:%S} → {end:%H:%M:%S}" if end else "")
        if tl.view:
            n = len(tl.chunk_files)
            ready = n - len(self._not_ready & set(tl.chunk_files))
            bits.append(f"360 footage, {tl.view} view" + (f" ({ready}/{n} pieces ready)" if n and ready < n else ""))
        if locked:
            bits.append(f"{locked} locked")
        if gaps:
            bits.append(f"{gaps} recording gaps")
        if extra:
            bits.append(extra)
        self.source_label.setText(" · ".join(b for b in bits if b))

    # --------------------------------------------------------------- events
    def _highlights_file(self) -> Path | None:
        h = self.highlights.path()
        if not h or not self.tl:
            return None
        trip_file = self._trip_highlights_dir() / "highlights.json"
        if trip_file.is_file():
            return trip_file
        general = Path(h) / "highlights.json"
        return general if general.is_file() else None

    def _trip_highlights_dir(self) -> Path:
        label = f"{self.tl.start:%Y-%m-%d_%H%M%S}" if self.tl and self.tl.start else "unknown"
        cam = (self.tl.camera or "") if self.tl else ""
        return Path(self.highlights.path()) / "trips" / f"{label}{'_' + cam if cam else ''}"

    def _load_data(self) -> None:
        tl = self.tl
        if not tl:
            return
        tdir = self.transcripts.path() or None
        hfile = self._highlights_file()
        gen = self._gen
        self._show_source("<i>reading GPS, transcripts, highlights…</i>")
        # Until they're read the lanes say "…", not a misleading "(0)".
        self._events_loading = True
        self._refresh_table()

        def done(data: TripData):
            if gen != self._gen or tl is not self.tl:
                return
            self._events_loading = False
            self.data = data
            self._merge_external(refresh=False)
            self._speech = [m for m in data.markers if m.lane == "speech"]
            self._speech_t = [m.t for m in self._speech]
            self.bar.set_data(data)
            self.route.set_data(data)
            self._refresh_table()
            notes = "; ".join(data.notes)
            src = f"events from {data.highlights_file}" if data.highlights_file else ""
            self._show_source(" · ".join(x for x in (src, f"<span style='color:gray'>{notes}"
                                                     "</span>" if notes else "") if x))
            self._on_position(self.player.current_time() if self.player else self.bar.t)

        def stopped():   # cancelled in the Jobs dock: show what's there again
            if gen == self._gen and tl is self.tl:
                self._events_loading = False
                self._refresh_table()

        def fail(err: str):
            stopped()
            self._failed(gen, err)

        self.ctx.jobs.run_task("Read trip events for the Trip Viewer",
                               lambda _t: load_trip_data(tl, tdir, hfile), done, fail,
                               key="viewer-data", on_cancel=stopped)

    def _merge_external(self, refresh: bool = True) -> None:
        """Swap in the markers other pages added (search hits etc.)."""
        if not self.tl:
            return
        own = [m for m in self.data.markers if not m.external]
        self.data.markers = own + external_markers(self.tl, self.ctx.timeline_markers)
        self.data.finish()
        if refresh:
            self.bar.set_data(self.data)
            self.route.set_data(self.data)
            self._refresh_table()
            self._show_info(self._now())

    def _find_moments(self) -> None:
        """Run an event search limited to this trip's clips and mark the hits."""
        from ..search_service import SETTINGS_INDEX, default_index_dir, service
        query = self.find_query.text().strip()
        tl = self.tl
        if not query:
            return
        if not tl:
            self.find_status.setText("Open a trip first.")
            return
        svc = service()
        if svc.missing():
            self.find_status.setText("Event search isn't installed (see the Event Search page).")
            return
        from ...search.query import Filters
        stems = {seg.stem for seg in tl.segments}
        if tl.combined:
            stems.add(Path(tl.combined).stem)
        index_dir = str(self.ctx.settings.value(SETTINGS_INDEX, "") or default_index_dir())
        self.find_status.setText("Searching…")

        def done(result):
            _idx, moments, secs = result
            # Replace earlier hits for the same words instead of stacking duplicates.
            self.ctx.timeline_markers[:] = [m for m in self.ctx.timeline_markers
                                            if not (m.get("kind") == "search" and m.get("label") == query)]
            self.ctx.add_timeline_markers([m.marker() for m in moments])
            self.find_status.setText(f"{len(moments)} moments marked ({secs:.1f} s)"
                                     if moments else "No matches in this trip's indexed clips.")

        svc.search_async(index_dir, query, filters=Filters(stems=stems), top=self.find_top.value(),
                         transcripts_dir=self.transcripts.path() or None,
                         on_done=done,
                         on_error=lambda e: self.find_status.setText(f"Failed: {e.splitlines()[0][:120]}"),
                         on_status=self.find_status.setText)

    def _find_highlights(self) -> None:
        tl = self.tl
        if not tl or not tl.start:
            return
        if not self.ctx.card:
            QMessageBox.warning(self, "No card", "Pick the card folder at the top first: "
                                "highlights are found in the original clips.")
            return
        if not self.highlights.path():
            QMessageBox.warning(self, "No highlights folder", "Pick a highlights folder first.")
            return
        out = self._trip_highlights_dir()
        last = tl.segments[-1].start or tl.start
        args = ["highlights", self.ctx.card, "-o", str(out), "--no-cut", "--min-score", "0",
                "--kind", tl.kind if tl.kind in ("drive", "parking") else "all",
                "--since", tl.start.isoformat(timespec="seconds"),
                "--until", (last + timedelta(seconds=1)).isoformat(timespec="seconds")]
        if self.transcripts.path() and Path(self.transcripts.path()).is_dir():
            args += ["--transcripts", self.transcripts.path()]
        tl_ref = tl
        self.ctx.jobs.submit(f"Highlights {tl.start:%Y-%m-%d %H:%M}", args,
                             on_finish=lambda job: tl_ref is self.tl and self._load_data())

    def report_args(self, t: float | None = None) -> list[str] | None:
        """`bdc report` arguments for trip time ``t`` (default: now)."""
        if not self.tl or not self.tl.segments:
            return None
        seg, into = self.tl.locate(self._now() if t is None else t)
        src = seg.source if seg.source and Path(seg.source).is_file() else None
        # Without the original file (a combined video whose clips are gone from the
        # card) the clip name is looked up in the footage library.
        args = ["report", str(src) if src else seg.name, "--at", f"{into:.2f}"]
        if self.transcripts.path() and Path(self.transcripts.path()).is_dir():
            args += ["--transcripts", self.transcripts.path()]
        if self.tl.view:  # 360 footage: the clip and stills show the view on screen
            args += ["--view", self.tl.view]
        return args

    def _incident_report(self) -> None:
        args = self.report_args()
        if args is None:
            QMessageBox.information(self, "No trip", "Open a trip first, then move to the moment "
                                    "the report is about.")
            return
        if self.player and self.player.playing:
            self.player.pause()
        t = self._now()
        wall = self.tl.wall_at(t)
        label = f"Incident report {wall:%Y-%m-%d %H:%M:%S}" if wall else "Incident report"

        def done(job):
            folder = next((ln.split("Folder: ", 1)[1].strip() for ln in reversed(job.log)
                           if ln.startswith("Folder: ")), None)
            if job.state == "done" and folder:
                self.ctx.status.emit(f"Incident report written to {folder}")
                open_path(folder)
            elif job.state == "failed":
                self.ctx.status.emit("Incident report failed; see Jobs for the log")

        self.ctx.jobs.submit(label, args, on_finish=done)
        self.ctx.status.emit(f"{label}: started (see Jobs)")

    def _lanes_changed(self, *_):
        lanes = [l for l, cb in self.lane_boxes.items() if cb.isChecked()]
        self.ctx.settings.setValue("viewer/hidden_lanes",
                                   ",".join(l for l in LANES if l not in lanes))
        self.bar.set_lanes(lanes)
        self.route.set_lanes(lanes)
        self._refresh_table()

    def _refresh_table(self) -> None:
        lanes = set(self.bar.lanes)
        self.visible = [m for m in self.data.markers if m.lane in lanes]
        rows = []
        for m in self.visible:
            wall = self.tl.wall_at(m.t) if self.tl else None
            seg = self.tl.segment_at(m.t) if self.tl else None
            rows.append([(fmt_clock(m.t), m.t), (f"{wall:%H:%M:%S}" if wall else "", m.t),
                         LANE_LABELS[m.lane], m.label,
                         m.detail if m.detail != m.label else "",
                         seg.name if seg else ""])
        self.table.set_rows(rows, self.visible)
        counts = self.data.lane_counts()
        loading = self._events_loading
        for lane, cb in self.lane_boxes.items():
            cb.setText(f"{LANE_LABELS[lane]} (…)" if loading and not counts[lane]
                       else f"{LANE_LABELS[lane]} ({counts[lane]})")
        self.table_label.setText(f"{len(self.visible)} events shown of {len(self.data.markers)}"
                                 " · double-click to jump")

    # ------------------------------------------------------------ transport
    def _seek(self, t: float) -> None:
        if not self.tl:
            return
        t = min(max(t, 0.0), self.tl.duration)
        self._view_want["t"] = t
        self._view_want["seek"] += 1
        if self.player:
            self.player.seek(t)
        else:
            self._on_position(t)

    def _now(self) -> float:
        return self.player.current_time() if self.player else self.bar.t

    def _nudge(self, dt: float) -> None:
        self._seek(self._now() + dt)

    def _toggle(self) -> None:
        if self.player and self.tl:
            self.player.toggle()

    def _jump_event(self, direction: int) -> None:
        now = self._now()
        pts = [m.t for m in self.visible if m.lane != "speech"] or [m.t for m in self.visible]
        if direction > 0:
            nxt = [t for t in pts if t - PREROLL > now + 0.5]
            if nxt:
                self._seek(min(nxt) - PREROLL)
        else:
            prv = [t for t in pts if t - PREROLL < now - 1.0]
            if prv:
                self._seek(max(prv) - PREROLL)

    def _jump_clip(self, direction: int) -> None:
        if not self.tl:
            return
        now = self._now()
        i = self.tl.index_at(now)
        if direction < 0:
            seg = self.tl.segments[i]
            target = seg.offset if now - seg.offset > 2 or i == 0 else self.tl.segments[i - 1].offset
        else:
            target = self.tl.segments[min(i + 1, len(self.tl.segments) - 1)].offset
        self._seek(target)

    def _apply_volume(self, *_):
        self.ctx.settings.setValue("viewer/mute", "true" if self.mute.isChecked() else "false")
        self.ctx.settings.setValue("viewer/volume", self.volume.value())
        if self.player:
            self.player.set_volume(self.volume.value() / 100, self.mute.isChecked())

    def _on_playing(self, playing: bool) -> None:
        self.play_btn.setText("⏸ Pause" if playing else "▶ Play")

    def _update_buttons(self) -> None:
        has = self.tl is not None
        self.find_btn.setEnabled(has and bool(self.tl and self.tl.start))
        self.reload_btn.setEnabled(has)
        self.play_btn.setEnabled(has and self.player is not None)

    def _on_position(self, t: float) -> None:
        self._view_want["t"] = t
        self.bar.set_position(t)
        self.route.set_position(t)
        self._show_info(t)

    def _show_info(self, t: float) -> None:
        tl = self.tl
        if not tl or not tl.segments:
            self.info.set_items([("Trip", "none loaded"), ("", "")])
            self.time_label.setText("0:00 / 0:00")
            self.map_link.setText("")
            return
        seg, into = tl.locate(t)
        i = tl.index_at(t)
        wall = tl.wall_at(t)
        self.time_label.setText(f"{fmt_clock(t)} / {fmt_clock(tl.duration)}")
        fix = self.data.fix_at(t)
        speed = self.data.speed_at(t)
        nxt = next((m for m in self.visible if m.t > t + 0.5 and m.lane != "speech"), None)
        driven, vmax = self.data.driven_at(t), self.data.top_speed
        items = [
            ("Clock", f"{wall:%a %Y-%m-%d %H:%M:%S}" if wall else "unknown"),
            ("Trip time", f"{fmt_clock(t)} / {fmt_clock(tl.duration)}"),
            ("Clip", f"{i + 1}/{len(tl.segments)} {seg.name} @ {fmt_clock(into)}"
                     + ("  LOCKED" if seg.locked else "")),
            ("Speed", f"{speed:.0f} km/h ({speed / 1.609:.0f} mph)" if speed is not None else "—"),
            ("Position", f"{fix.lat:.5f}, {fix.lon:.5f}" if fix else "no fix"),
            ("Heading", f"{fix.bearing:.0f}° {COMPASS[int((fix.bearing % 360) / 45 + 0.5) % 8]}"
                        if fix and fix.bearing is not None else "—"),
            ("Distance", f"{driven:.1f} / {self.data.distance_km:.1f} km" if self.data.speed else "—"),
            ("Top speed", f"{vmax:.0f} km/h" if vmax is not None else "—"),
            ("Next event", f"{LANE_LABELS[nxt.lane]} in {fmt_clock(nxt.t - t)}: {nxt.label[:40]}"
                           if nxt else "—"),
            ("GPS clips", f"{self.data.gps_clips}/{len(tl.segments)}"
                          + (f" · transcribed {self.data.transcribed_clips}"
                             if self.data.transcribed_clips else "")),
        ]
        self.info.set_items(items)
        if fix:
            url = f"https://www.openstreetmap.org/?mlat={fix.lat:.6f}&mlon={fix.lon:.6f}#map=17/{fix.lat:.6f}/{fix.lon:.6f}"
            gurl = f"https://www.google.com/maps?q={fix.lat:.6f},{fix.lon:.6f}"
            self.map_link.setText(f"Open this spot in <a href='{url}'>OpenStreetMap</a> · "
                                  f"<a href='{gurl}'>Google Maps</a>")
        else:
            self.map_link.setText("<span style='color:gray'>no GPS fix at this moment</span>")
        # Current spoken line (speech spans are sorted by start).
        line = ""
        j = bisect.bisect_right(self._speech_t, t) - 1
        while j >= 0 and j >= bisect.bisect_right(self._speech_t, t) - 4:
            m = self._speech[j]
            if m.end is not None and m.t <= t <= m.end + 0.5:
                line = m.label
                break
            j -= 1
        self.now_text.setText(f"“{line}”" if line else " ")

    def on_shown(self) -> None:
        if self.ctx.scan and self.trip_box.count() == 0:
            self.on_card_scanned(self.ctx.scan)

    def hideEvent(self, ev) -> None:
        # Switching pages pauses playback (minimizing the window doesn't).
        if not ev.spontaneous() and self.player and self.player.playing:
            self.player.pause()
        super().hideEvent(ev)


__all__ = ["ViewerPage"]


def _with_360(tl: Timeline) -> tuple[Timeline, bool]:
    """(timeline, whether it holds 360 footage); runs on the worker thread
    because finding out may probe the files."""
    return tl, bool(spherical_media(tl))
