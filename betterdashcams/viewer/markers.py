"""Everything the viewer marks on a trip's timeline, read in one go.

Sources, all optional:
* GPS embedded in each original clip: speed curve, position, and hard braking
  (worked out here, the same detector `bdc highlights` uses, so no run needed);
* transcripts from `bdc transcribe` (``<clip stem>.json``): every spoken line,
  plus keyword hits;
* `bdc highlights` output (``highlights.json``): loud spikes (they need the
  audio decoded, which is slow, so they come only from a highlights run) and
  each scored moment;
* the card itself: clips the camera locked (RO folder) and gaps in recording.
"""

from __future__ import annotations

import bisect
import json
import re
import struct
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..highlights import braking, gps, keywords
from .timeline import Timeline

# Lane order on the timeline (top to bottom) and in the filters.
LANES = ["search", "moment", "brake", "loud", "words", "speech", "locked", "gap"]
LANE_LABELS = {"search": "Search hits", "moment": "Highlights", "brake": "Hard brake", "loud": "Loud",
               "words": "Keywords", "speech": "Speech", "locked": "Locked clip",
               "gap": "Rec. gap"}


@dataclass
class Marker:
    t: float  # trip time, seconds
    lane: str  # one of LANES
    label: str  # short, for the table and tooltips
    detail: str = ""
    end: float | None = None  # spans (speech lines, locked clips) end here
    score: float = 0.0
    external: bool = False  # handed over by another page (AppContext.timeline_markers)

    @property
    def key(self) -> tuple:
        return (round(self.t, 1), self.lane, self.label)


@dataclass
class Fix:
    t: float
    speed_kmh: float | None
    lat: float
    lon: float
    bearing: float | None
    utc: datetime | None


@dataclass
class TripData:
    markers: list[Marker] = field(default_factory=list)
    fixes: list[Fix] = field(default_factory=list)  # sorted by t, valid fixes only
    speed: list[tuple[float, float]] = field(default_factory=list)  # (t, smoothed km/h)
    notes: list[str] = field(default_factory=list)  # what was found / missing, for the UI
    gps_clips: int = 0
    transcribed_clips: int = 0
    highlights_file: Path | None = None
    _ft: list[float] = field(default_factory=list, repr=False)
    _speed_cache: tuple | None = field(default=None, repr=False, compare=False)

    def finish(self) -> "TripData":
        self.markers.sort(key=lambda m: (m.t, LANES.index(m.lane)))
        self.fixes.sort(key=lambda f: f.t)
        self._ft = [f.t for f in self.fixes]
        return self

    def fix_at(self, t: float, tolerance: float = 1.5) -> Fix | None:
        if not self._ft:
            return None
        i = bisect.bisect_right(self._ft, t)
        best = None
        for j in (i - 1, i):
            if 0 <= j < len(self.fixes) and abs(self.fixes[j].t - t) <= tolerance:
                if best is None or abs(self.fixes[j].t - t) < abs(best.t - t):
                    best = self.fixes[j]
        return best

    def _speed_index(self) -> tuple[list[float], list[float], float | None]:
        """(sample times, km driven up to each, top speed), built once per speed
        list: the viewer asks 25 times a second while playing, and summing a
        long trip's samples each time kept a core busy."""
        c = self._speed_cache
        if c is None or c[0] is not self.speed:
            times, cum, total = [], [], 0.0
            prev = None
            for t1, v1 in self.speed:
                if prev is not None and 0 < t1 - prev[0] <= 2.0:
                    total += (prev[1] + v1) / 2 * (t1 - prev[0]) / 3600
                times.append(t1)
                cum.append(total)
                prev = (t1, v1)
            top = max((v for _, v in self.speed), default=None)
            c = self._speed_cache = (self.speed, times, cum, top)
        return c[1], c[2], c[3]

    def speed_at(self, t: float) -> float | None:
        if not self.speed:
            return None
        times = self._speed_index()[0]
        i = bisect.bisect_right(times, t) - 1
        if i >= 0 and t - self.speed[i][0] <= 1.5:
            return self.speed[i][1]
        return None

    def driven_at(self, t: float) -> float:
        """km driven from the start of the trip up to ``t``."""
        if not self.speed:
            return 0.0
        times, cum, _ = self._speed_index()
        i = bisect.bisect_right(times, t)
        return cum[i - 1] if i else 0.0

    @property
    def top_speed(self) -> float | None:
        return self._speed_index()[2] if self.speed else None

    @property
    def distance_km(self) -> float:
        return self._speed_index()[1][-1] if self.speed else 0.0

    def lane_counts(self) -> dict[str, int]:
        out = {k: 0 for k in LANES}
        for m in self.markers:
            out[m.lane] += 1
        return out


