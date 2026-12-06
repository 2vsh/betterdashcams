"""Damaged and odd clips: what a power cut, a full card or a firmware quirk
leaves behind. Nothing here may crash, hang or invent GPS positions.

The real camera writes ``moov`` (and the ``gps `` index in it) last, so a clip
cut off by a power loss has video data but no index. Other cases are odd box
sizes and blocks with garbage numbers that still claim a fix.
"""
import datetime as dt
import json
import math
import shutil
import struct

import pytest

from betterdashcams import synthetic
from betterdashcams.clips import scan_card
from betterdashcams.combine.trips import group_trips
from betterdashcams.highlights import gps
from betterdashcams.importer import core
from betterdashcams.synthetic import ClipSpec, gps_block

UTC = dt.datetime(2026, 12, 4, 22, 54, 0)

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="needs ffmpeg")


def _box(kind, body):
    return struct.pack(">I", 8 + len(body)) + kind + body


def _gps_file(path, blocks, *, gps_entries=None, extra_top=b""):
    """MP4-shaped file: ftyp, mdat with ``blocks``, moov with a ``gps `` index."""
    head = _box(b"ftyp", b"isom\0\0\0\0") + extra_top
    first = len(head) + 8
    if gps_entries is None:
        gps_entries = [(first + i * 16384, 16384) for i in range(len(blocks))]
    entries = b"".join(struct.pack(">II", o, n) for o, n in gps_entries)
    path.write_bytes(head + _box(b"mdat", b"".join(blocks))
                     + _box(b"moov", _box(b"gps ", b"\0" * 8 + entries)))
    return path


def _fix(i, lat=34.92, lon=-87.64, kmh=50.0):
    return gps_block(UTC + dt.timedelta(seconds=i), lat + i * 0.0001, lon, kmh, 90.0)


# ---------------------------------------------------------------- block level

def test_garbage_numbers_in_a_fix_block():
    b = bytearray(_fix(0))
    b[48:52] = struct.pack("<f", float("nan"))  # longitude NaN
    assert not gps.parse_block(0, bytes(b)).valid
    b = bytearray(_fix(0))
    b[44:48] = struct.pack("<f", float("inf"))
    assert not gps.parse_block(0, bytes(b)).valid
    b = bytearray(_fix(0))
    b[44:48] = struct.pack("<f", 9500.0)  # 95 degrees north
    assert not gps.parse_block(0, bytes(b)).valid
    b = bytearray(_fix(0))
    b[44:48] = struct.pack("<f", -3455.0)
    assert not gps.parse_block(0, bytes(b)).valid

    # A good position with nonsense speed / bearing keeps the position only.
    b = bytearray(_fix(0))
    b[52:60] = struct.pack("<2f", float("nan"), float("inf"))
    f = gps.parse_block(0, bytes(b))
    assert f.valid and f.speed_kmh == 0.0 and f.bearing == 0.0
    b = bytearray(_fix(0))
    b[52:56] = struct.pack("<f", -12.0)
    assert gps.parse_block(0, bytes(b)).speed_kmh == 0.0

    # Impossible date (month 13): position kept, time dropped.
    b = bytearray(_fix(0))
    b[16:40] = struct.pack("<6I", 22, 54, 0, 26, 13, 40)
    f = gps.parse_block(0, bytes(b))
    assert f.valid and f.utc is None and f.lat == pytest.approx(34.92, abs=1e-4)


def test_short_or_foreign_blocks_are_no_fix():
    assert not gps.parse_block(0, b"").valid
    assert not gps.parse_block(0, _fix(0)[:40]).valid  # cut mid-block
    b = bytearray(_fix(0))
    b[4:12] = b"freeXXX "
    assert not gps.parse_block(0, bytes(b)).valid


