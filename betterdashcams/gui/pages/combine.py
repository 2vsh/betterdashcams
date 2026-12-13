"""Trips & Combine: group clips into trips and join them losslessly."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSplitter, QCheckBox, QVBoxLayout, QWidget,
)

from ...clips import filter_clips
from ...combine.join import output_name
from ...combine.trips import DEFAULT_GAP_SECONDS, Trip, group_trips
from ..context import CardScan
from ..jobs import fmt_secs
from ..widgets import DataTable, PathPicker, StatGrid, file_actions, human_size
from .base import Page


class CombinePage(Page):
    title = "Trips & Combine"
    description = ("Clips with less than the gap between them form one trip. Combining joins "
                   "a trip into one video per camera without re-encoding.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.trips: list[Trip] = []

        self.gap = QDoubleSpinBox(minimum=5, maximum=3600, decimals=0, suffix=" s")
        self.gap.setValue(float(ctx.settings.value("combine/gap", DEFAULT_GAP_SECONDS)))
        self.kind = QComboBox()
        self.kind.addItems(["drive", "parking", "all"])
        self.kind.setCurrentText(str(ctx.settings.value("combine/kind", "drive")))
        self.camera = QComboBox()
        self.camera.addItems(["all", "F", "R", "I"])
        self.output = PathPicker("combine/output", "Folder for joined videos (not on the card)")
        self.overwrite = QCheckBox("Overwrite existing outputs")
        for w in (self.gap, self.kind, self.camera):
            (w.valueChanged if w is self.gap else w.currentTextChanged).connect(self._regroup)
        self.output.changed.connect(lambda _: self._regroup())

        form = QFormLayout()
        opts = QHBoxLayout()
        for label, w in (("Gap", self.gap), ("Footage", self.kind), ("Camera", self.camera)):
            opts.addWidget(QLabel(label))
            opts.addWidget(w)
        opts.addWidget(self.overwrite)
        opts.addStretch(1)
        form.addRow("Trips", opts)
        form.addRow("Output", self.output)
        self.layout_.addLayout(form)

        self.stats = StatGrid(columns=5)
        self.layout_.addWidget(self.stats)

        self.table = DataTable(["#", "Start", "End", "Length", "Clips", "Locked", "Cams", "Kind",
                                "Size", "Gaps >5s", "Output"])
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.itemSelectionChanged.connect(self._trip_selected)
        self.table.doubleClicked.connect(lambda idx: self._open_trip(self.table.payload(idx.row())))
        self.table.row_actions = self._trip_actions
        self.table.setToolTip("Double-click a trip to play it in the Trip Viewer; right-click "
                              "for its combined video")

        self.detail_label = QLabel("Select a trip to see its clips.")
        self.detail = DataTable(["Start", "Seq", "Cam", "Locked", "Gap before", "Size", "File"])
        self.detail.doubleClicked.connect(
            lambda idx: (c := self.detail.payload(idx.row())) and self.ctx.open_clip(c.path))
        self.detail.row_actions = lambda clips: (
            [("Play in the Trip Viewer", lambda: self.ctx.open_clip(clips[0].path))]
            + file_actions([c.path for c in clips]))
        det = QWidget()
        dl = QVBoxLayout(det)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(self.detail_label)
        dl.addWidget(self.detail)

        split = QSplitter(Qt.Vertical)
        split.addWidget(self.table)
        split.addWidget(det)
        split.setSizes([330, 220])
        self.layout_.addWidget(split, 1)

        self.sel_label = QLabel()
        self.dry_btn = QPushButton("Dry run")
        self.dry_btn.setToolTip("Show what would be written, write nothing")
        self.go_sel = QPushButton("Combine selected")
        self.go_all = QPushButton("Combine all listed")
        self.dry_btn.clicked.connect(lambda: self._combine(selected=True, dry=True))
        self.go_sel.clicked.connect(lambda: self._combine(selected=True))
        self.go_all.clicked.connect(lambda: self._combine(selected=False))
        bar = QHBoxLayout()
        bar.addWidget(self.sel_label, 1)
        for b in (self.dry_btn, self.go_sel, self.go_all):
            bar.addWidget(b)
        self.layout_.addLayout(bar)
        self._trip_selected()

    # ------------------------------------------------------------------ data
    def on_card_scanned(self, scan: CardScan):
        # Cameras on this card (Tesla has six, most have one or two).
        cur = self.camera.currentText()
        cams = sorted({c.camera for c in scan.videos}) if scan else []
        items = ["all"] + sorted(set(cams) | {"F", "R", "I"}, key=lambda c: ("FRI".find(c) % 9, c))
        self.camera.blockSignals(True)
        self.camera.clear()
        self.camera.addItems(items)
        self.camera.setCurrentText(cur if cur in items else "all")
        self.camera.blockSignals(False)
        self._regroup()

    def _filters(self):
        kind = self.kind.currentText()
        kinds = ("drive", "parking") if kind == "all" else (kind,)
        cams = None if self.camera.currentText() == "all" else [self.camera.currentText()]
        return kinds, cams

    def _regroup(self, *_):
        self.ctx.settings.setValue("combine/gap", self.gap.value())
        self.ctx.settings.setValue("combine/kind", self.kind.currentText())
        scan = self.ctx.scan
        if scan is None:
            self.table.set_rows([])
            self.stats.set_items([("Card", self.ctx.card or "none selected")])
            self.set_nav_status("")
            return
        kinds, cams = self._filters()
        clips = filter_clips(scan.videos, kinds=kinds, cameras=cams)
        self.trips = group_trips(clips, gap=self.gap.value())
        out = Path(self.output.path()) if self.output.path() else None

        rows, done_count, total_len, total_size = [], 0, 0.0, 0
        self._existing: set[str] = set()
        for t in self.trips:
            length = (t.end - t.start).total_seconds()
            size = sum(scan.size(c) for c in t.clips)
            gaps = sum(1 for a, b in zip(t.clips, t.clips[1:])
                       if (b.start - a.end).total_seconds() > 5 and a.camera == b.camera)
            names = [output_name(t, cam) for cam in t.cameras]
            exists = [n for n in names if out and (out / n).exists()]
            self._existing.update(exists)
            status = ("✓ " if exists and len(exists) == len(names) else
                      "partial " if exists else "") + ", ".join(names)
            done_count += bool(exists) and len(exists) == len(names)
            total_len += length
            total_size += size
            rows.append([
                t.index, (f"{t.start:%Y-%m-%d %H:%M:%S}", t.start), (f"{t.end:%H:%M:%S}", t.end),
                (fmt_secs(length), length), len(t.clips), t.locked_count, "".join(t.cameras),
                t.kind, (human_size(size), size), gaps, status,
            ])
        self.table.set_rows(rows, self.trips)
        left = len(self.trips) - done_count
        self.set_nav_status(f"{len(self.trips)} trips" + (
            "" if not out else " · all combined" if not left else f" · {left} to combine"))
        self.stats.set_items([
            ("Trips", len(self.trips)), ("Clips", len(clips)),
            ("Recorded", fmt_secs(total_len)), ("Size", human_size(total_size)),
            ("Already combined", f"{done_count}/{len(self.trips)}" if out else "pick output"),
        ])
        self._trip_selected()

    def _trip_selected(self):
        sel = self.table.selected_payloads()
        self.sel_label.setText(f"{len(sel)} of {len(self.trips)} trips selected"
                               f" ({sum(len(t.clips) for t in sel)} clips)")
        self.go_sel.setEnabled(bool(sel))
        self.dry_btn.setEnabled(bool(sel))
        self.go_all.setEnabled(bool(self.trips))
        if len(sel) != 1:
            self.detail.set_rows([])
            self.detail_label.setText("Select one trip to see its clips." if not sel else
                                      f"{len(sel)} trips selected.")
            return
        t = sel[0]
        scan = self.ctx.scan
        rows, prev = [], {}
        for c in t.clips:
            gap = (c.start - prev[c.camera].end).total_seconds() if c.camera in prev else None
            prev[c.camera] = c
            sz = scan.size(c) if scan else 0
            rows.append([(f"{c.start:%H:%M:%S}", c.start), c.seq, c.camera,
                         "locked" if c.locked else "",
                         (f"{gap:+.0f} s" if gap is not None else "", gap if gap is not None else -1e9),
                         (human_size(sz), sz), str(c.path)])
        self.detail.set_rows(rows, t.clips)
        self.detail_label.setText(f"Trip {t.index}: {len(t.clips)} clips, {t.locked_count} locked. "
                                  "Gap = start minus previous clip's nominal end.")

    # --------------------------------------------------------------- actions
    def _combine(self, selected: bool, dry: bool = False):
        card = self.ctx.card
        out = self.output.path()
        if not card:
            QMessageBox.warning(self, "No card", "Pick the card folder at the top first.")
            return
        if not out and not dry:
            QMessageBox.warning(self, "No output folder", "Pick an output folder first.")
            return
        trips = self.table.selected_payloads() if selected else self.trips
        if not trips:
            return
        kinds, cams = self._filters()
        args = ["combine", card, "-o", out or str(Path.home() / "dashcam-dry-run"),
                "--gap", f"{self.gap.value():g}", "--kind", self.kind.currentText()]
        for c in cams or []:
            args += ["--camera", c]
        if selected:
            for t in trips:
                args += ["--trip", t.label]  # stable ID, not the row number
        if self.overwrite.isChecked():
            args.append("--overwrite")
        if dry:
            args.append("--dry-run")
        label = ("Dry run" if dry else "Combine") + (
            f" trip {trips[0].index}" if len(trips) == 1 else f" {len(trips)} trips")
        self.ctx.jobs.submit(label, args, on_finish=lambda job: self._regroup())

    def _outputs(self, t: Trip) -> list[Path]:
        """Where this trip's combined videos go (they may not exist yet)."""
        out = self.output.path()
        return [Path(out) / output_name(t, cam) for cam in t.cameras] if out else []

    def _open_trip(self, t: Trip | None, combined: Path | None = None) -> None:
        if t is None:
            return
        cam = t.cameras[0]
        if combined is not None:
            self.ctx.open_in_viewer({"combined": str(combined)})
            return
        self.ctx.open_in_viewer({
            "key": (t.label, cam), "clips": t.clips_for(cam),
            "title": f"Trip #{t.index} {t.start:%Y-%m-%d %H:%M} [{cam}]"})

    def _trip_actions(self, trips) -> list:
        t = trips[0]
        acts = [("Play trip in the Trip Viewer (raw clips)", lambda: self._open_trip(t))]
        # Only outputs this page already saw on disk (no stat on the UI thread).
        done = [p for p in self._outputs(t) if p.name in getattr(self, "_existing", set())]
        for p in done:
            acts.append((f"Open {p.name} in the Trip Viewer",
                         lambda p=p: self._open_trip(t, combined=p)))
        if done:
            acts += file_actions([done[0]])
        else:
            acts += file_actions([t.clips[0].path])
        return acts
