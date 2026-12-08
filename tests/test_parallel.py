"""Per-clip work on several threads must give exactly what one-at-a-time gave."""
import dataclasses
import shutil
import subprocess
import threading
import time

import pytest

from betterdashcams import decode, parallel, synthetic
from betterdashcams.clips import scan_card
from betterdashcams.highlights.detect import Settings, find_moments
from betterdashcams.importer import core
from betterdashcams.library import Library
from betterdashcams.mapview.routes import CachedGpsReader, build_routes

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture(scope="module")
def card(tmp_path_factory):
    return synthetic.default_card(tmp_path_factory.mktemp("par") / "card")


def test_ordered_keeps_order_and_errors(monkeypatch):
    def fn(i):
        time.sleep(0.02 * (5 - i % 5))  # later items finish first
        if i == 3:
            raise ValueError("bad clip")
        return i * 10

    for n in (1, 4):
        got = list(parallel.ordered(fn, range(8), n))
        assert [g[0] for g in got] == list(range(8))
        assert [g[1] for g in got] == [0, 10, 20, None, 40, 50, 60, 70]
        assert isinstance(got[3][2], ValueError)
    # Serial path runs in the caller's thread.
    assert list(parallel.ordered(lambda _: threading.current_thread().name, [1], 1))[0][1] \
        == threading.current_thread().name
    monkeypatch.setenv("BDC_X", "3")
    assert parallel.workers("BDC_X", 6) == 3
    monkeypatch.setenv("BDC_X", "nope")
    assert 1 <= parallel.workers("BDC_X", 6) <= 6


def test_ordered_cancel_starts_nothing_new():
    started = []

    def fn(i):
        started.append(i)
        time.sleep(0.05)
        return i

    run = parallel.ordered(fn, range(100), 3)
    next(run)
    run.close()  # the caller cancelled
    time.sleep(0.3)
    assert len(started) <= 8  # what was in flight, not the other 90+


@needs_ffmpeg
def test_map_routes_same_with_parallel_reads(card, tmp_path):
    clips = scan_card(card.root)

    def routes(n):
        src = CachedGpsReader(tmp_path / f"gps{n}.json")
        out = build_routes(clips, source=src, workers=n)
        return [(r.index, r.camera, [str(c.path) for c in r.clips], r.offsets, r.durations,
                 [dataclasses.astuple(p) for p in r.points],
                 [(e.lane, e.label, e.detail, e.score, e.lat, e.lon, e.clip, e.into) for e in r.events])
                for r in out], src.misses

    one, misses1 = routes(1)
    four, misses4 = routes(4)
    assert one == four and misses1 == misses4 > 0


@needs_ffmpeg
def test_highlights_same_with_parallel_clips(card):
    clips = scan_card(card.root)
    one = [m.to_dict() for m in find_moments(clips, Settings(), n_workers=1)]
    seen = []
    four = [m.to_dict() for m in find_moments(clips, Settings(), n_workers=4,
                                              progress=lambda i, n, c: seen.append(i))]
    assert one == four and one
    assert seen == list(range(len(clips)))  # progress still in clip order


@needs_ffmpeg
def test_audio_check_reads_the_header_not_ffprobe(card, tmp_path, monkeypatch):
    calls = []
    real = subprocess.run
    monkeypatch.setattr(decode.subprocess, "run",
                        lambda cmd, *a, **k: calls.append(cmd) or real(cmd, *a, **k))
    clip = card.path(card.clip(100))
    assert decode.has_audio_stream(clip) is True
    silent = tmp_path / "v.mp4"
    real(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x64:d=1",
          "-c:v", "mpeg4", str(silent)], check=True)
    assert decode.has_audio_stream(silent) is False
    assert calls == []
    # Not an MP4: ffprobe decides.
    mkv = tmp_path / "a.mkv"
    real(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=d=1", str(mkv)], check=True)
    assert decode.has_audio_stream(mkv) is True and len(calls) == 1
    junk = tmp_path / "junk.MP4"
    junk.write_bytes(b"\0" * 100)
    assert decode.has_audio_stream(junk) is False


@needs_ffmpeg
@pytest.mark.parametrize("pipeline", ["0", "1"])
def test_import_pipelined_same_result(card, tmp_path, monkeypatch, pipeline):
    monkeypatch.setenv("BDC_IMPORT_PIPELINE", pipeline)
    lines = []
    lib = Library(tmp_path / "lib")
    res = core.run_import(core.plan_import(card.root, lib, reserve_gb=0), log=lines.append)
    assert not res.errors and res.copied == len(card.clips) + len(card.photos)
    nums = [int(line[1:line.index("/")]) for line in lines]
    assert nums == sorted(nums)  # log in card order
    got = {c.id: (c.gps_points, c.duration is not None) for c in lib.clips()}
    assert got and all(d for _, d in got.values())
    assert sum(1 for p, _ in got.values() if p) == len(card.facts["gps_seqs"])
    assert not list(lib.root.rglob("*.part"))
    # index_many (bdc library-index) on threads stores the same as index_clip.
    before = {c.id: (c.gps_points, c.duration, c.utc_offset_hours) for c in lib.clips()}
    assert len(list(lib.index_many(lib.clips(), workers=4))) == len(before)
    assert {c.id: (c.gps_points, c.duration, c.utc_offset_hours) for c in lib.clips()} == before
    assert core.check_card(card.root, lib, deep=True, log=lambda _: None).safe


def test_pipelined_verify_failure_fails_only_that_file(tmp_path, monkeypatch):
    monkeypatch.setenv("BDC_IMPORT_PIPELINE", "1")
    names = ["2026_1204_125413_034200F.MP4", "2026_1204_125513_034201F.MP4",
             "2026_1204_125613_034202F.MP4"]
    movie = tmp_path / "card" / "DCIM" / "Movie"
    movie.mkdir(parents=True)
    for i, n in enumerate(names):
        (movie / n).write_bytes(bytes([i]) * 5000)
    real = core.hash_file

    def bad_readback(p, progress=None):
        return "x" if p.name == names[1] + ".part" else real(p, progress)

    monkeypatch.setattr(core, "hash_file", bad_readback)
    lines = []
    lib = Library(tmp_path / "lib")
    res = core.run_import(core.plan_import(tmp_path / "card", lib, reserve_gb=0),
                          log=lines.append)
    assert res.copied == 2 and len(res.errors) == 1 and names[1] in res.errors[0]
    assert lines[1].startswith("[2/3] FAILED") and lines[2].startswith("[3/3] copied")
    assert sorted(p.name for p in (lib.root / "DCIM" / "Movie").iterdir()) == [names[0], names[2]]
    assert lib.get(names[1]) is None
