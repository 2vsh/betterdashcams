import datetime as dt
import struct
from pathlib import Path

from betterdashcams.clips import Clip
from betterdashcams.highlights import audio, braking, cut, detect, gps, keywords
from betterdashcams.highlights.events import Event


def _block(speed_knots, valid=True):
    b = bytearray(16384)
    b[0:4] = struct.pack(">I", 16384)
    b[4:12] = b"freeGPS "
    if valid:
        b[16:40] = struct.pack("<6I", 19, 45, 1, 26, 12, 4)
        b[40:43] = b"ANW"
        b[44:60] = struct.pack("<4f", 4130.5, 8745.25, speed_knots, 90.0)
    return bytes(b)


def test_parse_block():
    f = gps.parse_block(0, _block(50.0))
    assert f.valid and f.utc == dt.datetime(2026, 12, 4, 19, 45, 1, tzinfo=dt.timezone.utc)
    assert abs(f.speed_kmh - 92.6) < 0.01
    assert abs(f.lat - 41.508333) < 1e-4 and abs(f.lon + 87.754166) < 1e-4
    assert not gps.parse_block(1, _block(0, valid=False)).valid


def test_read_track_from_mp4(tmp_path):
    blocks = [_block(10.0 + i) for i in range(3)]
    header = b"\x00\x00\x00\x10ftypmp42\x00\x00\x00\x00"
    mdat_off = len(header)
    mdat = struct.pack(">I4s", 8 + sum(map(len, blocks)), b"mdat") + b"".join(blocks)
    entries = b"".join(struct.pack(">II", mdat_off + 8 + i * 16384, 16384) for i in range(3))
    gps_atom = struct.pack(">I4s", 8 + 8 + len(entries), b"gps ") + b"\x00" * 8 + entries
    moov = struct.pack(">I4s", 8 + len(gps_atom), b"moov") + gps_atom
    p = tmp_path / "x.MP4"
    p.write_bytes(header + mdat + moov)
    track = gps.read_track(p)
    assert [round(f.speed_kmh / 1.852) for f in track] == [10, 11, 12]


def _track(speeds):
    return [gps.GpsFix(i, None, s is not None, 0, 0, s, 0) for i, s in enumerate(speeds)]


def test_braking_ignores_single_sample_dropouts():
    assert braking.detect_braking(_track([100, 101, 100, 0, 99, 100, 101])) == []


def test_braking_finds_hard_stop():
    ev = braking.detect_braking(_track([60, 60, 60, 42, 24, 12, 8, 8, 8]))
    assert len(ev) == 1 and ev[0].kind == "braking" and ev[0].extra["g"] >= braking.HARD_BRAKE_G
    assert ev[0].extra["level"] == "hard" and ev[0].detail.startswith("hard: ")
    assert 2 <= ev[0].offset <= 5


def test_firm_stop_is_not_a_hard_brake():
    """About 0.36 g (12-13 km/h lost each second): a quick but ordinary stop.
    Counted as hard before; still found when asked for firm stops."""
    firm = [100, 100, 98, 94, 87, 80, 70, 58, 45, 32, 19, 8, 3, 0, 0]
    assert braking.detect_braking(_track(firm)) == []
    ev = braking.detect_braking(_track(firm), min_g=0.30)
    assert len(ev) == 1 and ev[0].extra["level"] == "firm"
    assert 0.33 < ev[0].extra["g"] < braking.HARD_BRAKE_G


def test_brake_levels():
    assert braking.brake_level(0.36) == "firm"
    assert braking.brake_level(braking.HARD_BRAKE_G) == "hard"
    assert braking.brake_level(0.7) == "emergency"
    assert braking.brake_label(0.5) == "hard brake 0.50 g"


