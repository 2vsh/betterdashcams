"""Hard braking from the embedded GPS speed (about one sample per second).

The camera stores no raw G-sensor samples, so deceleration is worked out from
GPS speed. Single samples where the receiver glitches to 0 km/h are common, so
the speed is median filtered over 3 samples first.
"""
from __future__ import annotations

from .events import Event
from .gps import GpsFix

G = 9.81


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


def detect_braking(track: list[GpsFix], min_g: float = 0.35, window_s: int = 2,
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
        events.append(Event(
            "braking", float(offset), round(peak[1] / min_g, 2),
            f"{peak[1]:.2f} g, {start_v:.0f} -> {end_v:.0f} km/h",
            {"g": round(peak[1], 3), "from_kmh": round(start_v, 1), "to_kmh": round(end_v, 1)}))

    for h in hits:
        if group and h[0] - group[-1][0] > 1:
            flush()
            group = []
        group.append(h)
    flush()
    return events
