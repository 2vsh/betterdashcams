"""Which trips the Map page shows."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .places import Place
from .routes import MapEvent, TripRoute


@dataclass
class MapFilter:
    since: date | None = None  # inclusive, camera-clock date of the trip start
    until: date | None = None  # inclusive
    kinds: set[str] = field(default_factory=lambda: {"drive", "parking"})
    near: Place | None = None  # route passes within near.radius_m
    area: tuple[float, float, float, float] | None = None  # lat0, lon0, lat1, lon1
    lanes: set[str] = field(default_factory=lambda: {"moment", "brake", "locked", "search"})
    with_events: bool = False  # only trips with at least one shown event
    with_gps: bool = True  # hide trips without a single fix (nothing to draw)

    def events(self, route: TripRoute) -> list[MapEvent]:
        return [e for e in route.events if e.lane in self.lanes]

    def wants(self, start: date, kind: str) -> bool:
        """Date and kind only: what can be known before a trip's GPS is read
        (the Map reads these trips first)."""
        if self.since and start < self.since:
            return False
        if self.until and start > self.until:
            return False
        return kind in self.kinds or (kind == "mixed" and bool(self.kinds))

    def matches(self, route: TripRoute) -> bool:
        if not self.wants(route.start.date(), route.kind):
            return False
        if self.with_gps and not route.points:
            return False
        if self.near is not None and not route.passes_within(self.near.lat, self.near.lon,
                                                             self.near.radius_m):
            return False
        if self.area is not None and not route.passes_through(*self.area):
            return False
        if self.with_events and not self.events(route):
            return False
        return True

    def apply(self, routes: list[TripRoute]) -> list[TripRoute]:
        return [r for r in routes if self.matches(r)]
