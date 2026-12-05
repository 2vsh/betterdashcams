"""Driving stats: GPS glitch filtering, per-trip numbers, grouping, CLI and the Stats page."""

import json
import math
import os
import time
from datetime import datetime, timedelta

import pytest

from betterdashcams import cli
from betterdashcams.library import Library
from betterdashcams.stats import core


def add_clip(lib, name, start, *, kind="drive", locked=False, duration=60.0, fixes=()):
    """Put one clip and its GPS fixes [(t, lat, lon, kmh)] straight into the library."""
    cid = name.split(".")[0].upper()
    folder = "Movie/RO" if locked else "Movie/Parking" if kind == "parking" else "Movie"
    with lib.db() as con:
        con.execute(
            "INSERT INTO clips (id,name,rel,size,hash,start,seq,camera,kind,locked,duration,"
            "gps_points,imported) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, name, f"DCIM/{folder}/{name}", 1, "h", start.isoformat(), int(cid[-6:-1].strip("P") or 0),
             cid[-1], kind, int(locked), duration, len(fixes), "now"))
        con.executemany("INSERT INTO gps VALUES (?,?,?,?,?,?,?)",
                        [(cid, t, None, lat, lon, kmh, 90.0) for t, lat, lon, kmh in fixes])
    return cid


def east(t0, n, lat, lon0, kmh, start_lon_t=0):
    """n fixes 1 s apart heading east at kmh."""
    m_per_deg = 111_320 * math.cos(math.radians(lat))
    out = []
    for i in range(n):
        lon = lon0 + (kmh / 3.6) * (i + start_lon_t) / m_per_deg
        out.append((float(t0 + i), lat, lon, kmh))
    return out


def name(start, seq, cam="F", parking=False):
    return f"{start:%Y_%m%d_%H%M%S}_{seq:06d}{'P' if parking else ''}{cam}.MP4"


@pytest.fixture
def lib(tmp_path):
    lib = Library(tmp_path / "lib")
    # Trip 1, Dec 4: two front clips at 72 km/h (1.2 km each), rear clip too (must not double count).
    s = datetime(2026, 12, 4, 8, 0, 0)
    a = east(0, 60, 41.5, -88.0, 72.0)
    b = east(0, 60, 41.5, a[-1][2] + (72 / 3.6) / (111_320 * math.cos(math.radians(41.5))), 72.0)
    add_clip(lib, name(s, 100), s, fixes=a)
    add_clip(lib, name(s + timedelta(seconds=60), 101), s + timedelta(seconds=60), fixes=b, locked=True)
    add_clip(lib, name(s, 100, "R"), s, fixes=a)
    add_clip(lib, name(s + timedelta(seconds=60), 101, "R"), s + timedelta(seconds=60), fixes=b, locked=True)
    # Trip 2, same day evening: 60 s at 50 km/h then a hard stop (50 -> 0 in 3 s), with glitches.
    s2 = datetime(2026, 12, 4, 18, 0, 0)
    fx = east(0, 40, 41.6, -88.1, 50.0)
    last = fx[-1]
    fx += [(40.0, 41.6, last[2] + 0.00008, 30.0), (41.0, 41.6, last[2] + 0.00012, 12.0),
           (42.0, 41.6, last[2] + 0.00013, 0.0)]
    fx += [(float(t), 41.6, last[2] + 0.00013 + (t % 2) * 0.00001, 0.0) for t in range(43, 60)]
    fx[10] = (10.0, 0.0, 0.0, 50.0)                                     # (0, 0) fix
    fx[20] = (20.0, 41.9, fx[20][2], 50.0)                              # 33 km spike
    fx[25] = (25.0, fx[25][1], fx[25][2], 380.0)                        # speed blip
    add_clip(lib, name(s2, 200), s2, fixes=fx)
    # Dec 6: one 2-minute trip at 100 km/h with a 30 s tunnel gap; parking clip that must not count.
    s3 = datetime(2026, 12, 6, 12, 0, 0)
    t = east(0, 120, 41.7, -88.2, 100.0)
    add_clip(lib, name(s3, 300), s3, duration=120.0, fixes=t[:40] + t[70:])
    add_clip(lib, name(s3 + timedelta(hours=2), 301, parking=True), s3 + timedelta(hours=2),
             kind="parking", fixes=east(0, 60, 41.7, -88.2, 90.0))
    return lib


def test_clean_fixes_drops_glitches():
    fx = [core.Fix(float(i), 41.5, -88.0 + i * 0.0002, 60.0, 0, float(i)) for i in range(10)]
    fx[3] = core.Fix(3.0, 42.5, -88.0, 60.0, 0, 3.0)      # spike
    fx[6] = core.Fix(6.0, 0.0, 0.0, 60.0, 0, 6.0)         # null island
    fx[8].kmh = 999.0
    kept, dropped = core.clean_fixes(fx)
    assert dropped == 2 and [f.t for f in kept] == [0, 1, 2, 4, 5, 7, 8, 9]
    assert kept[-2].kmh is None
    # A permanent jump after a long gap (new segment) is kept.
    far = [core.Fix(0.0, 41.5, -88.0, 0.0, 0, 0.0), core.Fix(600.0, 42.0, -88.0, 0.0, 0, 600.0)]
    assert len(core.clean_fixes(far)[0]) == 2


