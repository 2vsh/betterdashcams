"""Export: highlight reels and single clips with burned-in speed, time and map."""

from __future__ import annotations

import datetime as dt
import json
import tempfile
from pathlib import Path

from PySide6.QtCore import QDateTime, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDateTimeEdit, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QSpinBox, QSplitter, QTabWidget,
    QVBoxLayout, QWidget,
)

from ...clips import filter_clips, scan_card
from ...export.command import EXPORTS, HEIGHTS, label_for, load_moments, plan_segment
from ...export.render import ENCODERS
from ...export.telemetry import coverage, top_speed
from ..jobs import fmt_secs
from ..tasks import run_bg
from ..widgets import DataTable, PathPicker, StatGrid, human_size, open_path
from .base import Page

SOURCES = ("Card", "Library")


def _library_root() -> str | None:
    try:
        from ...library import Library, default_library
        root = default_library()
        return str(root) if root and Library(root).exists else None
    except Exception:
        return None


def _when(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text)


class ExportPage(Page):
    title = "Export"
    description = ("Make a highlight reel or export one stretch of footage, with speed, date/time "
                   "and a mini-map burned in. Overlays re-encode; 'Stream copy' is instant but "
                   "plain.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        s = ctx.settings
        self.moments: list[dict] = []
        self._timeline_cache: tuple[str, list] | None = None
        self._plan_gen = 0

        # ---- source / output / overlay options
        self.source = QComboBox()
        self.source.addItems(SOURCES)
        self.source.setCurrentText(str(s.value("export/source", "Card")))
        self.source.setToolTip("Card = the card picked at the top. Library = clips imported "
                               "with `bdc import` (GPS read at import, so faster).")
        self.output = PathPicker("export/output", "Folder for exports (default: library/Exports)",
                                 default="" if _library_root() else
                                 str(Path.home() / "Dashcam exports"))
        self.parts = {}
        opts = QHBoxLayout()
        for key, text in (("speed", "Speed"), ("time", "Date/time"), ("map", "Mini-map"),
                          ("label", "Moment label")):
            cb = QCheckBox(text)
            cb.setChecked(str(s.value(f"export/{key}", "true")) == "true")
            cb.toggled.connect(self._save_opts)
            self.parts[key] = cb
            opts.addWidget(cb)
        self.units = QComboBox()
        self.units.addItems(["mph", "kmh"])
        self.units.setCurrentText(str(s.value("export/units", "mph")))
        self.height_box = QComboBox()
        self.height_box.addItems(list(HEIGHTS))
        self.height_box.setCurrentText(str(s.value("export/height", "1080")))
        self.height_box.setToolTip("Output height. Never upscales. 'source' keeps 4K (big, slow).")
        self.encoder = QComboBox()
        self.encoder.addItems(list(ENCODERS))
        self.encoder.setCurrentText(str(s.value("export/encoder", "libx264")))
        self.encoder.setToolTip("libx264 works everywhere. h264_nvenc = NVIDIA GPU, "
                                "h264_videotoolbox = Mac, h264_qsv = Intel. Much faster.")
        self.crf = QSpinBox(minimum=12, maximum=40)
        self.crf.setValue(int(s.value("export/crf", 21)))
        self.crf.setToolTip("Quality: lower = better and bigger (libx264/nvenc/qsv)")
        self.view = QComboBox()
        self.view.addItems(["front", "rear", "left", "right"])
        self.view.setCurrentText(str(s.value("export/view", "front")))
        self.view.setToolTip("360 clips (Insta360): which flat view to export. "
                             "Ordinary clips ignore it.")
        self.copy = QCheckBox("Stream copy")
        self.copy.setToolTip("No overlay, no resize, cuts on keyframes. Seconds instead of minutes.")
        self.copy.toggled.connect(self._save_opts)
        for w in (self.units, self.height_box, self.encoder, self.view):
            w.currentTextChanged.connect(self._save_opts)
        for label, w in (("Units", self.units), ("Height", self.height_box),
                         ("Encoder", self.encoder), ("CRF", self.crf)):
            opts.addWidget(QLabel(label))
            opts.addWidget(w)
        opts.addWidget(self.copy)
        opts.addStretch(1)

        form = QFormLayout()
        src_row = QHBoxLayout()
        src_row.addWidget(self.source)
        self.source_label = QLabel()
        self.source_label.setStyleSheet("color: gray")
        src_row.addWidget(self.source_label, 1)
        form.addRow("Footage", src_row)
        form.addRow("Overlay", opts)
        vrow = QHBoxLayout()
        vrow.addWidget(self.view)
        vrow.addWidget(QLabel("for 360 footage (Insta360): which way the flat video looks"))
        vrow.addStretch(1)
        form.addRow("360 view", vrow)
        form.addRow("Output", self.output)
        self.layout_.addLayout(form)
        self.source.currentTextChanged.connect(self._source_changed)

        # ---- tabs
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_reel_tab(), "Highlight reel")
        self.tabs.addTab(self._build_clip_tab(), "Single clip")

        # ---- preview + recent exports
        self.preview = QLabel("Preview: pick a moment and press 'Preview frame'.")
        self.preview.setAlignment(Qt.AlignCenter)
        self.preview.setMinimumSize(320, 180)
        self.preview.setStyleSheet("background:#111; color:#aaa")
        self._preview_pix: QPixmap | None = None
        self.recent = DataTable(["Created", "Kind", "Length", "Segments", "Overlay", "Size", "File"])
        self.recent.doubleClicked.connect(
            lambda idx: (p := self.recent.payload(idx.row())) and open_path(p))
        right = QSplitter(Qt.Vertical)
        right.addWidget(self.preview)
        rw = QWidget()
        rl = QVBoxLayout(rw)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("Exports in the output folder (double-click to play)"))
        rl.addWidget(self.recent)
        right.addWidget(rw)
        right.setSizes([300, 200])

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.tabs)
        split.addWidget(right)
        split.setSizes([700, 420])
        self.layout_.addWidget(split, 1)
        self.output.changed.connect(lambda _: self._refresh_recent())
        self._source_changed()

    # ------------------------------------------------------------------ tabs
    def _build_reel_tab(self) -> QWidget:
        s = self.ctx.settings
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        self.hl_folder = PathPicker("export/highlights", "Folder with highlights.json "
                                    "(from Highlights / `bdc highlights`)")
        self.hl_folder.changed.connect(lambda _: self._load_moments())
        row = QHBoxLayout()
        row.addWidget(QLabel("Highlights"))
        row.addWidget(self.hl_folder, 1)
        lay.addLayout(row)
        self.reel_stats = StatGrid(columns=5)
        lay.addWidget(self.reel_stats)
        self.moment_table = DataTable(["#", "Start", "Score", "Kinds", "Locked", "Parked",
                                       "Detail", "Camera clip"])
        self.moment_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.moment_table.itemSelectionChanged.connect(self._moments_selected)
        lay.addWidget(self.moment_table, 1)

        self.pre = QDoubleSpinBox(minimum=0, maximum=60, decimals=0, suffix=" s before")
        self.pre.setValue(float(s.value("export/pre", 6)))
        self.post = QDoubleSpinBox(minimum=0, maximum=60, decimals=0, suffix=" s after")
        self.post.setValue(float(s.value("export/post", 6)))
        self.max_len = QDoubleSpinBox(minimum=3, maximum=600, decimals=0, prefix="max ",
                                      suffix=" s")
        self.max_len.setValue(float(s.value("export/max", 25)))
        self.fade = QCheckBox("Fade between")
        self.fade.setChecked(True)
        self.top_n = QSpinBox(minimum=1, maximum=500, prefix="top ")
        self.top_n.setValue(10)
        for sp in (self.pre, self.post, self.max_len):
            sp.valueChanged.connect(self._moments_selected)
        opts = QHBoxLayout()
        for x in (self.pre, self.post, self.max_len, self.fade):
            opts.addWidget(x)
        opts.addStretch(1)
        lay.addLayout(opts)

        self.reel_sel = QLabel()
        self.reel_preview_btn = QPushButton("Preview frame")
        self.reel_preview_btn.setToolTip("Render one frame of the first selected moment "
                                         "with the overlay")
        self.reel_sel_btn = QPushButton("Export reel of selected")
        self.reel_top_btn = QPushButton("Export reel of")
        self.reel_preview_btn.clicked.connect(lambda: self._reel(still=True))
        self.reel_sel_btn.clicked.connect(lambda: self._reel())
        self.reel_top_btn.clicked.connect(lambda: self._reel(top=True))
        bar = QHBoxLayout()
        bar.addWidget(self.reel_sel, 1)
        for b in (self.reel_preview_btn, self.reel_sel_btn, self.reel_top_btn, self.top_n):
            bar.addWidget(b)
        lay.addLayout(bar)
        return w

    def _build_clip_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        self.clip_start = QDateTimeEdit()
        self.clip_start.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.clip_start.setCalendarPopup(True)
        self.clip_len = QDoubleSpinBox(minimum=1, maximum=3600, decimals=0, suffix=" s")
        self.clip_len.setValue(30)
        self.clip_cam = QComboBox()
        self.clip_cam.addItems(["F", "R", "I"])
        self.clip_label = QLineEdit()
        self.clip_label.setPlaceholderText("optional text, top left")
        self.use_moment = QPushButton("Use selected moment")
        self.use_moment.setToolTip("Start 10 s before the moment selected on the reel tab")
        self.use_moment.clicked.connect(self._use_moment)
        form = QFormLayout()
        r1 = QHBoxLayout()
        for x in (self.clip_start, QLabel("length"), self.clip_len, QLabel("camera"),
                  self.clip_cam, self.use_moment):
            r1.addWidget(x)
        r1.addStretch(1)
        form.addRow("From", r1)
        form.addRow("Label", self.clip_label)
        lay.addLayout(form)
        self.clip_stats = StatGrid(columns=5)
        lay.addWidget(self.clip_stats)
        self.pieces = DataTable(["Clip", "Starts", "In", "Out", "Length", "Locked"])
        lay.addWidget(QLabel("Footage used (joined across clip boundaries; stops at a gap)"))
        lay.addWidget(self.pieces, 1)
        for x in (self.clip_start.dateTimeChanged, self.clip_len.valueChanged,
                  self.clip_cam.currentTextChanged):
            x.connect(self._plan_clip)
        self.clip_preview_btn = QPushButton("Preview frame")
        self.clip_btn = QPushButton("Export clip")
        self.clip_preview_btn.clicked.connect(lambda: self._clip(still=True))
        self.clip_btn.clicked.connect(lambda: self._clip())
        bar = QHBoxLayout()
        bar.addStretch(1)
        bar.addWidget(self.clip_preview_btn)
        bar.addWidget(self.clip_btn)
        lay.addLayout(bar)
        return w

    # ------------------------------------------------------------------ state
    def _save_opts(self, *_):
        s = self.ctx.settings
        for k, cb in self.parts.items():
            s.setValue(f"export/{k}", "true" if cb.isChecked() else "false")
            cb.setEnabled(not self.copy.isChecked())
        s.setValue("export/units", self.units.currentText())
        s.setValue("export/height", self.height_box.currentText())
        s.setValue("export/encoder", self.encoder.currentText())
        s.setValue("export/view", self.view.currentText())
        s.setValue("export/crf", self.crf.value())
        for w in (self.height_box, self.encoder, self.crf, self.units):
            w.setEnabled(not self.copy.isChecked())

    def source_path(self) -> str | None:
        if self.source.currentText() == "Library":
            return _library_root()
        return self.ctx.card or None

    def _source_changed(self, *_):
        self.ctx.settings.setValue("export/source", self.source.currentText())
        self._timeline_cache = None
        src = self.source_path()
        lib = _library_root()
        self.source_label.setText(
            (src or ("no library set up (use Import)" if self.source.currentText() == "Library"
                     else "no card picked")) + (f"   ·   library: {lib}" if lib else ""))
        if lib and not self.hl_folder.path():
            cand = Path(lib) / "Highlights"
            if (cand / "highlights.json").exists():
                self.hl_folder.set_path(str(cand))
        self._load_moments()
        self._plan_clip()
        self._refresh_recent()

    def on_card_scanned(self, scan):
        cams = sorted({c.camera for c in getattr(scan, "videos", [])} - {"F", "R", "I"})
        if cams:
            cur = self.clip_cam.currentText()
            self.clip_cam.blockSignals(True)
            self.clip_cam.clear()
            self.clip_cam.addItems(["F", "R", "I"] + cams)
            self.clip_cam.setCurrentText(cur)
            self.clip_cam.blockSignals(False)
        if self.source.currentText() == "Card":
            self._timeline_cache = None
            self._plan_clip()

    def on_card_changed(self, path):
        self._source_changed()

    def on_shown(self):
        self._refresh_recent()

    def _out_dir(self) -> str | None:
        out = self.output.path()
        if out:
            return out
        src = self.source_path()
        if src and self.source.currentText() == "Library":
            return str(Path(src) / EXPORTS)
        return None

    def _timeline(self) -> list:
        """Every drive/parking clip of the source, in recording order."""
        src = self.source_path()
        if not src:
            return []
        if self._timeline_cache and self._timeline_cache[0] == src:
            return self._timeline_cache[1]
        if self.source.currentText() == "Card" and self.ctx.scan is not None:
            tl = filter_clips(self.ctx.scan.videos, kinds=("drive", "parking"))
        else:
            tl = filter_clips(scan_card(src), kinds=("drive", "parking"))
        self._timeline_cache = (src, tl)
        return tl

    # ------------------------------------------------------------------ reel tab
    def _load_moments(self):
        folder = self.hl_folder.path()
        f = Path(folder) / "highlights.json" if folder else None
        if folder and Path(folder).is_file():
            f = Path(folder)
        try:
            self.moments = load_moments(f) if f and f.is_file() else []
        except (OSError, ValueError) as e:
            self.moments = []
            self.ctx.status.emit(f"Could not read {f}: {e}")
        rows = []
        for i, m in enumerate(self.moments, 1):
            start = _when(m["start"])
            ev = m.get("events") or [{}]
            rows.append([i, (f"{start:%Y-%m-%d %H:%M:%S}", start),
                         (f"{m.get('score') or 0:.1f}", m.get("score") or 0),
                         ", ".join(m.get("kinds") or []), "locked" if m.get("locked") else "",
                         "parked" if m.get("parking") else "", label_for(m),
                         Path(ev[0].get("clip", "")).name])
        self.moment_table.set_rows(rows, list(range(1, len(self.moments) + 1)))
        self._moments_selected()

    def _moments_selected(self, *_):
        s = self.ctx.settings
        s.setValue("export/pre", self.pre.value())
        s.setValue("export/post", self.post.value())
        s.setValue("export/max", self.max_len.value())
        picked = sorted(self.moment_table.selected_payloads())
        est = 0.0
        for i in picked:
            m = self.moments[i - 1]
            ln = (_when(m.get("end") or m["start"]) - _when(m["start"])).total_seconds()
            est += min(ln + self.pre.value() + self.post.value(), self.max_len.value())
        n = len(self.moments)
        kinds: dict[str, int] = {}
        for m in self.moments:
            for k in m.get("kinds") or []:
                kinds[k] = kinds.get(k, 0) + 1
        self.reel_stats.set_items([
            ("Moments", n), ("Selected", len(picked)), ("Reel length", fmt_secs(est)),
            ("Kinds", ", ".join(f"{k} {v}" for k, v in kinds.items()) or "-"),
            ("Best score", f"{max((m.get('score') or 0) for m in self.moments):.1f}"
             if self.moments else "-"),
        ])
        self.reel_sel.setText(f"{len(picked)} of {n} moments selected, about {fmt_secs(est)}")
        self.reel_sel_btn.setEnabled(bool(picked))
        self.reel_preview_btn.setEnabled(bool(picked))
        self.reel_top_btn.setEnabled(bool(self.moments))
        self.use_moment.setEnabled(len(picked) >= 1)

    def _common_args(self) -> list[str] | None:
        src = self.source_path()
        if not src:
            QMessageBox.warning(self, "No footage", "Pick a card at the top, or set up a library.")
            return None
        args = [src]
        out = self._out_dir()
        if out:
            args += ["-o", out]
        if self.copy.isChecked():
            args.append("--copy")
        else:
            parts = [k for k, cb in self.parts.items() if cb.isChecked()]
            args += ["--overlay", ",".join(parts) or "none", "--units", self.units.currentText(),
                     "--height", self.height_box.currentText(), "--encoder",
                     self.encoder.currentText(), "--crf", str(self.crf.value()),
                     "--view", self.view.currentText()]
        return args

    def _hl_file(self) -> str | None:
        folder = self.hl_folder.path()
        if not folder:
            return None
        p = Path(folder)
        return str(p if p.is_file() else p / "highlights.json")

    def _reel(self, still: bool = False, top: bool = False):
        common = self._common_args()
        hl = self._hl_file()
        if common is None or not hl:
            return
        args = ["export", "reel", *common, "--highlights", hl, "--pre", f"{self.pre.value():g}",
                "--post", f"{self.post.value():g}", "--max-length", f"{self.max_len.value():g}"]
        if not self.fade.isChecked():
            args.append("--no-fade")
        picked = sorted(self.moment_table.selected_payloads())
        if top:
            args += ["--top", str(self.top_n.value())]
            title = f"Reel of top {self.top_n.value()}"
        else:
            if not picked:
                return
            args += ["--pick", ",".join(map(str, picked[:1] if still else picked))]
            title = f"Reel of {len(picked)} moment{'s' * (len(picked) != 1)}"
        self._submit(args, title, still)

    # ------------------------------------------------------------------ clip tab
    def _use_moment(self):
        picked = sorted(self.moment_table.selected_payloads())
        if not picked:
            return
        m = self.moments[picked[0] - 1]
        start = _when(m["start"]) - dt.timedelta(seconds=10)
        end = _when(m.get("end") or m["start"]) + dt.timedelta(seconds=20)
        self.clip_start.setDateTime(QDateTime(start.replace(microsecond=0)))
        self.clip_len.setValue(round((end - start).total_seconds()))
        self.clip_label.setText(label_for(m))
        self.tabs.setCurrentIndex(1)

    def _window(self) -> tuple[dt.datetime, dt.datetime]:
        start = self.clip_start.dateTime().toPython()
        return start, start + dt.timedelta(seconds=self.clip_len.value())

    def _plan_clip(self, *_):
        src = self.source_path()
        if not src:
            self.pieces.set_rows([])
            self.clip_stats.set_items([("Footage", "none")])
            return
        self._plan_gen += 1
        gen = self._plan_gen
        start, end = self._window()
        cam = self.clip_cam.currentText()

        unset = self.clip_start.dateTime().date().year() < 2001   # never set: QDateTimeEdit's 2000-01-01

        def work():
            tl = self._timeline()
            return plan_segment(src, start, end, cam, timeline=tl), (tl[-1].start if tl else None)

        def done(res):
            seg, last = res
            if gen != self._plan_gen:
                return
            if unset and last is not None:
                self.clip_start.setDateTime(QDateTime(last))   # re-plans for the newest clip
                return
            self._show_plan(seg, start)

        run_bg(work, done, lambda msg: self.clip_stats.set_items([("Error", msg)]))

    def _show_plan(self, seg, start):
        if seg is None:
            self.pieces.set_rows([])
            self.clip_stats.set_items([("Footage", "none in this window"), ("From", f"{start:%H:%M:%S}")])
            self.clip_btn.setEnabled(False)
            self.clip_preview_btn.setEnabled(False)
            return
        rows = []
        for c, a, b in seg.pieces:
            rows.append([c.path.name, (f"{c.start:%H:%M:%S}", c.start), (f"{a:.1f}", a),
                         (f"{b:.1f}", b), (f"{b - a:.1f} s", b - a), "locked" if c.locked else ""])
        self.pieces.set_rows(rows)
        units = self.units.currentText()
        top = top_speed(seg.samples, units)
        first = seg.pieces[0]
        begins = first[0].start + dt.timedelta(seconds=first[1])
        self.clip_stats.set_items([
            ("Starts", f"{begins:%H:%M:%S}"), ("Length", fmt_secs(seg.duration)),
            ("Clips", len(seg.pieces)), ("GPS", f"{coverage(seg.samples) * 100:.0f}%"),
            ("Top speed", f"{top:.0f} {units}" if top is not None else "no GPS"),
        ])
        self.clip_btn.setEnabled(True)
        self.clip_preview_btn.setEnabled(True)

    def _clip(self, still: bool = False):
        common = self._common_args()
        if common is None:
            return
        start, end = self._window()
        args = ["export", "clip", *common, "--from", start.isoformat(), "--to", end.isoformat(),
                "--camera", self.clip_cam.currentText()]
        if self.clip_label.text().strip():
            args += ["--label", self.clip_label.text().strip()]
        self._submit(args, f"Clip {start:%m-%d %H:%M:%S} ({fmt_secs(self.clip_len.value())})", still)

    # ------------------------------------------------------------------ jobs
    def _submit(self, args: list[str], title: str, still: bool):
        if still:
            png = Path(tempfile.gettempdir()) / "bdc-export-preview.png"
            png.unlink(missing_ok=True)
            args = args + ["--still", str(png)]
            self.preview.setText("Rendering preview…")
            self.ctx.jobs.submit("Preview: " + title, args,
                                 on_finish=lambda job: self._show_preview(png, job))
            return
        if not self._out_dir():
            QMessageBox.warning(self, "No output folder", "Pick an output folder first.")
            return
        args.append("--overwrite")
        self.ctx.jobs.submit("Export " + title, args, on_finish=lambda job: self._refresh_recent())

    def _show_preview(self, png: Path, job):
        if not png.exists():
            self.preview.setText("Preview failed; see the Jobs panel for the log.\n"
                                 + (job.last_line or ""))
            return
        self._preview_pix = QPixmap(str(png))
        self._scale_preview()

    def _scale_preview(self):
        if self._preview_pix and not self._preview_pix.isNull():
            self.preview.setPixmap(self._preview_pix.scaled(
                self.preview.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._scale_preview()

    def _refresh_recent(self):
        """List earlier exports. Runs every time the page is shown, and the
        output folder can hold hundreds of sidecars (combined trips carry their
        GPS), so the folder is read on a worker thread."""
        out = self._out_dir()
        self._recent_gen = getattr(self, "_recent_gen", 0) + 1
        gen = self._recent_gen

        def done(result):
            if gen == self._recent_gen:
                self.recent.set_rows(*result)

        run_bg(lambda: _read_recent(out), done)


def _read_recent(out: str | None) -> tuple[list, list]:
    """(rows, video paths) of the newest exports in ``out`` (worker thread)."""
    rows, paths = [], []
    if not out or not Path(out).is_dir():
        return rows, paths
    sides = []
    for side in Path(out).glob("*.json"):
        try:
            sides.append((side.stat().st_mtime, side))
        except OSError:
            continue
    for _, side in sorted(sides, reverse=True)[:200]:
        try:
            doc = json.loads(side.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict) or doc.get("kind") not in ("clip", "reel"):
            continue
        video = side.with_name(doc.get("video") or side.stem + ".mp4")
        try:
            size = video.stat().st_size
        except OSError:
            size = 0
        created = doc.get("created", "")
        rows.append([(created.replace("T", " "), created), doc.get("kind"),
                     (fmt_secs(doc.get("duration") or 0), doc.get("duration") or 0),
                     len(doc.get("segments") or []), doc.get("overlay", ""),
                     (human_size(size), size), video.name])
        paths.append(str(video))
    return rows, paths
