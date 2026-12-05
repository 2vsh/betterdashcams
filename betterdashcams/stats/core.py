"""Driving stats from the footage library: per trip, then per day, week or month.

Everything comes from ``Library`` (clips + the GPS table ``bdc import`` fills),
so no clip is opened. Only *drive* clips count; parking-mode clips are not
driving. Each trip uses one camera's clips (front preferred, like the Map and
Trip Viewer), so the front and rear videos of the same drive count once.

GPS glitches are filtered before anything is measured:

* fixes at (0, 0) or outside valid lat/lon are dropped;
* a *spike* (a fix that jumps far from both neighbours, while the neighbours
  agree with each other) is dropped;
* a jump between two fixes that needs more than ``MAX_PLAUSIBLE_KMH`` is not
  counted as distance (and the later fix is dropped while the track settles);
* reported speeds above ``MAX_SPEED_KMH`` are discarded, and speed is median
  filtered over 3 samples (single 0 km/h or 400 km/h blips vanish);
* distance is not added while standing still (GPS drift at a red light);
* gaps of up to ``BRIDGE_S`` with no fix (tunnels, parking garages) are bridged
  with a straight line when the implied speed is plausible.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable, Iterable

from ..clips import DEFAULT_CLIP_SECONDS
from ..combine.trips import DEFAULT_GAP_SECONDS, group_trips
from ..highlights import braking, gps
from ..mapview.geo import haversine_m

MAX_PLAUSIBLE_KMH = 250.0   # implied speed between two fixes above this = glitch
MAX_SPEED_KMH = 250.0       # reported speed above this = glitch
SPIKE_M = 150.0             # a fix this far off both neighbours that agree = spike
STEP_S = 5.0                # fixes further apart than this are a gap
BRIDGE_S = 120.0            # bridge gaps up to this long (tunnels) with a straight line
MOVING_KMH = 5.0            # above this the car is moving
STILL_KMH = 3.0             # both ends below this: GPS drift, not distance
HARD_BRAKE_G = 0.35
SPEED_BUCKET_KMH = 10
SPEED_BUCKETS = 16          # 0-10 ... 140-150, 150+
KM_PER_MI = 1.609344

ProgressFn = Callable[[int, int, str], None]


# ------------------------------------------------------------------ results
@dataclass
class Brake:
    clip_id: str
    into: float          # seconds into that clip
    trip_t: float        # seconds into the trip
    g: float
    detail: str


@dataclass
class TripStats:
    index: int
    camera: str
    clips: list           # LibClip, the camera the stats use, in order
    durations: list[float]
    distance_km: float = 0.0
    moving_s: float = 0.0
    top_kmh: float | None = None
    top_at: tuple[str, float] | None = None   # (clip_id, seconds into it)
    brakes: list[Brake] = field(default_factory=list)
    locked_clips: int = 0
    fixes: int = 0
    dropped: int = 0      # glitch fixes removed
    bridged_s: float = 0.0
    speed_hist: list[float] = field(default_factory=lambda: [0.0] * SPEED_BUCKETS)
    hour_s: list[float] = field(default_factory=lambda: [0.0] * 24)  # moving s per hour

    @property
    def start(self) -> datetime:
        return self.clips[0].start

    @property
    def duration_s(self) -> float:
        return sum(self.durations)

    @property
    def end(self) -> datetime:
        return self.clips[-1].start + timedelta(seconds=self.durations[-1])

    @property
    def label(self) -> str:
        return f"{self.start:%Y-%m-%d_%H%M%S}"

    @property
    def key(self) -> tuple[str, str]:
        """Same key the Trip Viewer's trip list uses."""
        return (self.label, self.camera)

    @property
    def hard_brakes(self) -> int:
        return len(self.brakes)

    @property
    def avg_kmh(self) -> float | None:
        return self.distance_km / (self.moving_s / 3600) if self.moving_s >= 30 else None

    @property
    def gps_clips(self) -> int:
        return sum(1 for c in self.clips if c.gps_points)

    @property
    def unindexed(self) -> int:
        return sum(1 for c in self.clips if c.gps_points is None)

    @property
    def gps_coverage(self) -> float:
        """Share of the trip's seconds that had a usable fix (0..1)."""
        return min(1.0, self.fixes / self.duration_s) if self.duration_s else 0.0


