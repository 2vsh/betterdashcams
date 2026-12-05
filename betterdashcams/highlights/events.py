"""The shared Event type that every detector returns."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


@dataclass
class Event:
    kind: str            # "braking", "loud", "keyword", "locked"
    offset: float        # seconds from the start of the clip
    score: float         # how strong this one signal is; roughly 1 = notable
    detail: str = ""     # human readable, e.g. "0.45 g, 72 -> 40 km/h"
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)
