"""Event Search: describe a moment in plain words, get a gallery of where it happened."""

from __future__ import annotations

import json
import math
import tempfile
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
    QFrame, QHBoxLayout, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem, QProgressBar, QPushButton,
    QSpinBox, QSplitter, QVBoxLayout, QWidget,
)

from ..jobs import fmt_secs
from ..search_service import SETTINGS_INDEX, default_index_dir, service
from ..widgets import DataTable, PathPicker, StatGrid, file_actions, human_size, open_path
from .base import Page

EXAMPLES = ("e.g.  a cyclist · red light at night · heavy rain on the windshield · "
            "a police car · car pulling out in front of me · snow on the road · tunnel")


def _pixmap(data: bytes | None) -> QPixmap:
    pm = QPixmap()
    if data:
        pm.loadFromData(data, "JPG")
    return pm


# Scope choices: label, Filters.parking value, `bdc search` flag.
SCOPE_KINDS = (("All clips", None, None), ("Parking only", True, "--parking-only"),
               ("Driving only", False, "--driving-only"))


def _parking_setting(index) -> bool | None:
    try:
        return SCOPE_KINDS[int(index)][1]
    except (TypeError, ValueError, IndexError):
        return None


def card_clip_indexed(index, clip) -> bool:
    """Whether ``clip`` is in ``index``: a 360 clip only once every flat view
    is (each view is its own entry, "<stem>@front" ...)."""
    from ...search.build import SEARCH_VIEWS
    from ...search.index import clip_key
    have = index.views(clip_key(clip.path))
    if getattr(clip, "spherical", False) or clip.path.suffix.lower() == ".insv":
        return set(SEARCH_VIEWS) <= have
    return "" in have


def _has_parking(index) -> bool:
    from ...search.query import is_parking
    return any(is_parking(src.meta) for src in getattr(index, "sources", None) or [])


def brake_text(m) -> str:
    """Brake column: the nearby hard brake, or why there is none, never blank."""
    if m.braking:
        return m.braking
    if m.gps is False or (m.gps is None and m.speed_kmh is None):
        return "no GPS"
    if m.gps is None:
        return ""  # results saved by an older version: unknown
    return "none within 6 s"


def said_text(m) -> str:
    """Said column: what was said within 10 s, or why nothing shows."""
    if m.said:
        return m.said
    if m.transcribed is None:
        return "no transcripts yet"
    if m.transcribed is False:
        return "clip not transcribed"
    return "nothing said within 10 s"


def _clip_name(m) -> str:
    """The clip a hit is in; for 360 footage also the view it was seen in."""
    name = Path(m.clip_source or m.source).name
    return f"{name} ({m.view} view)" if getattr(m, "view", None) else name


