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
    ev = braking.detect_braking(_track([60, 60, 60, 45, 30, 20, 15, 15, 15]))
    assert len(ev) == 1 and ev[0].kind == "braking" and ev[0].extra["g"] > 0.35
    assert 2 <= ev[0].offset <= 5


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
