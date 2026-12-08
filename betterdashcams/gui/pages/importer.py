"""Import: copy new footage from the card into the library when it's plugged in.

The copy, the safe-to-wipe check and the follow-up processing all run as
``bdc`` jobs, so the Jobs panel shows progress and the exact command.
Nothing here ever deletes from the card.
"""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QThreadPool, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSplitter, QVBoxLayout, QWidget,
)
from PySide6.QtCore import Qt

from ...importer import core, volumes
from ...importer.command import CHECK_TAG, RESULT_TAG
from ...library import Library, default_library, set_default_library
from ..jobs import DONE, fmt_secs
from ..tasks import run_bg
from ..widgets import DataTable, PathPicker, StatGrid, human_size, open_path
from .base import Page

MODELS = ["tiny", "base", "small", "medium", "large-v3"]


def tagged(job, tag: str) -> dict | None:
    """The JSON a ``bdc import``/``import-check`` job printed after ``tag``."""
    for line in reversed(job.log):
        if line.startswith(tag + " "):
            try:
                return json.loads(line[len(tag) + 1:])
            except ValueError:
                return None
    return None


class ImportPage(Page):
    title = "Import"
    description = ("Plug in the card: new clips and photos are copied to the library, each copy "
                   "read back and hash-checked, then combined, transcribed and scanned for "
                   "highlights. The card is never changed.")

    POLL_MS = 3000

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        s = ctx.settings
        self.cards: list[volumes.Volume] = []
        self.plans: dict[str, core.Plan] = {}
        self.present: set[str] = set()
        self.importing: set[str] = set()
        self.polling = False
        self.checks: dict[str, dict] = {}  # card root -> last check result
        # Own threads: card detection must not wait behind long tasks of other pages.
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(2)

        # ---------------------------------------------------------- settings
        self.library = PathPicker("import/library", "Library folder on your computer or a big "
                                  "external drive, e.g. D:\\Dashcam",
                                  default=str(default_library() or ""))
        self.library.changed.connect(self._library_changed)
        self.watch = QCheckBox("Watch for the card")
        self.auto = QCheckBox("Import automatically when it's plugged in")
        self.photos = QCheckBox("Photos")
        self.parking = QCheckBox("Parking clips")
        self.do_combine = QCheckBox("Combine trips")
        self.do_transcribe = QCheckBox("Transcribe")
        self.do_highlights = QCheckBox("Find highlights")
        self.model = QComboBox()
        self.model.addItems(MODELS)
        self.model.setCurrentText(str(s.value("import/model", "small")))
        self.reserve = QDoubleSpinBox(minimum=0, maximum=10000, decimals=0, suffix=" GB")
        self.reserve.setValue(float(s.value("import/reserve_gb", core.DEFAULT_RESERVE_GB)))
        self.reserve.setToolTip("Stop copying before the library drive has less than this free")
        for box, key, default in ((self.watch, "watch", True), (self.auto, "auto", True),
                                  (self.photos, "photos", True), (self.parking, "parking", True),
                                  (self.do_combine, "combine", True),
                                  (self.do_transcribe, "transcribe", True),
                                  (self.do_highlights, "highlights", True)):
            box.setChecked(str(s.value(f"import/{key}", default)).lower() in ("true", "1"))
            box.toggled.connect(lambda v, k=key: self.ctx.settings.setValue(f"import/{k}", v))
        self.watch.toggled.connect(self._watch_toggled)
        self.photos.toggled.connect(lambda _: self._replan())
        self.parking.toggled.connect(lambda _: self._replan())
        self.reserve.valueChanged.connect(self._reserve_changed)
        self.model.currentTextChanged.connect(lambda v: self.ctx.settings.setValue("import/model", v))

        form = QFormLayout()
        form.addRow("Library", self.library)
        row = QHBoxLayout()
        for w in (self.watch, self.auto, QLabel("Copy:"), self.photos, self.parking,
                  QLabel("Keep free:"), self.reserve):
            row.addWidget(w)
        row.addStretch(1)
        form.addRow("Card", row)
        row = QHBoxLayout()
        for w in (self.do_combine, self.do_transcribe, QLabel("model"), self.model,
                  self.do_highlights):
            row.addWidget(w)
        row.addStretch(1)
        form.addRow("Then", row)
        self.layout_.addLayout(form)

        self.stats = StatGrid(columns=4)
        self.layout_.addWidget(self.stats)
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.layout_.addWidget(self.banner)

        # ---------------------------------------------------------- tables
        self.card_table = DataTable(["Card", "Label", "Serial", "Files", "New", "New size",
                                     "In library", "Newly locked", "Conflicts", "Fits",
                                     "Last check"])
        self.card_table.itemSelectionChanged.connect(self._update_buttons)
        self.history = DataTable(["When", "Type", "Card", "Result", "Copied", "Size", "Skipped",
                                  "Moved to RO", "Conflicts", "Errors", "Took", "New footage"])
        self.history.doubleClicked.connect(self._history_details)

        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(QLabel("<b>Cards plugged in</b> (detected by their DCIM/Movie folder)"))
        tl.addWidget(self.card_table)
        bot = QWidget()
        bl = QVBoxLayout(bot)
        bl.setContentsMargins(0, 0, 0, 0)
        bl.addWidget(QLabel("<b>History</b> (double-click for details)"))
        bl.addWidget(self.history)
        split = QSplitter(Qt.Vertical)
        split.addWidget(top)
        split.addWidget(bot)
        split.setSizes([150, 300])
        self.layout_.addWidget(split, 1)

        self.import_btn = QPushButton("Import now")
        self.import_btn.clicked.connect(lambda: self._import_selected())
        self.check_btn = QPushButton("Check: safe to wipe?")
        self.check_btn.setToolTip("Re-read every file on the card and confirm the library has the "
                                  "same bytes. Never deletes anything.")
        self.check_btn.clicked.connect(self._check_selected)
        self.view_card_btn = QPushButton("Browse card")
        self.view_card_btn.setToolTip("Show this card on the other pages")
        self.view_card_btn.clicked.connect(self._browse_card)
        self.view_lib_btn = QPushButton("Browse library")
        self.view_lib_btn.setToolTip("Show the whole library on the other pages (Card, Trips, Viewer…)")
        self.view_lib_btn.clicked.connect(self._browse_library)
        self.refresh_btn = QPushButton("Look for cards")
        self.refresh_btn.clicked.connect(self.poll)
        bar = QHBoxLayout()
        bar.addWidget(self.refresh_btn)
        bar.addStretch(1)
        for b in (self.view_lib_btn, self.view_card_btn, self.check_btn, self.import_btn):
            bar.addWidget(b)
        self.layout_.addLayout(bar)

        self.timer = QTimer(self, interval=self.POLL_MS)
        self.timer.timeout.connect(self.poll)
        self._watch_toggled(self.watch.isChecked())
        self._refresh_library()
        self._update_buttons()

    # ------------------------------------------------------------------ state
    def lib(self) -> Library | None:
        p = self.library.path()
        return Library(p) if p else None

    def selected_card(self) -> volumes.Volume | None:
        sel = self.card_table.selected_payloads()
        if sel:
            return sel[0]
        return self.cards[0] if len(self.cards) == 1 else None

    def on_shown(self):
        self._refresh_library()
        self.poll()

    def _library_changed(self, path: str):
        set_default_library(path or None)
        self._refresh_library()
        self._replan()

    def _reserve_changed(self, v):
        self.ctx.settings.setValue("import/reserve_gb", v)
        self._replan()

    def _watch_toggled(self, on: bool):
        if on:
            self.timer.start()
            QTimer.singleShot(0, self.poll)
        else:
            self.timer.stop()

    def _update_buttons(self):
        card = self.selected_card()
        ok = bool(card and self.lib())
        self.import_btn.setEnabled(ok and str(card.root) not in self.importing)
        self.check_btn.setEnabled(ok)
        self.view_card_btn.setEnabled(card is not None)
        lib = self.lib()
        self.view_lib_btn.setEnabled(bool(lib and lib.dcim.is_dir()))

    # ------------------------------------------------------------------ detection
    def poll(self):
        if self.polling:
            return
        self.polling = True
        # The card folder is checked on the worker, with the same time limit as
        # mounted volumes: a pulled card or dead network path can block a stat
        # for a long time, which froze the window here every poll.
        extra = [self.ctx.card] if self.ctx.card else []
        lib = self.lib()

        def find():
            mounted = volumes.find_cards()
            roots = {str(c.root) for c in mounted}
            more = [volumes.Volume(Path(e), Path(e).name or e) for e in extra if e not in roots]
            cards = mounted + [v for v, ok in zip(more, volumes.check_cards(more)) if ok]
            # Never offer the library itself as a card.
            if lib is not None:
                cards = [c for c in cards if c.root.resolve() != lib.root.resolve()]
            return cards, roots

        def done(res):
            self.polling = False
            self._cards_found(*res)

        def fail(msg):
            self.polling = False
            self.ctx.status.emit(f"Card detection failed: {msg.splitlines()[0]}")

        run_bg(find, done, fail, pool=self.pool)

    def _cards_found(self, cards: list[volumes.Volume], mounted: set[str] = frozenset()):
        """``mounted``: cards that are real mounted volumes. Only those import
        automatically; the folder picked at the top is only listed."""
        roots = {str(c.root) for c in cards}
        arrived = [c for c in cards if str(c.root) not in self.present]
        gone = self.present - roots
        self.present = roots
        self.cards = cards
        for root in gone:
            self.plans.pop(root, None)
        if arrived or gone or not cards:
            self._fill_cards()
        for c in arrived:
            self.ctx.status.emit(f"Dashcam card found: {c.root} ({c.label})")
            if self.auto.isChecked() and self.lib() and str(c.root) in mounted:
                self._import(c)
        if arrived or gone:
            self._replan()

    # ------------------------------------------------------------------ plan
    def _replan(self):
        lib = self.lib()
        if lib is None:
            self._fill_cards()
            return
        for c in self.cards:
            root = str(c.root)
            photos, parking, reserve = (self.photos.isChecked(), self.parking.isChecked(),
                                        self.reserve.value())
            self.ctx.jobs.run_task(
                f"Check card {c.label or root} against the library",
                lambda _t, c=c: core.plan_import(c.root, Library(lib.root), photos=photos,
                                                 parking=parking, reserve_gb=reserve),
                lambda plan, root=root: self._planned(root, plan),
                lambda msg, root=root: self.ctx.status.emit(
                    f"Couldn't read {root}: {msg.splitlines()[0]}"),
                key=f"plan:{root}", pool=self.pool)

    def _planned(self, root: str, plan: core.Plan):
        if root in self.present:
            self.plans[root] = plan
            self._fill_cards()

    def _fill_cards(self):
        rows = []
        for c in self.cards:
            p = self.plans.get(str(c.root))
            chk = self.checks.get(str(c.root))
            check = ("" if chk is None else
                     ("✓ safe to wipe " if chk.get("safe") else "✗ not safe ") + chk.get("checked", "")[11:16])
            if p is None:
                vals = ["…"] * 6 + ["reading…" if self.lib() else "pick a library"]
            else:
                new = p.by(core.NEW)
                vals = [len(p.items), len(new), (human_size(p.copy_bytes), p.copy_bytes),
                        len(p.by(core.HAVE)), len(p.by(core.MOVE)), len(p.by(core.CONFLICT)),
                        "yes" if p.fits else f"NO: {human_size(p.free)} free"]
            rows.append([str(c.root), c.label, c.serial, *vals, check])
        self.card_table.set_rows(rows, self.cards)
        if self.cards and not self.card_table.selected_payloads():
            self.card_table.selectRow(0)
        self._update_buttons()
        self._refresh_stats()

    def _refresh_stats(self):
        lib = self.lib()
        items = [("Cards found", len(self.cards) if self.watch.isChecked() or self.cards
                  else "not watching")]
        if lib is None:
            items += [("Library", "pick a folder"), ("Free", ""), ("In library", "")]
        else:
            try:
                free = human_size(lib.free_bytes())
            except OSError:
                free = "?"
            clips = getattr(self, "_lib_clips", None)
            items += [("Library", str(lib.root)), ("Free on library drive", free),
                      ("In library", clips or "empty")]
        hist = getattr(self, "_history", [])
        last = next((h for h in reversed(hist) if h.get("type") == "import"), None)
        items += [("Last import", f"{last.get('finished', '')[:16].replace('T', ' ')} "
                                  f"{last.get('status', '')}" if last else "never")]
        p = next(iter(self.plans.values()), None)
        if p is not None:
            items += [("New on card", f"{len(p.by(core.NEW))} files, {human_size(p.copy_bytes)}"),
                      ("After import", human_size(max(p.free - p.copy_bytes, 0)) + " free")]
        else:
            items += [("New on card", "no card"), ("After import", "")]
        self.stats.set_items(items)

    # ------------------------------------------------------------------ library
    def _refresh_library(self):
        lib = self.lib()
        if lib is None or not lib.exists:
            self._history, self._lib_clips = [], None
            self._fill_history()
            self._refresh_stats()
            return

        def load():
            clips = lib.clips(photos=True)
            n_v = sum(1 for c in clips if not c.is_photo)
            size = sum(c.size for c in clips)
            gps = sum(1 for c in clips if c.has_gps)
            summary = (f"{n_v:,} clips, {len(clips) - n_v:,} photos, {human_size(size)}, "
                       f"{gps:,} with GPS")
            return lib.history(), summary

        def done(res):
            self._history, self._lib_clips = res
            self._fill_history()
            self._refresh_stats()

        self.ctx.jobs.run_task(
            "Read library summary", lambda _t: load(), done,
            lambda msg: self.ctx.status.emit(f"Library: {msg.splitlines()[0]}"),
            key="library-summary", pool=self.pool)

    def _fill_history(self):
        rows, payloads = [], []
        for h in reversed(getattr(self, "_history", [])):
            when = (h.get("finished") or h.get("checked") or h.get("started") or "")
            when = when.replace("T", " ")[:19]
            card = h.get("card_label") or Path(h.get("card", "")).name or h.get("card", "")
            if h.get("type") == "check":
                safe = h.get("safe")
                result = ("SAFE TO WIPE" if safe else
                          f"not safe: {len(h.get('missing', []))} missing, "
                          f"{len(h.get('mismatched', []))} different")
                result += " (deep)" if h.get("deep") else ""
                rows.append([when, "check", card, result, f"{h.get('verified', 0)} verified",
                             (human_size(h.get("bytes", 0)), h.get("bytes", 0)), "", "", "", "",
                             "", f"{h.get('files', 0)} files on card"])
            else:
                span = ""
                if h.get("first_new"):
                    span = f"{h['first_new'][:16].replace('T', ' ')} → {h['last_new'][:16].replace('T', ' ')}"
                rows.append([when, "import", card, h.get("status", ""), h.get("copied", 0),
                             (human_size(h.get("copied_bytes", 0)), h.get("copied_bytes", 0)),
                             h.get("skipped", 0), h.get("moved", 0), len(h.get("conflicts", [])),
                             len(h.get("errors", [])), fmt_secs(h.get("seconds")), span])
            payloads.append(h)
        self.history.set_rows(rows, payloads)

    def _history_details(self, idx):
        h = self.history.payload(idx.row())
        if not h:
            return
        lines = [f"{k}: {v}" for k, v in h.items()
                 if k not in ("new_videos",) and v not in ("", [], None)]
        if h.get("new_videos"):
            lines.append(f"new_videos: {len(h['new_videos'])} files")
        box = QMessageBox(self)
        box.setWindowTitle("Import details" if h.get("type") == "import" else "Check details")
        box.setText("\n".join(lines[:60]))
        box.exec()

    # ------------------------------------------------------------------ actions
    def _import_selected(self):
        card = self.selected_card()
        if card:
            self._import(card)

    def _import(self, card: volumes.Volume):
        lib = self.lib()
        if lib is None:
            QMessageBox.warning(self, "No library", "Pick a library folder first.")
            return
        root = str(card.root)
        if root in self.importing:
            return
        args = ["import", root, "-l", str(lib.root), "--reserve-gb", f"{self.reserve.value():g}"]
        if not self.photos.isChecked():
            args.append("--no-photos")
        if not self.parking.isChecked():
            args.append("--no-parking")
        self.importing.add(root)
        self._update_buttons()
        self.banner.setText(f"Importing {card.label or root}… (progress in the Jobs panel)")
        self.ctx.jobs.submit(f"Import {card.label or root}", args,
                             on_finish=lambda job, card=card: self._imported(card, job))

    def _imported(self, card: volumes.Volume, job):
        self.importing.discard(str(card.root))
        res = tagged(job, RESULT_TAG)
        self._refresh_library()
        self._replan()
        if res is None or "id" not in res:
            why = (res or {}).get("error") or job.last_line or job.state
            self.banner.setText(f"<span style='color:#c33'><b>Import of {card.label} stopped:</b> "
                                f"{why}</span>")
            return
        result = core.Result(**res)
        followups = core.followup_commands(
            result, combine=self.do_combine.isChecked(),
            transcribe=self.do_transcribe.isChecked(),
            highlights=self.do_highlights.isChecked(), model=self.model.currentText())
        for title, args in followups:
            self.ctx.jobs.submit(title, args)
        color = "#2a2" if result.ok else "#c33"
        queued = f" Queued: {', '.join(t for t, _ in followups)}." if followups else ""
        self.banner.setText(
            f"<span style='color:{color}'><b>Import {result.status}:</b></span> "
            f"{core.summarize(result)}.{queued} Run <b>Check: safe to wipe?</b> before "
            "formatting the card.")
        if job.state != DONE and result.errors:
            self.banner.setText(self.banner.text() + "<br>" + "<br>".join(result.errors[:5]))

    def _check_selected(self):
        card, lib = self.selected_card(), self.lib()
        if not card or not lib:
            return
        self.banner.setText(f"Checking {card.label}: re-reading every file on the card…")
        self.ctx.jobs.submit(f"Check {card.label or card.root}",
                             ["import-check", str(card.root), "-l", str(lib.root)],
                             on_finish=lambda job, card=card: self._checked(card, job))

    def _checked(self, card: volumes.Volume, job):
        res = tagged(job, CHECK_TAG)
        self._refresh_library()
        if res is None:
            self.banner.setText(f"<span style='color:#c33'>Check of {card.label} failed: "
                                f"{job.last_line}</span>")
            return
        self.checks[str(card.root)] = res
        self._fill_cards()
        size = human_size(res.get("bytes", 0))
        if res.get("safe"):
            self.banner.setText(
                f"<span style='color:#2a2'><b>{card.label} is safe to wipe.</b></span> All "
                f"{res['verified']:,} clips and photos ({size}) are in the library, byte for byte "
                f"(checked {res['checked'][11:16]}). Format the card in the camera's menu. "
                "Nothing was deleted.")
        else:
            problems = res.get("missing", []) + res.get("mismatched", [])
            self.banner.setText(
                f"<span style='color:#c33'><b>{card.label} is NOT safe to wipe:</b></span> "
                f"{len(res.get('missing', []))} missing from the library, "
                f"{len(res.get('mismatched', []))} different. Import again, then re-check. "
                f"First: {', '.join(problems[:5])}")

    def _browse_card(self):
        card = self.selected_card()
        if card:
            self.ctx.set_card(str(card.root))

    def _browse_library(self):
        lib = self.lib()
        if lib and lib.dcim.is_dir():
            self.ctx.set_card(str(lib.root))
