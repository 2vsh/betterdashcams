"""Collect everything an incident report needs around one moment.

A *moment* is a clip plus an offset into it. Around it the report takes a
window (default 30 s before, 30 s after) on the same camera, without crossing
a gap in recording, and gathers:

* the original clips that cover the window (name, size, SHA-256, import hash)
* GPS samples (one per second) for the window, plus some context for the map
* the camera clock time, the UTC time and the camera's UTC offset
* hard braking found in the GPS speed
* transcript segments said inside the window

Clips and GPS come from the footage library when the clip is in it, else
straight from the card folder the clip sits in.
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..clips import Clip, parse_name, scan_card
from ..highlights import cut as cutter

MAP_CONTEXT_S = 60.0       # GPS drawn (faded) on the map beyond the window
SCAN_BACK = timedelta(minutes=10)


class ReportError(RuntimeError):
    pass


@dataclass
class Sample:
    rel: float                 # seconds from the moment (negative = before)
    wall: datetime             # camera clock
    utc: datetime | None
    lat: float
    lon: float
    speed_kmh: float | None
    bearing: float | None
    clip: str                  # clip file name


@dataclass
class SourceFile:
    name: str
    path: Path
    start: datetime
    duration: float
    size: int
    sha256: str
    locked: bool
    in_s: float                # part of this clip used in the exported clip
    out_s: float
    import_hash: str = ""      # blake2b recorded by `bdc import`, if from the library
    card: str = ""


@dataclass
class Line:
    rel: float
    end_rel: float
    text: str
    clip: str


@dataclass
class Incident:
    moment: datetime           # camera clock
    clip: Clip                 # the clip the moment is in
    offset: float              # seconds into that clip
    before: float
    after: float
    camera: str
    pieces: list = field(default_factory=list)        # [(Clip, in_s, out_s)] for cutting
    sources: list[SourceFile] = field(default_factory=list)
    samples: list[Sample] = field(default_factory=list)   # window only
    context: list[Sample] = field(default_factory=list)   # window + MAP_CONTEXT_S
    utc_offset_hours: float | None = None
    braking: list[dict] = field(default_factory=list)
    transcript: list[Line] = field(default_factory=list)
    transcripts_dir: Path | None = None
    library: Path | None = None
    notes: list[str] = field(default_factory=list)

    # -------------------------------------------------------------- derived
    @property
    def start_rel(self) -> float:
        """Window start actually covered by footage (seconds from the moment)."""
        if not self.pieces:
            return -self.before
        c, a, _ = self.pieces[0]
        return (c.start + timedelta(seconds=a) - self.moment).total_seconds()

    @property
    def end_rel(self) -> float:
        if not self.pieces:
            return self.after
        c, _, b = self.pieces[-1]
        return (c.start + timedelta(seconds=b) - self.moment).total_seconds()

    @property
    def moment_utc(self) -> datetime | None:
        s = self.sample_at(0.0, 1.5)
        if s and s.utc:
            return s.utc + timedelta(seconds=-s.rel)
        if self.utc_offset_hours is not None:
            return (self.moment - timedelta(hours=self.utc_offset_hours)).replace(tzinfo=timezone.utc)
        return None

    def sample_at(self, rel: float, tolerance: float = 1.5) -> Sample | None:
        best = min(self.samples, key=lambda s: abs(s.rel - rel), default=None)
        return best if best and abs(best.rel - rel) <= tolerance else None

    def position(self) -> Sample | None:
        """Best position for the moment: the nearest fix within 5 s."""
        return self.sample_at(0.0, 5.0)

    def wall_at(self, rel: float) -> datetime:
        return self.moment + timedelta(seconds=rel)

    def locate(self, rel: float) -> tuple[Clip, float] | None:
        """(clip, seconds into it) showing ``rel`` seconds from the moment."""
        when = self.moment + timedelta(seconds=rel)
        for c, a, b in self.pieces:
            t = (when - c.start).total_seconds()
            if a - 0.01 <= t <= b + 0.01:
                return c, min(max(t, a), max(a, b - 0.05))
        return None


# ------------------------------------------------------------------ helpers
def sha256_file(path: str | os.PathLike, chunk: int = 4 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def card_root(path: Path) -> Path:
    """The folder holding DCIM above ``path``, else the clip's own folder."""
    for p in path.parents:
        if (p / "DCIM").is_dir():
            return p
        if p.name.upper() == "DCIM":
            return p.parent
    return path.parent