@dataclass
class PeriodStats:
    key: str            # 2026-12-04 / 2026-W49 / 2026-12 / trip label
    start: date
    label: str          # for chart axes
    trips: list[TripStats] = field(default_factory=list)

    def _sum(self, attr: str) -> float:
        return sum(getattr(t, attr) for t in self.trips)

    @property
    def distance_km(self) -> float:
        return self._sum("distance_km")

    @property
    def duration_s(self) -> float:
        return self._sum("duration_s")

    @property
    def moving_s(self) -> float:
        return self._sum("moving_s")

    @property
    def hard_brakes(self) -> int:
        return int(self._sum("hard_brakes"))

    @property
    def locked_clips(self) -> int:
        return int(self._sum("locked_clips"))

    @property
    def avg_kmh(self) -> float | None:
        return self.distance_km / (self.moving_s / 3600) if self.moving_s >= 30 else None

    @property
    def top_kmh(self) -> float | None:
        v = [t.top_kmh for t in self.trips if t.top_kmh is not None]
        return max(v) if v else None

    @property
    def brakes_per_100km(self) -> float | None:
        return self.hard_brakes / self.distance_km * 100 if self.distance_km >= 1 else None

    @property
    def days(self) -> int:
        return len({t.start.date() for t in self.trips})

    @property
    def dropped(self) -> int:
        return int(self._sum("dropped"))

    @property
    def fixes(self) -> int:
        return int(self._sum("fixes"))

    @property
    def unindexed(self) -> int:
        return int(self._sum("unindexed"))

    @property
    def gps_coverage(self) -> float:
        d = self.duration_s
        return min(1.0, self.fixes / d) if d else 0.0

    @property
    def speed_hist(self) -> list[float]:
        out = [0.0] * SPEED_BUCKETS
        for t in self.trips:
            out = [a + b for a, b in zip(out, t.speed_hist)]
        return out

    @property
    def hour_s(self) -> list[float]:
        out = [0.0] * 24
        for t in self.trips:
            out = [a + b for a, b in zip(out, t.hour_s)]
        return out

    @property
    def top_trip(self) -> TripStats | None:
        v = [t for t in self.trips if t.top_kmh is not None]
        return max(v, key=lambda t: t.top_kmh) if v else None

    @property
    def longest_trip(self) -> TripStats | None:
        return max(self.trips, key=lambda t: t.distance_km, default=None)


# ------------------------------------------------------------------ glitch filter
@dataclass
class Fix:
    t: float              # seconds into the trip
    lat: float
    lon: float
    kmh: float | None
    clip: int             # index into TripStats.clips
    into: float           # seconds into that clip


