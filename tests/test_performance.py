"""The faster paths (batched library reads, header durations, parallel probing)
must give the same answers as the simple per-clip ones they replaced."""
import datetime as dt
import shutil
import subprocess

import pytest

from betterdashcams.clips import parse_name
from betterdashcams.library import Library, clip_duration


def _lib_with_gps(tmp_path, n=5):
    lib = Library(tmp_path / "lib")
    for i in range(n):
        start = dt.datetime(2026, 12, 4, 10, 0) + dt.timedelta(minutes=i)
        name = f"{start:%Y_%m%d_%H%M%S}_{i + 1:06d}F.MP4"
        clip = parse_name(lib.dcim / "Movie" / name, lib.dcim)
        cid = lib.record(clip, f"DCIM/Movie/{name}", 10, "h")
        with lib.db() as con:
            # Clip 2 has no fix; the others 3 points, inserted out of order.
            pts = [] if i == 2 else [(cid, t, None, 41 + i + t / 10000, -87.0, 50.0, 0.0)
                                     for t in (2.0, 0.0, 1.0)]
            con.executemany("INSERT INTO gps VALUES (?,?,?,?,?,?,?)", pts)
            con.execute("UPDATE clips SET gps_points=? WHERE id=?", (len(pts), cid))
    return lib


def test_track_and_gps_many_match_per_clip_reads(tmp_path):
    lib = _lib_with_gps(tmp_path)
    clips = lib.clips()
    slow = [p for c in clips if c.gps_points for p in lib.gps(c.id)]
    assert lib.track() == slow and len(slow) == 12
    assert [p.t for p in lib.track()[:3]] == [0.0, 1.0, 2.0]
    since = clips[3].start
    assert lib.track(since=since) == [p for c in clips[3:] for p in lib.gps(c.id)]
    assert lib.track(until=clips[1].start) == lib.gps(clips[0].id)
    assert lib.track(kind="parking") == []

    many = lib.gps_many()
    assert set(many) == {c.id for c in clips if c.gps_points}
    for c in clips:
        assert many.get(c.id, []) == lib.gps(c.id)
    # By ID list (lower case or file names are fine), in batches of 500.
    some = lib.gps_many([clips[0].path.name.lower(), clips[2].id, "NOPE"])
    assert list(some) == [clips[0].id]
    assert Library(tmp_path / "none").gps_many() == {} and Library(tmp_path / "none").track() == []


def test_by_id_and_schema_once(tmp_path):
    lib = _lib_with_gps(tmp_path, n=3)
    ids = lib.by_id()
    assert list(ids) == [c.id for c in lib.clips()]
    assert ids[lib.clips()[0].id].gps_points == 3
    # The results(kind) lookup has its own index.
    with lib.db() as con:
        names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert "results_kind" in names
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    # A library whose database was deleted while the app runs is recreated.
    shutil.rmtree(lib.meta)
    lib.put_result("X", "events", 1)
    assert lib.results("events") == {"X": 1}


def test_index_clip_returns_stored_values(tmp_path, monkeypatch):
    lib = _lib_with_gps(tmp_path, n=1)
    c = lib.clips()[0]
    lib.path(c.rel).parent.mkdir(parents=True, exist_ok=True)
    lib.path(c.rel).write_bytes(b"\0" * 10)  # no moov: no duration, no GPS
    monkeypatch.setattr("betterdashcams.library.clip_duration", lambda p: 61.5)
    got = lib.index_clip(c.id)
    again = lib.get(c.id)
    assert (got.duration, got.gps_points) == (61.5, 0)
    assert (again.duration, again.gps_points, again.utc_offset_hours) == \
        (got.duration, got.gps_points, got.utc_offset_hours)


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="needs ffmpeg")
def test_header_duration_matches_ffprobe_and_parallel_probe_keeps_order(tmp_path):
    from betterdashcams.clips import scan_card
    from betterdashcams.combine import join
    from betterdashcams.ffmpeg import probe
    movie = tmp_path / "DCIM" / "Movie"
    movie.mkdir(parents=True)
    for i, secs in enumerate((1, 2, 3, 1, 2)):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc=size=64x36:rate=10:duration={secs}", "-c:v", "mpeg4",
                        str(movie / f"2026_1204_10000{i}_00000{i + 1}F.MP4")], check=True)
    (movie / "2026_1204_100009_000009F.MP4").write_bytes(b"\0" * 100)  # broken
    clips = scan_card(tmp_path)
    for c in clips[:-1]:
        assert abs(clip_duration(c.path) - probe(c.path).duration) < 0.1
    assert clip_duration(clips[-1].path) is None
    runs, skipped = join._split_compatible(clips, lambda s: None)
    assert [c.path.name for c in runs[0]] == [c.path.name for c in clips[:-1]]
    assert [round(c.duration) for c in runs[0]] == [1, 2, 3, 1, 2]
    assert [c.path.name for c, _ in skipped] == [clips[-1].path.name]
