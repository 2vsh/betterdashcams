"""GPS glitch filtering. Real case (Feb 2026 clip): one second mid-drive held a
block flagged as a fix but with lat cut to 3944.0, lon 0.0 and speed 0. The map
drew a line from the route to the prime meridian."""
import datetime as dt
import struct

from betterdashcams.clips import scan_card
from betterdashcams.highlights import gps
from betterdashcams.mapview import build_routes
from betterdashcams.synthetic import gps_block
from betterdashcams.library import Library

import pytest

UTC = dt.datetime(2026, 2, 19, 17, 58, 14)


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    return tmp_path / "cache"


def _box(kind, body):
    return struct.pack(">I", 8 + len(body)) + kind + body


def gps_clip(path, fixes, seconds=60, start_utc=UTC):
    """MP4-shaped file: mvhd duration + one GPS block per (lat, lon, kmh) or None."""
    mvhd = _box(b"mvhd", b"\0" * 12 + struct.pack(">II", 1000, int(seconds * 1000)) + b"\0" * 80)
    head = _box(b"ftyp", b"isom\0\0\0\0")
    blocks = b"".join(gps_block(start_utc + dt.timedelta(seconds=i), *f) if f
                      else gps_block(None) for i, f in enumerate(fixes))
    first = len(head) + 8
    entries = b"".join(struct.pack(">II", first + i * 16384, 16384) for i in range(len(fixes)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + _box(b"mdat", blocks) + _box(b"moov", mvhd + _box(b"gps ", b"\0" * 8 + entries)))


def _corrupt_block(utc):
    """Shaped like the bad block from the real clip (made-up position): 'ANW', lat 3944.0, lon 0.0, speed 0."""
    b = bytearray(gps_block(utc, 39.74, -104.99, 90.0))
    b[44:60] = struct.pack("<4f", 3944.0, 0.0, 0.0, 0.0)
    return bytes(b)


def test_corrupt_block_is_no_fix():
    assert gps.parse_block(0, gps_block(UTC, 39.74, -104.99, 90.0)).valid
    assert not gps.parse_block(4, _corrupt_block(UTC)).valid
    b = bytearray(gps_block(UTC, 39.74, -104.99, 90.0))
    b[44:48] = struct.pack("<f", 3475.0)  # 75 minutes: not NMEA
    assert not gps.parse_block(0, bytes(b)).valid
    b = bytearray(gps_block(UTC, 39.74, -104.99, 90.0))
    b[42:43] = b"\0"  # no hemisphere
    assert not gps.parse_block(0, bytes(b)).valid


def _pts(n=30, lat=39.74, lon=-104.99, step=0.0003):
    return [(float(i), lat + i * step, lon) for i in range(n)]  # ~33 m/s


def test_drop_glitches_single_far_fix():
    pts = _pts()
    pts[4] = (4.0, 39.7333, -0.0)
    kept, dropped = gps.drop_glitches(pts, lambda p: p)
    assert dropped == 1 and 4.0 not in [p[0] for p in kept]


def test_drop_glitches_bad_first_and_last_fix():
    pts = _pts()
    pts[0] = (0.0, 35.0, -10.0)
    pts[-1] = (29.0, 35.0, -10.0)
    kept, dropped = gps.drop_glitches(pts, lambda p: p)
    assert dropped == 2 and [p[0] for p in kept] == [float(i) for i in range(1, 29)]


def test_drop_glitches_short_bad_run_and_bad_values():
    pts = _pts()
    for i in (10, 11):
        pts[i] = (float(i), 48.0, 2.0)
    pts[20] = (20.0, 0.0, 0.0)
    pts[21] = (21.0, 95.0, -87.0)
    kept, dropped = gps.drop_glitches(pts, lambda p: p)
    assert dropped == 4 and all(abs(p[2] + 104.99) < 1e-9 for p in kept)


def test_drop_glitches_keeps_real_track():
    pts = _pts(120)
    pts = pts[:50] + pts[70:]  # tunnel: 20 s without a fix
    assert gps.drop_glitches(pts, lambda p: p) == (pts, 0)
    # New segment after a long gap far away is real (e.g. parked, ferry).
    far = [(0.0, 41.5, -88.0), (600.0, 42.0, -88.0)]
    assert gps.drop_glitches(far, lambda p: p)[1] == 0


def _clip_with_glitch(path):
    fixes = [(39.7400 + i * 0.00015, -104.9900, 60.0) for i in range(60)]
    gps_clip(path, fixes, 60, start_utc=UTC)
    data = bytearray(path.read_bytes())
    # Overwrite block 4 in place with the corrupt one (blocks follow ftyp + mdat header).
    first = data.index(b"freeGPS ") - 4
    off = first + 4 * 16384
    data[off:off + 16384] = _corrupt_block(UTC + dt.timedelta(seconds=4))
    path.write_bytes(bytes(data))


def test_read_track_drops_corrupt_block(tmp_path):
    p = tmp_path / "DCIM" / "Movie" / "2026_0219_115812_000190F.MP4"
    _clip_with_glitch(p)
    track = gps.read_track(p)
    assert len(track) == 60 and not track[4].valid and sum(f.valid for f in track) == 59


def test_map_route_has_no_ocean_line(tmp_path, cache):
    card = tmp_path / "card"
    _clip_with_glitch(card / "DCIM" / "Movie" / "2026_0219_115812_000190F.MP4")
    (r,) = build_routes(scan_card(card))
    lat0, lon0, lat1, lon1 = r.bbox
    assert lon1 - lon0 < 0.01 and lat1 - lat0 < 0.02
    assert r.distance_km < 1.5


def test_map_route_filters_old_cached_glitch(tmp_path, cache):
    """GPS cached or imported before the filter existed still holds the bad fix."""
    class Src:
        hits = misses = 0

        def get(self, clip, brake_g=0.35):
            fix = [[i, 39.74 + i * 0.00015, -104.99, 60.0] for i in range(60)]
            fix[4] = [4, 39.733333, -0.0, 0.0]
            return {"dur": 60.0, "fix": fix, "brake": []}

        def save(self):
            pass
    card = tmp_path / "card"
    gps_clip(card / "DCIM" / "Movie" / "2026_0219_115812_000190F.MP4", [None] * 60, 60)
    (r,) = build_routes(scan_card(card), source=Src())
    assert r.dropped == 1 and r.bbox[1] < -87.6 and r.bbox[3] < -87.6


def test_library_reads_drop_glitches(tmp_path):
    from betterdashcams.clips import parse_name
    lib = Library(tmp_path / "lib")
    name = "2026_0219_115812_000190F.MP4"
    cid = lib.record(parse_name(lib.dcim / "Movie" / name, lib.dcim), f"DCIM/Movie/{name}", 10, "h")
    pts = [(cid, float(t), None, 39.74 + t * 0.00015, -104.99, 60.0, 0.0) for t in range(20)]
    pts[4] = (cid, 4.0, None, 39.733333, -0.0, 0.0, 0.0)
    with lib.db() as con:
        con.executemany("INSERT INTO gps VALUES (?,?,?,?,?,?,?)", pts)
        con.execute("UPDATE clips SET gps_points=? WHERE id=?", (len(pts), cid))
    for got in (lib.gps(cid), lib.track(), next(iter(lib.gps_many().values()))):
        assert len(got) == 19 and all(p.lon < -87 for p in got)