def test_trip_braking_spans_clips():
    """A stop that starts at the end of one clip and ends in the next is found
    once, at trip time, on the same 1 s grid whatever the clip offsets."""
    clip1 = [(float(t), 80.0) for t in range(59)] + [(59.0, 64.0)]
    clip2 = [(59.8 + t, v) for t, v in enumerate([38.0, 24.0, 12.0, 4.0, 0.0, 0.0])]
    assert braking.detect_braking(_track([v for _t, v in clip1])) == []
    assert braking.detect_braking(_track([v for _t, v in clip2])) == []
    ev = braking.detect_trip_braking(clip1 + clip2)
    assert len(ev) == 1 and 58 <= ev[0].offset <= 62


def test_loud_spike_over_background():
    levels = [-35.0] * 300
    levels[150:155] = [-10.0] * 5
    ev = audio.detect_loud(levels)
    assert len(ev) == 1 and abs(ev[0].offset - 15.0) < 0.6
    assert audio.detect_loud([-10.0] * 300) == []   # loud but steady is not a spike


def test_keywords_use_word_timing():
    doc = {"segments": [{"start": 3.0, "end": 6.0, "text": "Whoa, watch out!",
                         "words": [{"start": 3.1, "end": 3.4, "word": " Whoa,"},
                                   {"start": 3.5, "end": 3.8, "word": " watch"}]}]}
    ev = keywords.detect_keywords(doc, keywords.compile_keywords(["watch out", "whoa"]))
    assert [(e.extra["keyword"], e.offset) for e in ev] == [("whoa", 3.1), ("watch out", 3.5)]


def _clip(start, locked=False, seq=1):
    return Clip(Path(f"/x/{seq}.MP4"), start, seq, "F", False, locked, False, 60.0)


def test_group_moments_merges_and_scores():
    t0 = dt.datetime(2026, 12, 4, 13, 0, 0)
    c = _clip(t0, locked=True)
    timed = [detect.TimedEvent(c, Event("braking", 10, 1.2)),
             detect.TimedEvent(c, Event("loud", 12, 1.0)),
             detect.TimedEvent(c, Event("loud", 50, 1.0))]
    ms = detect.group_moments(timed, merge_s=6)
    assert len(ms) == 2
    assert ms[0].kinds == ["braking", "loud"] and ms[0].score > ms[1].score


def test_pieces_span_clip_boundary_and_stop_at_gaps():
    t0 = dt.datetime(2026, 12, 4, 13, 0, 0)
    a, b = _clip(t0, seq=1), _clip(t0 + dt.timedelta(seconds=60), seq=2)
    far = _clip(t0 + dt.timedelta(seconds=600), seq=3)
    p = cut.pieces_for(t0 + dt.timedelta(seconds=50), t0 + dt.timedelta(seconds=70), [a, b, far])
    assert [(x[0].seq, x[1], x[2]) for x in p] == [(1, 50.0, 60.0), (2, 0.0, 10.0)]


def test_pieces_pick_the_run_holding_the_moment_not_the_one_before_a_gap():
    # Previous trip ends 5 s before the next one starts; a moment 3 s into the
    # new trip with 10 s of lead-in must show the new trip, not the old tail.
    t0 = dt.datetime(2026, 12, 4, 13, 0, 0)
    old = _clip(t0, seq=1)                                   # 13:00:00-13:01:00
    new = _clip(t0 + dt.timedelta(seconds=65), seq=2)        # 13:01:05-13:02:05
    moment = t0 + dt.timedelta(seconds=68)
    p = cut.pieces_for(moment - dt.timedelta(seconds=10), moment + dt.timedelta(seconds=10),
                       [old, new], anchor=moment)
    assert [(x[0].seq, x[1], x[2]) for x in p] == [(2, 0.0, 13.0)]


def test_pieces_only_use_the_moments_camera():
    t0 = dt.datetime(2026, 12, 4, 13, 0, 0)
    front = _clip(t0, seq=1)
    rear = Clip(Path("/x/1R.MP4"), t0, 1, "R", False, False, False, 60.0)
    p = cut.pieces_for(t0 + dt.timedelta(seconds=10), t0 + dt.timedelta(seconds=20),
                       [front, rear], camera="F")
    assert [x[0].camera for x in p] == ["F"]


