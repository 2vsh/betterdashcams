"""Build one route per trip from the GPS every clip carries, plus the events
to pin on the map.

Where a clip's GPS comes from is behind one small interface, ``GpsSource``
(``get(clip, brake_g) -> dict``). ``LibraryGpsSource`` reads the shared footage
library's GPS table (``betterdashcams.library``, filled by ``bdc import``),
keyed by the stable clip ID, so a clip that's been imported is never parsed
again. Clips not in the library yet (still only on the card) fall back to
``CachedGpsReader``, which parses the file once and keeps the result in
``<cache>/gps_index.json`` keyed by file name and size.

Trip times line up with the Trip Viewer's (raw clips laid end to end, each
clip as long as its mp4 says), and every point and event also records its
clip and the offset into it, which is what the viewer is opened with.
"""

from __future__ import annotations

import bisect
import json
import os
import struct
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable, Iterator, Protocol

from ..clips import DEFAULT_CLIP_SECONDS, Clip, filter_clips
from ..combine.trips import DEFAULT_GAP_SECONDS, Trip, group_trips
from ..highlights import braking, gps
from .geo import cache_dir, haversine_m

INDEX_VERSION = 2  # 2: fixes go through gps.drop_glitches (old caches held glitches)
MAX_PLAUSIBLE_KMH = gps.MAX_PLAUSIBLE_KMH  # a jump faster than this between fixes is a GPS glitch
BREAK_S = 5.0  # no fix for longer than this: lift the pen when drawing the route


@dataclass
class RoutePoint:
    t: float  # trip time (seconds), same as the Trip Viewer's
    lat: float
    lon: float
    kmh: float | None
    clip: int  # index into TripRoute.clips
    into: float  # seconds into that clip


@dataclass
class MapEvent:
    lane: str  # a viewer lane: moment, brake, locked, search, loud, words …
    label: str
    detail: str
    score: float
    lat: float
    lon: float
    route: "TripRoute"
    clip: int
    into: float

    @property
    def when(self) -> datetime:
        return self.route.clips[self.clip].start + timedelta(seconds=self.into)

    @property
    def source(self) -> Path:
        return self.route.clips[self.clip].path


@dataclass(eq=False)
class TripRoute:
    index: int  # trip number, as in Trips & Combine and the viewer
    camera: str
    kind: str  # drive / parking / mixed
    clips: list[Clip]
    offsets: list[float]  # trip time where each clip starts
    durations: list[float]
    points: list[RoutePoint] = field(default_factory=list)
    events: list[MapEvent] = field(default_factory=list)
    distance_km: float = 0.0
    max_kmh: float | None = None
    moving_s: float = 0.0  # seconds above 5 km/h
    gps_clips: int = 0
    dropped: int = 0         # glitch fixes filtered out
    bbox: tuple[float, float, float, float] | None = None  # lat0, lon0, lat1, lon1

    @property
    def start(self) -> datetime:
        return self.clips[0].start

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
    def duration_s(self) -> float:
        return self.offsets[-1] + self.durations[-1] if self.clips else 0.0

    @property
    def locked(self) -> int:
        return sum(c.locked for c in self.clips)

    def point_near_time(self, t: float, tolerance: float = 30.0) -> RoutePoint | None:
        """Fix closest to trip time ``t`` (points are in time order)."""
        i = bisect.bisect_left(self.points, t, key=lambda p: p.t)
        near = [self.points[j] for j in (i - 1, i) if 0 <= j < len(self.points)]
        best = min(near, key=lambda p: abs(p.t - t), default=None)
        return best if best is not None and abs(best.t - t) <= tolerance else None

    def passes_within(self, lat: float, lon: float, radius_m: float) -> bool:
        if self.bbox is None:
            return False
        lat0, lon0, lat1, lon1 = self.bbox
        pad = radius_m / 111_000.0
        if not (lat0 - pad <= lat <= lat1 + pad):
            return False
        return any(haversine_m(lat, lon, p.lat, p.lon) <= radius_m for p in self.points[::2])

    def passes_through(self, lat0: float, lon0: float, lat1: float, lon1: float) -> bool:
        """Any fix inside the box (corners in any order)."""
        la, lb = sorted((lat0, lat1))
        oa, ob = sorted((lon0, lon1))
        return any(la <= p.lat <= lb and oa <= p.lon <= ob for p in self.points)


