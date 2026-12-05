from datetime import datetime
from pathlib import Path

from betterdashcams.clips import filter_clips, parse_name, scan_card, sort_recording_order
from betterdashcams.combine.trips import group_trips


def touch(p: Path):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"")


def test_parse_name():
    c = parse_name("/card/DCIM/Movie/RO/2026_1204_165445_034264F.MP4", "/card/DCIM")
    assert c.start == datetime(2026, 12, 4, 16, 54, 45)
    assert c.seq == 34264 and c.camera == "F" and not c.parking and c.locked
    p = parse_name("2026_1204_175347_034275PF.MP4")
    assert p.parking and p.kind == "parking"
    assert parse_name("._2026_1204_175347_034275PF.MP4") is None
    assert parse_name("FILE0000.CHK") is None
    assert parse_name("2026_1204_151210_034161F.JPG").is_photo


def make_card(root: Path):
    movie = root / "DCIM" / "Movie"
    names = [
        movie / "2026_1204_100000_000001F.MP4",
        movie / "2026_1204_100000_000001R.MP4",
        movie / "RO" / "2026_1204_100100_000002F.MP4",  # locked, pulled out of loop
        movie / "2026_1204_100200_000003F.MP4",
        movie / "._2026_1204_100200_000003F.MP4",
        movie / "Parking" / "2026_1204_120000_000004PF.MP4",
        movie / "2026_1204_140000_000005F.MP4",  # new trip after a long gap
        root / "DCIM" / "Photo" / "2026_1204_100130_000006F.JPG",
    ]
    for n in names:
        touch(n)


def test_scan_and_trips(tmp_path):
    make_card(tmp_path)
    clips = scan_card(tmp_path)
    assert all(not c.is_photo for c in clips)
    assert len(clips) == 6
    drive = filter_clips(clips)
    trips = group_trips(drive, gap=120)
    assert [len(t.clips) for t in trips] == [4, 1]
    assert trips[0].cameras == ["F", "R"]
    assert trips[0].locked_count == 1
    assert len(trips[0].clips_for("F")) == 3
    parking = group_trips(filter_clips(clips, kinds=["parking"]))
    assert len(parking) == 1 and parking[0].kind == "parking"


def test_clip_in_loop_and_ro_stays_locked(tmp_path):
    # The loop folder is walked before RO; the RO copy's lock must not be lost.
    movie = tmp_path / "DCIM" / "Movie"
    touch(movie / "2026_1204_100000_000001F.MP4")
    touch(movie / "RO" / "2026_1204_100000_000001F.MP4")
    clips = scan_card(tmp_path)
    assert len(clips) == 1 and clips[0].locked
    assert clips[0].path.parent.name == "RO"


def _c(hhmmss, seq, day="2026_1101"):
    return parse_name(f"/card/DCIM/Movie/{day}_{hhmmss}_{seq:06d}F.MP4", "/card/DCIM")


def test_clock_going_back_keeps_recording_order():
    # Daylight saving time ends at 02:00 -> 01:00 while driving.
    clips = [_c("015800", 10), _c("015900", 11), _c("010000", 12), _c("010100", 13),
             _c("013000", 1, day="2026_1031")]  # the day before: its own trip
    ordered = sort_recording_order(clips)
    assert [c.seq for c in ordered] == [1, 10, 11, 12, 13]
    trips = group_trips(clips, gap=120)
    assert [[c.seq for c in t.clips] for t in trips] == [[1], [10, 11, 12, 13]]


def test_clock_going_back_still_ends_a_trip_after_a_real_stop():
    # Stop at 01:59 (first pass), drive again at 01:30 (second pass) = 31 min later.
    clips = [_c("015800", 10), _c("015900", 11), _c("013000", 12)]
    assert [len(t.clips) for t in group_trips(clips, gap=120)] == [2, 1]


def test_mixed_cards_fall_back_to_time_order():
    # Two cards copied into one folder: the second card's counter restarted.
    old = [_c("100000", 500, day="2026_1201"), _c("100100", 501, day="2026_1201")]
    new = [_c("100000", 1, day="2026_1210"), _c("100100", 2, day="2026_1210")]
    assert [c.seq for c in sort_recording_order(new + old)] == [500, 501, 1, 2]