def _utc(v) -> datetime | None:
    if not v:
        return None
    if isinstance(v, datetime):
        d = v
    else:
        try:
            d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def utc_offset_from(samples: list[Sample]) -> float | None:
    """Camera clock minus UTC in hours, rounded to quarter hours (time zones are)."""
    votes: dict[int, int] = {}
    for s in samples:
        if s.utc is None:
            continue
        diff = (s.wall - s.utc.replace(tzinfo=None)).total_seconds()
        q = round(diff / 900)
        if abs(q) <= 14 * 4 and abs(diff - q * 900) <= 120:
            votes[q] = votes.get(q, 0) + 1
    if not votes:
        return None
    return max(votes, key=votes.get) / 4


# ------------------------------------------------------------------ resolving
@dataclass
class Moment:
    clip: Clip
    offset: float
    timeline: list[Clip]          # clips of the same camera/kind around it
    library: object = None        # Library when the clip came from it
    lib_clips: dict = field(default_factory=dict)  # clip_id -> LibClip


def _open_library(library):
    from ..library import Library, default_library
    root = Path(library) if library else default_library()
    if not root:
        return None
    lib = Library(root)
    return lib if lib.exists else None


def find_moment(clip: str | None = None, at: float = 0.0, *, time: datetime | None = None,
                library: str | os.PathLike | None = None, card: str | os.PathLike | None = None,
                camera: str | None = None) -> Moment:
    """Work out which clip and offset a report is for.

    ``clip`` is a clip file path, a file name or a clip ID (``2026_1204_..F``);
    names and IDs are looked up in the library. Or give ``time`` (camera clock)
    with ``card`` or the library to find the clip that was recording then.
    """
    from ..library import clip_id
    lib = _open_library(library)
    target: Clip | None = None
    lib_clip = None
    if clip:
        p = Path(clip)
        if lib is not None:
            lib_clip = lib.get(p.name)
            if lib_clip is not None and not lib_clip.path.exists():
                lib_clip = None
        if p.is_file():
            target = parse_name(p, card_root(p))
            if target is None:
                raise ReportError(f"{p.name} is not a dashcam clip name "
                                  "(YYYY_MMDD_HHMMSS_NNNNNNF.MP4)")
            if lib_clip is not None and Path(lib_clip.path).resolve() != p.resolve():
                # Same clip, but the user pointed at the card copy: use the card.
                if card is None:
                    card = card_root(p)
                lib_clip = None
            elif lib_clip is None and card is None:
                card = card_root(p)
        elif lib_clip is not None:
            target = lib_clip.as_clip()
        else:
            raise ReportError(f"clip not found: {clip}" +
                              ("" if lib else " (no footage library set; pass a file path)"))
    elif time is None:
        raise ReportError("give a clip (with --at) or --time")

    if card is None and (lib_clip is not None or (target is None and lib is not None)):
        cams = camera or (target.camera if target else None)
        kind = target.kind if target else None
        lo = (target.start if target else time) - SCAN_BACK
        hi = (target.start if target else time) + SCAN_BACK
        rows = [c for c in lib.clips(since=lo, until=hi)
                if (cams is None or c.camera == cams) and (kind is None or c.kind == kind)
                and c.path.exists()]
        mapping = {c.id: c for c in rows}
        timeline = [c.as_clip() for c in rows]
        moment = Moment(target, at, timeline, lib, mapping)
    else:
        if card is None:
            raise ReportError("no footage library is set; pass --card or a clip file path")
        allc = [c for c in scan_card(card) if not c.is_photo]
        ref = target.start if target else time
        timeline = [c for c in allc if abs(c.start - ref) <= SCAN_BACK]
        if target is not None:
            timeline = [c for c in timeline if c.camera == target.camera and c.kind == target.kind]
            # use the scanned copy (it knows whether the clip is locked)
            same = [c for c in timeline if c.seq == target.seq]
            if same:
                target = same[0]
        elif camera:
            timeline = [c for c in timeline if c.camera == camera.upper()]
        moment = Moment(target, at, timeline, lib if lib_clip else None, {})
        # GPS still comes from the library when it has this clip
        if lib is not None:
            moment.library = lib
            for c in timeline:
                lc = lib.get(c.path.name)
                if lc is not None:
                    moment.lib_clips[clip_id(c.path.name)] = lc

    if moment.clip is None:  # by time
        for c in moment.timeline:
            d = cutter.clip_duration(c)
            if c.start <= time < c.start + timedelta(seconds=d):
                moment.clip, moment.offset = c, (time - c.start).total_seconds()
                break
        if moment.clip is None:
            raise ReportError(f"no clip was recording at {time:%Y-%m-%d %H:%M:%S}")
        moment.timeline = [c for c in moment.timeline
                           if c.camera == moment.clip.camera and c.kind == moment.clip.kind]
    d = cutter.clip_duration(moment.clip)
    if not (0 <= moment.offset <= d + 0.5):
        raise ReportError(f"--at {moment.offset:g} s is outside {moment.clip.path.name} "
                          f"(0 to {d:.0f} s)")
    if all(c.path != moment.clip.path for c in moment.timeline):
        moment.timeline.append(moment.clip)
        moment.timeline.sort(key=lambda c: c.start)
    return moment


