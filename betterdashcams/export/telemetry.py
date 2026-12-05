"""Per-second telemetry (camera-clock time, position, speed) for the pieces of
footage that make up one exported segment."""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

HOLD_S = 3          # keep showing the last fix this long when GPS drops out
KMH_PER_MPH = 1.609344


@dataclass
class Sample:
    t: float                    # seconds from the start of the segment (may start < 0)
    when: datetime              # camera clock (local time)
    lat: float | None = None
    lon: float | None = None
    kmh: float | None = None
    real: bool = False          # a fix from this very second (not held / filled in)

    @property
    def has_pos(self) -> bool:
        return self.lat is not None and self.lon is not None


def gps_source(root: str | Path | None = None):
    """The best GPS source for footage under ``root``: the footage library if
    ``root`` is one (or a default library exists), else reading each clip's
    embedded track (cached on disk)."""
    from ..mapview.routes import CachedGpsReader, LibraryGpsSource
    from ..library import Library, default_library
    for cand in (root, default_library()):
        if cand:
            lib = Library(cand)
            if lib.exists:
                return LibraryGpsSource(lib, CachedGpsReader())
    return CachedGpsReader()


def segment_samples(pieces, source) -> list[Sample]:
    """One sample per camera second covered by ``pieces`` ([(clip, in_s, out_s)])."""
    out: list[Sample] = []
    offset = 0.0
    for clip, a, b in pieces:
        try:
            fixes = {int(f[0]): f for f in source.get(clip).get("fix", [])}
        except Exception:
            fixes = {}
        s = int(math.floor(a))
        while s < b:
            f = fixes.get(s)
            smp = Sample(t=offset + (s - a), when=clip.start + timedelta(seconds=s))
            if f is not None and not (f[1] == 0 and f[2] == 0):
                smp.lat, smp.lon, smp.kmh, smp.real = f[1], f[2], f[3], True
            out.append(smp)
            s += 1
        offset += b - a
    clean(out)
    return out


def clean(samples: list[Sample]) -> None:
    """Fix the camera's usual GPS glitches in place: single-second drops to
    0 km/h between moving seconds, and short gaps without a fix (hold the
    last fix for ``HOLD_S`` seconds)."""
    for i in range(1, len(samples) - 1):
        p, c, n = samples[i - 1], samples[i], samples[i + 1]
        if p.kmh and n.kmh and p.kmh > 5 and n.kmh > 5 and (c.kmh is None or c.kmh < 1):
            c.kmh = (p.kmh + n.kmh) / 2
            if not c.has_pos and p.has_pos and n.has_pos:
                c.lat, c.lon = (p.lat + n.lat) / 2, (p.lon + n.lon) / 2
    last, since = None, 0
    for s in samples:
        if s.has_pos:
            last, since = s, 0
            continue
        since += 1
        if last is not None and since <= HOLD_S:
            s.lat, s.lon = last.lat, last.lon
            if s.kmh is None:
                s.kmh = last.kmh


def coverage(samples: list[Sample]) -> float:
    """Share of seconds with a real GPS fix, 0..1."""
    return sum(s.real for s in samples) / len(samples) if samples else 0.0


def speed(kmh: float | None, units: str) -> float | None:
    if kmh is None:
        return None
    return kmh / KMH_PER_MPH if units == "mph" else kmh


def top_speed(samples: list[Sample], units: str = "kmh") -> float | None:
    v = [s.kmh for s in samples if s.kmh is not None]
    return speed(max(v), units) if v else None
