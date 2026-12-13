"""Transcribe: run Whisper over the card and browse/search what was said."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QSpinBox, QVBoxLayout, QWidget,
)

from ...transcribe import store
from ..context import CardScan
from ..widgets import DataTable, PathPicker, StatGrid, file_actions
from .base import Page

MODELS = ["tiny", "base", "small", "medium", "large-v3", "distil-large-v3"]


class TranscribePage(Page):
    title = "Transcribe"
    description = ("Speech-to-text on the clip audio, offline with Whisper. Already-done clips "
                   "are skipped, so you can stop and resume.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        s = ctx.settings
        self.rows: list[dict] = []
        self.done_stems: set[str] = set()

        # ---------------------------------------------------------- run form
        self.out = PathPicker("transcribe/out", "Folder for transcripts",
                              default=str(Path.home() / "dashcam" / "transcripts"))
        self.out.changed.connect(lambda _: self.reload())
        self.model = QComboBox(editable=True)
        self.model.addItems(MODELS)
        self.model.setCurrentText(str(s.value("transcribe/model", "small")))
        self.language = QLineEdit(str(s.value("transcribe/language", "en")))
        self.language.setMaximumWidth(60)
        self.language.setToolTip("Language code, or 'auto' to detect")
        self.device = QComboBox()
        self.device.addItems(["auto", "cpu", "cuda"])
        self.compute = QComboBox(editable=True)
        self.compute.addItems(["int8", "float16", "int8_float16", "float32"])
        self.parking = QCheckBox("Include parking")
        self.locked_only = QCheckBox("Locked only")
        self.force = QCheckBox("Redo done clips")
        self.keep_noise = QCheckBox("Keep low-confidence")
        self.since = QLineEdit(placeholderText="since 2026-12-04[T13:00]")
        self.until = QLineEdit(placeholderText="until …")
        self.limit = QSpinBox(maximum=100000, specialValueText="no limit")

        engine = QHBoxLayout()
        for label, w in (("Model", self.model), ("Lang", self.language), ("Device", self.device),
                         ("Compute", self.compute)):
            engine.addWidget(QLabel(label))
            engine.addWidget(w)
        engine.addStretch(1)
        which = QHBoxLayout()
        for w in (self.parking, self.locked_only, self.since, self.until, QLabel("Limit"),
                  self.limit, self.force, self.keep_noise):
            which.addWidget(w)
        which.addStretch(1)

        self.run_btn = QPushButton("Transcribe card")
        self.run_btn.clicked.connect(self._run)
        self.engine_note = QLabel()
        self.engine_note.setWordWrap(True)  # the 'not installed' note is long
        self.install_btn = QPushButton("Install transcription")
        self.install_btn.clicked.connect(self._install)
        run_row = QHBoxLayout()
        run_row.addWidget(self.engine_note, 1)
        run_row.addWidget(self.install_btn)
        run_row.addWidget(self.run_btn)

        box = QGroupBox("Run")
        form = QFormLayout(box)
        form.addRow("Output", self.out)
        form.addRow("Engine", engine)
        form.addRow("Clips", which)
        form.addRow(run_row)
        self.layout_.addWidget(box)

        self.stats = StatGrid(columns=5)
        self.layout_.addWidget(self.stats)

        # ------------------------------------------------------- browse/search
        self.query = QLineEdit(placeholderText="Search what was said (whole words; tick regex for patterns)")
        self.query.textChanged.connect(self._filter)
        self.regex = QCheckBox("Regex")
        self.regex.toggled.connect(self._filter)
        self.hits = QLabel()
        reload_btn = QPushButton("Reload")
        reload_btn.clicked.connect(self.reload)
        srow = QHBoxLayout()
        srow.addWidget(self.query, 1)
        srow.addWidget(self.regex)
        srow.addWidget(self.hits)
        srow.addWidget(reload_btn)
        self.table = DataTable(["Time", "Clip", "@", "Len", "Locked", "Text"])
        self.table.doubleClicked.connect(self._open)
        self.table.setToolTip("Double-click to play this moment in the Trip Viewer; "
                              "right-click for the system player")
        self.table.row_actions = lambda rows: (
            [("Play this moment in the Trip Viewer", lambda: self._play(rows[0]))]
            + file_actions([r["source"] for r in rows if r.get("source")]))

        browse = QWidget()
        bl = QVBoxLayout(browse)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addLayout(srow)
        bl.addWidget(self.table)
        self.layout_.addWidget(browse, 1)

        self._check_engine()
        self.reload()

    # ----------------------------------------------------------------- run
    def _check_engine(self):
        importlib.invalidate_caches()
        ok = importlib.util.find_spec("faster_whisper") is not None
        self.engine_note.setText(
            "faster-whisper installed. The first run downloads the model." if ok else
            "<span style='color:#c33'>faster-whisper is not installed.</span> Click "
            "<b>Install transcription</b> (runs <code>bdc extras install transcribe</code>; "
            "adds the CUDA libraries on NVIDIA PCs).")
        self.install_btn.setVisible(not ok)

    def _install(self):
        self.ctx.jobs.submit("Install transcription", ["extras", "install", "transcribe"],
                             on_finish=lambda job: self._check_engine())

    def _run(self):
        if not self.ctx.card:
            return
        s = self.ctx.settings
        s.setValue("transcribe/model", self.model.currentText())
        s.setValue("transcribe/language", self.language.text())
        args = ["transcribe", self.ctx.card, "-o", self.out.path() or "transcripts",
                "--model", self.model.currentText(), "--language", self.language.text() or "en",
                "--device", self.device.currentText(), "--compute-type", self.compute.currentText()]
        for flag, box in (("--parking", self.parking), ("--locked-only", self.locked_only),
                          ("--force", self.force), ("--keep-noise", self.keep_noise)):
            if box.isChecked():
                args.append(flag)
        if self.since.text().strip():
            args += ["--since", self.since.text().strip()]
        if self.until.text().strip():
            args += ["--until", self.until.text().strip()]
        if self.limit.value():
            args += ["--limit", str(self.limit.value())]
        self.ctx.jobs.submit(f"Transcribe ({self.model.currentText()})", args,
                             on_finish=lambda job: self.reload())

    # -------------------------------------------------------------- browse
    def reload(self):
        out = self.out.path()
        if not out or not Path(out).is_dir():
            self.rows, self.done_stems = [], set()
            self._show()
            return

        def load():
            docs = list(store.iter_transcripts(out))
            return list(store.iter_segments(out)), {d["clip"] for d in docs}

        def done(result):
            self.rows, self.done_stems = result
            self._show()

        self.ctx.jobs.run_task("Read transcripts", lambda _t: load(), done, key="transcripts")

    def on_card_scanned(self, scan: CardScan):
        self._show_stats()

    def on_shown(self):
        self.reload()

    def _show(self):
        rows = []
        for r in self.rows:
            dur = r["end"] - r["start"]
            rows.append([((r["time"] or "").replace("T", " "), r["time"] or ""), r["clip"],
                         (store._mmss(r["start"]), r["start"]), (f"{dur:.1f}s", dur),
                         "locked" if r.get("locked") else "", r["text"].strip()])
        self.table.set_rows(rows, self.rows)
        self._filter()
        self._show_stats()

    def _show_stats(self):
        scan = self.ctx.scan
        words = sum(len(r["text"].split()) for r in self.rows)
        items = [("Transcribed clips", len(self.done_stems)), ("Segments", len(self.rows)),
                 ("Words", words)]
        if scan:
            vids = [c for c in scan.videos if c.kind == "drive"]
            done = sum(1 for c in vids if c.path.stem in self.done_stems)
            items += [("Card drive clips done", f"{done}/{len(vids)}"),
                      ("Left (≈min audio)", len(vids) - done)]
            self.set_nav_status(f"{done:,}/{len(vids):,} clips done" if vids else "")
        else:
            self.set_nav_status(f"{len(self.done_stems):,} clips done" if self.done_stems else "")
        self.stats.set_items(items)

    def _filter(self):
        q = self.query.text().strip()
        if not q:
            for r in range(self.table.rowCount()):
                self.table.setRowHidden(r, False)
            self.hits.setText(f"{len(self.rows)} segments")
            return
        try:
            pat = re.compile(q if self.regex.isChecked() else r"\b" + re.escape(q) + r"\b", re.I)
        except re.error as e:
            self.hits.setText(f"bad regex: {e}")
            return
        shown = 0
        for r in range(self.table.rowCount()):
            row = self.table.payload(r)
            hit = bool(row and pat.search(row["text"]))
            self.table.setRowHidden(r, not hit)
            shown += hit
        self.hits.setText(f"{shown} matches")

    def _open(self, idx):
        self._play(self.table.payload(idx.row()))

    def _play(self, row):
        """The clip in its trip, a moment before this line was said. The viewer
        reads the files on a worker (no card access on the UI thread here)."""
        if not row:
            return
        src = row.get("source")
        if not src and self.ctx.scan is not None:  # older transcripts: find the clip by name
            src = next((str(c.path) for c in self.ctx.scan.videos
                        if c.path.stem.upper() == str(row.get("clip", "")).upper()), None)
        if src:
            self.ctx.open_clip(src, float(row.get("start") or 0.0))
        else:
            self.ctx.status.emit(f"{row.get('clip')} is not on the card, and its transcript "
                                 "doesn't say where the clip is.")
