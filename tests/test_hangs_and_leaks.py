"""Guards against memory that grows forever and calls that can block forever.

Each test pins one fix from the Dec 2026 leak/hang audit, so it can't quietly
come back: bounded job logs and job lists, a tile cache that doesn't re-walk
the disk on every Map filter change, per-frame viewer maths that no longer
scans the whole trip, subprocesses that can't wait forever, and a quit that
doesn't wait on a stuck worker thread.
"""

import gc
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from betterdashcams.viewer.markers import TripData

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


# ---------------------------------------------------------------- non-GUI
def test_trip_distance_index_matches_the_plain_sum():
    speed = [(float(t), 30.0 + (t % 7)) for t in range(0, 600)]
    speed += [(700.0, 50.0), (701.0, 52.0)]  # a gap: not counted
    data = TripData(speed=speed)

    def slow(t):
        return sum((v0 + v1) / 2 * (t1 - t0) / 3600 for (t0, v0), (t1, v1)
                   in zip(speed, speed[1:]) if t1 <= t and 0 < t1 - t0 <= 2.0)

    for t in (-1, 0, 0.5, 1, 299.5, 599, 650, 700, 701, 9999):
        assert data.driven_at(t) == pytest.approx(slow(t))
    assert data.distance_km == pytest.approx(slow(1e9))
    assert data.top_speed == 52.0
    assert data.speed_at(300.2) == speed[300][1]
    assert data.speed_at(650) is None
    # A new speed list (reload) is noticed.
    data.speed = [(0.0, 10.0), (1.0, 10.0)]
    assert data.top_speed == 10.0 and data.distance_km == pytest.approx(10 / 3600)
    assert TripData().driven_at(5) == 0.0 and TripData().top_speed is None


def test_viewer_info_is_fast_on_a_long_trip():
    # 3 h at 10 samples/s: the old per-frame sum took ~50 ms per call.
    speed = [(i / 10, 50.0) for i in range(3 * 3600 * 10)]
    data = TripData(speed=speed)
    data.driven_at(1.0)  # builds the index once
    t0 = time.perf_counter()
    for i in range(250):  # ten seconds of playback at 25 frames/s
        data.driven_at(i * 40.0)
        data.speed_at(i * 40.0)
        _ = data.top_speed, data.distance_km
    assert time.perf_counter() - t0 < 0.5


def test_probe_timeout_raises_instead_of_hanging(monkeypatch, tmp_path):
    from betterdashcams import ffmpeg

    def stuck(cmd, **kw):
        assert kw.get("timeout")
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    monkeypatch.setattr(ffmpeg, "require", lambda tool="ffmpeg": tool)
    monkeypatch.setattr(ffmpeg.subprocess, "run", stuck)
    with pytest.raises(ffmpeg.FFmpegError, match="no answer"):
        ffmpeg.probe(tmp_path / "x.mp4")


def test_audio_and_duration_probes_have_timeouts(monkeypatch):
    from betterdashcams import decode
    from betterdashcams.highlights import cut
    from betterdashcams.transcribe import audio

    seen = []

    def stuck(cmd, **kw):
        seen.append(kw.get("timeout"))
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout") or 0)

    monkeypatch.setattr(subprocess, "run", stuck)
    monkeypatch.setattr(decode, "require", lambda tool="ffmpeg": tool)
    assert decode.has_audio_stream("x.mp4") is False
    assert audio.has_audio("x.mp4") is False
    assert cut.probe_duration("x.mp4") == cut.NOMINAL_CLIP_S
    assert len(seen) == 3 and all(seen)