def clean_fixes(fixes: list[Fix]) -> tuple[list[Fix], int]:
    """Drop GPS glitches. Returns (kept fixes, number dropped)."""
    ok = [f for f in fixes
          if -90 <= f.lat <= 90 and -180 <= f.lon <= 180 and not (abs(f.lat) < 1e-6 and abs(f.lon) < 1e-6)]
    dropped = len(fixes) - len(ok)

    # Spikes: far from both neighbours that are themselves close together.
    keep: list[Fix] = []
    for i, f in enumerate(ok):
        if 0 < i < len(ok) - 1:
            a, b = ok[i - 1], ok[i + 1]
            if b.t - a.t <= 2 * STEP_S:
                # Short-circuit: almost every fix is near its neighbour, so
                # one distance usually settles it (this loop was most of the
                # stats page's time).
                da = haversine_m(a.lat, a.lon, f.lat, f.lon)
                if da > SPIKE_M:
                    db = haversine_m(f.lat, f.lon, b.lat, b.lon)
                    if db > SPIKE_M and haversine_m(a.lat, a.lon, b.lat, b.lon) < min(da, db) / 2:
                        dropped += 1
                        continue
        keep.append(f)

    # Impossible jumps: drop the later fix until the track is plausible again.
    # After a long gap any jump is fine (new segment); after 3 drops in a row
    # accept the new position (the earlier fix was the bad one).
    out: list[Fix] = []
    streak = 0
    for f in keep:
        if out:
            p = out[-1]
            dt = f.t - p.t
            if 0 < dt <= BRIDGE_S and streak < 3:
                v = haversine_m(p.lat, p.lon, f.lat, f.lon) / dt * 3.6
                if v > MAX_PLAUSIBLE_KMH:
                    dropped += 1
                    streak += 1
                    continue
        streak = 0
        out.append(f)

    for f in out:
        if f.kmh is not None and not (0 <= f.kmh <= MAX_SPEED_KMH):
            f.kmh = None
    return out, dropped


def smooth(fixes: list[Fix]) -> list[float | None]:
    """3-sample median of reported speed. At a track edge or a gap, where
    there are no two neighbours, the lowest speed of the window is used, so a
    lone blip never becomes the top speed."""
    out: list[float | None] = []
    for i, f in enumerate(fixes):
        if f.kmh is None:
            out.append(None)
            continue
        win = [g.kmh for g in fixes[max(0, i - 1):i + 2]
               if abs(g.t - f.t) <= STEP_S and g.kmh is not None]
        out.append(sorted(win)[1] if len(win) == 3 else min(win))
    return out


# ------------------------------------------------------------------ trips
def _load_gps(lib, ids: list[str]) -> dict[str, list]:
    if not ids:
        return {}
    out: dict[str, list] = {i: [] for i in ids}
    with lib.db() as con:
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            rows = con.execute(
                f"SELECT clip_id, t, lat, lon, speed_kmh FROM gps WHERE clip_id IN "
                f"({','.join('?' * len(part))}) ORDER BY clip_id, t", part).fetchall()
            for r in rows:
                out[r["clip_id"]].append((r["t"], r["lat"], r["lon"], r["speed_kmh"]))
    return out