def fmt_clock(t: float) -> str:
    t = int(t)
    h, r = divmod(t, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def _library_track(stem: str) -> list[gps.GpsFix]:
    """GPS of a clip from the footage library (stored at import), for clips the
    card no longer holds. [] when there is no library or it has no fix."""
    try:
        from ..library import Library, default_library
        root = default_library()
        if root is None:
            return []
        points = Library(root).gps(stem)
    except Exception:  # no library, locked or old database: just no GPS
        return []
    rows = [[int(round(p.t)), p.utc, p.lat, p.lon, p.speed_kmh, p.bearing] for p in points]
    return gps.track_from_rows({"fixes": rows}) if rows else []


def load_trip_data(
    tl: Timeline,
    transcripts: str | Path | None = None,
    highlights: str | Path | None = None,
    keyword_pattern: re.Pattern | None = None,
    brake_g: float = braking.HARD_BRAKE_G,
    progress: Callable[[int, int], None] | None = None,
) -> TripData:
    """Read GPS, transcripts and highlights for every clip of ``tl``.

    ``highlights`` may be a ``highlights.json`` file or the folder holding it.
    """
    data = TripData()
    pattern = keyword_pattern or keywords.compile_keywords(keywords.DEFAULT_KEYWORDS)
    tdir = Path(transcripts) if transcripts and Path(transcripts).is_dir() else None
    gps_stems: set[str] = set()
    trip_speed: list[tuple[float, float | None]] = []  # (trip s, km/h) of the whole trip
    n = len(tl.segments)

    for i, seg in enumerate(tl.segments):
        if progress:
            progress(i, n)
        # ---- structure: locked clips and recording gaps
        if seg.locked:
            data.markers.append(Marker(seg.offset, "locked", "locked clip",
                                       f"{seg.name}: the camera locked this clip "
                                       "(G-sensor or button)", end=seg.end, score=2))
        if seg.gap_before is not None and seg.gap_before > 2.0:
            data.markers.append(Marker(seg.offset, "gap", f"gap {seg.gap_before:.0f} s",
                                       f"camera recorded nothing for {seg.gap_before:.0f} s "
                                       f"before {seg.name}"))
        # ---- GPS
        track: list[gps.GpsFix] = []
        if seg.gps:
            # Saved by `bdc combine`: works after the card has looped over the clip.
            track = gps.track_from_rows(seg.gps)
        elif seg.source is not None and seg.source.is_file():
            try:
                track = gps.read_track(seg.source)
            except (OSError, ValueError, struct.error):
                track = []
        if not any(f.valid for f in track):
            track = _library_track(seg.stem) or track
        if any(f.valid for f in track):
            gps_stems.add(seg.stem)
            data.gps_clips += 1
            limit = seg.duration
            for f in track:
                if f.valid and f.index <= limit and f.lat is not None and f.lon is not None:
                    data.fixes.append(Fix(seg.offset + f.index, f.speed_kmh, f.lat, f.lon,
                                          f.bearing, f.utc))
                if f.valid and f.index <= limit:
                    trip_speed.append((seg.offset + f.index, f.speed_kmh))
        # ---- transcripts
        if tdir is not None:
            doc = keywords.load_sidecar(tdir, seg.stem)
            if doc:
                data.transcribed_clips += 1
                for s in doc.get("segments", []):
                    st, en = float(s.get("start", 0)), float(s.get("end", 0))
                    if st > seg.duration:
                        continue
                    text = str(s.get("text", "")).strip()
                    data.markers.append(Marker(seg.offset + st, "speech", text, text,
                                               end=seg.offset + min(en, seg.duration)))
                for ev in keywords.detect_keywords(doc, pattern):
                    word = ev.extra.get("keyword", "")
                    data.markers.append(Marker(seg.offset + ev.offset, "words",
                                               f"“{word}”", ev.detail, score=1))

    # ---- speed curve and hard braking, over the whole trip: the same detector
    # and input as the Map and Stats (a stop across two clips is found too).
    trip_speed.sort(key=lambda p: p[0])
    track = braking.trip_track(trip_speed)   # one sample per trip second
    data.speed = [(float(j), v) for j, v in enumerate(braking.smooth_speed(track))
                  if v is not None]
    for ev in braking.detect_braking(track, brake_g):
        g = float(ev.extra.get("g", 0.0))
        data.markers.append(Marker(ev.offset, "brake", braking.brake_label(g), ev.detail,
                                   score=ev.score))

    # ---- highlights.json
    hfile = None
    if highlights:
        h = Path(highlights)
        hfile = h / "highlights.json" if h.is_dir() else h
        if not hfile.is_file():
            hfile = None
    if hfile is not None:
        data.highlights_file = hfile
        try:
            doc = json.loads(hfile.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            data.notes.append(f"could not read {hfile}: {e}")
            doc = {}
        for m in doc.get("moments", []):
            placed = []
            for ev in m.get("events", []):
                kind = ev.get("kind")
                seg = tl.find(ev.get("clip", "")) if ev.get("clip") else None
                if seg is not None:
                    t = seg.offset + float(ev.get("offset", 0.0))
                else:
                    when = ev.get("time")
                    t = tl.time_at_wall(datetime.fromisoformat(when)) if when else None
                    seg = tl.segment_at(t) if t is not None else None
                if t is None:
                    continue
                placed.append(t)
                stem = seg.stem if seg else ""
                if kind == "loud":
                    data.markers.append(Marker(t, "loud", "loud", ev.get("detail", ""),
                                               score=float(ev.get("score", 1))))
                elif kind == "keyword" and tdir is None:
                    word = (ev.get("extra") or {}).get("keyword", "")
                    data.markers.append(Marker(t, "words", f"“{word}”", ev.get("detail", ""),
                                               score=1))
                elif kind == "braking" and stem not in gps_stems:
                    data.markers.append(Marker(t, "brake", "brake", ev.get("detail", ""),
                                               score=float(ev.get("score", 1))))
            if placed:
                kinds = "+".join(m.get("kinds", []))
                details = "; ".join(f"{e.get('kind')}: {e.get('detail')}"
                                    for e in m.get("events", [])[:4])
                data.markers.append(Marker(min(placed), "moment",
                                           f"score {m.get('score', 0):g} {kinds}", details,
                                           end=max(placed), score=float(m.get("score", 0))))

    # ---- notes for the UI
    if data.gps_clips == 0:
        data.notes.append("no GPS (no fix, or original clips not reachable)")
    if tdir is None:
        data.notes.append("no transcripts folder")
    elif data.transcribed_clips == 0:
        data.notes.append("no clip of this trip is transcribed yet")
    if hfile is None:
        data.notes.append("no highlights.json: loud spikes need Find highlights")
    elif not any(m.lane in ("moment", "loud") for m in data.markers):
        data.notes.append("highlights.json has nothing in this trip (run Find highlights)")
    if progress:
        progress(n, n)
    return data.finish()


def external_markers(tl: Timeline, items: list[dict]) -> list[Marker]:
    """Place markers handed over by other pages (``AppContext.timeline_markers``).

    Placed by source clip + offset when the clip is part of this trip, else by
    wall-clock ``time``; markers outside the trip are dropped. ``kind`` picks
    the lane when it names one, otherwise they go in the "search" lane.
    """
    out = []
    for it in items:
        t = None
        src = it.get("source")
        seg = tl.find(str(src)) if src else None
        if seg is not None:
            t = seg.offset + float(it.get("offset") or 0.0)
        elif it.get("time"):
            try:
                t = tl.time_at_wall(datetime.fromisoformat(str(it["time"])))
            except ValueError:
                t = None
        if t is None:
            continue
        kind = it.get("kind")
        lane = kind if kind in LANES and kind != "gap" else "search"
        dur = float(it.get("duration") or 0.0)
        out.append(Marker(t, lane, str(it.get("label") or kind or "marker"),
                          str(it.get("note") or ""), end=t + dur if dur > 0 else None,
                          score=float(it.get("score") or 0.0), external=True))
    return out


__all__ = ["external_markers", "LANES", "LANE_LABELS", "Fix", "Marker", "TripData", "load_trip_data", "fmt_clock"]
