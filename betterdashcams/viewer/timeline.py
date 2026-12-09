"""One continuous timeline ("trip time", seconds from 0) over a trip.

A trip is a list of *segments*, one per original 1-minute clip, laid end to end.
Each segment knows its wall-clock start (from the file name) and which media
file plays it:

* raw clips: every segment plays its own file from 0;
* a combined video (``bdc combine`` output): every segment plays a slice of the
  one big file, at the offset its ``.json`` sidecar records.

Gaps in recording (the camera skipped a few seconds between clips) take no
trip time, so wall clock = segment start + time into the segment.
"""

from __future__ import annotations

import bisect
import json
import os
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

from ..clips import DEFAULT_CLIP_SECONDS, Clip


@dataclass
class Segment:
    """One original clip's stretch of the timeline."""

    offset: float  # trip time where this clip starts
    duration: float
    start: datetime | None  # camera clock at the clip's first frame
    name: str  # original clip file name (transcript / highlight lookups use its stem)
    source: Path | None  # original clip on the card (GPS is read from here); may be gone
    media: Path  # file the player opens for this stretch
    media_offset: float = 0.0  # where this stretch starts inside ``media``
    locked: bool = False
    seq: int | None = None
    gap_before: float | None = None  # seconds of no recording before this clip
    gps: dict | None = None  # GPS saved in a combine sidecar (gps.track_to_rows), if any

    @property
    def end(self) -> float:
        return self.offset + self.duration

    @property
    def stem(self) -> str:
        return Path(self.name).stem


@dataclass
class Timeline:
    segments: list[Segment]
    title: str = ""
    camera: str = ""
    kind: str = "drive"
    combined: Path | None = None  # set when playing one combined video
    utc_offset_hours: float | None = None
    view: str | None = None  # 360 footage: the flat view the media files show
    # 360 footage: each original media file is played as flat pieces,
    # media -> [(start in media, piece file)] (cameras.spherical.view_chunks).
    # Segments keep pointing at the original file.
    chunks: dict[Path, list[tuple[float, Path]]] = field(default_factory=dict, repr=False)
    _starts: list[float] = field(default_factory=list, repr=False)
    _chunk_of: dict[Path, tuple[Path, float]] = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self._starts = [s.offset for s in self.segments]
        self._chunk_of = {f: (m, st) for m, parts in self.chunks.items() for st, f in parts}

    @property
    def duration(self) -> float:
        return self.segments[-1].end if self.segments else 0.0

    @property
    def start(self) -> datetime | None:
        return self.segments[0].start if self.segments else None

    @property
    def media_files(self) -> list[Path]:
        """Files in play order, without repeats."""
        out: list[Path] = []
        for s in self.segments:
            if not out or out[-1] != s.media:
                out.append(s.media)
        if self.chunks:
            out = [f for m in out for f in ([p for _, p in self.chunks[m]] if m in self.chunks else [m])]
        return out

    @property
    def chunk_files(self) -> list[Path]:
        """Every 360 piece, in play order."""
        return [f for f in self.media_files if f in self._chunk_of]

    def chunk_span(self, piece: Path) -> tuple[float, float]:
        """Trip time a 360 piece covers."""
        m, st = self._chunk_of[piece]
        parts = self.chunks[m]
        i = next(k for k, (s0, f) in enumerate(parts) if f == piece)
        start = self.time_in_media(piece, 0.0)
        if i + 1 < len(parts):
            return start, start + parts[i + 1][0] - st
        return start, max((s.end for s in self.segments if s.media == m), default=start)

    def index_at(self, t: float) -> int:
        if not self.segments:
            return -1
        t = min(max(t, 0.0), self.duration)
        return max(0, bisect.bisect_right(self._starts, t) - 1)

    def segment_at(self, t: float) -> Segment | None:
        i = self.index_at(t)
        return self.segments[i] if i >= 0 else None

    def locate(self, t: float) -> tuple[Segment, float]:
        """(segment, seconds into that clip) for trip time ``t``."""
        seg = self.segment_at(t)
        if seg is None:
            raise ValueError("empty timeline")
        return seg, min(max(t - seg.offset, 0.0), seg.duration)

    def media_at(self, t: float) -> tuple[Path, float]:
        """(file to open, position in it in seconds) for trip time ``t``."""
        seg, into = self.locate(t)
        media, pos = seg.media, seg.media_offset + into
        parts = self.chunks.get(media)
        if parts:
            k = max(0, bisect.bisect_right([st for st, _ in parts], pos + 1e-6) - 1)
            return parts[k][1], pos - parts[k][0]
        return media, pos

    def time_in_media(self, media: Path, pos: float) -> float:
        """Inverse of ``media_at``: trip time of position ``pos`` in ``media``."""
        if media in self._chunk_of:
            media, st = self._chunk_of[media]
            pos += st
        best = None
        for s in self.segments:
            if s.media != media:
                continue
            if best is None or s.media_offset <= pos:
                best = s
            if s.media_offset > pos:
                break
        if best is None:
            return 0.0
        return best.offset + max(0.0, pos - best.media_offset)

    def wall_at(self, t: float) -> datetime | None:
        seg, into = self.locate(t)
        return seg.start + timedelta(seconds=into) if seg.start else None

    def time_at_wall(self, when: datetime) -> float | None:
        """Trip time of a camera-clock moment, or None if nothing was recording then."""
        for s in self.segments:
            if s.start and s.start <= when <= s.start + timedelta(seconds=s.duration):
                return s.offset + (when - s.start).total_seconds()
        return None

    def find(self, name: str) -> Segment | None:
        """Segment of the clip named ``name`` (file name or stem, any folder)."""
        stem = Path(name).stem.upper()
        for s in self.segments:
            if s.stem.upper() == stem:
                return s
        return None


