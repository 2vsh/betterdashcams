"""Indexing progress, stopping mid-index and resuming, and jobs outliving the app."""

import json
import os
import subprocess
import sys
import textwrap
import time

import pytest

from betterdashcams.search.progress import IndexProgress

_KEEP = []  # a JobManager that ran a QProcess must outlive the test (GC crashes later GUI tests)

LINES = [
    "Finding clips in /Volumes/Untitled...",
    "Downloading google/siglip2-base-patch16-384: 812 / 1,503 MB (54%), 1:12",
    "Loading google/siglip2-base-patch16-384 on Apple GPU (mps) (the first run downloads it)...",
    "400 videos selected, 58 already indexed, 342 to do",
    "Indexing 342 videos, starting with 2026_1204_125413_034200F (the first one takes longest)",
    "[1/342] 2026_1204_125413_034200F  60 frames (keyframes) decode 4.1s embed 2.0s  10x realtime  eta 57 min",
    "[2/342] 2026_1204_125513_034201F: FAILED no frames decoded (empty or broken file)",
]


def test_progress_follows_the_index_output():
    p = IndexProgress()
    assert p.feed(LINES[0]) and p.fraction() is None
    p.feed(LINES[1])
    assert p.downloading and p.dl_mb == 812 and p.dl_total_mb == 1503
    assert p.fraction() == pytest.approx(812 / 1503)
    p.feed(LINES[2])
    assert not p.downloading and p.device == "Apple GPU (mps)"
    p.feed(LINES[3])
    p.feed(LINES[4])
    assert (p.already, p.total, p.done) == (58, 342, 0) and p.current == "2026_1204_125413_034200F"
    p.feed(LINES[5])
    assert (p.done, p.realtime, p.eta_min, p.current) == (1, 10, 57, "")
    p.feed(LINES[6])
    assert p.done == 2 and p.failed == 1 and "no frames" in p.last_error
    assert not p.feed("some other log line")
    p.feed("Indexed 1 videos (60 frames), 58 already done, 1 failed -> /idx")
    assert p.finished


def test_stopped_run_is_detected_and_resumed(tmp_path):
    np = pytest.importorskip("numpy")
    from betterdashcams.search import index as ix
    d = tmp_path / "idx"
    ix.write_entry(d, "done", {"model": "m", "step": 1.0}, times=[0.0], emb=np.ones((1, 4)),
                   speed=[0.0], thumbs=[b"x"])
    # Killed mid-clip: frames written under a temporary name, no .json yet; or
    # the .npz renamed but the .json (written last) still a temp file.
    (d / "half.tmp.npz").write_bytes(b"partial")
    np.savez(d / "nojson.npz", t=np.zeros(1))
    (d / "nojson.json.tmp").write_text("{")
    assert not ix.needs_index(d, "done", "m", 1.0)
    assert ix.needs_index(d, "half", "m", 1.0) and ix.needs_index(d, "nojson", "m", 1.0)
    assert ix.clean_partial(d) == 2
    assert not list(d.glob("*.tmp*")) and not list(d.glob("*.json.tmp"))
    assert json.loads((d / "done.json").read_text())["model"] == "m"


def test_job_stops_when_the_app_is_gone(tmp_path):
    """A `bdc` job whose app crashed or was force-quit ends itself (and its children)."""
    pidfile = tmp_path / "child.pid"
    child = textwrap.dedent(f"""
        import os, time
        from betterdashcams.parentwatch import watch_parent
        open({str(pidfile)!r}, "w").write(str(os.getpid()))
        watch_parent(interval=0.2)
        time.sleep(60)
    """)
    app = textwrap.dedent(f"""
        import os, subprocess, sys, time
        env = dict(os.environ, BDC_PARENT_PID=str(os.getpid()))
        subprocess.Popen([sys.executable, "-c", {child!r}], env=env)
        time.sleep(60)
    """)
    parent = subprocess.Popen([sys.executable, "-c", app])
    end = time.time() + 20
    while time.time() < end and not pidfile.exists():
        time.sleep(0.1)
    pid = int(pidfile.read_text())
    parent.kill()  # like a crash or force-quit: no chance to cancel its jobs
    parent.wait()
    end = time.time() + 15
    while time.time() < end and _alive(pid):
        time.sleep(0.2)
    assert not _alive(pid), "the job kept running after its app was gone"


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        from betterdashcams.parentwatch import parent_alive
        return parent_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # Reap it if it is our zombie (it isn't: its parent was the killed app).
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except OSError:
        return True


def test_gui_shows_index_progress_and_quit_warning(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    from betterdashcams.gui import search_service
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.context import AppContext
    from betterdashcams.gui.pages.search import SearchPage

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("betterdashcams-tests")
    app.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    (tmp_path / "idx").mkdir()
    QSettings().setValue(search_service.SETTINGS_INDEX, str(tmp_path / "idx"))
    svc = search_service.SearchService()
    svc.missing = lambda: []
    monkeypatch.setattr(search_service, "_service", svc)

    fake = tmp_path / "fakebdc.py"
    fake.write_text("import time\nfor l in %r:\n    print(l, flush=True)\ntime.sleep(30)\n" % LINES)
    ctx = AppContext()
    _KEEP.append(ctx)
    ctx.jobs.program = [sys.executable, str(fake)]
    ctx.card = str(tmp_path)
    page = SearchPage(ctx)
    page._index_card()
    end = time.time() + 15
    while time.time() < end and (page.progress is None or page.progress.done < 2):
        app.processEvents()
    job = page._index_job
    try:
        assert not page.prog_box.isHidden() and "Indexing clips" in page.prog_phase.text()
        assert page.prog_count.text().startswith("2 / 342 clips")
        detail = page.prog_detail.text()
        assert "1 failed" in detail and "58 already indexed" in detail and "min left" in detail
        assert not page.index_btn.isEnabled() and page.empty_box.isHidden()
        assert not page.search_btn.isEnabled()
        msg = MainWindow.quit_message([job])
        assert "Index for event search (2/342)" in msg and "carries on" in msg
        page._cancel_index()
        end = time.time() + 10
        while time.time() < end and job.state == "running":
            app.processEvents()
        assert job.state == "cancelled" and page.prog_box.isHidden() and page.index_btn.isEnabled()
    finally:
        if job.state == "running":
            ctx.jobs.cancel(job)
        if job.process is not None:
            job.process.waitForFinished(5000)
        for _ in range(20):
            app.processEvents()
        QSettings().clear()
