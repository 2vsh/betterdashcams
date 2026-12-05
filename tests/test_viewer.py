"""Trip viewer model: timeline mapping, combined sidecars, and event loading."""

import datetime as dt
import json
import struct

from betterdashcams.clips import parse_name
from betterdashcams.viewer import from_clips, from_combined, load_trip_data, mp4_duration
from betterdashcams.viewer.markers import LANES


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _gps_block(knots):
    b = bytearray(16384)
    b[0:4] = struct.pack(">I", 16384)
    b[4:12] = b"freeGPS "
    b[16:40] = struct.pack("<6I", 22, 54, 10, 26, 12, 4)
    b[40:43] = b"ANW"
    b[44:60] = struct.pack("<4f", 4130.5, 8745.25, knots, 90.0)
    return bytes(b)


def fake_clip(path, seconds=60, speeds_kmh=None):
    """A tiny MP4-shaped file: mvhd with the duration, optional Novatek GPS."""
    mvhd = _box(b"mvhd", b"\0" * 12 + struct.pack(">II", 1000, int(seconds * 1000)) + b"\0" * 80)
    head = _box(b"ftyp", b"isom\0\0\0\0")
    blocks = b"".join(_gps_block(v / 1.852) for v in speeds_kmh or [])
    mdat = _box(b"mdat", blocks)
    moov_body = mvhd
    if speeds_kmh:
        first = len(head) + 8
        entries = b"".join(struct.pack(">II", first + i * 16384, 16384)
                           for i in range(len(speeds_kmh)))
        moov_body += _box(b"gps ", b"\0" * 8 + entries)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(head + mdat + _box(b"moov", moov_body))
    return parse_name(path, path.parent.parent)


def test_mp4_duration(tmp_path):
    c = fake_clip(tmp_path / "Movie" / "2026_1204_165410_000001F.MP4", 59.5)
    assert abs(mp4_duration(c.path) - 59.5) < 1e-6
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"nope")
    assert mp4_duration(junk) is None


def test_timeline_over_raw_clips(tmp_path):
    m = tmp_path / "Movie"
    clips = [fake_clip(m / "2026_1204_165410_000001F.MP4", 60),
             fake_clip(m / "2026_1204_165510_000002F.MP4", 59),
             fake_clip(m / "RO" / "2026_1204_165620_000003F.MP4", 60)]  # 11 s gap before
    clips[2].locked = True
    tl = from_clips(clips)
    assert [s.offset for s in tl.segments] == [0, 60, 119]
    assert tl.duration == 179
    seg, into = tl.locate(119.5)
    assert seg.name.endswith("000003F.MP4") and abs(into - 0.5) < 1e-9
    assert tl.media_at(65) == (clips[1].path, 5.0)
    assert tl.wall_at(65) == dt.datetime(2026, 12, 4, 16, 55, 15)
    # wall clock inside the recording gap maps to nothing; after it, to the third clip
    assert tl.time_at_wall(dt.datetime(2026, 12, 4, 16, 56, 12)) is None
    assert tl.time_at_wall(dt.datetime(2026, 12, 4, 16, 56, 30)) == 129
    assert round(tl.segments[2].gap_before) == 11
    assert tl.time_in_media(clips[1].path, 5.0) == 65


def test_timeline_over_combined_video(tmp_path):
    video = tmp_path / "trip_2026-12-04_165410_F.mp4"
    video.write_bytes(b"")
    (tmp_path / "trip_2026-12-04_165410_F.json").write_text(json.dumps({
        "trip": "2026-12-04_165410", "camera": "F", "kind": "drive",
        "clips": [
            {"file": "/card/2026_1204_165410_000001F.MP4", "seq": 1,
             "start": "2026-12-04T16:54:10", "offset": 0.0, "duration": 60.0, "locked": False},
            {"file": "/card/RO/2026_1204_165510_000002F.MP4", "seq": 2,
             "start": "2026-12-04T16:55:10", "offset": 60.0, "duration": 60.0, "locked": True},
        ]}))
    tl = from_combined(video)
    assert tl.combined == video and len(tl.segments) == 2
    assert tl.media_at(70) == (video, 70.0)  # one file, position = trip time
    assert tl.segment_at(70).locked and tl.media_files == [video]
    assert tl.find("2026_1204_165510_000002F").offset == 60


