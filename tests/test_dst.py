"""Daylight saving time on the camera clock.

Whether Jace's camera follows DST is unknown, so both directions must work if
it does: falling back repeats an hour of file names, springing forward skips
one. Either way a drive through the change is one trip, in recording order.
"""
import datetime as dt
import json
import shutil
import subprocess

import pytest

from betterdashcams import synthetic
from betterdashcams.cli import main
from betterdashcams.clips import parse_name, scan_card
from betterdashcams.combine.trips import group_trips
from betterdashcams.synthetic import ClipSpec

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="needs ffmpeg")

SPRING = "2027_0314"   # US DST starts Sunday 14 March 2027, 02:00 -> 03:00
FALL = "2026_1101"     # US DST ends Sunday 1 November 2026, 02:00 -> 01:00


def _c(hhmmss, seq, day=SPRING):
    return parse_name(f"/card/DCIM/Movie/{day}_{hhmmss}_{seq:06d}F.MP4", "/card/DCIM")


def _seqs(trips):
    return [[c.seq for c in t.clips] for t in trips]


def test_spring_forward_is_one_trip():
    clips = [_c("015800", 10), _c("015900", 11), _c("030000", 12), _c("030100", 13)]
    assert _seqs(group_trips(clips)) == [[10, 11, 12, 13]]
    # A photo taken across the change uses a sequence number too.
    clips = [_c("015900", 11), _c("030000", 13)]
    assert _seqs(group_trips(clips)) == [[11, 13]]
    # UK / EU style 01:00 -> 02:00.
    clips = [_c("005900", 20), _c("020000", 21)]
    assert _seqs(group_trips(clips)) == [[20, 21]]


def test_real_hour_long_stop_is_still_two_trips():
    # Same times on a weekday: no clock change happens then.
    assert len(group_trips([_c("015900", 11, "2027_0316"), _c("030000", 12, "2027_0316")])) == 2
    # Sunday, but parking mode recorded in between (counter moved on a lot).
    assert len(group_trips([_c("015900", 11), _c("030000", 40)])) == 2
    # Sunday afternoon: not a clock change.
    assert len(group_trips([_c("135900", 11), _c("150000", 12)])) == 2
    # Clock change plus a real 30 min stop.
    assert len(group_trips([_c("015900", 11), _c("033000", 12)])) == 2


def test_fall_back_end_to_end_order_and_gaps():
    clips = [_c("015800", 10, FALL), _c("015900", 11, FALL), _c("010000", 12, FALL),
             _c("010100", 13, FALL), _c("011000", 14, FALL)]  # 8 min stop -> new trip
    assert _seqs(group_trips(clips)) == [[10, 11, 12, 13], [14]]


def _write(root, specs, offsets):
    """Write clips with a different camera-clock UTC offset per clip (the clock
    changed), GPS carrying on from clip to clip."""
    pos = (41.88, -87.63)
    for spec, off in zip(specs, offsets):
        blocks, pos = synthetic.track_points(spec, pos, 60.0, off)
        synthetic.write_clip(root / spec.rel, spec, blocks, seed=spec.seq)


def _creation_time(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return out.stdout.strip()


@needs_ffmpeg
def test_combine_across_fall_back(tmp_path):
    root = tmp_path / "card"
    s = 6
    cdt, cst = dt.timedelta(hours=-5), dt.timedelta(hours=-6)
    t = dt.datetime(2026, 11, 1, 1, 59, 48)
    specs = [ClipSpec(t, 500, s, speeds=[50.0] * s),
             ClipSpec(t + dt.timedelta(seconds=s), 501, s, speeds=[50.0] * s),
             # 02:00:00 CDT is 01:00:00 CST: the name goes back an hour.
             ClipSpec(dt.datetime(2026, 11, 1, 1, 0, 0), 502, s, speeds=[50.0] * s),
             ClipSpec(dt.datetime(2026, 11, 1, 1, 0, 6), 503, s, speeds=[50.0] * s)]
    _write(root, specs, [cdt, cdt, cst, cst])
    out = tmp_path / "out"
    assert main(["combine", str(root), "-o", str(out)]) == 0
    sidecars = sorted(out.glob("*.json"))
    assert len(sidecars) == 1, [p.name for p in out.iterdir()]
    meta = json.loads(sidecars[0].read_text())
    assert [c["seq"] for c in meta["clips"]] == [500, 501, 502, 503]
    offsets = [c["offset"] for c in meta["clips"]]
    assert offsets == sorted(offsets)
    assert meta["trip"] == "2026-11-01_015948"
    # Recording date is real UTC from GPS, not the repeated local hour.
    assert meta["utc_offset_hours"] == -5
    assert _creation_time(sidecars[0].with_suffix(".mp4")).startswith("2026-11-01T06:59:48")
    # GPX times keep going forward through the change.
    gpx = sidecars[0].with_suffix(".gpx").read_text()
    times = [line.split("<time>")[1][:19] for line in gpx.splitlines() if "<time>" in line]
    assert times == sorted(times) and len(times) == 4 * s


@needs_ffmpeg
def test_combine_across_spring_forward(tmp_path):
    root = tmp_path / "card"
    s = 6
    cst, cdt = dt.timedelta(hours=-6), dt.timedelta(hours=-5)
    t = dt.datetime(2027, 3, 14, 1, 59, 48)
    specs = [ClipSpec(t, 600, s, speeds=[50.0] * s),
             ClipSpec(t + dt.timedelta(seconds=s), 601, s, speeds=[50.0] * s),
             ClipSpec(dt.datetime(2027, 3, 14, 3, 0, 0), 602, s, speeds=[50.0] * s)]
    _write(root, specs, [cst, cst, cdt])
    assert _seqs(group_trips(scan_card(root))) == [[600, 601, 602]]
    out = tmp_path / "out"
    assert main(["combine", str(root), "-o", str(out)]) == 0
    sidecars = list(out.glob("*.json"))
    assert len(sidecars) == 1
    assert [c["seq"] for c in json.loads(sidecars[0].read_text())["clips"]] == [600, 601, 602]