# ------------------------------------------------------------------ gathering
def _gps_rows(m: Moment, c: Clip) -> list[tuple]:
    """[(t, utc, lat, lon, speed_kmh, bearing)] for one clip."""
    from ..library import clip_id
    lc = m.lib_clips.get(clip_id(c.path.name)) if m.lib_clips else None
    if m.library is not None and lc is not None and lc.gps_points is not None:
        return [(p.t, p.utc, p.lat, p.lon, p.speed_kmh, p.bearing) for p in m.library.gps(lc.id)]
    try:
        from ..highlights.gps import read_track
        return [(float(f.index), f.utc, f.lat, f.lon, f.speed_kmh, f.bearing)
                for f in read_track(c.path) if f.valid and f.lat is not None]
    except Exception:
        return []


def _transcript_doc(folder: Path | None, stem: str, lib, lc) -> dict | None:
    if lib is not None and lc is not None:
        doc = lib.result(lc.id, "transcript")
        if isinstance(doc, dict) and doc.get("segments") is not None:
            return doc
    if folder is None:
        return None
    for name in (f"{stem}.json", f"{stem.upper()}.json"):
        p = Path(folder) / name
        if p.is_file():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            return doc if isinstance(doc, dict) else None
    return None


def default_transcripts(m: Moment) -> Path | None:
    cands = []
    if m.library is not None:
        cands.append(m.library.transcripts)
    cands += [Path.home() / "dashcam" / "transcripts", Path("transcripts")]
    return next((p for p in cands if p.is_dir()), None)