# ------------------------------------------------------------------ GPS source

class GpsSource(Protocol):
    """Where per-clip GPS comes from. ``get`` returns
    ``{"dur": s, "fix": [[second, lat, lon, kmh|None], ...],
    "brake": [[offset, g, detail, score], ...]}`` with valid fixes only."""

    def get(self, clip: Clip, brake_g: float = 0.35) -> dict: ...

    def save(self) -> None: ...


class CachedGpsReader:
    """Interim GpsSource: reads each clip's embedded GPS once, cached on disk."""

    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path) if path else cache_dir() / "gps_index.json"
        self._lock = threading.Lock()
        self.dirty = False
        self.hits = self.misses = 0
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
            self.clips: dict = doc.get("clips", {}) if doc.get("v") == INDEX_VERSION else {}
        except (OSError, ValueError):
            self.clips = {}

    @staticmethod
    def key(clip: Clip) -> str | None:
        try:
            return f"{clip.path.name.upper()}|{os.stat(clip.path).st_size}"
        except OSError:
            return None

    def cached(self, clip: Clip, brake_g: float = 0.35) -> bool:
        """True if ``get`` will answer from the cache without reading the file."""
        key = self.key(clip)
        with self._lock:
            hit = self.clips.get(key) if key else None
        return hit is not None and hit.get("brake_g") == brake_g

    def get(self, clip: Clip, brake_g: float = 0.35) -> dict:
        from ..viewer.timeline import mp4_duration
        key = self.key(clip)
        with self._lock:
            hit = self.clips.get(key) if key else None
        if hit is not None and hit.get("brake_g") == brake_g:
            with self._lock:
                self.hits += 1
            return hit
        with self._lock:  # get() runs on several threads at once (build_routes)
            self.misses += 1
        try:
            track = gps.read_track(clip.path)
        except (OSError, ValueError, struct.error):
            track = []
        dur = clip.duration or mp4_duration(clip.path) or DEFAULT_CLIP_SECONDS
        fixes = [[f.index, round(f.lat, 6), round(f.lon, 6),
                  None if f.speed_kmh is None else round(f.speed_kmh, 1)]
                 for f in track if f.valid and f.lat is not None and f.lon is not None
                 and not (f.lat == 0 and f.lon == 0)]
        brakes = [[round(e.offset, 1), round(e.extra.get("g", 0.0), 2), e.detail, round(e.score, 2)]
                  for e in braking.detect_braking(track, brake_g)] if fixes else []
        entry = {"dur": round(dur, 3), "fix": fixes, "brake": brakes, "brake_g": brake_g}
        if key:
            with self._lock:
                self.clips[key] = entry
                self.dirty = True
        return entry

    def save(self) -> None:
        if not self.dirty:
            return
        with self._lock:
            body = json.dumps({"v": INDEX_VERSION, "clips": self.clips}, separators=(",", ":"))
            self.dirty = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(body, encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass  # a cache; next run just reads the clips again


class LibraryGpsSource:
    """GpsSource over the footage library; unknown or unindexed clips go to ``fallback``."""

    def __init__(self, library, fallback: GpsSource | None = None):
        self.lib = library
        self.fallback = fallback or CachedGpsReader()
        self._clips: dict | None = None
        self._points: dict | None = None
        self._lock = threading.Lock()  # get() runs on several threads (build_routes)
        self.hits = 0

    @property
    def misses(self) -> int:
        return getattr(self.fallback, "misses", 0)

    def _known(self) -> dict:
        with self._lock:
            if self._clips is None:
                try:
                    self._clips = {c.id: c for c in self.lib.clips()}
                except Exception:  # a broken or locked database must not break the map
                    self._clips = {}
            return self._clips

    def cached(self, clip: Clip, brake_g: float = 0.35) -> bool:
        """True if the library (or the fallback's cache) has this clip's GPS."""
        from ..library import clip_id
        lc = self._known().get(clip_id(clip.path.name))
        if lc is not None and lc.gps_points is not None:
            return True
        cached = getattr(self.fallback, "cached", None)
        return bool(cached and cached(clip, brake_g))

    def get(self, clip: Clip, brake_g: float = 0.35) -> dict:
        from ..library import clip_id
        lc = self._known().get(clip_id(clip.path.name))
        if lc is None or lc.gps_points is None:
            return self.fallback.get(clip, brake_g)
        with self._lock:
            self.hits += 1
            if self._points is None:
                # All GPS in one query: one query per clip took ~0.5 s per 1,000 clips.
                try:
                    self._points = self.lib.gps_many()
                except Exception:
                    self._points = {}
        pts = self._points.get(lc.id, []) if lc.gps_points else []
        dur = lc.duration or clip.duration or DEFAULT_CLIP_SECONDS
        fixes = [[int(round(p.t)), p.lat, p.lon, p.speed_kmh] for p in pts]
        brakes = []
        if fixes:
            # Rebuild a per-second track (gaps = no fix) for the braking detector.
            track = [gps.GpsFix(i, None, False, None, None, None, None)
                     for i in range(fixes[-1][0] + 1)]
            for i, lat, lon, kmh in fixes:
                if 0 <= i < len(track):
                    track[i] = gps.GpsFix(i, None, True, lat, lon, kmh, None)
            brakes = [[round(e.offset, 1), round(e.extra.get("g", 0.0), 2), e.detail,
                       round(e.score, 2)] for e in braking.detect_braking(track, brake_g)]
        return {"dur": dur, "fix": fixes, "brake": brakes, "brake_g": brake_g}

    def save(self) -> None:
        self.fallback.save()


# ------------------------------------------------------------------ building

ProgressFn = Callable[[int, int, str], None]


class ReadEstimate:
    """Time left to read the Map's GPS.

    Clips already in the library or the GPS cache take a millisecond; clips
    whose file has to be read take a large fraction of a second (more on a
    card). Reads mix the two in any order (the trips on screen go first), so
    "time so far / clips done" said 1:20 left when most of what remained was
    cached, or far too little the other way round. This counts both kinds up
    front and times each kind separately: left = slow clips left x time per
    slow clip (recent ones weigh most) + the same for cached ones.

    ``step`` is called from the reading thread and ``seconds_left`` from the
    UI thread; a lock keeps the counts consistent."""

    WINDOW = 40  # recent slow reads the rate is taken from

    def __init__(self):
        self._lock = threading.Lock()
        self.slow_left = self.fast_left = 0
        self.slow_done = self.fast_done = 0
        self._slow_times: list[float] = []
        self._fast_time = 0.0
        self._last: float | None = None

    def plan(self, slow: int, fast: int) -> None:
        with self._lock:
            self.slow_left, self.fast_left = slow, fast
            self._last = time.monotonic()

    def step(self, slow: bool) -> None:
        """One clip's GPS was used. The wall time since the previous one is
        put down to it: with reads running ahead on several threads that is
        the real pace, not one read's own time."""
        now = time.monotonic()
        with self._lock:
            dt = now - self._last if self._last is not None else 0.0
            self._last = now
            if slow:
                self.slow_left = max(0, self.slow_left - 1)
                self.slow_done += 1
                self._slow_times.append(dt)
                if len(self._slow_times) > self.WINDOW:
                    del self._slow_times[0]
            else:
                self.fast_left = max(0, self.fast_left - 1)
                # The first cached read also loads the whole library's GPS
                # in one query: not a per-clip cost.
                if self.fast_done:
                    self._fast_time += dt
                self.fast_done += 1

    def seconds_left(self) -> float | None:
        """None until there is something to go on (a few slow reads)."""
        with self._lock:
            fast = (self._fast_time / max(self.fast_done - 1, 1)) * self.fast_left
            if not self.slow_left:
                return fast
            if len(self._slow_times) < 3:
                return None
            per = sum(self._slow_times) / len(self._slow_times)
            # Counts down between reads, but never below the reads still to come.
            since = time.monotonic() - (self._last or time.monotonic())
            return max(per * self.slow_left - since, per * (self.slow_left - 1)) + fast


def build_routes(
    clips: Iterable[Clip],
    *,
    gap: float = DEFAULT_GAP_SECONDS,
    kinds: Iterable[str] = ("drive", "parking"),
    highlights: Iterable[str | os.PathLike] = (),
    extra_markers: Iterable[dict] = (),
    brake_g: float = braking.HARD_BRAKE_G,
    source: GpsSource | None = None,
    progress: ProgressFn | None = None,
    first: Callable[[Trip], bool] | None = None,
    on_route: Callable[[TripRoute], None] | None = None,
    workers: int | None = None,
    estimate: ReadEstimate | None = None,
) -> list[TripRoute]:
    """One TripRoute per trip and camera (front camera preferred, so each trip
    is drawn once). ``highlights`` are ``highlights.json`` files or folders
    holding them (``<folder>/trips/*/highlights.json`` too).

    ``progress`` may raise (e.g. the GUI's Cancel): what was read so far is
    saved first. The GPS cache is also saved every ``SAVE_EVERY`` clips, so
    quitting halfway through a big card doesn't lose the work.

    ``first(trip)``: trips it returns True for are read before the rest. It is
    asked again before every trip, so a caller can change what it wants while
    the read runs (the Map: the date range and kinds on screen).
    ``on_route(route)``: each trip as soon as its GPS is read (before highlight
    pins are added), so a caller can draw partial results.
    ``workers``: clips read at once (default ``read_workers()``); results are
    used in the same order as a one-at-a-time read, so routes are identical.
    ``estimate``: filled in as clips are read, for a "time left" (``ReadEstimate``)."""
    source = source or CachedGpsReader()
    report = progress or (lambda *_: None)
    videos = filter_clips([c for c in clips if not c.is_photo], kinds=tuple(kinds))
    trips = group_trips(videos, gap=gap)
    total = len(videos)
    routes: list[TripRoute] = []
    by_stem: dict[str, tuple[TripRoute, int]] = {}
    slow: set[int] | None = None
    if estimate is not None:
        todo = [c for t in trips for c in _route_clips(t)]
        cached = getattr(source, "cached", None)
        # Same brake_g as the reads below (source.get's default).
        slow = {id(c) for c in todo if not (cached and cached(c))}
        estimate.plan(len(slow), len(todo) - len(slow))
    reader = _Prefetch(source, read_workers() if workers is None else workers)
    try:
        _read_routes(trips, total, routes, by_stem, reader, brake_g, report, first, on_route,
                     estimate, slow)
    finally:
        reader.close()
        source.save()
    routes.sort(key=lambda r: r.index)
    return _finish_routes(routes, by_stem, highlights, extra_markers)


SAVE_EVERY = 50  # clips read between GPS cache saves


def read_workers() -> int:
    """Clips whose GPS is read at once: BDC_GPS_READERS, else up to 6.
    A clip's GPS is ~60 small reads spread over the file, so the time goes to
    waiting on the card or drive; a few reads in flight hide that wait."""
    from ..parallel import workers
    return workers("BDC_GPS_READERS", 6, cap=8)


def _route_cam(trip) -> str:
    cams = trip.cameras
    return "F" if "F" in cams else cams[0]


def _route_clips(trip) -> list[Clip]:
    return trip.clips_for(_route_cam(trip))


class _Prefetch:
    """Reads the next clips' GPS on a few threads while the current trip is
    built. Which trips come next can change mid-read (``first``), so reads
    are keyed by clip and whatever was read ahead is used when its trip
    comes up. At most ``2 * n`` reads are queued or running."""

    def __init__(self, source, n: int):
        self.source, self.n = source, n
        self._futures: dict[int, object] = {}
        self._pool = None
        if n > 1:
            from concurrent.futures import ThreadPoolExecutor
            self._pool = ThreadPoolExecutor(max_workers=n, thread_name_prefix="bdc-gps")

    def ahead(self, clips: Iterable[Clip]) -> None:
        """Start reading these (in order) until the read-ahead is full."""
        if self._pool is None:
            return
        for c in clips:
            if len(self._futures) >= 2 * self.n:
                return
            if id(c) not in self._futures:
                self._futures[id(c)] = self._pool.submit(self.source.get, c)

    def get(self, clip: Clip) -> dict:
        fut = self._futures.pop(id(clip), None)
        return fut.result() if fut is not None else self.source.get(clip)

    def save(self) -> None:
        self.source.save()

    def close(self) -> None:
        if self._pool is not None:
            # Cancel/finish: drop queued reads, don't wait for running ones
            # (one stuck on a pulled card must not hang the job).
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._futures.clear()


def _upcoming(pending, first, current, limit: int) -> Iterator[Clip]:
    """Clips in the order they'd be read next: this trip's, then wanted
    trips', then the rest (stops looking after ``limit`` clips)."""
    seen = 0
    yield from current
    seen += len(current)
    for want in ((True, False) if first else (None,)):
        for t in pending:
            if seen >= limit:
                return
            if want is None or bool(first(t)) == want:
                cl = _route_clips(t)
                seen += len(cl)
                yield from cl


def _read_routes(trips, total, routes, by_stem, source, brake_g, report, first=None,
                 on_route=None, estimate=None, slow=None) -> None:
    done = 0
    since_save = 0
    pending = list(trips)
    prefetch = isinstance(source, _Prefetch) and source.n > 1
    while pending:
        i = next((k for k, t in enumerate(pending) if first(t)), 0) if first else 0
        trip = pending.pop(i)
        cam = _route_cam(trip)
        tclips = trip.clips_for(cam)
        done += len(trip.clips) - len(tclips)
        route = TripRoute(trip.index, cam, trip.kind, [], [], [])
        offset = 0.0
        for k, c in enumerate(tclips):
            done += 1
            report(done, total, f"Reading GPS: {done:,} / {total:,} clips ({c.path.name})")
            if prefetch:
                source.ahead(_upcoming(pending, first, tclips[k:], 4 * source.n))
            entry = source.get(c)  # its per-clip "brake" is unused: see below
            if estimate is not None:
                estimate.step(id(c) in slow)
            since_save += 1
            if since_save >= SAVE_EVERY:
                since_save = 0
                source.save()
            dur = float(entry.get("dur") or DEFAULT_CLIP_SECONDS)
            if dur < 0.5:
                continue  # broken clip; the viewer skips these too
            ci = len(route.clips)
            route.clips.append(c)
            route.offsets.append(offset)
            route.durations.append(dur)
            by_stem[c.path.stem.upper()] = (route, ci)
            fixes = [f for f in entry.get("fix", []) if f[0] <= dur]
            if fixes:
                route.gps_clips += 1
            for i, lat, lon, kmh in fixes:
                route.points.append(RoutePoint(offset + i, lat, lon, kmh, ci, float(i)))
            offset += dur
        if not route.clips:
            continue
        # Glitches across clip boundaries (and in GPS cached by older
        # versions): one bad fix would draw a line across an ocean.
        route.points, route.dropped = gps.drop_glitches(route.points, lambda p: (p.t, p.lat, p.lon))
        _stats(route)
        # Braking over the whole trip: the same detector and input as the Trip
        # Viewer and Stats, so all three show the same brakes.
        for e in braking.detect_trip_braking([(p.t, p.kmh) for p in route.points], brake_g):
            ci = max(0, bisect.bisect_right(route.offsets, e.offset) - 1)
            g = float(e.extra.get("g", 0.0))
            _pin(route, ci, e.offset - route.offsets[ci], "brake", braking.brake_label(g),
                 e.detail, e.score)
        _pin_locked(route)
        routes.append(route)
        if on_route is not None:
            on_route(route)


def _finish_routes(routes, by_stem, highlights, extra_markers) -> list[TripRoute]:
    for doc in _highlight_docs(highlights):
        for m in doc.get("moments", []):
            _pin_moment(m, by_stem, routes)
    for it in extra_markers:
        _pin_external(it, by_stem, routes)
    for r in routes:
        r.events.sort(key=lambda e: (e.clip, e.into))
    return routes


def _stats(route: TripRoute) -> None:
    pts = route.points
    if not pts:
        return
    lats = [p.lat for p in pts]
    lons = [p.lon for p in pts]
    route.bbox = (min(lats), min(lons), max(lats), max(lons))
    speeds = [p.kmh for p in pts if p.kmh is not None]
    route.max_kmh = max(speeds) if speeds else None
    d = 0.0
    for a, b in zip(pts, pts[1:]):
        dt = b.t - a.t
        if not 0 < dt <= BREAK_S:
            continue
        m = haversine_m(a.lat, a.lon, b.lat, b.lon)
        if m / dt * 3.6 <= MAX_PLAUSIBLE_KMH:
            d += m
        if (a.kmh or 0) > 5:
            route.moving_s += dt
    route.distance_km = d / 1000


def _fix_for(route: TripRoute, ci: int, into: float) -> RoutePoint | None:
    """Nearest fix to that moment, if one is within 30 s (else it can't be placed)."""
    return route.point_near_time(route.offsets[ci] + into, 30.0)


def _pin(route: TripRoute, ci: int, into: float, lane: str, label: str, detail: str,
         score: float) -> MapEvent | None:
    p = _fix_for(route, ci, into)
    if p is None:
        return None
    ev = MapEvent(lane, label, detail, score, p.lat, p.lon, route, ci, into)
    route.events.append(ev)
    return ev


def _pin_locked(route: TripRoute) -> None:
    prev_locked = False
    for ci, c in enumerate(route.clips):
        if c.locked and not prev_locked:
            run = 1
            while ci + run < len(route.clips) and route.clips[ci + run].locked:
                run += 1
            _pin(route, ci, route.durations[ci] / 2, "locked",
                 "locked clip" if run == 1 else f"{run} locked clips",
                 f"{c.path.name}: the camera locked this clip (G-sensor or button)", 2.0)
        prev_locked = c.locked


def _highlight_docs(paths: Iterable[str | os.PathLike]) -> list[dict]:
    files: list[Path] = []
    for p in paths:
        p = Path(p)
        if p.is_file():
            files.append(p)
        elif p.is_dir():
            files += [f for f in [p / "highlights.json"] if f.is_file()]
            files += sorted((p / "trips").glob("*/highlights.json")) if (p / "trips").is_dir() else []
    docs = []
    for f in dict.fromkeys(files):
        try:
            docs.append(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return docs


def _locate(by_stem: dict, routes: list[TripRoute], source: str | None, offset: float,
            when: str | None) -> tuple[TripRoute, int, float] | None:
    if source:
        hit = by_stem.get(Path(str(source)).stem.upper())
        if hit:
            return hit[0], hit[1], float(offset or 0.0)
    if when:
        try:
            t = datetime.fromisoformat(str(when))
        except ValueError:
            return None
        t = t.replace(tzinfo=None)
        for r in routes:
            if r.start - timedelta(seconds=1) <= t <= r.end:
                for ci, c in enumerate(r.clips):
                    into = (t - c.start).total_seconds()
                    if 0 <= into <= r.durations[ci]:
                        return r, ci, into
    return None


def _pin_moment(m: dict, by_stem: dict, routes: list[TripRoute]) -> None:
    events = m.get("events") or []
    for ev in events:
        loc = _locate(by_stem, routes, ev.get("clip"), ev.get("offset", 0.0), ev.get("time"))
        if loc is None:
            continue
        route, ci, into = loc
        key = (ci, round(into))
        if any(e.lane == "moment" and (e.clip, round(e.into)) == key for e in route.events):
            return  # same moment from the card-wide and the per-trip highlights.json
        kinds = "+".join(m.get("kinds", []))
        detail = "; ".join(f"{e.get('kind')}: {e.get('detail')}" for e in events[:4])
        _pin(route, ci, into, "moment", f"score {float(m.get('score', 0)):g} {kinds}".strip(),
             detail, float(m.get("score", 0)))
        return


def _pin_external(it: dict, by_stem: dict, routes: list[TripRoute]) -> None:
    loc = _locate(by_stem, routes, it.get("source"), it.get("offset") or 0.0, it.get("time"))
    if loc is None:
        return
    route, ci, into = loc
    kind = it.get("kind")
    lane = kind if kind in ("moment", "brake", "locked") else "search"
    _pin(route, ci, into, lane, str(it.get("label") or kind or "marker"),
         str(it.get("note") or ""), float(it.get("score") or 0.0))


__all__ = ["CachedGpsReader", "GpsSource", "LibraryGpsSource", "MapEvent", "RoutePoint", "TripRoute", "build_routes"]