def trip_stats(index: int, camera: str, clips: list, points: dict[str, list],
               brake_g: float = HARD_BRAKE_G) -> TripStats:
    ts = TripStats(index, camera, list(clips), [])
    raw: list[Fix] = []
    offset = 0.0
    for ci, c in enumerate(clips):
        dur = float(c.duration or DEFAULT_CLIP_SECONDS)
        ts.durations.append(dur)
        ts.locked_clips += bool(c.locked)
        for t, lat, lon, kmh in points.get(c.id, []):
            if 0 <= t <= dur + 1:
                raw.append(Fix(offset + t, lat, lon, kmh, ci, t))
        offset += dur
    fixes, ts.dropped = clean_fixes(raw)
    ts.fixes = len(fixes)
    speed = smooth(fixes)

    # Top speed: smoothed reported speed (where any) else nothing.
    best = None
    for f, v in zip(fixes, speed):
        if v is not None and (best is None or v > best[0]):
            best = (v, f)
    if best:
        ts.top_kmh = round(best[0], 1)
        ts.top_at = (clips[best[1].clip].id, best[1].into)

    dist = 0.0
    for (a, va), (b, vb) in zip(zip(fixes, speed), zip(fixes[1:], speed[1:])):
        dt = b.t - a.t
        if dt <= 0 or dt > BRIDGE_S:
            continue
        m = haversine_m(a.lat, a.lon, b.lat, b.lon)
        implied = m / dt * 3.6
        if implied > MAX_PLAUSIBLE_KMH:
            continue   # the receiver re-located: not distance travelled
        if dt > STEP_S:   # bridged gap (tunnel): straight line, if it looks like driving
            if MOVING_KMH < implied <= MAX_PLAUSIBLE_KMH:
                dist += m
                ts.moving_s += dt
                ts.bridged_s += dt
                _bucket(ts, implied, dt, clips[a.clip].start, a.into)
            continue
        va_ = va if va is not None else implied
        vb_ = vb if vb is not None else implied
        if va_ < STILL_KMH and vb_ < STILL_KMH:
            continue   # standing still: GPS drift
        dist += m
        v = (va_ + vb_) / 2
        if v > MOVING_KMH:
            ts.moving_s += dt
            _bucket(ts, v, dt, clips[a.clip].start, a.into)
    ts.distance_km = dist / 1000

    # Hard braking on a per-second track of the whole trip rebuilt from the
    # clean fixes (so a stop across a clip boundary is still found).
    if fixes:
        n = int(round(fixes[-1].t)) + 1
        track = [gps.GpsFix(i, None, False, None, None, None, None) for i in range(n)]
        for f in fixes:
            i = int(round(f.t))
            if f.kmh is not None:
                track[i] = gps.GpsFix(i, None, True, f.lat, f.lon, f.kmh, None)
        starts = [0.0]
        for d in ts.durations[:-1]:
            starts.append(starts[-1] + d)
        for e in braking.detect_braking(track, brake_g):
            ci = max(0, bisect.bisect_right(starts, e.offset) - 1)
            ts.brakes.append(Brake(clips[ci].id, e.offset - starts[ci], e.offset,
                                   float(e.extra.get("g", 0.0)), e.detail))
    return ts