def build_incident(m: Moment, before: float = 30.0, after: float = 30.0,
                   transcripts: str | os.PathLike | None = None,
                   hash_progress=None) -> Incident:
    from ..library import clip_id
    clip = m.clip
    moment = clip.start + timedelta(seconds=m.offset)
    ws, we = moment - timedelta(seconds=before), moment + timedelta(seconds=after)
    near = [c for c in m.timeline
            if c.start < we + timedelta(seconds=MAP_CONTEXT_S)
            and c.start > ws - timedelta(seconds=MAP_CONTEXT_S) - SCAN_BACK]
    pieces = cutter.pieces_for(ws, we, near, anchor=moment, camera=clip.camera)
    if not pieces:
        raise ReportError("no footage covers that moment")
    inc = Incident(moment=moment, clip=clip, offset=m.offset, before=before, after=after,
                   camera=clip.camera, pieces=pieces,
                   library=m.library.root if m.library is not None else None)

    # ---- sources and hashes
    for i, (c, a, b) in enumerate(pieces, 1):
        if hash_progress:
            hash_progress(i, len(pieces), c.path.name)
        lc = m.lib_clips.get(clip_id(c.path.name))
        inc.sources.append(SourceFile(
            name=c.path.name, path=c.path, start=c.start, duration=cutter.clip_duration(c),
            size=c.path.stat().st_size, sha256=sha256_file(c.path), locked=bool(c.locked),
            in_s=a, out_s=b, import_hash=lc.hash if lc else "", card=lc.card if lc else ""))

    # ---- GPS
    lo = inc.start_rel - MAP_CONTEXT_S
    hi = inc.end_rel + MAP_CONTEXT_S
    for c in near:
        cend = c.start + timedelta(seconds=cutter.clip_duration(c))
        if (cend - moment).total_seconds() < lo or (c.start - moment).total_seconds() > hi:
            continue
        for t, utc, lat, lon, spd, brg in _gps_rows(m, c):
            if lat is None or lon is None or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
                continue
            wall = c.start + timedelta(seconds=t)
            rel = (wall - moment).total_seconds()
            if lo <= rel <= hi:
                inc.context.append(Sample(rel, wall, _utc(utc), lat, lon, spd, brg, c.path.name))
    inc.context.sort(key=lambda s: s.rel)
    inc.samples = [s for s in inc.context if inc.start_rel - 0.5 <= s.rel <= inc.end_rel + 0.5]

    # ---- time zone
    off = utc_offset_from(inc.context)
    if off is None:
        lc = m.lib_clips.get(clip_id(clip.path.name))
        if lc is not None and lc.utc_offset_hours is not None:
            off = lc.utc_offset_hours
            inc.notes.append("UTC offset taken from the library (no GPS time in the window).")
    inc.utc_offset_hours = off
    if not inc.samples:
        inc.notes.append("No GPS fix in the window: position and speed are unknown.")

    # ---- hard braking from GPS speed
    try:
        from ..highlights.braking import detect_braking
        from ..highlights.gps import GpsFix
        if inc.samples:
            # one slot per second counted from the first reading (rel can be x.5)
            first = inc.samples[0].rel
            by_s = {int(round(s.rel - first)): s for s in inc.samples}
            track = []
            for k in range(max(by_s) + 1):
                s = by_s.get(k)
                track.append(GpsFix(k, None, s is not None, s and s.lat, s and s.lon,
                                    s.speed_kmh if s else None, s and s.bearing))
            for e in detect_braking(track):
                inc.braking.append({"rel": first + e.offset, **e.extra, "detail": e.detail})
    except Exception:  # noqa: BLE001 - braking is a nice-to-have
        pass

    # ---- transcript
    folder = Path(transcripts) if transcripts else default_transcripts(m)
    inc.transcripts_dir = folder
    seen_any = False
    for c, _a, _b in pieces:
        lc = m.lib_clips.get(clip_id(c.path.name))
        doc = _transcript_doc(folder, c.path.stem, m.library, lc)
        if doc is None:
            continue
        seen_any = True
        for s in doc.get("segments") or []:
            try:
                r0 = (c.start - moment).total_seconds() + float(s["start"])
                r1 = (c.start - moment).total_seconds() + float(s["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if r1 >= inc.start_rel and r0 <= inc.end_rel and str(s.get("text", "")).strip():
                inc.transcript.append(Line(r0, r1, str(s["text"]).strip(), c.path.name))
    inc.transcript.sort(key=lambda l: l.rel)
    if not seen_any:
        inc.notes.append("No transcript found for these clips (run Transcribe first to include "
                         "what was said).")
    return inc
