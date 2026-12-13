"""Card overview: what is on the card, per day and per clip."""

from __future__ import annotations

from collections import defaultdict

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QSplitter, QVBoxLayout, QWidget

from ...clips import DEFAULT_CLIP_SECONDS
from ...combine.trips import DEFAULT_GAP_SECONDS, group_trips
from ..context import CardScan
from ..jobs import fmt_secs
from ..widgets import DataTable, StatGrid, file_actions, human_size, open_path
from .base import Page


def recorded(clips) -> float:
    """Seconds of video in ``clips``: real lengths where known (Insta360 files
    up to 26 min each), one minute for a dashcam clip that was not probed."""
    return sum(c.duration or DEFAULT_CLIP_SECONDS for c in clips)


class CardPage(Page):
    title = "Card"
    description = ("Everything found on the card. Double-click a clip to play it in the Trip "
                   "Viewer; right-click for the system player or its folder.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.stats = StatGrid(columns=4)
        self.stats.set_items([("Card", ctx.card or "none selected"),
                              ("Status", "" if ctx.card else "Pick the card folder at the top (Browse…).")])
        self.layout_.addWidget(self.stats)

        self.days = DataTable(["Day", "Drive clips", "Parking clips", "Locked", "Photos", "Trips",
                               "First", "Last", "Recorded", "Size"])
        self.days.itemSelectionChanged.connect(self._day_selected)

        self.filter = QLineEdit(placeholderText="Filter clips (any column, e.g. 'locked', '12-04 16:', 'parking')")
        self.filter.textChanged.connect(self._apply_filter)
        self.count = QLabel()
        self.clips = DataTable(["Start", "Length", "Seq", "Cam", "Kind", "Locked", "Size", "Folder",
                                "File"])
        self.clips.doubleClicked.connect(lambda idx: self._open(idx.row()))
        self.clips.row_actions = self._clip_actions

        clip_box = QWidget()
        cl = QVBoxLayout(clip_box)
        cl.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        top.addWidget(self.filter, 1)
        top.addWidget(self.count)
        cl.addLayout(top)
        cl.addWidget(self.clips)

        split = QSplitter(Qt.Vertical)
        split.addWidget(self.days)
        split.addWidget(clip_box)
        split.setSizes([180, 420])
        self.layout_.addWidget(split, 1)

        ctx.scan_progress.connect(self._progress)
        ctx.scan_failed.connect(self._failed)

    def on_card_changed(self, path):
        self.days.set_rows([])
        self.clips.set_rows([])
        self._apply_filter()

    def _progress(self, done, total, message):
        self.stats.set_items([("Card", self.ctx.card), ("Status", message)])
        self.set_nav_status(f"scanning {done / total:.0%}" if total else "scanning…")

    def _failed(self, message):
        self.set_nav_status("no card" if self.ctx.scan is None else self.nav_status)
        self.stats.set_items([("Card", self.ctx.card or "none selected"), ("Status", message)])
        if self.ctx.scan is None:
            self.days.set_rows([])
            self.clips.set_rows([])
            self._apply_filter()

    def on_card_scanned(self, scan: CardScan):
        vids, photos = scan.videos, scan.photos
        drive = [c for c in vids if c.kind == "drive"]
        parking = [c for c in vids if c.kind == "parking"]
        locked = [c for c in vids if c.locked]
        trips = group_trips(drive, DEFAULT_GAP_SECONDS)
        size = sum(scan.sizes.values())
        cams = sorted({c.camera for c in vids})
        span = f"{vids[0].start:%Y-%m-%d %H:%M} → {vids[-1].end:%Y-%m-%d %H:%M}" if vids else "-"
        guessed = sum(1 for c in vids if not c.duration)
        days = len({c.start.date() for c in vids})
        self.set_nav_status(f"{len(vids):,} clips · {days} day{'s' if days != 1 else ''}"
                            + (f" · {len(locked)} locked" if locked else ""))
        self.stats.set_items([
            ("Card", str(scan.root)), ("Span", span),
            ("Drive clips", f"{len(drive)} ({recorded(drive) / 3600:.1f} h)"),
            ("Parking clips", f"{len(parking)} ({recorded(parking) / 3600:.1f} h)"),
            ("Locked (RO)", len(locked)), ("Photos", len(photos)),
            ("Drive trips", len(trips)), ("Cameras", ", ".join(cams) or "-"),
            ("Days", len({c.start.date() for c in vids})), ("Total size", human_size(size)),
            ("Scan time", f"{scan.seconds:.2f}s"),
            # Dashcam clips are not probed on scan (too slow for a full card): those
            # count as one minute each. Insta360 files are read for their real length.
            ("Lengths", "read from the files" if not guessed else
             f"{DEFAULT_CLIP_SECONDS:.0f} s assumed for {guessed} of {len(vids)} clips"),
        ])

        per = defaultdict(lambda: defaultdict(list))
        for c in scan.clips:
            per[c.start.date()][c.kind].append(c)
            if c.locked:
                per[c.start.date()]["locked"].append(c)
        trip_days = defaultdict(int)
        for t in trips:
            trip_days[t.start.date()] += 1
        rows, payloads = [], []
        for day in sorted(per):
            d = per[day]
            v = d["drive"] + d["parking"]
            first = min((c.start for c in v), default=None)
            last = max((c.end for c in v), default=None)
            day_size = sum(scan.size(c) for k in ("drive", "parking", "photo") for c in d[k])
            rows.append([
                (f"{day:%Y-%m-%d %a}", day), len(d["drive"]), len(d["parking"]), len(d["locked"]),
                len(d["photo"]), trip_days[day],
                f"{first:%H:%M}" if first else "", f"{last:%H:%M}" if last else "",
                (fmt_secs(recorded(v)), recorded(v)), (human_size(day_size), day_size),
            ])
            payloads.append(day)
        self.days.set_rows(rows, payloads)

        rows, payloads = [], []
        for c in scan.clips:
            sz = scan.size(c)
            rows.append([
                (f"{c.start:%Y-%m-%d %H:%M:%S}", c.start),
                (fmt_secs(c.duration), c.duration or 0.0) if c.duration else ("", 0.0),
                c.seq, c.camera, c.kind,
                "locked" if c.locked else "", (human_size(sz), sz),
                str(c.path.parent.relative_to(scan.root)) if c.path.is_relative_to(scan.root) else str(c.path.parent),
                c.path.name,
            ])
            payloads.append(c)
        self.clips.set_rows(rows, payloads)
        self._apply_filter()

    def _day_selected(self):
        days = self.days.selected_payloads()
        if days:
            self.filter.setText(f"{days[0]:%Y-%m-%d}")

    def _apply_filter(self):
        shown = self.clips.filter_rows(self.filter.text())
        self.count.setText(f"{shown} of {self.clips.rowCount()} files")

    def _open(self, row):
        clip = self.clips.payload(row)
        if clip is None:
            return
        if clip.is_photo:
            open_path(clip.path)
        else:
            self.ctx.open_clip(clip.path)

    def _clip_actions(self, clips):
        vids = [c for c in clips if not c.is_photo]
        acts = [("Play in the Trip Viewer", lambda: self.ctx.open_clip(vids[0].path))] if vids else []
        return acts + file_actions([c.path for c in clips])