def test_relocation_is_not_distance():
    """A receiver that settles somewhere else (more than 3 fixes in a row) is
    followed, but the jump itself is not driven distance."""
    fx = [(float(i), 41.5, -88.0 + i * 0.0002, 60.0) for i in range(10)]
    fx += [(float(i), 41.6, -88.0 + i * 0.0002, 60.0) for i in range(10, 20)]
    t = core.trip_stats(1, "F", [_FakeClip()], {"X": fx})
    assert t.distance_km == pytest.approx(15 * 0.0002 * 83_400 / 1000, rel=0.05)  # 3 fixes lost settling
    assert t.moving_s == pytest.approx(15)


class _FakeClip:
    id, duration, locked, gps_points, start = "X", 60.0, False, 20, datetime(2026, 12, 1, 9)


def test_trip_stats(lib):
    trips = core.compute_trips(lib)
    assert [t.camera for t in trips] == ["F", "F", "F"]  # rear clips not double counted
    t1, t2, t3 = trips
    assert t1.distance_km == pytest.approx(2.4, abs=0.05)
    assert t1.duration_s == 120 and t1.moving_s == pytest.approx(119, abs=1)
    assert t1.top_kmh == pytest.approx(72) and t1.avg_kmh == pytest.approx(72, abs=1)
    assert t1.locked_clips == 1 and t1.hard_brakes == 0

    assert t2.dropped == 2                     # (0,0) and the 33 km spike
    assert t2.top_kmh == pytest.approx(50)     # the 380 km/h blip is gone
    assert t2.distance_km == pytest.approx(40 * 50 / 3.6 / 1000, abs=0.08)  # no spike km, no drift
    assert t2.hard_brakes == 1 and t2.brakes[0].g > 0.35
    assert t2.moving_s < 50

    assert t3.bridged_s == pytest.approx(31)   # tunnel bridged
    assert t3.distance_km == pytest.approx(119 * 100 / 3.6 / 1000, abs=0.05)
    assert t3.gps_coverage == pytest.approx(90 / 120, abs=0.01)
    assert sum(t3.speed_hist) == pytest.approx(t3.moving_s)
    assert t3.hour_s[12] == pytest.approx(t3.moving_s)


def test_grouping(lib):
    trips = core.compute_trips(lib)
    days = core.group(trips, "day")
    assert [p.key for p in days] == ["2026-12-04", "2026-12-05", "2026-12-06"]
    assert [len(p.trips) for p in days] == [2, 0, 1]
    assert days[0].hard_brakes == 1 and days[0].locked_clips == 1
    assert days[0].top_kmh == pytest.approx(72)
    weeks = core.group(trips, "week")
    assert [p.key for p in weeks] == ["2026-W49"] and weeks[0].start.isoformat() == "2026-11-30"
    assert [p.key for p in core.group(trips, "month")] == ["2026-12"]
    assert len(core.group(trips, "trip")) == 3
    tot = core.total(trips)
    assert tot.days == 2 and tot.top_trip is trips[2]
    assert len(core.compute_trips(lib, since=datetime(2026, 12, 5))) == 1


def test_cli(lib, capsys):
    assert cli.main(["stats", "-l", str(lib.root)]) == 0
    out = capsys.readouterr().out
    assert "2026-12-04 Fri" in out and "Top speed: 100 km/h" in out and "Hard brakes: 1" in out
    assert cli.main(["stats", "-l", str(lib.root), "--by", "week", "--json", "--mph"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["units"]["speed"] == "mph" and doc["periods"][0]["period"] == "2026-W49"
    assert doc["total"]["top_mph"] == pytest.approx(62.1, abs=0.1)
    assert [len(t["brakes"]) for t in doc["trips"]] == [0, 1, 0]
    assert cli.main(["stats", "-l", str(lib.root), "--csv", "--until", "2026-12-04"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2 and lines[1].startswith("2026-12-04,")
    assert cli.main(["stats", "-l", str(lib.root / "nope")]) == 2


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
    while time.time() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_stats_page(app, lib, monkeypatch, tmp_path):
    monkeypatch.setenv("BDC_LIBRARY", str(lib.root))
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    from betterdashcams.gui.app import MainWindow
    w = MainWindow()
    page = next(p for p in w.pages if p.title == "Stats")
    page.range_box.setCurrentText("All time")
    w.show_page("Stats")
    page.on_shown()
    assert wait(app, lambda: page.trips is not None)
    assert len(page.trips) == 3
    assert page.period_table.rowCount() == 3 and page.trip_table.rowCount() == 3
    assert "100 km/h" in page.summary_text()
    page.by_box.setCurrentText("Week")
    assert page.period_table.rowCount() == 1
    page.units_box.setCurrentText("mi / mph")
    assert "62 mph" in page.summary_text()
    page.select_period(0)
    assert page.trip_table.rowCount() == 3
    opened = []
    page.ctx.open_in_viewer = lambda req: opened.append(req)
    page._open_trip(page.trips[1])
    assert opened and opened[0]["key"] == page.trips[1].key
    # Charts paint without errors.
    for c in page.charts:
        c.resize(400, 200)
        c.grab()
    w.close()
