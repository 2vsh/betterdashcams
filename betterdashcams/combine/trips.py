"""Group clips into trips.

A trip is a run of clips where each clip starts no more than ``gap`` seconds
after the previous one ended. The camera writes clips back to back while
driving, so a longer gap means the car was switched off (or the camera was in
parking mode).

Trips are found across all cameras together, then split per camera, so the
front and rear videos of one trip share the same trip number and start time.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Iterable

from ..clips import Clip, sort_recording_order

DEFAULT_GAP_SECONDS = 120.0


@dataclass
class Trip:
    index: int  # 1-based, in time order
    clips: list[Clip] = field(default_factory=list)

    @property
    def start(self) -> datetime:
        return self.clips[0].start

    @property
    def end(self) -> datetime:
        return max(c.end for c in self.clips)

    @property
    def cameras(self) -> list[str]:
        order = {"F": 0, "R": 1, "I": 2}
        return sorted({c.camera for c in self.clips}, key=lambda c: (order.get(c, 9), c))

    @property
    def kind(self) -> str:
        kinds = {c.kind for c in self.clips}
        return kinds.pop() if len(kinds) == 1 else "mixed"

    @property
    def locked_count(self) -> int:
        return sum(1 for c in self.clips if c.locked)

    def clips_for(self, camera: str) -> list[Clip]:
        return [c for c in self.clips if c.camera == camera]

    @property
    def label(self) -> str:
        return f"{self.start:%Y-%m-%d_%H%M%S}"


def _clock_sprang_forward(prev: Clip, clip: Clip, latest_end: datetime, max_gap: timedelta) -> bool:
    """True if the gap before ``clip`` is the hour a clock change skipped
    (daylight saving time starting), not a stop. Clock changes happen early on
    a Sunday morning (01:00 -> 02:00 or 02:00 -> 03:00), and the camera's
    counter only moves on by a clip or a photo or two across one."""
    hour = timedelta(hours=1)
    return (clip.start.weekday() == 6
            and 0 <= clip.seq - prev.seq <= 3
            and hour - timedelta(minutes=5) <= clip.start - latest_end <= hour + max_gap
            and time(0, 50) <= latest_end.time() <= time(2, 10)
            and time(1, 50) <= clip.start.time() <= time(3, 10))


def group_trips(clips: Iterable[Clip], gap: float = DEFAULT_GAP_SECONDS) -> list[Trip]:
    clips = sort_recording_order(clips)
    trips: list[Trip] = []
    max_gap = timedelta(seconds=gap)
    current: Trip | None = None
    latest_end: datetime | None = None
    prev: Clip | None = None
    for clip in clips:
        if prev is not None and latest_end is not None and clip.start < prev.start - timedelta(minutes=5):
            # The clock went back (daylight saving time ended): move the end of
            # recording so far back by the whole hour(s) the clock lost before
            # measuring the gap. A step back of 29 min is a 1 h change plus 31
            # min of real time, so round up.
            hours = math.ceil((prev.start - clip.start).total_seconds() / 3600)
            latest_end -= timedelta(hours=hours)
        elif prev is not None and latest_end is not None and _clock_sprang_forward(
                prev, clip, latest_end, max_gap):
            latest_end += timedelta(hours=1)
        if current is None or clip.start - latest_end > max_gap or clip.kind != current.clips[0].kind:
            current = Trip(index=len(trips) + 1)
            trips.append(current)
            latest_end = clip.end
        current.clips.append(clip)
        latest_end = max(latest_end, clip.end)
        prev = clip
    return trips