def test_combined_without_sidecar_uses_name(tmp_path):
    video = tmp_path / "trip_2026-12-04_165410_F.mp4"
    video.write_bytes(b"")
    tl = from_combined(video)
    assert len(tl.segments) == 1 and tl.start == dt.datetime(2026, 12, 4, 16, 54, 10)


def test_load_trip_data_merges_every_source(tmp_path):
    m = tmp_path / "Movie"
    speeds = [60] * 10 + [45, 30, 15, 10] + [10] * 6
    clips = [fake_clip(m / "2026_1204_165410_000001F.MP4", 20, speeds),
             fake_clip(m / "RO" / "2026_1204_165430_000002F.MP4", 20)]
    clips[1].locked = True
    tl = from_clips(clips)
    tr = tmp_path / "tr"
    tr.mkdir()
    (tr / "2026_1204_165430_000002F.json").write_text(json.dumps({
        "clip": "2026_1204_165430_000002F",
        "segments": [{"start": 3.0, "end": 5.0, "text": " Watch out!", "words": []}]}))
    hl = tmp_path / "hl"
    hl.mkdir()
    (hl / "highlights.json").write_text(json.dumps({"moments": [{
        "score": 2.5, "kinds": ["loud"],
        "events": [{"kind": "loud", "offset": 4.0, "score": 1.2, "detail": "-9 dBFS",
                    "clip": "/elsewhere/2026_1204_165430_000002F.MP4",
                    "time": "2026-12-04T16:54:34"}]}]}))
    data = load_trip_data(tl, tr, hl)
    by = {}
    for mk in data.markers:
        by.setdefault(mk.lane, []).append(mk)
    assert set(by) == {"brake", "locked", "speech", "words", "loud", "moment"}
    assert 9 <= by["brake"][0].t <= 13
    assert by["speech"][0].t == 23 and by["speech"][0].label == "Watch out!"
    assert by["words"][0].t == 23
    assert by["loud"][0].t == 24 and by["moment"][0].score == 2.5
    assert by["locked"][0].t == 20 and by["locked"][0].end == 40
    assert data.gps_clips == 1 and data.transcribed_clips == 1
    assert data.fix_at(5).speed_kmh > 59 and data.fix_at(30) is None
    assert data.distance_km > 0.1
    assert [mk.t for mk in data.markers] == sorted(mk.t for mk in data.markers)
    assert all(mk.lane in LANES for mk in data.markers)


def test_load_trip_data_without_sources_explains(tmp_path):
    clips = [fake_clip(tmp_path / "Movie" / "2026_1204_165410_000001F.MP4", 20)]
    data = load_trip_data(from_clips(clips))
    assert data.markers == [] and any("GPS" in n for n in data.notes)
    assert any("highlights" in n for n in data.notes)


def test_external_markers_by_clip_or_time(tmp_path):
    from betterdashcams.viewer.markers import external_markers
    m = tmp_path / "Movie"
    clips = [fake_clip(m / "2026_1204_165410_000001F.MP4", 60),
             fake_clip(m / "2026_1204_165510_000002F.MP4", 60)]
    tl = from_clips(clips)
    out = external_markers(tl, [
        {"kind": "search", "label": "red truck", "source": "/x/2026_1204_165510_000002F.MP4",
         "offset": 5, "duration": 3, "score": 0.8, "note": "hit"},
        {"label": "by time", "time": "2026-12-04T16:54:30"},
        {"label": "other day", "time": "2026-12-05T10:00:00"},
    ])
    assert [(x.t, x.lane, x.end) for x in out] == [(65.0, "search", 68.0), (20.0, "search", None)]
    assert all(x.external for x in out)