class SearchPage(Page):
    title = "Event Search"
    description = ("Type what you are looking for. A local image-text model compares it with "
                   "~1 frame per second of every indexed clip; a vision model can re-check the "
                   "top hits for actions over time.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        from ...search.models import DEFAULT_EMBED_MODEL, DEFAULT_VLM, EMBED_MODELS, VLM_MODELS
        s = ctx.settings
        self.svc = service()
        self.index = None
        self.moments: list = []
        self.last_query = ""

        # ------------------------------------------------------------ index
        self.index_dir = PathPicker(SETTINGS_INDEX, "Folder for the search index",
                                    default=default_index_dir())
        self.index_dir.changed.connect(lambda _: self.refresh_index())
        self.model = QComboBox(editable=True)
        for mid, label in EMBED_MODELS.items():
            self.model.addItem(mid)
            self.model.setItemData(self.model.count() - 1, label, Qt.ToolTipRole)
        self.model.setCurrentText(str(s.value("search/model", DEFAULT_EMBED_MODEL)))
        # Don't let the longest model id set the window's minimum width.
        self.model.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.model.setMinimumContentsLength(18)
        self.model.setToolTip("\n".join(f"{k}: {v}" for k, v in EMBED_MODELS.items()))
        self.step = QDoubleSpinBox(minimum=0.25, maximum=10, singleStep=0.25, suffix=" s")
        self.step.setValue(float(s.value("search/step", 1.0)))
        self.step.setToolTip("Seconds between sampled frames")
        self.device = QComboBox()
        self.device.addItems(["auto", "cuda", "mps", "cpu"])
        self.device.setCurrentText(str(s.value("search/device", "auto")))
        self.parking = QCheckBox("Parking too")
        self.full = QCheckBox("Full decode")
        self.full.setToolTip("Decode every frame instead of only keyframes: exact spacing, "
                             "several times slower. Only needed if the camera writes few keyframes.")
        self.since = QLineEdit(placeholderText="since 2026-12-04[T13:00]")
        self.until = QLineEdit(placeholderText="until …")
        for w in (self.since, self.until):
            w.setMaximumWidth(170)
        self.index_btn = QPushButton("Index card")
        self.index_btn.setToolTip("Runs `bdc index` on the card. Already-indexed clips are skipped.")
        self.index_btn.clicked.connect(self._index_card)
        self.index_vid_btn = QPushButton("Index combined videos…")
        self.index_vid_btn.setToolTip("Index a folder of trip_….mp4 files (for when the card "
                                      "clips are gone). Not needed if the card clips are indexed.")
        self.index_vid_btn.clicked.connect(self._index_videos)
        self.setup_btn = QPushButton("Install event search")
        self.setup_btn.clicked.connect(self._setup)
        self.deps = QLabel()
        self.deps.setWordWrap(True)

        r1 = QHBoxLayout()
        for label, w in (("Model", self.model), ("Every", self.step), ("Device", self.device)):
            r1.addWidget(QLabel(label))
            r1.addWidget(w)
        r1.addWidget(self.parking)
        r1.addWidget(self.full)
        r1.addWidget(self.since)
        r1.addWidget(self.until)
        r1.addStretch(1)
        r1.addWidget(self.index_btn)
        r1.addWidget(self.index_vid_btn)
        folder = QHBoxLayout()
        folder.addWidget(self.index_dir, 1)
        folder.addWidget(self.setup_btn)
        box = QGroupBox("Index")
        form = QFormLayout(box)
        form.addRow("Folder", folder)
        form.addRow("Build", r1)
        # Its own row: next to a button, the wrapped note was cut off at the bottom.
        form.addRow(self.deps)
        self.layout_.addWidget(box)

        self.stats = StatGrid(columns=5)
        self.layout_.addWidget(self.stats)

        # Shown while the index is empty: says why Search can't work yet and
        # offers the one button that fixes it.
        self.empty_box = QFrame()
        self.empty_box.setFrameShape(QFrame.StyledPanel)
        self.empty_msg = QLabel()
        self.empty_msg.setWordWrap(True)
        self.empty_msg.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.empty_msg.setMinimumWidth(1)
        self.empty_index_btn = QPushButton("Index card now")
        self.empty_index_btn.clicked.connect(self._index_card)
        self.empty_jobs_btn = QPushButton("Show Jobs")
        self.empty_jobs_btn.clicked.connect(self._show_jobs)
        eb = QHBoxLayout(self.empty_box)
        eb.addWidget(self.empty_msg, 1)
        eb.addWidget(self.empty_index_btn)
        eb.addWidget(self.empty_jobs_btn)
        self.empty_box.hide()
        self.layout_.addWidget(self.empty_box)
        self._index_job = None

        # Live indexing progress, right on the page (the Jobs dock may be hidden).
        self.prog_box = QFrame()
        self.prog_box.setFrameShape(QFrame.StyledPanel)
        self.prog_phase = QLabel()
        self.prog_bar = QProgressBar()
        self.prog_bar.setTextVisible(False)  # macOS draws no text inside; counts go beside it
        self.prog_bar.setMinimumWidth(120)
        self.prog_count = QLabel()
        self.prog_detail = QLabel()
        self.prog_detail.setWordWrap(True)
        self.prog_detail.setMinimumWidth(1)
        self.prog_detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.prog_cancel = QPushButton("Stop indexing")
        self.prog_cancel.setToolTip("Clips finished so far stay indexed; Index card later "
                                    "carries on with the rest.")
        self.prog_cancel.clicked.connect(self._cancel_index)
        prog_jobs = QPushButton("Log…")
        prog_jobs.setToolTip("Show the Jobs panel with the full output")
        prog_jobs.clicked.connect(self._show_jobs)
        pt = QHBoxLayout()
        pt.addWidget(self.prog_phase)
        pt.addWidget(self.prog_bar, 1)
        pt.addWidget(self.prog_count)
        pt.addWidget(prog_jobs)
        pt.addWidget(self.prog_cancel)
        pl = QVBoxLayout(self.prog_box)
        pl.addLayout(pt)
        pl.addWidget(self.prog_detail)
        self.prog_box.hide()
        self.layout_.addWidget(self.prog_box)
        self.progress = None          # IndexProgress of the job shown
        self._reloaded_at = 0         # clips done when the index was last reloaded
        self._tick = QTimer(self, interval=1000)
        self._tick.timeout.connect(self._show_progress)
        self.ctx.jobs.output.connect(self._job_output)
        self.ctx.jobs.changed.connect(self._job_changed)

        # ----------------------------------------------------------- search
        self.query = QLineEdit(placeholderText="Describe the moment… " + EXAMPLES)
        self.query.returnPressed.connect(self._search)
        self.negative = QLineEdit(placeholderText="not like… (optional)")
        self.negative.setMaximumWidth(200)
        self.negative.setToolTip("Pushes down frames that look like this, e.g. 'parked car'")
        self.top = QSpinBox(minimum=1, maximum=500, value=int(s.value("search/top", 40)))
        self.search_btn = QPushButton("Search")
        self.search_btn.setDefault(True)
        self.search_btn.clicked.connect(self._search)
        q = QHBoxLayout()
        q.addWidget(self.query, 1)
        q.addWidget(self.negative)
        q.addWidget(QLabel("Top"))
        q.addWidget(self.top)
        q.addWidget(self.search_btn)

        self.min_speed = QSpinBox(maximum=300, suffix=" km/h", specialValueText="any")
        self.max_speed = QSpinBox(minimum=-1, maximum=300, value=-1, suffix=" km/h",
                                  specialValueText="any")
        self.max_speed.setToolTip("2 km/h ≈ stopped. Frames without GPS fail speed filters.")
        self.braking = QCheckBox("Near hard brake")
        self.braking.setToolTip("Only moments within 5 s of a hard brake (from GPS speed)")
        self.locked = QCheckBox("Locked only")
        self.use_transcripts = QCheckBox("Boost if said")
        self.use_transcripts.setChecked(True)
        self.use_transcripts.setToolTip("Small boost when a word of the description was said within "
                                        "10 s (uses the Transcribe page's folder)")
        self.said = QLineEdit(placeholderText="only near speech matching… (regex)")
        self.said.setMaximumWidth(220)
        # Which clips to search: (label, Filters.parking, CLI flag)
        self.scope_kind = QComboBox()
        for label, val, flag in SCOPE_KINDS:
            self.scope_kind.addItem(label, val)
        self.scope_kind.setToolTip("Parking only: clips the camera recorded in parking mode (P in the "
                                   "file name, DCIM/Movie/Parking) and combined parking trips. "
                                   "Parking clips are only indexed when 'Parking too' was ticked.")
        self.scope_kind.setCurrentIndex(max(0, self.scope_kind.findData(
            _parking_setting(s.value("search/scope_kind", None)))))
        self.combined = QLineEdit(placeholderText="all indexed footage")
        self.combined.setReadOnly(True)
        self.combined.setToolTip("Limit to one combined trip video; results also show the time "
                                 "inside that video")
        pick = QPushButton("Combined video…")
        pick.clicked.connect(self._pick_combined)
        clear = QPushButton("All")
        clear.clicked.connect(lambda: self.combined.clear())
        f = QHBoxLayout()
        for label, w in (("Speed ≥", self.min_speed), ("≤", self.max_speed)):
            f.addWidget(QLabel(label))
            f.addWidget(w)
        for w in (self.braking, self.locked, self.use_transcripts, self.said):
            f.addWidget(w)
        f.addWidget(QLabel("Scope"))
        f.addWidget(self.scope_kind)
        f.addWidget(self.combined, 1)
        f.addWidget(pick)
        f.addWidget(clear)

        self.vlm = QComboBox(editable=True)
        for mid in VLM_MODELS:
            self.vlm.addItem(mid)
        self.vlm.setToolTip("\n".join(f"{k}: {v}" for k, v in VLM_MODELS.items()))
        self.vlm.setCurrentText(str(s.value("search/vlm", DEFAULT_VLM)))
        self.recheck_n = QSpinBox(minimum=1, maximum=200, value=int(s.value("search/recheck_n", 15)))
        self.recheck_frames = QSpinBox(minimum=2, maximum=16, value=6, suffix=" frames")
        self.recheck_btn = QPushButton("Re-check top N with vision model")
        self.recheck_btn.setToolTip("Shows the frames around each hit to a local vision-language "
                                    "model and re-ranks by its yes/no answer. Runs as a job; the "
                                    "first run downloads the model (~4.5 GB for 2B).")
        self.recheck_btn.clicked.connect(self._recheck)
        self.hide_no = QCheckBox("Hide 'no' answers")
        self.hide_no.toggled.connect(self._show)
        r = QHBoxLayout()
        r.addWidget(QLabel("Vision model"))
        r.addWidget(self.vlm, 1)
        r.addWidget(QLabel("N"))
        r.addWidget(self.recheck_n)
        r.addWidget(self.recheck_frames)
        r.addWidget(self.recheck_btn)
        r.addWidget(self.hide_no)

        sbox = QGroupBox("Search")
        sl = QVBoxLayout(sbox)
        sl.addLayout(q)
        sl.addLayout(f)
        sl.addLayout(r)
        self.layout_.addWidget(sbox)

        # Right under the search box: at the bottom of the page it fell off
        # shorter screens, so failed searches looked like nothing happened.
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(1)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.layout_.addWidget(self.status)

        # ---------------------------------------------------------- results
        self.gallery = QListWidget()
        self.gallery.setViewMode(QListView.IconMode)
        self.gallery.setIconSize(QSize(256, 144))
        self.gallery.setResizeMode(QListView.Adjust)
        self.gallery.setMovement(QListView.Static)
        self.gallery.setSpacing(4)
        self.gallery.setUniformItemSizes(True)
        self.gallery.setWordWrap(True)
        self.gallery.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.gallery.itemSelectionChanged.connect(self._gallery_selected)
        self.gallery.itemDoubleClicked.connect(lambda it: self._open(it.data(Qt.UserRole)))

        self.table = DataTable(["#", "Time", "Score", "Match", "Vision", "Speed", "Brake", "Said",
                                "Clip", "@", "Combined @", "Locked", "Vision answer"])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self._table_selected)
        self.table.doubleClicked.connect(lambda idx: self._open(self.table.payload(idx.row())))
        self.table.row_actions = lambda ms: (
            [("Play in the Trip Viewer", lambda: self._open(ms[0]))]
            + file_actions([m.combined or m.clip_source or m.source for m in ms]))
        self.gallery.setToolTip("Double-click a result to play it in the Trip Viewer")

        res_split = QSplitter(Qt.Vertical)
        res_split.addWidget(self.gallery)
        res_split.addWidget(self.table)
        res_split.setSizes([420, 200])

        # detail panel
        self.preview = QLabel("Select a result")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(320, 180)
        self.strip = QHBoxLayout()
        self.strip.setSpacing(2)
        strip_w = QWidget()
        strip_w.setLayout(self.strip)
        self.detail = StatGrid(columns=1)
        self.answer = QLabel()
        self.answer.setWordWrap(True)
        self.answer.setTextInteractionFlags(Qt.TextSelectableByMouse)
        open_btn = QPushButton("Play in Trip Viewer")
        open_btn.setToolTip("Play the selected result in the Trip Viewer, a few seconds before "
                            "the moment, with the trip's timeline (double-click does the same)")
        open_btn.clicked.connect(lambda: self._open(self._current()))
        file_btn = QPushButton("Open file in system player")
        file_btn.clicked.connect(lambda: self._open_file(self._current()))
        add_sel = QPushButton("Add selected to Timeline")
        add_sel.clicked.connect(lambda: self._add_to_timeline(self._selected()))
        add_all = QPushButton("Add all to Timeline")
        add_all.clicked.connect(lambda: self._add_to_timeline(self._visible()))
        clear_tl = QPushButton("Clear timeline markers")
        clear_tl.setToolTip("Remove every marker other pages added to the Trip Viewer")
        clear_tl.clicked.connect(self._clear_timeline)
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self.preview)
        rl.addWidget(strip_w)
        rl.addWidget(self.detail)
        rl.addWidget(self.answer)
        rl.addStretch(1)
        for b in (open_btn, file_btn, add_sel, add_all, clear_tl):
            rl.addWidget(b)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(res_split)
        split.addWidget(right)
        split.setSizes([900, 360])
        self.layout_.addWidget(split, 1)

        self._check_deps()
        self.refresh_index()

    # ------------------------------------------------------------- index
    def _check_deps(self):
        miss = self.svc.missing()
        from ...search.setup import DISK_NOTE
        if miss:
            self.deps.setText(f"<span style='color:#c33'>Not installed yet: {', '.join(miss)}.</span> "
                              f"Click <b>Install event search</b> (runs <code>bdc search-setup</code>; "
                              f"picks the CUDA build on NVIDIA cards). {DISK_NOTE}")
        else:
            self.deps.setText("Packages installed. Models download on first use into "
                              "~/.cache/huggingface. " + DISK_NOTE)
        self.setup_btn.setText("Install event search" if miss else "Reinstall / update")
        for w in (self.index_btn, self.index_vid_btn, self.search_btn, self.recheck_btn):
            w.setEnabled(not miss)
        self._show_progress()

    def _setup(self):
        self.ctx.jobs.submit("Install event search", ["search-setup"],
                             on_finish=lambda job: self._check_deps())

    def refresh_index(self):
        d = self.index_dir.path()
        if not d or not Path(d).is_dir() or self.svc.missing():
            self.index = None
            self._stats()
            return

        def done(idx):
            self._index_loading = False
            self.index = idx
            self._stats()
            if self.moments:
                self._show()

        def fail(e):
            self._index_loading = False
            self._set_status(f"Index: {e}")
            self._update_empty()

        self._index_loading = True
        self.ctx.jobs.run_task("Load search index", lambda _t: self.svc.load_index(d), done,
                               fail, key="search-index")

    def _empty_reason(self) -> str | None:
        """Why Search can't find anything yet, or None when the index has videos."""
        if self.svc.missing():
            return None  # the install note above already says what to do
        if self.index is not None and len(self.index):
            return None
        if getattr(self, "_index_loading", False):
            return None  # don't flash "nothing indexed" while the index is still being read
        d = self.index_dir.path() or default_index_dir()
        job = self._index_job or next(
            (j for j in reversed(getattr(self.ctx.jobs, "jobs", []))
             if j.title in ("Index for event search", "Index combined videos")), None)
        if job is not None and job.state in ("queued", "running"):
            return ""  # the progress box shows it; Search stays off until clips exist
        if job is not None and job.state == "failed":
            last = next((l for l in reversed(job.log) if l.strip()), "")
            return (f"<span style='color:#c33'><b>Indexing failed.</b></span> {last}<br>"
                    f"Open Jobs for the full log, or try again.")
        card = self.ctx.card
        where = f"the card ({card})" if card else "a card (pick it at the top first)"
        return (f"<b>No clips indexed yet</b> in {d}, so Search has nothing to look through. "
                f"Press <b>Index card now</b> to sample {where}; it runs as a job and can take "
                f"a while the first time (the search model downloads, ~1.5 GB). "
                f"Tick <b>Parking too</b> first to include parking clips.")

    def _update_empty(self):
        reason = self._empty_reason()
        self.empty_box.setVisible(bool(reason))
        if reason:
            self.empty_msg.setText(reason)
            job = self._index_job
            self.empty_index_btn.setEnabled(job is None or job.state not in ("queued", "running"))
            self.empty_index_btn.setText("Index card again" if job is not None and
                                         job.state == "failed" else "Index card now")
        empty = reason is not None
        if not self.svc.missing():
            self.search_btn.setEnabled(not empty)
            self.recheck_btn.setEnabled(not empty)
        self.search_btn.setToolTip("Index some footage first (see the note above)" if empty else "")

    def _show_jobs(self):
        dock = getattr(self.window(), "jobs_dock", None)
        if dock is not None:
            dock.show()
            dock.raise_()

    def _stats(self, device: str | None = None):
        self._update_empty()
        idx = self.index
        items = []
        nav = "not installed" if self.svc.missing() else ""
        if idx is None:
            items = [("Index", self.index_dir.path() or "-"), ("Videos", 0)]
            nav = nav or "nothing indexed"
        else:
            st = idx.stats()
            items = [("Videos indexed", st["videos"]), ("Frames", f"{st['frames']:,}"),
                     ("Footage", fmt_secs(st["seconds"])), ("Index size", human_size(st["bytes"])),
                     ("Model", (st["model"] or "-").split("/")[-1])]
            if st.get("videos_360"):
                items.append(("360 clips", f"{st['videos_360']} (4 views each)"))
            scan = self.ctx.scan
            if scan:
                vids = [c for c in scan.videos if c.kind == "drive"]
                done = sum(1 for c in vids if card_clip_indexed(idx, c))
                items.append(("Card drive clips indexed", f"{done}/{len(vids)}"))
                nav = f"{done:,}/{len(vids):,} clips indexed" if vids else ""
            else:
                nav = f"{st['videos']:,} videos indexed"
            if st["other_model_videos"]:
                items.append(("Other-model videos (ignored)", st["other_model_videos"]))
            modes = {}
            for s_ in idx.sources:
                modes[s_.meta.get("mode")] = modes.get(s_.meta.get("mode"), 0) + 1
            items.append(("Sampling", ", ".join(f"{k} {v}" for k, v in modes.items()) or "-"))
        p, job = self.progress, self._index_job
        if p is not None and job is not None and job.state == "running" and p.total:
            items.append(("Indexing now", f"{p.done:,}/{p.total:,} clips"))
            nav = f"indexing {p.done:,}/{p.total:,}"
        self.set_nav_status(nav)
        if self.svc.embedder is not None:
            items.append(("Search runs on", self.svc.embedder.device))
        self.stats.set_items(items)

    def on_card_scanned(self, scan):
        self._stats()

    def on_shown(self):
        self._check_deps()
        self.refresh_index()
        self._attach_running()

    def _save_settings(self):
        s = self.ctx.settings
        s.setValue("search/model", self.model.currentText())
        s.setValue("search/step", self.step.value())
        s.setValue("search/device", self.device.currentText())
        s.setValue("search/top", self.top.value())
        s.setValue("search/vlm", self.vlm.currentText())
        s.setValue("search/recheck_n", self.recheck_n.value())
        s.setValue("search/scope_kind", self.scope_kind.currentIndex())

    def _index_args(self, paths: list[str]) -> list[str]:
        self._save_settings()
        args = ["index", *paths, "-o", self.index_dir.path() or default_index_dir(),
                "--model", self.model.currentText(), "--step", f"{self.step.value():g}",
                "--device", self.device.currentText()]
        if self.parking.isChecked():
            args.append("--parking")
        if self.full.isChecked():
            args.append("--full-decode")
        if self.since.text().strip():
            args += ["--since", self.since.text().strip()]
        if self.until.text().strip():
            args += ["--until", self.until.text().strip()]
        return args

    def _index_card(self):
        if not self.ctx.card:
            self._set_status("Pick the card folder at the top first.")
            return
        idx = self.index
        if idx is not None and len(idx) and idx.model_id != self.model.currentText():
            self._set_status(f"Note: the index was built with {idx.model_id}; indexing with "
                             f"{self.model.currentText()} re-does every clip.")
        self._watch(self.ctx.jobs.submit(
            "Index for event search", self._index_args([self.ctx.card]),
            on_finish=self._index_finished))

    def _index_finished(self, job):
        self.refresh_index()
        self._update_empty()

    # ------------------------------------------------------ index progress
    INDEX_TITLES = ("Index for event search", "Index combined videos")

    def _watch(self, job):
        """Follow ``job`` on the page; replays what it printed so far."""
        from ...search.progress import IndexProgress
        self._index_job = job
        self.progress = IndexProgress()
        for line in job.log[1:]:
            self.progress.feed(line)
        self._reloaded_at = self.progress.done
        self._tick.start()
        self._show_progress()

    def _attach_running(self):
        """Pick up an index job started earlier (e.g. before this page was opened)."""
        if self._index_job is not None and self._index_job.state in ("queued", "running"):
            return
        job = next((j for j in reversed(self.ctx.jobs.jobs) if j.title in self.INDEX_TITLES
                    and j.state in ("queued", "running")), None)
        if job is not None:
            self._watch(job)

    def _job_output(self, job, line):
        if job.title in self.INDEX_TITLES and job is not self._index_job \
                and job.state == "running":
            self._watch(job)
            return
        if job is not self._index_job or self.progress is None:
            return
        if self.progress.feed(line):
            self._show_progress()
            self._stats()
            # Videos count grows while it runs: reload the index now and then.
            if self.progress.done - self._reloaded_at >= 20:
                self._reloaded_at = self.progress.done
                self.refresh_index()

    def _job_changed(self, job):
        if job.title in self.INDEX_TITLES and job.state in ("queued", "running") \
                and job is not self._index_job:
            self._watch(job)
        elif job is self._index_job:
            self._show_progress()

    def _cancel_index(self):
        job = self._index_job
        if job is not None and job.state in ("queued", "running"):
            self.ctx.jobs.cancel(job)
            self._show_progress()
            self.refresh_index()

    def _show_progress(self):
        job, p = self._index_job, self.progress
        running = job is not None and job.state in ("queued", "running") and p is not None
        for b in (self.index_btn, self.index_vid_btn, self.empty_index_btn):
            b.setEnabled(not running and not self.svc.missing())
        self.index_btn.setText("Indexing…" if running else "Index card")
        self.prog_box.setVisible(running)
        self._update_empty()
        if not running:
            self._tick.stop()
            return
        frac = p.fraction()
        if job.state == "queued":
            self.prog_phase.setText("<b>Waiting for another job to finish…</b>")
            frac = None
        else:
            self.prog_phase.setText(f"<b>{p.phase}</b>")
        if frac is None:
            self.prog_bar.setRange(0, 0)  # busy
        else:
            self.prog_bar.setRange(0, 1000)
            self.prog_bar.setValue(int(frac * 1000))
        if p.downloading:
            tot = f"{p.dl_total_mb:,.0f} MB" if p.dl_total_mb else "? MB"
            self.prog_count.setText(f"{p.dl_mb or 0:,.0f} / {tot}"
                                    + (f" · {frac:.0%}" if frac is not None else ""))
        elif p.total:
            self.prog_count.setText(f"{p.done:,} / {p.total:,} clips · {p.done / p.total:.0%}")
        else:
            self.prog_count.setText("")
        bits = []
        el = job.elapsed
        if el is not None:
            bits.append(f"elapsed {fmt_secs(el)}")
        if p.eta_min is not None and p.done < p.total:
            bits.append("about " + (f"{p.eta_min:.0f} min" if p.eta_min < 90
                                    else f"{p.eta_min / 60:.1f} h") + " left")
        elif p.total and not p.done:
            bits.append("time left shows after the first clip")
        if p.realtime:
            bits.append(f"{p.realtime:.0f}× realtime")
        if p.already:
            bits.append(f"{p.already:,} already indexed (skipped)")
        if p.failed:
            bits.append(f"<span style='color:#c33'>{p.failed} failed</span>"
                        + (f" (last: {p.last_error[:80]})" if p.last_error else ""))
        if p.model:
            bits.append(f"model {p.model.split('/')[-1]}" + (f" on {p.device}" if p.device else ""))
        clip = []
        if p.current:
            clip.append(f"working on {p.current}")
        elif p.total and p.done < p.total and p.last:
            clip.append(f"working on clip {p.done + 1} of {p.total} (last done: {p.last})")
        self.prog_detail.setText(" · ".join(clip + bits) + "<br><span style='color:gray'>"
                                 "Safe to stop or quit: finished clips are kept and the next "
                                 "Index card carries on from there.</span>")

    def _index_videos(self):
        start = str(self.ctx.settings.value("combine/output", "") or Path.home())
        d = QFileDialog.getExistingDirectory(self, "Folder of combined trip videos", start)
        if d:
            self._watch(self.ctx.jobs.submit("Index combined videos", self._index_args([d]),
                                             on_finish=self._index_finished))

    # ------------------------------------------------------------ search
    def _filters(self):
        from ...search.query import Filters, combined_stems
        f = Filters(
            min_speed=self.min_speed.value() or None,
            max_speed=None if self.max_speed.value() < 0 else float(self.max_speed.value()),
            braking_within=5.0 if self.braking.isChecked() else None,
            locked_only=self.locked.isChecked(),
            parking=self.scope_kind.currentData(),
            said=self.said.text().strip() or None)
        if self.combined.text():
            f.stems = combined_stems(self.combined.text())
        return f

    def _transcripts_dirs(self) -> list[str]:
        """Where transcripts may be, best first: the Transcribe page's folder,
        the footage library's Transcripts, then the Transcribe default. Always
        looked up so the Said column fills in; the score boost is optional."""
        from ...library import default_library
        cands = [str(self.ctx.settings.value("transcribe/out", "") or "")]
        try:
            lib = default_library()
        except Exception:  # noqa: BLE001 - a broken config just means no library
            lib = None
        if lib:
            from ...library import Library
            cands.append(str(Library(lib).transcripts))
        cands.append(str(Path.home() / "dashcam" / "transcripts"))
        return [c for c in cands if c]

    def _search(self):
        query = self.query.text().strip()
        if not query:
            self._set_status("Type what you are looking for first.")
            return
        if self._empty_reason() is not None:
            self._set_status("<span style='color:#c33'>Nothing to search yet: no clips are "
                             "indexed. Press <b>Index card now</b> above.</span>")
            return
        try:
            filters = self._filters()
        except (OSError, ValueError) as e:
            self._set_status(f"Combined video: {e}")
            return
        self._save_settings()
        self.search_btn.setEnabled(False)
        self.last_query = query
        self._set_status(f"Searching for “{query}”…")

        def done(result):
            self.search_btn.setEnabled(True)
            self.index, self.moments, secs = result
            self._stats()
            self._show()
            msg = (f"“{query}”: {len(self.moments)} moments in {secs:.2f} s "
                   f"({len(self.index):,} frames compared). Scores are cosine "
                   f"similarity; compare them within one search, not across searches.")
            if filters.parking and not self.moments and not _has_parking(self.index):
                msg = ("No parking clips in the index. Tick 'Parking too' and press "
                       "Index card, then search again.")
            elif not self.moments:
                msg = (f"“{query}”: nothing matched in {len(self.index):,} indexed frames. "
                       f"Filters (Scope, speed, Near hard brake, Locked only, speech, "
                       f"combined video) may be removing everything; try with fewer.")
            self._set_status(msg)

        def fail(err):
            self.search_btn.setEnabled(True)
            self._set_status(f"<span style='color:#c33'>Search failed: "
                             f"{err.splitlines()[0]}</span>")

        self.svc.search_async(
            self.index_dir.path() or default_index_dir(), query, filters=filters,
            top=self.top.value(), negative=self.negative.text().strip() or None,
            transcripts_dir=self._transcripts_dirs(),
            boost_said=self.use_transcripts.isChecked(), device=self.device.currentText(),
            combined=self.combined.text() or None, on_done=done, on_error=fail,
            on_status=self._set_status, jobs=self.ctx.jobs)

    def _recheck(self):
        query = self.query.text().strip()
        if not query:
            self._set_status("Type a description first.")
            return
        self._save_settings()
        out = Path(tempfile.gettempdir()) / "bdc-search-recheck.json"
        args = ["search", query, "-o", self.index_dir.path() or default_index_dir(),
                "--top", str(max(self.top.value(), self.recheck_n.value())),
                "--recheck", str(self.recheck_n.value()), "--vlm", self.vlm.currentText(),
                "--recheck-frames", str(self.recheck_frames.value()),
                "--device", self.device.currentText(), "--json", str(out)]
        if self.negative.text().strip():
            args += ["--not", self.negative.text().strip()]
        if self.min_speed.value():
            args += ["--min-speed", str(self.min_speed.value())]
        if self.max_speed.value() >= 0:
            args += ["--max-speed", str(self.max_speed.value())]
        if self.braking.isChecked():
            args += ["--braking", "5"]
        if self.locked.isChecked():
            args.append("--locked-only")
        flag = SCOPE_KINDS[self.scope_kind.currentIndex()][2]
        if flag:
            args.append(flag)
        if self.said.text().strip():
            args += ["--said", self.said.text().strip()]
        if self.combined.text():
            args += ["--combined", self.combined.text()]
        tdir = next((d for d in self._transcripts_dirs() if Path(d).is_dir()), None)
        if tdir:
            args += ["--transcripts", tdir]
            if not self.use_transcripts.isChecked():
                args.append("--no-boost")
        out.unlink(missing_ok=True)
        self.last_query = query

        def finished(job):
            if not out.exists():
                self._set_status("The re-check job wrote no results; see its log in Jobs.")
                return
            from ...search.query import Moment
            data = json.loads(out.read_text(encoding="utf-8"))
            self.moments = [Moment.from_dict(d) for d in data.get("moments", [])]
            self.refresh_index()
            self._show()
            yes = sum(1 for m in self.moments if m.recheck and (m.recheck.get("yes") or 0) >= 0.5)
            self._set_status(f"“{query}”: vision model ({data.get('recheck_model')}) said yes to "
                             f"{yes} of {sum(1 for m in self.moments if m.recheck)} checked.")

        self.ctx.jobs.submit(f"Re-check “{query[:30]}”", args, on_finish=finished)
        self._set_status("Re-check running in Jobs (loads the vision model first).")

    def _pick_combined(self):
        start = str(self.ctx.settings.value("combine/output", "") or Path.home())
        path, _ = QFileDialog.getOpenFileName(self, "Combined trip video", start,
                                              "Trip videos (*.mp4 *.json);;All files (*)")
        if path:
            if not Path(path).with_suffix(".json").exists():
                self._set_status("That video has no .json sidecar from Trips & Combine.")
                return
            self.combined.setText(path)

    # ----------------------------------------------------------- results
    def _thumb(self, m, frame: int | None = None) -> bytes | None:
        idx = self.index
        src = idx.by_stem.get(m.stem) if idx else None
        if src is None:
            return None
        i = m.frame if frame is None else frame
        return src.thumb(i) if 0 <= i < len(src.t) else None

    def _visible(self) -> list:
        if not self.hide_no.isChecked():
            return list(self.moments)
        return [m for m in self.moments
                if not m.recheck or not (m.recheck.get("yes", 1) < 0.5)]

    def _show(self):
        moments = self._visible()
        self.gallery.clear()
        rows = []
        for m in moments:
            when = (m.time or "").replace("T", " ")
            vis = ""
            if m.recheck:
                y = m.recheck.get("yes")
                vis = "?" if y is None or (isinstance(y, float) and math.isnan(y)) else f"{y:.0%}"
            cap = f"#{m.rank}  {when[5:]}\n{m.score:.3f}"
            if vis:
                cap += f" · vision {vis}"
            if m.speed_kmh is not None:
                cap += f" · {m.speed_kmh:.0f} km/h"
            it = QListWidgetItem(QIcon(_pixmap(self._thumb(m))), cap)
            it.setData(Qt.UserRole, m)
            it.setToolTip(self._tooltip(m))
            self.gallery.addItem(it)
            yv = (m.recheck or {}).get("yes")
            rows.append([
                m.rank, (when, m.time or ""), (f"{m.score:.3f}", m.score), (f"{m.prob:.0%}", m.prob),
                (vis, yv if isinstance(yv, float) and not math.isnan(yv) else -1),
                (f"{m.speed_kmh:.0f}" if m.speed_kmh is not None else "no GPS",
                 m.speed_kmh if m.speed_kmh is not None else -1),
                brake_text(m), said_text(m)[:80], _clip_name(m),
                (fmt_secs(m.clip_offset), m.clip_offset),
                (fmt_secs(m.combined_offset) if m.combined_offset is not None else "",
                 m.combined_offset if m.combined_offset is not None else -1),
                "locked" if m.locked else "", (m.recheck or {}).get("answer", ""),
            ])
        self.table.set_rows(rows, moments)
        self.gallery.setGridSize(QSize(266, 190))

    def _tooltip(self, m) -> str:
        lines = [f"{m.time}  ({m.kind})", f"{m.clip_source or m.source} @ {m.clip_offset:.1f} s"
                 + (f", {m.view} view (360)" if m.view else ""),
                 f"score {m.score:.4f} (raw {m.raw_score:.4f}), model match {m.prob:.1%}"]
        if m.combined_offset is not None:
            lines.append(f"combined video @ {fmt_secs(m.combined_offset)}")
        lines.append(f"hard brake: {brake_text(m)}")
        lines.append(f"said: {said_text(m)}")
        if m.recheck:
            lines.append(f"vision: {m.recheck.get('answer')}")
        return "\n".join(lines)

    def _selected(self) -> list:
        return [it.data(Qt.UserRole) for it in self.gallery.selectedItems()]

    def _current(self):
        sel = self._selected()
        return sel[0] if sel else None

    def _gallery_selected(self):
        sel = self._selected()
        self._detail(sel[0] if sel else None)
        if getattr(self, "_syncing", False):
            return
        self._syncing = True
        ids = {id(m) for m in sel}
        self.table.clearSelection()
        for r in range(self.table.rowCount()):
            if id(self.table.payload(r)) in ids:
                self.table.selectRow(r) if len(ids) == 1 else self.table.selectionModel().select(
                    self.table.model().index(r, 0),
                    self.table.selectionModel().Select | self.table.selectionModel().Rows)
        self._syncing = False

    def _table_selected(self):
        if getattr(self, "_syncing", False):
            return
        self._syncing = True
        ids = {id(m) for m in self.table.selected_payloads()}
        for i in range(self.gallery.count()):
            it = self.gallery.item(i)
            it.setSelected(id(it.data(Qt.UserRole)) in ids)
            if it.isSelected():
                self.gallery.scrollToItem(it)
        self._syncing = False
        sel = self.table.selected_payloads()
        self._detail(sel[0] if sel else None)

    def _detail(self, m):
        while self.strip.count():
            w = self.strip.takeAt(0).widget()
            if w:
                w.deleteLater()
        if m is None:
            self.preview.setText("Select a result")
            self.detail.set_items([])
            self.answer.setText("")
            return
        pm = _pixmap(self._thumb(m))
        self.preview.setPixmap(pm.scaled(self.preview.width(), self.preview.height(),
                                         Qt.KeepAspectRatio, Qt.SmoothTransformation)
                               if not pm.isNull() else QPixmap())
        # Film strip: the frames around the hit, to see what happens over time.
        for k in range(m.frame - 3, m.frame + 4):
            data = self._thumb(m, k)
            if data is None:
                continue
            lab = QLabel()
            lab.setPixmap(_pixmap(data).scaledToWidth(64, Qt.SmoothTransformation))
            src = self.index.by_stem.get(m.stem)
            lab.setToolTip(f"{float(src.t[k]):.1f} s" + ("  ← best frame" if k == m.frame else ""))
            if k == m.frame:
                lab.setStyleSheet("border: 2px solid palette(highlight);")
            self.strip.addWidget(lab)
        items = [("When", (m.time or "?").replace("T", " ")), ("Clip", _clip_name(m)),
                 ("In clip", f"{m.clip_offset:.1f} s"), ("Span", f"{m.start:.0f}–{m.end:.0f} s"),
                 ("Score", f"{m.score:.4f}"), ("Model match", f"{m.prob:.1%}"),
                 ("Speed", f"{m.speed_kmh:.0f} km/h" if m.speed_kmh is not None else "no GPS"),
                 ("Kind", m.kind + (" · locked" if m.locked else ""))]
        if m.combined_offset is not None:
            items.append(("Combined video", f"{Path(m.combined).name} @ {fmt_secs(m.combined_offset)}"))
        items.append(("Hard brake", brake_text(m)))
        if not m.said:
            items.append(("Said", said_text(m)))
        if m.boosts:
            items.append(("Boosts", ", ".join(m.boosts)))
        self.detail.set_items(items)
        txt = []
        if m.recheck:
            txt.append(f"<b>Vision model</b> ({m.recheck.get('model', '').split('/')[-1]}): "
                       f"{m.recheck.get('answer', '')}")
        if m.said:
            txt.append(f"<b>Said nearby:</b> {m.said}")
        self.answer.setText("<br>".join(txt))

    def _open(self, m):
        """Play the moment in the Trip Viewer: the clip inside its card trip,
        or the combined video when the clip is no longer on the card."""
        if m is None:
            self._set_status("Select a result first.")
            return
        clip = m.clip_source or (None if m.combined else m.source)
        self.ctx.open_clip(clip, m.clip_offset if clip else m.offset, combined=m.combined,
                           combined_offset=m.combined_offset)

    def _open_file(self, m):
        if m is None:
            return
        p = m.combined or m.clip_source or m.source
        if p and Path(p).exists():
            open_path(p)
        else:
            self._set_status(f"File not found: {p}")

    def _add_to_timeline(self, moments):
        if not moments:
            self._set_status("Select results first (Ctrl/Shift-click for several).")
            return
        self.ctx.add_timeline_markers([m.marker() for m in moments])
        self._set_status(f"Added {len(moments)} marker(s) to the Trip Viewer's “Search hits” lane. "
                         "Open the trip there to see them.")
        self.ctx.status.emit(f"Added {len(moments)} search hit(s) to the timeline")

    def _clear_timeline(self):
        self.ctx.clear_timeline_markers()
        self._set_status("Timeline markers cleared.")

    def _set_status(self, text: str):
        self.status.setText(text)
        if text:  # also in the window's status bar, which is always on screen
            import re
            self.ctx.status.emit(re.sub(r"<[^>]+>", "", text)[:200])