# ------------------------------------------------------------------ durations

def mp4_duration(path: str | os.PathLike) -> float | None:
    """Duration from the MP4 ``moov/mvhd`` box. Reads a few KB, no ffprobe."""
    from ..highlights.gps import _atoms
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            for kind, off, hl, box in _atoms(f, 0, size):
                if kind != b"moov":
                    continue
                for k2, o2, hl2, _s2 in _atoms(f, off + hl, off + box):
                    if k2 != b"mvhd":
                        continue
                    f.seek(o2 + hl2)
                    body = f.read(32)
                    if body[0] == 1:
                        scale, dur = struct.unpack(">IQ", body[20:32])
                    else:
                        scale, dur = struct.unpack(">II", body[12:20])
                    return dur / scale if scale else None
    except (OSError, struct.error, IndexError):
        return None
    return None


def from_clips(clips: Iterable[Clip], title: str = "") -> Timeline:
    """Timeline over raw clips (one camera), in recording order."""
    clips = [c for c in clips if not c.is_photo]
    segs: list[Segment] = []
    offset = 0.0
    prev: Segment | None = None
    for c in clips:
        dur = c.duration or mp4_duration(c.path) or DEFAULT_CLIP_SECONDS
        if dur < 0.5:
            continue  # broken clip (camera lost power mid-write)
        gap = None
        if prev is not None and prev.start:
            gap = (c.start - prev.start).total_seconds() - prev.duration
        seg = Segment(offset, dur, c.start, c.path.name, c.path, c.path, 0.0, c.locked, c.seq, gap)
        segs.append(seg)
        offset += dur
        prev = seg
    cams = {c.camera for c in clips}
    kinds = {c.kind for c in clips}
    return Timeline(segs, title=title, camera="".join(sorted(cams)),
                    kind=kinds.pop() if len(kinds) == 1 else "mixed")


def spherical_media(tl: Timeline) -> list[Path]:
    """The timeline's 360 media files (Insta360 .insv, 360 combined trips)."""
    from ..cameras.spherical import is_spherical
    return [m for m in tl.media_files if is_spherical(m)]


def with_view(tl: Timeline, view: str) -> Timeline:
    """``tl`` playing every 360 media file as flat ``view`` pieces
    (``cameras.spherical.view_chunks``). Only plans the pieces; nothing is
    encoded here (``make_view_chunk`` does that, ``missing_chunks`` says
    what is left). Same timings, so markers, GPS and transcripts line up."""
    import dataclasses
    from ..cameras.spherical import check_view, view_chunks
    check_view(view)
    todo = spherical_media(tl)
    if not todo:
        return tl
    chunks = {m: view_chunks(m, view) for m in todo}
    chunks = {m: c for m, c in chunks.items() if c}
    return dataclasses.replace(tl, view=view, chunks=chunks, _starts=[], _chunk_of={})


def missing_chunks(tl: Timeline) -> list[Path]:
    """360 pieces not made yet, in play order."""
    out = []
    for f in tl.chunk_files:
        try:
            if f.stat().st_size > 0:
                continue
        except OSError:
            pass
        out.append(f)
    return out


def next_chunk(tl: Timeline, t: float, missing: Iterable[Path]) -> Path | None:
    """Which missing piece to make next for someone watching at trip time
    ``t``: the one playing now or the next one after it, else (everything
    ahead is done) the first missing one before it."""
    missing = set(missing)
    if not missing:
        return None
    order = [f for f in tl.chunk_files if f in missing]
    for f in order:
        if tl.chunk_span(f)[1] > t + 0.05:
            return f
    return order[0]


def make_view_chunk(tl: Timeline, piece: Path, **kw) -> Path:
    """Encode one planned piece (``cameras.spherical.make_chunk``)."""
    from ..cameras.spherical import make_chunk
    media, _st = tl._chunk_of[piece]
    k = next(i for i, (_, f) in enumerate(tl.chunks[media]) if f == piece)
    return make_chunk(media, tl.view or "front", k, **kw)


def sidecar_for(video: str | os.PathLike) -> Path:
    return Path(video).with_suffix(".json")


def from_combined(video: str | os.PathLike) -> Timeline:
    """Timeline over one ``bdc combine`` output, using its ``.json`` sidecar to
    know which original clip each stretch came from. Without a sidecar the video
    is one segment with no wall clock (or the time parsed from a trip_ name)."""
    video = Path(video)
    side = sidecar_for(video)
    if side.is_file():
        data = json.loads(side.read_text(encoding="utf-8"))
        segs: list[Segment] = []
        prev: Segment | None = None
        for e in data.get("clips", []):
            src = Path(e["file"])
            start = datetime.fromisoformat(e["start"]) if e.get("start") else None
            off = float(e.get("offset", 0.0))
            dur = float(e.get("duration") or 0.0) or DEFAULT_CLIP_SECONDS
            gap = None
            if prev is not None and prev.start and start:
                gap = (start - prev.start).total_seconds() - prev.duration
            seg = Segment(off, dur, start, src.name, src, video, off, bool(e.get("locked")),
                          e.get("seq"), gap, e.get("gps"))
            segs.append(seg)
            prev = seg
        if segs:
            return Timeline(segs, title=video.name, camera=data.get("camera", ""),
                            kind=data.get("kind", "drive"), combined=video,
                            utc_offset_hours=data.get("utc_offset_hours"))
    dur = mp4_duration(video) or 0.0
    start = None
    stem = video.stem
    if stem.startswith("trip_"):
        try:
            start = datetime.strptime(stem[5:22], "%Y-%m-%d_%H%M%S")
        except ValueError:
            start = None
    seg = Segment(0.0, dur, start, video.name, None, video, 0.0)
    return Timeline([seg], title=video.name, combined=video)
