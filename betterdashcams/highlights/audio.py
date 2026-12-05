"""Loud audio spikes: honks, shouting, impacts.

Audio is decoded with ffmpeg to 16 kHz mono and measured in short windows. A
window counts as a spike when it is both loud in absolute terms and much
louder than the clip's own background (road noise varies a lot with speed).
"""
from __future__ import annotations

import math
import subprocess
from array import array

from .events import Event

RATE = 16000


def loudness_db(path: str, window_s: float = 0.1, ffmpeg: str = "ffmpeg") -> list[float]:
    """Return dBFS per window for the clip's audio ([] if it has none)."""
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0?",
           "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]
    raw = subprocess.run(cmd, capture_output=True, check=False).stdout
    if len(raw) < 2:
        return []
    samples = array("h")
    samples.frombytes(raw[: len(raw) // 2 * 2])
    n = max(1, int(RATE * window_s))
    try:
        import numpy as np  # optional, much faster
        a = np.frombuffer(samples.tobytes(), dtype=np.int16).astype(np.float64)
        k = len(a) // n
        if k == 0:
            return []
        rms = np.sqrt((a[: k * n].reshape(k, n) ** 2).mean(axis=1))
        return [20 * math.log10(max(r, 1.0) / 32768.0) for r in rms]
    except ImportError:
        out = []
        for s in range(0, len(samples) - n + 1, n):
            chunk = samples[s:s + n]
            rms = math.sqrt(sum(x * x for x in chunk) / n)
            out.append(20 * math.log10(max(rms, 1.0) / 32768.0))
        return out


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    return s[len(s) // 2]


def detect_loud(levels: list[float], window_s: float = 0.1, min_db: float = -18.0,
                over_background_db: float = 15.0, background_s: float = 10.0,
                merge_s: float = 2.0, background_floor_db: float = -40.0) -> list[Event]:
    """Find windows at least min_db loud and over_background_db above the local median."""
    if not levels:
        return []
    half = max(1, int(background_s / window_s / 2))
    step = max(1, half // 10)
    # Background: median of the surrounding +/- background_s/2, sampled sparsely for speed.
    bg_at: dict[int, float] = {}
    for c in range(0, len(levels), step):
        # Floor the background: when the mic is muted the "background" is near
        # silence and any sound at all would look like a huge spike.
        bg_at[c] = max(background_floor_db, _median(levels[max(0, c - half):c + half + 1]))
    events: list[Event] = []
    cur: list[tuple[int, float, float]] = []

    def flush():
        if not cur:
            return
        i, lvl, bg = max(cur, key=lambda h: h[1] - h[2])
        excess = lvl - bg
        events.append(Event(
            # 1 at the threshold, +1 per 10 dB more, capped so noise alone can't dominate.
            "loud", round(i * window_s, 2),
            round(min(2.5, 1 + (excess - over_background_db) / 10), 2),
            f"{lvl:.0f} dBFS, {excess:.0f} dB over background",
            {"dbfs": round(lvl, 1), "over_db": round(excess, 1),
             "length_s": round((cur[-1][0] - cur[0][0] + 1) * window_s, 1)}))

    for i, lvl in enumerate(levels):
        bg = bg_at[i - i % step]
        if lvl >= min_db and lvl - bg >= over_background_db:
            if cur and (i - cur[-1][0]) * window_s > merge_s:
                flush()
                cur = []
            cur.append((i, lvl, bg))
    flush()
    return events
