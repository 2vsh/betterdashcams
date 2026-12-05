"""Named places ("Home", "Work") and the stops trips most often start or end at."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Iterable

from .geo import haversine_m

if TYPE_CHECKING:
    from .routes import TripRoute


@dataclass
class Place:
    name: str
    lat: float
    lon: float
    radius_m: float = 300.0

    def contains(self, lat: float, lon: float) -> bool:
        return haversine_m(self.lat, self.lon, lat, lon) <= self.radius_m

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Place":
        return cls(str(d["name"]), float(d["lat"]), float(d["lon"]),
                   float(d.get("radius_m", 300.0)))


def nearest_place(lat: float, lon: float, places: Iterable[Place]) -> Place | None:
    """The closest place whose radius covers (lat, lon)."""
    best, best_d = None, None
    for p in places:
        d = haversine_m(p.lat, p.lon, lat, lon)
        if d <= p.radius_m and (best_d is None or d < best_d):
            best, best_d = p, d
    return best


@dataclass
class Stop:
    lat: float
    lon: float
    count: int  # trip starts + ends within the radius
    starts: int
    ends: int


def frequent_stops(routes: Iterable["TripRoute"], radius_m: float = 250.0,
                   min_count: int = 2) -> list[Stop]:
    """Cluster trip start and end points (greedy, most visited first).

    Uses each trip's first and last fix, so a trip that got its first fix a few
    hundred metres down the road counts there, not at the driveway.
    """
    ends: list[tuple[float, float, str]] = []
    for r in routes:
        if r.points:
            ends.append((r.points[0].lat, r.points[0].lon, "s"))
            ends.append((r.points[-1].lat, r.points[-1].lon, "e"))
    stops: list[tuple[list[float], list[tuple[float, float, str]]]] = []
    for lat, lon, kind in ends:
        for centre, members in stops:
            if haversine_m(centre[0], centre[1], lat, lon) <= radius_m:
                members.append((lat, lon, kind))
                n = len(members)
                centre[0] += (lat - centre[0]) / n
                centre[1] += (lon - centre[1]) / n
                break
        else:
            stops.append(([lat, lon], [(lat, lon, kind)]))
    out = [Stop(c[0], c[1], len(m), sum(k == "s" for *_, k in m), sum(k == "e" for *_, k in m))
           for c, m in stops if len(m) >= min_count]
    return sorted(out, key=lambda s: -s.count)
