"""Group clips into trips.

A trip is a run of clips where each clip starts no more than ``gap`` seconds
after the previous one ended. The camera writes clips back to back while
driving, so a longer gap means the car was switched off (or the camera was in
parking mode).

Trips are found across all cameras together, then split per camera, so the
front and rear videos of one trip share the same trip number and start time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Iterable

from ..clips import Clip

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


def group_trips(clips: Iterable[Clip], gap: float = DEFAULT_GAP_SECONDS) -> list[Trip]:
    clips = sorted(clips, key=lambda c: (c.start, c.seq, c.camera))
    trips: list[Trip] = []
    max_gap = timedelta(seconds=gap)
    current: Trip | None = None
    latest_end: datetime | None = None
    for clip in clips:
        if current is None or clip.start - latest_end > max_gap or clip.kind != current.clips[0].kind:
            current = Trip(index=len(trips) + 1)
            trips.append(current)
            latest_end = clip.end
        current.clips.append(clip)
        latest_end = max(latest_end, clip.end)
    return trips