def test_check_cards_skips_a_volume_whose_check_is_stuck(monkeypatch, tmp_path):
    from betterdashcams.importer import volumes

    gate = []
    calls = []

    def slow_check(root):
        calls.append(str(root))
        while not gate:
            time.sleep(0.01)
        return True

    monkeypatch.setattr(volumes, "is_dashcam_card", slow_check)
    monkeypatch.setattr(volumes, "_CHECK_TIMEOUT", 0.2)
    v = volumes.Volume(tmp_path, "X")
    try:
        t0 = time.monotonic()
        assert volumes.check_cards([v]) == [False]  # timed out
        assert volumes.check_cards([v]) == [False]  # still stuck: not checked again
        assert time.monotonic() - t0 < 2
        assert len(calls) == 1
    finally:
        gate.append(1)
    deadline = time.monotonic() + 5
    while volumes._hung and time.monotonic() < deadline:
        time.sleep(0.01)
    assert volumes.check_cards([v]) == [True]  # it answered: checked again


def test_git_never_waits_for_a_password(monkeypatch):
    from betterdashcams import updater

    class NoTty:
        def isatty(self):
            return False

    monkeypatch.setattr(sys, "stdin", NoTty())
    env = updater._git_env()
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GCM_INTERACTIVE"] == "never"
    assert "BatchMode=yes" in env["GIT_SSH_COMMAND"]


def test_flat_proxies_are_trimmed_oldest_first(monkeypatch, tmp_path):
    from betterdashcams.cameras import spherical

    monkeypatch.setattr(spherical, "proxy_dir", lambda: tmp_path)
    now = time.time()
    for i in range(5):
        f = tmp_path / f"c{i}.front.k.mp4"
        f.write_bytes(b"\0" * 400_000)
        os.utime(f, (now - 1000 + i, now - 1000 + i))
    part = tmp_path / "c9.front.k.mp4.123-4-abcdef.part.mp4"  # being written now
    part.write_bytes(b"\0" * 400_000)
    os.utime(part, (now - 60, now - 60))
    dead = tmp_path / "c8.front.k.mp4.part.mp4"  # left by a crash / force-quit
    dead.write_bytes(b"\0" * 400_000)
    os.utime(dead, (now - 2 * 3600, now - 2 * 3600))
    spherical.trim_proxies(limit_mb=1)  # room for two
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["c3.front.k.mp4", "c4.front.k.mp4", part.name]


@pytest.mark.skipif(sys.platform == "win32", reason="fake ffmpeg is a shell script")
def test_flat_piece_survives_ffmpeg_flooding_stderr(monkeypatch, tmp_path):
    """ffmpeg printing a lot of errors while we read its progress used to
    deadlock (both sides waiting on a full pipe)."""
    from betterdashcams import ffmpeg
    from betterdashcams.cameras import spherical

    fake = tmp_path / "ffmpeg"
    fake.write_text(
        "#!/bin/sh\n"
        "for a in \"$@\"; do out=\"$a\"; done\n"
        # ~1 MB of errors first (far beyond any pipe buffer), then progress.
        f"{sys.executable} -c \"import sys; sys.stderr.write('decode error\\n' * 80000)\"\n"
        "echo out_time_us=1000000\n"
        "echo data > \"$out\"\n")
    fake.chmod(0o755)
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"\0" * 10)
    monkeypatch.setattr(spherical, "proxy_dir", lambda: tmp_path / "proxies")
    monkeypatch.setattr(spherical, "layout", lambda p: spherical.Layout("dfisheye", 3840, 1920, 10.0))
    monkeypatch.setattr(spherical, "filter_graph", lambda *a, **k: "null")
    monkeypatch.setattr(spherical, "hwaccel_args", lambda: [])
    monkeypatch.setattr(ffmpeg, "require", lambda tool="ffmpeg": str(fake))
    got = []
    import threading
    result = []
    t = threading.Thread(target=lambda: result.append(
        spherical.make_chunk(clip, "front", 0, progress=got.append)), daemon=True)
    t.start()
    t.join(30)
    assert not t.is_alive(), "make_chunk deadlocked on a full stderr pipe"
    assert result and result[0].exists() and got == [1.0]


