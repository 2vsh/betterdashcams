"""Hard braking from the embedded GPS speed (about one sample per second).

The camera stores no raw G-sensor samples, so deceleration is worked out from
GPS speed. Single samples where the receiver glitches to 0 km/h are common, so
the speed is median filtered over 3 samples first.

This module is the one braking detector: the Map, the Trip Viewer, Stats and
highlights all call it, and the Map, Viewer and Stats run it over the whole
trip (``detect_trip_braking``) so they agree, also for a stop across two clips.
"""
from __future__ import annotations

from typing import Iterable

from .events import Event
from .gps import GpsFix

G = 9.81

# 0.35 g counted ordinary firm stops (a quick stop at a light) as hard brakes;
# on real footage 0.36 g felt "high-mild". 0.45 g over 2 s of GPS speed is a
# stop a passenger would call hard. Stats lets the threshold be changed.
HARD_BRAKE_G = 0.45
# (lowest g, name) from the top: what to call a stop of that strength.
LEVELS = [(0.60, "emergency"), (HARD_BRAKE_G, "hard"), (0.0, "firm")]


def brake_level(g: float) -> str:
    """'emergency', 'hard' or 'firm' for a peak deceleration of ``g``."""
    return next(name for low, name in LEVELS if g >= low)


def brake_label(g: float) -> str:
    """Short label for pins and timeline marks, e.g. 'hard brake 0.45 g'."""
    return f"{brake_level(g)} brake {g:.2f} g"


def smooth_speed(track: list[GpsFix]) -> list[float | None]:
    raw = [f.speed_kmh if f.valid else None for f in track]
    out: list[float | None] = []
    for i in range(len(raw)):
        win = raw[max(0, i - 1):i + 2]
        if len(win) == 3 and None not in win:
            out.append(sorted(win)[1])
        else:
            out.append(raw[i] if len(win) < 3 and raw[i] is not None and None not in win else None)
    return out


def detect_braking(track: list[GpsFix], min_g: float = HARD_BRAKE_G, window_s: int = 2,
                   min_speed_kmh: float = 20.0) -> list[Event]:
    """Return one Event per stretch where speed fell at >= min_g over window_s seconds."""
    speed = smooth_speed(track)
    hits: list[tuple[int, float, float, float]] = []   # (index, g, v_before, v_after)
    for i in range(window_s, len(speed)):
        a, b = speed[i - window_s], speed[i]
        if a is None or b is None or a < min_speed_kmh:
            continue
        g = (a - b) / window_s / 3.6 / G
        if g >= min_g:
            hits.append((i, g, a, b))
    events: list[Event] = []
    group: list[tuple[int, float, float, float]] = []

    def flush():
        if not group:
            return
        peak = max(group, key=lambda h: h[1])
        start_v = group[0][2]
        end_v = min(h[3] for h in group)
        offset = peak[0] - window_s / 2          # middle of the braking window
        g = round(peak[1], 3)
        events.append(Event(
            "braking", float(offset), round(peak[1] / min_g, 2),
            f"{brake_level(g)}: {peak[1]:.2f} g, {start_v:.0f} -> {end_v:.0f} km/h",
            {"g": g, "level": brake_level(g), "from_kmh": round(start_v, 1),
             "to_kmh": round(end_v, 1)}))

    for h in hits:
        if group and h[0] - group[-1][0] > 1:
            flush()
            group = []
        group.append(h)
    flush()
    return events


def trip_track(samples: Iterable[tuple[float, float | None]]) -> list[GpsFix]:
    """A per-second track (index = trip second) from (trip seconds, km/h)
    samples of the whole trip; seconds without a sample have no fix."""
    pts = [(int(round(t)), kmh) for t, kmh in samples if kmh is not None and t >= 0]
    if not pts:
        return []
    track = [GpsFix(i, None, False, None, None, None, None)
             for i in range(max(i for i, _ in pts) + 1)]
    for i, kmh in pts:
        track[i] = GpsFix(i, None, True, None, None, kmh, None)
    return track


def detect_trip_braking(samples: Iterable[tuple[float, float | None]],
                        min_g: float = HARD_BRAKE_G) -> list[Event]:
    """Braking over a whole trip; ``samples`` = (trip seconds, km/h) of every
    valid fix. Event offsets are trip seconds."""
    return detect_braking(trip_track(samples), min_g)


__all__ = ["HARD_BRAKE_G", "LEVELS", "brake_level", "brake_label", "smooth_speed",
           "detect_braking", "trip_track", "detect_trip_braking"]
