"""Map view: routes from embedded GPS, pins, filters, places, and the Map page."""

import datetime as dt
import json
import os
import struct
import time

import pytest

from betterdashcams.clips import scan_card
from betterdashcams.mapview import MapFilter, Place, build_routes, frequent_stops, haversine_m
from betterdashcams.mapview.geo import from_unit, to_unit
from betterdashcams.mapview.routes import CachedGpsReader


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _nmea(deg: float) -> float:
    d = int(abs(deg))
    return d * 100 + (abs(deg) - d) * 60


def _block(lat, lon, kmh, utc):
    b = bytearray(16384)
    b[0:4] = struct.pack(">I", 16384)
    b[4:12] = b"freeGPS "
    if lat is None:
        return bytes(b)
    b[16:40] = struct.pack("<6I", utc.hour, utc.minute, utc.second, utc.year - 2000, utc.month,
                           utc.day)
    b[40:43] = b"A" + (b"N" if lat >= 0 else b"S") + (b"E" if lon >= 0 else b"W")
    b[44:60] = struct.pack("<4f", _nmea(lat), _nmea(lon), kmh / 1.852, 90.0)
    return bytes(b)


def gps_clip(path, fixes, seconds=60, start_utc=None):
    """MP4-shaped file with mvhd duration and one GPS block per (lat, lon, kmh) or None."""
    start_utc = start_utc or dt.datetime(2026, 12, 4, 18, 0, 0)
    mvhd = _box(b"mvhd", b"\0" * 12 + struct.pack(">II", 1000, int(seconds * 1000)) + b"\0" * 80)
    head = _box(b"ftyp", b"isom\0\0\0\0")
    blocks = b"".join(_block(*(f or (None, None, None)), start_utc + dt.timedelta(seconds=i))
                      for i, f in enumerate(fixes))
    first = len(head) + 8
    entries = b"".join(struct.pack(">II", first + i * 16384, 16384) for i in range(len(fixes)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + _box(b"mdat", blocks) + _box(b"moov", mvhd + _box(b"gps ", b"\0" * 8 + entries)))


HOME = (41.80, -87.70)


def drive(lat0, lon0, dlat, dlon, n=60, kmh=50.0):
    return [(lat0 + dlat * i / n, lon0 + dlon * i / n, kmh) for i in range(n)]


def make_card(root, seconds=60):
    """Three trips: two days out from home and back, one far away a week later."""
    m = root / "DCIM" / "Movie"
    h = HOME
    # Trip 1, Dec 4 08:00: home -> north (2 clips), second clip locked.
    gps_clip(m / "2026_1204_080000_000100F.MP4", drive(h[0], h[1], 0.01, 0, seconds), seconds)
    gps_clip(m / "RO" / "2026_1204_080100_000101F.MP4",
             drive(h[0] + 0.01, h[1], 0.01, 0, seconds), seconds)
    # Trip 2, Dec 4 17:00: back home, with a hard brake (50 -> 0 in 2 s) in clip 1.
    back = drive(h[0] + 0.02, h[1], -0.02, 0, seconds, 72)
    for i in range(30, seconds):
        back[i] = (back[i][0], back[i][1], 0.0 if i >= 32 else 72.0 - 36 * (i - 29))
    gps_clip(m / "2026_1204_170000_000110F.MP4", back, seconds)
    gps_clip(m / "2026_1204_170100_000111F.MP4", [None] * seconds, seconds)  # no fix
    # Trip 3, Dec 11: far away (about 100 km south-west).
    gps_clip(m / "2026_1211_120000_000200F.MP4", drive(41.0, -88.5, 0.0, 0.01, seconds), seconds)
    return root


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    return tmp_path / "cache"


def test_geo_round_trip():
    lat, lon = from_unit(*to_unit(41.8, -87.7))
    assert abs(lat - 41.8) < 1e-9 and abs(lon + 87.7) < 1e-9
    assert abs(haversine_m(41.8, -87.7, 41.81, -87.7) - 1112) < 5


def test_build_routes(tmp_path, cache):
    card = make_card(tmp_path / "card")
    hl = tmp_path / "hl"
    hl.mkdir()
    (hl / "highlights.json").write_text(json.dumps({"moments": [{
        "score": 3.5, "kinds": ["loud", "keyword"], "events": [
            {"kind": "loud", "clip": str(card / "DCIM/Movie/2026_1204_080000_000100F.MP4"),
             "offset": 20.0, "detail": "-3 dB"}]}]}))
    extra = [{"kind": "search", "label": "dog", "time": "2026-12-11T12:00:30"}]
    routes = build_routes(scan_card(card), highlights=[hl], extra_markers=extra)
    assert [r.index for r in routes] == [1, 2, 3]
    r1, r2, r3 = routes
    assert len(r1.clips) == 2 and r1.locked == 1 and r1.gps_clips == 2
    assert r1.offsets == [0.0, 60.0] and len(r1.points) == 120
    assert 2.0 < r1.distance_km < 2.4  # 0.02 deg of latitude ≈ 2.2 km
    assert r2.gps_clips == 1 and len(r2.clips) == 2  # second clip has no fix
    lanes = {r.index: sorted(e.lane for e in r.events) for r in routes}
    assert lanes == {1: ["locked", "moment"], 2: ["brake"], 3: ["search"]}
    moment = next(e for e in r1.events if e.lane == "moment")
    assert moment.clip == 0 and moment.into == 20.0 and moment.label.startswith("score 3.5")
    assert abs(moment.lat - (HOME[0] + 0.01 * 20 / 60)) < 1e-4
    locked = next(e for e in r1.events if e.lane == "locked")
    assert locked.clip == 1 and locked.source.name == "2026_1204_080100_000101F.MP4"
    assert r1.key == ("2026-12-04_080000", "F")
    # Second build comes from the cache.
    src = CachedGpsReader()
    build_routes(scan_card(card), source=src)
    assert src.hits == 5 and src.misses == 0
    assert (cache / "gps_index.json").is_file()


def test_filters_and_places(tmp_path, cache):
    routes = build_routes(scan_card(make_card(tmp_path / "card")))
    home = Place("Home", *HOME, radius_m=300)
    assert [r.index for r in MapFilter(near=home).apply(routes)] == [1, 2]
    assert [r.index for r in MapFilter(since=dt.date(2026, 12, 5)).apply(routes)] == [3]
    assert [r.index for r in MapFilter(until=dt.date(2026, 12, 4)).apply(routes)] == [1, 2]
    area = (40.9, -88.6, 41.1, -88.3)
    assert [r.index for r in MapFilter(area=area).apply(routes)] == [3]
    assert [r.index for r in MapFilter(with_events=True, lanes={"brake"}).apply(routes)] == [2]
    assert MapFilter(kinds={"parking"}).apply(routes) == []
    stops = frequent_stops(routes)
    assert stops[0].count >= 2 and haversine_m(stops[0].lat, stops[0].lon, *HOME) < 300
    assert Place.from_dict(home.to_dict()) == home


def test_routes_from_library(tmp_path, cache):
    """Imported clips come from the library's GPS table (no re-parse); card-only clips
    fall back to reading the file."""
    from betterdashcams.importer import core
    from betterdashcams.mapview.routes import LibraryGpsSource
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    lib = core.Library(lib.root)
    assert lib.get("2026_1204_170000_000110F").gps_points == 60
    late = card / "DCIM/Movie/2026_1212_090000_000300F.MP4"  # not imported yet
    gps_clip(late, drive(41.5, -88.0, 0.005, 0.0))
    clips = [lc.as_clip() for lc in lib.clips()] + [c for c in scan_card(card) if c.path == late]
    src = LibraryGpsSource(lib)
    routes = build_routes(clips, source=src)
    assert [len(r.points) for r in routes] == [120, 60, 60, 60]
    assert src.hits == 5 and src.misses == 1
    assert [e.lane for e in routes[1].events] == ["brake"]  # braking found from library GPS
    assert routes[0].clips[0].path.is_relative_to(lib.root)


# ---------------------------------------------------------------- GUI

QtWidgets = pytest.importorskip("PySide6.QtWidgets")


@pytest.fixture(scope="module")
def app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a.setOrganizationName("betterdashcams-tests")
    a.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    yield a
    QSettings().clear()


def wait(app, cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return cond()


def test_map_page_filters_and_opens_viewer(app, tmp_path, cache, monkeypatch):
    monkeypatch.setenv("BDC_LIBRARY", str(tmp_path / "no-library"))
    monkeypatch.setenv("BDC_GPS_READERS", "1")  # one at a time, so the order is testable
    from PySide6.QtCore import QDate
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.map import MapPage
    from betterdashcams.gui.pages.viewer import ViewerPage
    card = make_card(tmp_path / "card", seconds=60)
    win = MainWindow()
    win.resize(1400, 900)
    page = next(p for p in win.pages if isinstance(p, MapPage))
    viewer = next(p for p in win.pages if isinstance(p, ViewerPage))
    page.tiles_box.setChecked(False)  # no network in tests
    win.ctx.set_card(str(card))
    assert wait(app, lambda: win.ctx.scan is not None)
    win.show_page("Map")
    assert wait(app, lambda: len(page.routes) == 3)
    page.since.setDate(QDate(2000, 1, 1))
    page.until.setDate(QDate(2026, 12, 31))
    assert page.trip_table.rowCount() == 3
    assert page.event_table.rowCount() == 2  # locked + brake (search lane has none here)
    page.until.setDate(QDate(2026, 12, 4))
    assert page.trip_table.rowCount() == 2
    # Name Home, filter by it.
    page.places.append(Place("Home", *HOME, 300))
    page._save_places()
    page.until.setDate(QDate(2026, 12, 31))
    page.near_box.setCurrentIndex(1)
    assert page.trip_table.rowCount() == 2
    assert page.trip_table.item(0, 7).text() == "Home" or page.trip_table.item(0, 8).text() == "Home"
    # Clicking the canvas on the brake pin picks it.
    brake = next(e for e in page.shown_events if e.lane == "brake")
    page.canvas.center_on(brake.lat, brake.lon, 16)
    page.canvas.repaint()
    from PySide6.QtCore import QPointF
    pick = page.canvas.pick_at(QPointF(page.canvas.width() / 2, page.canvas.height() / 2))
    assert pick is not None and pick.event is brake
    # Open it: the viewer loads that trip and seeks to just before the brake.
    page._picked(pick)
    page._open_selected()
    assert win.pages[win.nav.currentRow()] is viewer
    assert wait(app, lambda: viewer.tl is not None and viewer.tl.start is not None
                and viewer.tl.start.hour == 17)
    assert wait(app, lambda: abs(viewer._now() - (brake.into - 3.0)) < 1.5)
    # ... and shows the same brake as the map, at the same trip time and label.
    assert wait(app, lambda: viewer.data.lane_counts()["brake"] == 1), viewer.source_label.text()
    mark = next(m for m in viewer.data.markers if m.lane == "brake")
    assert abs(mark.t - (brake.route.offsets[brake.clip] + brake.into)) < 0.01
    assert mark.label == brake.label and mark.label.startswith("emergency brake")
    win.close()


def test_map_page_shows_gps_reading_progress(app, tmp_path, cache, monkeypatch):
    """While GPS is read, the map says so (count, bar) instead of "No routes"."""
    monkeypatch.setenv("BDC_LIBRARY", str(tmp_path / "no-library"))
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.map import MapPage
    card = make_card(tmp_path / "card", seconds=60)
    win = MainWindow()
    page = next(p for p in win.pages if isinstance(p, MapPage))
    page.tiles_box.setChecked(False)
    win.ctx.set_card(str(card))
    assert wait(app, lambda: win.ctx.scan is not None)
    win.show_page("Map")
    assert page._building and page.canvas.busy is not None
    assert page.canvas.busy[0].startswith("Reading GPS")
    # A count with a known total fills the bar and the summary.
    page._on_progress(3, 12, "Reading GPS: 3 / 12 clips")
    title, detail, frac = page.canvas.busy
    assert detail.startswith("3 / 12 clips") and frac == 0.25
    assert "3 / 12" in page.progress_label.text() and not page.progress_label.isHidden()
    page.canvas.repaint()  # paints the busy card without errors
    assert wait(app, lambda: len(page.routes) == 3)
    assert page.canvas.busy is None and page.progress_label.isHidden()
    win.close()


def test_lane_checkboxes_keep_native_spacing(app):
    """A style sheet on a QCheckBox drops the macOS gap between the box and the
    text before it; lane colours go through the palette instead."""
    from PySide6.QtGui import QColor, QPalette
    from betterdashcams.gui.widgets import colored_checkbox
    cb = colored_checkbox("Hard brake", "#8a0303")
    assert cb.styleSheet() == ""
    assert cb.palette().color(QPalette.WindowText) == QColor("#8a0303")


def test_tile_cache_offline(app, tmp_path):
    from PySide6.QtGui import QColor, QPixmap
    from betterdashcams.gui.tiles import TileCache
    tc = TileCache(folder=tmp_path / "tiles")
    tc.online = False
    assert tc.get(3, 2, 3) is None and not tc._queue  # offline: nothing fetched
    pm = QPixmap(256, 256)
    pm.fill(QColor("red"))
    tc.path_for(3, 2, 3).parent.mkdir(parents=True)
    pm.save(str(tc.path_for(3, 2, 3)))
    assert tc.get(3, 2, 3) is not None and tc.cached(3, 2, 3) is not None
    assert tc.disk_usage()[0] == 1


def test_build_routes_retargets_and_saves_as_it_goes(tmp_path, cache, monkeypatch):
    """Trips the caller wants go first (asked per trip), each is handed over as
    soon as it's read, and a cancel mid-read keeps what was read."""
    import betterdashcams.mapview.routes as routes_mod
    card = make_card(tmp_path / "card")
    clips = scan_card(card)
    want = {"day": dt.date(2026, 12, 11)}
    order = []
    routes = build_routes(clips, first=lambda t: t.start.date() == want["day"],
                          on_route=lambda r: order.append(r.index))
    assert order[0] == 3 and sorted(order) == [1, 2, 3]
    assert [r.index for r in routes] == [1, 2, 3]  # final list in trip order

    # Cancel after the first clip: the cache still has it, saved every N clips.
    monkeypatch.setattr(routes_mod, "SAVE_EVERY", 1)
    (cache / "gps_index.json").unlink()

    class Stop(Exception):
        pass

    def progress(done, total, msg):
        if done > 1:
            raise Stop()

    with pytest.raises(Stop):
        build_routes(clips, progress=progress)
    reader = CachedGpsReader()
    # The clip read plus whatever the parallel read-ahead had finished.
    assert len(reader.clips) >= 1


def test_run_task_jobs_dock(app):
    """In-app reads: quiet when quick, in the Jobs dock when slow, cancellable,
    and one per key (a new one replaces the old)."""
    from betterdashcams.gui.jobs import CANCELLED, DONE, JobManager
    jm = JobManager()
    got = {}
    quick = jm.run_task("Quick", lambda t: 42, lambda r: got.setdefault("quick", r))
    assert wait(app, lambda: "quick" in got) and got["quick"] == 42
    assert quick.state == DONE and quick not in jm.jobs  # never shown

    def slow(task):
        for i in range(1, 1000):
            task.progress(i, 1000, f"step {i}")
            task.partial(i)
            time.sleep(0.01)
        return "finished"

    parts = []
    events = []
    first = jm.run_task("Slow read", slow, lambda r: events.append("done"), key="k",
                        quiet_for=0.05, on_partial=parts.append,
                        on_cancel=lambda: events.append("cancel-1"))
    assert wait(app, lambda: first in jm.jobs and first.total == 1000 and parts)
    assert first.eta is not None or first.done == 0
    second = jm.run_task("Slow read again", slow, None, key="k", quiet_for=0.05,
                         on_cancel=lambda: events.append("cancel-2"))
    assert wait(app, lambda: first.state == CANCELLED)
    assert jm.tasks("k") == [second]
    jm.cancel(second)
    assert wait(app, lambda: second.state == CANCELLED)
    assert events == ["cancel-1", "cancel-2"]
    assert not jm.tasks()


def test_map_draws_trips_while_reading(app, tmp_path, cache, monkeypatch):
    """The read is a global job: trips appear as they're read, and changing the
    filters mid-read retargets it instead of restarting."""
    monkeypatch.setenv("BDC_LIBRARY", str(tmp_path / "no-library"))
    monkeypatch.setenv("BDC_GPS_READERS", "1")  # one at a time, so the order is testable
    from PySide6.QtCore import QDate
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.map import MapPage
    import betterdashcams.mapview.routes as routes_mod
    card = make_card(tmp_path / "card", seconds=60)
    real_get = CachedGpsReader.get
    seen = []

    def slow_get(self, clip, brake_g=0.35):
        seen.append(clip.path.name)
        time.sleep(0.4)
        return real_get(self, clip, brake_g)

    monkeypatch.setattr(routes_mod.CachedGpsReader, "get", slow_get)
    win = MainWindow()
    page = next(p for p in win.pages if isinstance(p, MapPage))
    page.tiles_box.setChecked(False)
    win.ctx.set_card(str(card))
    assert wait(app, lambda: win.ctx.scan is not None)
    page.since.setDate(QDate(2026, 12, 10))  # only the Dec 11 trip on screen
    page.until.setDate(QDate(2026, 12, 31))
    win.show_page("Card")  # an earlier test may have left Map as the saved page
    win.show_page("Map")
    assert page._building
    job = page.ctx.jobs.tasks("map-gps")[0]
    # The trip on screen is read first and drawn before the read finishes.
    assert wait(app, lambda: page.trip_table.rowCount() == 1)
    assert page._building and seen[0].startswith("2026_1211")
    assert wait(app, lambda: job in win.ctx.jobs.jobs)  # in the Jobs dock
    assert wait(app, lambda: not page._building, timeout=30)
    assert page.ctx.jobs.tasks("map-gps") == []
    page.since.setDate(QDate(2000, 1, 1))
    assert page.trip_table.rowCount() == 3
    win.close()


def test_cancel_abandons_a_stuck_read(app):
    """A read stuck on a dead card (a stat that never returns) can't be
    interrupted, so Cancel ends the job at once and ignores the late result."""
    import threading
    from betterdashcams.gui.jobs import CANCELLED, JobManager
    jm = JobManager()
    stuck = threading.Event()
    got = []

    def hung(task):
        stuck.wait(30)  # never reports progress: no chance to see the cancel
        return "late"

    job = jm.run_task("Scan stuck card", hung, got.append, quiet_for=0,
                      on_cancel=lambda: got.append("cancelled"))
    app.processEvents()
    jm.cancel(job)
    assert job.state == CANCELLED and got == ["cancelled"] and not jm.tasks()
    stuck.set()
    time.sleep(0.2)
    app.processEvents()
    assert got == ["cancelled"]  # the late result is dropped


def test_choosing_a_card_never_touches_it_on_the_ui_thread(app, tmp_path, monkeypatch):
    import threading
    from pathlib import Path
    from betterdashcams.gui.context import AppContext
    main = threading.current_thread()
    calls = []
    real = Path.is_dir

    def spy(self):
        if "stuck-card" in str(self):
            calls.append(threading.current_thread() is main)
        return real(self)

    monkeypatch.setattr(Path, "is_dir", spy)
    ctx = AppContext()
    ctx.set_card(str(tmp_path / "stuck-card"))
    assert wait(app, lambda: not ctx.scanning)
    assert calls and not any(calls)


@pytest.mark.parametrize("slow_first", [False, True])
def test_time_left_counts_cached_clips_as_free(tmp_path, slow_first):
    """The Map's "about X left": cached clips cost nothing, so the time left
    is the slow (file) reads still to come times their pace. The old
    "time so far / done" said far too little after a run of cached clips,
    and far too much once only cached clips were left."""
    from betterdashcams.clips import parse_name
    from betterdashcams.mapview.routes import ReadEstimate
    m = tmp_path / "card" / "DCIM" / "Movie"
    m.mkdir(parents=True)
    t0 = dt.datetime(2026, 12, 4, 8, 0)
    clips, slow = [], set()
    for i in range(40):
        p = m / f"{t0 + dt.timedelta(minutes=i):%Y_%m%d_%H%M%S}_{i:06d}F.MP4"
        p.write_bytes(b"\0")
        clips.append(parse_name(p))
        if (i < 20) == slow_first:
            slow.add(p.name)
    PER = 0.04

    class Source:
        def cached(self, clip, brake_g=0.35):
            return clip.path.name not in slow

        def get(self, clip, brake_g=0.35):
            if clip.path.name in slow:
                time.sleep(PER)
            return {"dur": 60.0, "fix": [], "brake": []}

        def save(self):
            pass

    est = ReadEstimate()
    seen = []  # (time, done, estimate)
    build_routes(clips, source=Source(), workers=1, estimate=est,
                 progress=lambda d, n, _m: seen.append((time.monotonic(), d, est.seconds_left())))
    end = time.monotonic()
    assert est.slow_left == 0 and est.fast_left == 0 and est.slow_done == 20
    checked = 0
    for t, done, left in seen:
        actual = end - t
        if left is None:
            continue
        # Reported before this clip's read: up to one read more than the estimate.
        assert abs(left - actual) <= 0.35 * actual + 2 * PER, (done, left, actual)
        checked += 1
    assert checked >= 15