@pytest.mark.skipif(sys.platform == "win32", reason="fake ffmpeg is a shell script")
def test_flat_piece_gives_up_on_a_hung_ffmpeg(monkeypatch, tmp_path):
    """ffmpeg that stops reporting progress (a bad clip, a stuck decoder) is
    killed and reported, not waited on forever with a black viewer."""
    from betterdashcams import ffmpeg
    from betterdashcams.cameras import spherical

    fake = tmp_path / "ffmpeg"
    fake.write_text("#!/bin/sh\necho out_time_us=1000000\nexec sleep 60\n")
    fake.chmod(0o755)
    clip = tmp_path / "clip.insv"
    clip.write_bytes(b"\0" * 10)
    monkeypatch.setattr(spherical, "proxy_dir", lambda: tmp_path / "proxies")
    monkeypatch.setattr(spherical, "layout", lambda p: spherical.Layout("dual", 1920, 1920, 10.0))
    monkeypatch.setattr(spherical, "hwaccel_args", lambda: [])
    monkeypatch.setattr(spherical, "STALL_SECONDS", 1.0)
    monkeypatch.setattr(ffmpeg, "require", lambda tool="ffmpeg": str(fake))
    t0 = time.monotonic()
    with pytest.raises(ffmpeg.FFmpegError, match="stopped making progress"):
        spherical.make_chunk(clip, "front", 0)
    assert time.monotonic() - t0 < 15
    assert not spherical._procs and not list((tmp_path / "proxies").glob("*.mp4"))


# --------------------------------------------------------------------- GUI
@pytest.fixture(scope="module")
def app():
    qw = pytest.importorskip("PySide6.QtWidgets")
    return qw.QApplication.instance() or qw.QApplication([])


def test_job_log_and_job_list_are_bounded(app):
    from betterdashcams.gui import jobs as J

    mgr = J.JobManager(program=[sys.executable, "-c", "pass"])
    panel = J.JobsPanel(mgr)
    job = J.Job(1, "t", ["x"])
    job.log.append("$ bdc x")
    for i in range(J.LOG_MAX_LINES * 2):
        mgr._line(job, f"line {i}")
    assert len(job.log) <= J.LOG_MAX_LINES
    assert job.log[0] == "$ bdc x" and "dropped" in job.log[1]
    assert job.log[-1] == f"line {J.LOG_MAX_LINES * 2 - 1}"

    for i in range(J.KEEP_FINISHED + 30):
        j = J.Job(100 + i, f"j{i}", [], state=J.DONE)
        mgr.jobs.append(j)
        mgr.changed.emit(j)
    running = J.Job(999, "running", [], state=J.RUNNING)
    mgr.jobs.append(running)
    mgr.changed.emit(running)
    mgr._prune()
    assert len(mgr.jobs) == J.KEEP_FINISHED + 1
    assert running in mgr.jobs and mgr.jobs[0].title == "j30"
    assert panel.table.rowCount() == len(mgr.jobs)
    assert set(panel.rows) == {j.id for j in mgr.jobs}


_KEEP_ALIVE = []


def test_finished_job_lets_go_of_its_callback(app):
    from betterdashcams.gui import jobs as J

    mgr = J.JobManager(program=[sys.executable, "-c", "print('[1/1] ok')"])
    seen = []
    job = mgr.submit("quick", [], on_finish=seen.append)
    deadline = time.time() + 20
    while job.state != J.DONE and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert seen == [job] and job.on_finish is None
    # Like the app's own manager, this one lives until the end (a manager
    # dropped right after its QProcess finished crashed later tests).
    _KEEP_ALIVE.append(mgr)