def test_keyword_timing_uses_the_matching_word():
    # "what" appears twice; the match is the second one.
    doc = {"segments": [{"start": 0.0, "end": 5.0, "text": "So what now? Oh what the hell",
                         "words": [{"start": 0.1, "word": " So"}, {"start": 0.4, "word": " what"},
                                   {"start": 0.8, "word": " now?"}, {"start": 2.0, "word": " Oh"},
                                   {"start": 2.4, "word": " what"}, {"start": 2.7, "word": " the"},
                                   {"start": 2.9, "word": " hell"}]}]}
    ev = keywords.detect_keywords(doc, keywords.compile_keywords(["what the", "oh my god"]))
    assert [(e.extra["keyword"], e.offset) for e in ev] == [("what the", 2.4)]


def test_empty_keyword_list_matches_nothing():
    doc = {"segments": [{"start": 0.0, "end": 1.0, "text": "anything at all"}]}
    assert keywords.detect_keywords(doc, keywords.compile_keywords([" ", ""])) == []


def test_short_keywords_only_match_word_endings():
    pat = keywords.compile_keywords(["cop", "crash", "holy"])
    hits = lambda t: [m.group(1).lower() for m in pat.finditer(t)]
    assert hits("Cops! It crashed. Holy cow") == ["cop", "crash", "holy"]
    assert hits("copy that, I can cope, crashpad, holyoke") == []


def test_camera_utc_offset_from_gps():
    # File name says 13:45:00 local; block 1 has the fix for 19:45:01 UTC.
    track = [gps.parse_block(0, _block(0, valid=False)), gps.parse_block(1, _block(30.0))]
    off = gps.camera_utc_offset(track, dt.datetime(2026, 12, 4, 13, 45, 0))
    assert off == dt.timedelta(hours=-6)
    # Daylight time on the camera clock (14:45 local) gives -5 h.
    assert gps.camera_utc_offset(track, dt.datetime(2026, 12, 4, 14, 45, 0)) == dt.timedelta(hours=-5)
    assert gps.camera_utc_offset(track[:1], dt.datetime(2026, 12, 4, 13, 45, 0)) is None


def test_creation_time_tag_is_utc_when_offset_known():
    from betterdashcams.combine.join import creation_time_tag
    start = dt.datetime(2026, 12, 4, 13, 45, 0)
    assert creation_time_tag(start, dt.timedelta(hours=-6)) == "2026-12-04T19:45:00Z"
    assert creation_time_tag(start, None) == "2026-12-04T13:45:00"


def test_highlights_since_until_limit_clips(tmp_path, capsys):
    from betterdashcams.cli import main
    movie = tmp_path / "card" / "DCIM" / "Movie"
    movie.mkdir(parents=True)
    for n in ("2026_1204_165410_000001F.MP4", "2026_1204_165510_000002F.MP4",
              "2026_1204_175510_000003F.MP4"):
        (movie / n).write_bytes(b"\0" * 64)
    out = tmp_path / "out"
    rc = main(["highlights", str(tmp_path / "card"), "-o", str(out), "--no-cut",
               "--since", "2026-12-04T16:55:00", "--until", "2026-12-04T17:00"])
    assert rc == 0
    err = capsys.readouterr().err
    assert "[1/1] scanning 2026_1204_165510_000002F.MP4" in err


def test_cut_failure_is_reported_and_leaves_no_file(tmp_path):
    import shutil
    import pytest
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    bad = tmp_path / "2026_1204_100000_000001F.MP4"
    bad.write_bytes(b"\0" * 4096)  # truncated clip
    clip = Clip(bad, dt.datetime(2026, 12, 4, 10), 1, "F", False, False, False, 60.0)
    logged = []
    dest = tmp_path / "out" / "moment.mp4"
    assert cut.cut([(clip, 1.0, 5.0)], dest, log=logged.append) is False
    assert not dest.exists() and not dest.with_suffix(".partial.mp4").exists()
    assert logged and "cut failed for moment.mp4" in logged[0]