def test_southern_and_western_hemispheres():
    f = gps.parse_block(0, gps_block(UTC, -33.8688, 151.2093, 36.0))   # Sydney
    assert f.lat == pytest.approx(-33.8688, abs=1e-4) and f.lon == pytest.approx(151.2093, abs=1e-4)
    f = gps.parse_block(0, gps_block(UTC, -22.9068, -43.1729, 36.0))   # Rio
    assert f.lat < 0 and f.lon < 0
    assert f.speed_kmh == pytest.approx(36.0, abs=0.01)


# ---------------------------------------------------------------- file level

def test_index_pointing_past_end_of_file(tmp_path):
    """The gps index lists more blocks than were written (card full / power cut)."""
    p = tmp_path / "x.MP4"
    blocks = [_fix(i) for i in range(5)]
    head_len = 16 + 8
    entries = [(head_len + i * 16384, 16384) for i in range(5)]
    entries += [(head_len + 5 * 16384 + 10 ** 9, 16384), (0, 16384), (head_len, 0)]
    _gps_file(p, blocks, gps_entries=entries)
    track = gps.read_track(p)
    assert len(track) == 8
    assert [f.valid for f in track] == [True] * 5 + [False] * 3


def test_file_cut_off_before_moov_keeps_the_blocks_that_were_written(tmp_path):
    """No ``gps `` index (moov never written): the fallback reader recovers the
    whole blocks that made it to the card, and nothing past the cut."""
    p = _gps_file(tmp_path / "x.MP4", [_fix(i) for i in range(5)])
    data = p.read_bytes()
    p.write_bytes(data[: len(data) // 2])  # power cut: moov never written
    track = gps.read_track(p)
    assert 2 <= len(track) <= 3
    assert all(f.valid for f in track)
    assert [f.utc.second for f in track] == list(range(len(track)))
    p.write_bytes(b"")
    assert gps.read_track(p) == []


def test_odd_box_sizes_do_not_hang(tmp_path):
    # A box claiming a size smaller than its header must stop the walk, not loop.
    p = tmp_path / "bad.MP4"
    p.write_bytes(_box(b"ftyp", b"isom\0\0\0\0") + struct.pack(">I4s", 4, b"free") + b"\0" * 64)
    assert gps.read_track(p) == []
    # size 0 = "to end of file": the walk ends there.
    p.write_bytes(_box(b"ftyp", b"isom\0\0\0\0") + struct.pack(">I4s", 0, b"mdat") + b"\0" * 64)
    assert gps.read_track(p) == []
    # 64-bit box size before moov is followed correctly.
    big = struct.pack(">I4sQ", 1, b"free", 16 + 32) + b"\0" * 32
    p = _gps_file(tmp_path / "big.MP4", [_fix(i) for i in range(3)], extra_top=big)
    assert [f.valid for f in gps.read_track(p)] == [True] * 3


def test_camera_utc_offset_skips_nonsense():
    start = dt.datetime(2026, 12, 4, 16, 54, 0)  # camera clock, UTC-6
    bad_zone = gps.GpsFix(0, dt.datetime(2026, 12, 1, 0, 0, tzinfo=dt.timezone.utc),
                          True, 34.9, -87.6, 50.0, 0.0)  # 3+ days off
    minutes_off = gps.GpsFix(1, dt.datetime(2026, 12, 4, 22, 47, 1, tzinfo=dt.timezone.utc),
                             True, 34.9, -87.6, 50.0, 0.0)  # clock 7 min off a zone
    good = gps.GpsFix(2, dt.datetime(2026, 12, 4, 22, 54, 2, tzinfo=dt.timezone.utc),
                      True, 34.9, -87.6, 50.0, 0.0)
    assert gps.camera_utc_offset([bad_zone, minutes_off], start) is None
    assert gps.camera_utc_offset([bad_zone, minutes_off, good], start) == dt.timedelta(hours=-6)


def test_saved_rows_with_junk_survive():
    rows = {"blocks": 3, "fixes": [[0, "not a time", 34.9, -87.6, 50, 0],
                                   [2, None, 34.9001, -87.6, None, None]]}
    track = gps.track_from_rows(rows)
    assert len(track) == 3 and track[0].valid and track[0].utc is None
    assert not track[1].valid and track[2].valid


# ---------------------------------------------------------------- whole features

@pytest.fixture(scope="module")
def cut_card(tmp_path_factory):
    """A trip whose last clip was cut off by a power loss (no moov)."""
    root = tmp_path_factory.mktemp("cut") / "card"
    t = dt.datetime(2026, 12, 4, 16, 54)
    specs = [ClipSpec(t, 300, 6, speeds=[40.0] * 6),
             ClipSpec(t + dt.timedelta(seconds=6), 301, 6, speeds=[45.0] * 6),
             ClipSpec(t + dt.timedelta(seconds=12), 302, 6, speeds=[50.0] * 6)]
    card = synthetic.write_card(root, specs, junk=False)
    # The camera writes moov last: cut inside mdat, before moov and the GPS.
    last = card.path(specs[-1])
    data = last.read_bytes()
    moov = next(off for kind, off, _ in synthetic._top_boxes(data) if kind == b"moov")
    last.write_bytes(data[: int(moov * 0.6)])
    return card


@needs_ffmpeg
def test_combine_skips_a_power_cut_clip(cut_card, tmp_path):
    from betterdashcams.cli import main
    out = tmp_path / "out"
    assert main(["combine", str(cut_card.root), "-o", str(out)]) == 0
    sidecars = list(out.glob("*.json"))
    assert len(sidecars) == 1
    meta = json.loads(sidecars[0].read_text())
    assert [c["seq"] for c in meta["clips"]] == [300, 301]
    assert len(meta["skipped"]) == 1 and "000302" in meta["skipped"][0]["file"]
    assert all("gps" in c for c in meta["clips"])


@needs_ffmpeg
def test_import_keeps_a_power_cut_clip(cut_card, tmp_path):
    """The cut clip is still footage: import copies it, indexes what it can,
    and the card is only "safe to wipe" once it's in the library too."""
    lib = core.Library(tmp_path / "lib")
    res = core.run_import(core.plan_import(cut_card.root, lib, reserve_gb=0), log=lambda s: None)
    assert res.ok and res.copied == 3
    lib = core.Library(lib.root)
    cut = lib.get(core.clip_id("2026_1204_165412_000302F.MP4"))
    assert cut is not None and cut.gps_points == 0
    good = lib.get(core.clip_id("2026_1204_165400_000300F.MP4"))
    assert good.gps_points == 6
    assert core.check_card(cut_card.root, lib, log=lambda s: None).safe


def test_trip_grouping_with_a_cut_clip(cut_card):
    trips = group_trips(scan_card(cut_card.root))
    assert len(trips) == 1 and len(trips[0].clips) == 3


@needs_ffmpeg
def test_combine_and_import_with_awkward_folder_names(tmp_path):
    """Spaces, an apostrophe and non-ASCII in every path (Windows user folders
    and drive labels look like this)."""
    from betterdashcams.cli import main
    base = tmp_path / "Jace's Drive (2) – Été"
    t = dt.datetime(2026, 12, 4, 16, 54)
    specs = [ClipSpec(t, 400, 4, speeds=[30.0] * 4),
             ClipSpec(t + dt.timedelta(seconds=4), 401, 4, speeds=[30.0] * 4)]
    card = synthetic.write_card(base / "SD card", specs, junk=False)
    out = base / "Combined videos"
    assert main(["combine", str(card.root), "-o", str(out)]) == 0
    meta = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    assert [c["seq"] for c in meta["clips"]] == [400, 401]
    assert meta["duration"] == pytest.approx(8.0, abs=0.5)
    lib = core.Library(base / "Library ö")
    res = core.run_import(core.plan_import(card.root, lib, reserve_gb=0), log=lambda s: None)
    assert res.ok and res.copied == 2
    assert core.check_card(card.root, core.Library(lib.root), log=lambda s: None).safe