def test_tile_disk_usage_walks_once_and_deletes_long_unused(app, tmp_path):
    from PySide6.QtCore import QUrl
    from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
    from betterdashcams.gui import tiles as T

    tc = T.TileCache(folder=tmp_path / "tiles")
    old = tc.path_for(5, 1, 1)
    new = tc.path_for(5, 1, 2)
    for p in (old, new):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 100)
    ancient = time.time() - T.DELETE_AFTER_S - 3600
    os.utime(old, (ancient, ancient))
    assert tc.disk_usage() == (1, 100)
    assert not old.exists() and new.exists()
    # Later calls don't walk the folder again.
    (new.parent / "7.png").write_bytes(b"y" * 50)
    assert tc.disk_usage() == (1, 100)

    # A fetched tile updates the count without a walk.
    class FakeReply:
        def __init__(self, data):
            self.data = data

        def readAll(self):
            return self.data

        def attribute(self, _a):
            return 200

        def error(self):
            return QNetworkReply.NoError

        def deleteLater(self):
            pass

    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QColor, QPixmap
    pm = QPixmap(4, 4)
    pm.fill(QColor("red"))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QBuffer.WriteOnly)
    pm.save(buf, "PNG")
    png = bytes(ba)
    reply = FakeReply(png)
    tc._inflight[reply] = (6, 2, 2)
    tc._nam = object()  # _pump must not create a real network manager
    tc._queue = []
    tc._done(reply)
    assert tc.disk_usage() == (2, 100 + len(png))
    assert QUrl and QNetworkRequest  # imported for the attribute enum


def test_tile_failures_are_bounded(app, tmp_path):
    from betterdashcams.gui import tiles as T

    tc = T.TileCache(folder=tmp_path / "tiles")
    long_ago = time.monotonic() - T.RETRY_AFTER_S - 1
    tc._failed = {(1, i, 0): long_ago for i in range(T.FAILED_MAX)}

    class Bad:
        def readAll(self):
            return b""

        def attribute(self, _a):
            return 500

        def error(self):
            return 1

        def errorString(self):
            return "boom"

        def deleteLater(self):
            pass

    r = Bad()
    tc._inflight[r] = (2, 0, 0)
    tc._nam = object()
    tc._done(r)
    assert len(tc._failed) == 1 and (2, 0, 0) in tc._failed


def test_map_canvas_forgets_routes_from_old_loads(app):
    from betterdashcams.gui.map_canvas import MapCanvas
    from betterdashcams.mapview.routes import TripRoute

    canvas = MapCanvas()

    def routes(n):
        out = []
        for i in range(n):
            r = TripRoute.__new__(TripRoute)
            r.points = []
            out.append(r)
        return out

    first = routes(20)
    canvas.set_routes(first, [])
    assert len(canvas._unit) == 20
    canvas.set_routes(first[:5], [])  # filtered: hidden ones stay cached
    assert len(canvas._unit) == 20
    del first
    second = routes(3)
    canvas.routes = []
    canvas.set_routes(second, [])
    gc.collect()
    assert len(canvas._unit) == 3


def test_route_map_point_lookup_is_binary_search(app):
    from betterdashcams.gui.route_map import RouteMap
    from betterdashcams.viewer.markers import Fix

    rm = RouteMap()
    rm.resize(300, 300)
    fixes = [Fix(float(t), None, 40 + t * 1e-5, -105 + t * 1e-5, None, None) for t in range(20000)]
    rm.set_data(TripData(fixes=fixes).finish())
    rm._project()
    assert rm._point_at(100.4) == rm._pts[100][1]
    assert rm._point_at(100.6) == rm._pts[101][1]
    assert rm._point_at(-10) is None and rm._point_at(30000) is None
    t0 = time.perf_counter()
    for i in range(5000):
        rm._point_at(i * 3.7)
    assert time.perf_counter() - t0 < 0.5


def test_quit_does_not_wait_for_a_stuck_worker(app):
    from PySide6.QtCore import QThreadPool
    from betterdashcams.gui.tasks import run_bg, wait_for_workers

    release = []
    pool = QThreadPool()
    run_bg(lambda: [time.sleep(0.01) for _ in iter(lambda: not release, False)],
           lambda _r: None, pool=pool)
    try:
        t0 = time.monotonic()
        assert wait_for_workers(200, pools=[pool]) is False
        assert time.monotonic() - t0 < 2
    finally:
        release.append(1)
    assert wait_for_workers(5000, pools=[pool]) is True