def _bucket(ts: TripStats, kmh: float, dt: float, clip_start: datetime, into: float) -> None:
    ts.speed_hist[min(SPEED_BUCKETS - 1, int(kmh // SPEED_BUCKET_KMH))] += dt
    ts.hour_s[(clip_start + timedelta(seconds=into)).hour] += dt


def compute_trips(lib, *, since: datetime | None = None, until: datetime | None = None,
                  gap: float = DEFAULT_GAP_SECONDS, brake_g: float = HARD_BRAKE_G,
                  progress: ProgressFn | None = None) -> list[TripStats]:
    """Stats for every drive trip in the library that starts in [since, until)."""
    report = progress or (lambda *_: None)
    clips = lib.clips(kind="drive", since=since, until=until)
    by_id = {c.id: c for c in clips}
    from ..library import clip_id
    views = []
    for c in clips:
        v = c.as_clip()
        if v is not None:
            v.duration = c.duration or DEFAULT_CLIP_SECONDS
            views.append(v)
    trips = group_trips(views, gap=gap)
    out: list[TripStats] = []
    done, total = 0, len(views)
    for trip in trips:
        cams = trip.cameras
        cam = "F" if "F" in cams else cams[0]
        tclips = [by_id[clip_id(v.path.name)] for v in trip.clips_for(cam)]
        tclips = [c for c in tclips if (c.duration is None or c.duration >= 0.5)]
        done += len(trip.clips)
        report(done, total, f"Trip {trip.index}: {len(tclips)} clips")
        if not tclips:
            continue
        pts = _load_gps(lib, [c.id for c in tclips if c.gps_points])
        out.append(trip_stats(len(out) + 1, cam, tclips, pts, brake_g))
    return out


# ------------------------------------------------------------------ grouping
PERIODS = ("trip", "day", "week", "month")


def period_of(d: datetime, by: str) -> tuple[str, date, str]:
    """(key, first day, short axis label) of the period ``d`` falls in."""
    day = d.date()
    if by == "day":
        return day.isoformat(), day, f"{day:%a %b} {day.day}"
    if by == "week":
        y, w, _ = day.isocalendar()
        monday = day - timedelta(days=day.weekday())
        return f"{y}-W{w:02d}", monday, f"{monday:%b} {monday.day}"
    if by == "month":
        first = day.replace(day=1)
        return f"{day:%Y-%m}", first, f"{day:%b %Y}"
    raise ValueError(by)


def group(trips: Iterable[TripStats], by: str = "day", fill: bool = True) -> list[PeriodStats]:
    """Trips grouped per day / week / month in time order (each trip counts
    in the period it started). ``fill`` adds empty periods between, so a
    chart's x axis is even. ``by="trip"``: one period per trip."""
    trips = sorted(trips, key=lambda t: t.start)
    if by == "trip":
        return [PeriodStats(t.label, t.start.date(), f"#{t.index} {t.start:%b} {t.start.day} {t.start:%H:%M}", [t])
                for t in trips]
    groups: dict[str, PeriodStats] = {}
    for t in trips:
        k, first, label = period_of(t.start, by)
        groups.setdefault(k, PeriodStats(k, first, label)).trips.append(t)
    out = sorted(groups.values(), key=lambda p: p.start)
    if fill and len(out) > 1 and len(out) < 2000:
        filled = []
        d = out[0].start
        end = out[-1].start
        while d <= end:
            k, first, label = period_of(datetime.combine(d, datetime.min.time()), by)
            filled.append(groups.get(k) or PeriodStats(k, first, label))
            d = _next(first, by)
        out = filled
    return out


def _next(d: date, by: str) -> date:
    if by == "day":
        return d + timedelta(days=1)
    if by == "week":
        return d + timedelta(days=7)
    return (d.replace(day=28) + timedelta(days=4)).replace(day=1)


def total(trips: Iterable[TripStats]) -> PeriodStats:
    trips = sorted(trips, key=lambda t: t.start)
    first = trips[0].start.date() if trips else date.today()
    return PeriodStats("all", first, "all", trips)


# ------------------------------------------------------------------ formatting
def fmt_duration(s: float) -> str:
    s = int(round(s))
    h, m = divmod(s // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m {s % 60:02d}s" if m < 10 else f"{m}m"


class Units:
    def __init__(self, miles: bool = False):
        self.miles = miles
        self.dist = "mi" if miles else "km"
        self.speed = "mph" if miles else "km/h"

    def d(self, km: float | None) -> float | None:
        return None if km is None else km / KM_PER_MI if self.miles else km

    def v(self, kmh: float | None) -> float | None:
        return self.d(kmh)

    def fd(self, km: float | None, digits: int = 1) -> str:
        return "–" if km is None else f"{self.d(km):,.{digits}f} {self.dist}"

    def fv(self, kmh: float | None) -> str:
        return "–" if kmh is None else f"{self.v(kmh):.0f} {self.speed}"


def period_row(p: PeriodStats, u: Units) -> dict:
    """Plain numbers for JSON / CSV (distance and speed in the chosen units)."""
    r = {
        "period": p.key, "start": p.start.isoformat(), "trips": len(p.trips), "days": p.days,
        f"distance_{u.dist}": _r(u.d(p.distance_km), 2),
        "driving_s": round(p.duration_s), "moving_s": round(p.moving_s),
        f"avg_{u.speed.replace('/', 'p')}": _r(u.v(p.avg_kmh), 1),
        f"top_{u.speed.replace('/', 'p')}": _r(u.v(p.top_kmh), 1),
        "hard_brakes": p.hard_brakes, "locked_clips": p.locked_clips,
        "gps_coverage": round(p.gps_coverage, 3), "glitches_dropped": p.dropped,
    }
    if len(p.trips) == 1 and p.key == p.trips[0].label:
        t = p.trips[0]
        r.update({"trip": t.index, "camera": t.camera, "end": t.end.isoformat(timespec="seconds"),
                  "first_clip": t.clips[0].id,
                  "brakes": [{"clip": b.clip_id, "at_s": round(b.into, 1), "g": round(b.g, 2)}
                             for b in t.brakes]})
    return r


def _r(v, n):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else round(v, n)
