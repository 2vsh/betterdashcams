"""Smoke tests for the desktop GUI. Skipped when PySide6 isn't installed."""

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QSettings  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a.setOrganizationName("betterdashcams-tests")
    a.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    yield a
    QSettings().clear()


def wait(app, cond, timeout=20):
    end = time.time() + timeout
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return cond()


def make_card(root):
    movie = root / "DCIM" / "Movie"
    (movie / "RO").mkdir(parents=True)
    names = ["2026_1204_125413_034200F.MP4", "2026_1204_125513_034201F.MP4",
             "2026_1204_165445_034220F.MP4"]
    for n in names:
        (movie / n).write_bytes(b"\0" * 10)
    (movie / "RO" / "2026_1204_125613_034202F.MP4").write_bytes(b"\0")
    (movie / "._2026_1204_125413_034200F.MP4").write_bytes(b"\0")
    return root


def test_job_progress_and_exit(app):
    from betterdashcams.gui.jobs import DONE, FAILED, JobManager
    script = "import sys\nfor i in range(1, 4): print(f'[{i}/3] step {i}')\nsys.exit(0)"
    jm = JobManager(program=[sys.executable, "-c", script])
    seen = []
    job = jm.submit("demo", [], on_finish=lambda j: seen.append(j.state))
    assert wait(app, lambda: seen)
    assert job.state == DONE and (job.done, job.total) == (3, 3)
    assert "[3/3] step 3" in job.log

    bad = jm.submit("bad", [])
    jm.program = [sys.executable, "-c", "raise SystemExit(2)"]  # takes effect for queued jobs
    assert wait(app, lambda: bad.state in (DONE, FAILED))


def test_job_cancel(app):
    from betterdashcams.gui.jobs import CANCELLED, JobManager
    jm = JobManager(program=[sys.executable, "-c", "import time; time.sleep(30)"])
    job = jm.submit("sleepy", [])
    queued = jm.submit("queued", [])
    assert wait(app, lambda: job.process is not None)
    jm.cancel(queued)
    jm.cancel(job)
    assert wait(app, lambda: job.finished is not None)
    assert job.state == CANCELLED and queued.state == CANCELLED


def test_main_window_scans_card(app, tmp_path):
    from betterdashcams.gui.app import MainWindow
    card = make_card(tmp_path / "card")
    win = MainWindow()
    win.ctx.set_card(str(card))
    assert wait(app, lambda: win.ctx.scan is not None)
    assert len(win.ctx.scan.videos) == 4  # AppleDouble file ignored
    card_page, combine_page = win.pages[0], win.pages[1]
    assert card_page.clips.rowCount() == 4
    assert [t.index for t in combine_page.trips] == [1, 2]
    assert combine_page.trips[0].locked_count == 1

    # Combine builds a `bdc combine` job with the same filters the table used.
    combine_page.output.set_path(str(tmp_path / "out"))
    combine_page.table.selectRow(0)
    win.ctx.jobs.program = [sys.executable, "-c", "pass"]
    combine_page._combine(selected=True, dry=True)
    job = win.ctx.jobs.jobs[-1]
    assert job.args[:2] == ["combine", str(card)]
    assert "--dry-run" in job.args and job.args[job.args.index("--trip") + 1] == "1"
    assert wait(app, lambda: job.finished is not None)
    win.close()


@pytest.mark.skipif(sys.platform == "win32", reason="uses os.setpgrp")
def test_job_cancel_kills_children(app):
    # Like `bdc combine` running ffmpeg: cancelling must stop the child too.
    from betterdashcams.gui.jobs import JobManager
    code = ("import os, subprocess, sys, time\n"
            "if os.environ.get('BDC_OWN_PROCESS_GROUP'): os.setpgrp()\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "print('child', p.pid, flush=True)\n"
            "time.sleep(30)\n")
    jm = JobManager(program=[sys.executable, "-c", code])
    job = jm.submit("parent", [])
    assert wait(app, lambda: any(l.startswith("child ") for l in job.log))
    child = int(next(l for l in job.log if l.startswith("child ")).split()[1])
    jm.cancel(job)
    assert wait(app, lambda: job.finished is not None)

    def gone():
        try:
            os.waitpid(child, os.WNOHANG)  # not our child; raises
        except ChildProcessError:
            pass
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return True
        # A killed but unreaped process shows as a zombie.
        try:
            return open(f"/proc/{child}/stat").read().split()[2] == "Z"
        except OSError:
            return True
    assert wait(app, gone, timeout=5)


def test_scan_reports_progress(app, tmp_path):
    from betterdashcams.gui.context import AppContext
    card = make_card(tmp_path / "card")
    ctx = AppContext()
    seen, failed = [], []
    ctx.scan_progress.connect(lambda d, t, m: seen.append((d, t, m)))
    ctx.scan_failed.connect(failed.append)
    ctx.set_card(str(card))
    assert wait(app, lambda: ctx.scan is not None)
    assert seen[0][1] == 0  # starts as "busy" while listing folders
    assert seen[-1][:2] == (4, 4)  # ends on every file read
    assert not failed and not ctx.scanning


def test_empty_or_missing_card_does_not_hang(app, tmp_path):
    from betterdashcams.gui.app import MainWindow
    win = MainWindow()
    win.ctx.set_card(str(tmp_path / "nope"))
    assert not win.ctx.scanning and win.scan_bar.isHidden()
    assert "not found" in win.statusBar().currentMessage()
    win.ctx.set_card("")
    assert not win.ctx.scanning
    assert "No card selected" in win.statusBar().currentMessage()
    win.close()


def _real_clip(path, seconds, freq):
    import shutil
    import subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size=160x90:rate=30:duration={seconds}", "-f", "lavfi", "-i",
                    f"sine=frequency={freq}:duration={seconds}:sample_rate=16000",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
                    str(path)], check=True)


def test_viewer_plays_trip_across_clips(app, tmp_path):
    pytest.importorskip("PySide6.QtMultimedia")
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.viewer import ViewerPage
    movie = tmp_path / "card" / "DCIM" / "Movie"
    _real_clip(movie / "2026_1204_165410_034200F.MP4", 2, 400)
    _real_clip(movie / "RO" / "2026_1204_165412_034201F.MP4", 2, 600)
    win = MainWindow()
    win.ctx.set_card(str(tmp_path / "card"))
    assert wait(app, lambda: win.ctx.scan is not None)
    page = next(p for p in win.pages if isinstance(p, ViewerPage))
    win.nav.setCurrentRow(win.pages.index(page))
    assert page.trip_box.count() == 2  # placeholder + one trip
    page.trip_box.setCurrentIndex(1)
    page._trip_chosen()
    assert wait(app, lambda: page.tl is not None)
    assert [s.locked for s in page.tl.segments] == [False, True]
    assert wait(app, lambda: page.data.lane_counts()["locked"] == 1)
    page._seek(1.0)
    page.player.play()
    assert wait(app, lambda: page.player.current_time() > 2.4, timeout=15)
    assert page.player.active.media.name == "2026_1204_165412_034201F.MP4"
    page._seek(0.5)  # back into the first clip, held by the other player
    assert wait(app, lambda: page.player.active.media.name.endswith("034200F.MP4"))
    page.player.pause()
    win.close()


def test_viewer_takes_markers_from_other_pages(app, tmp_path):
    pytest.importorskip("PySide6.QtMultimedia")
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.viewer import ViewerPage
    from betterdashcams.viewer.timeline import from_clips
    from betterdashcams.clips import scan_card
    card = make_card(tmp_path / "card")
    win = MainWindow()
    page = next(p for p in win.pages if isinstance(p, ViewerPage))
    page.set_timeline(from_clips(scan_card(card)[:2]))
    assert wait(app, lambda: page.data.lane_counts()["locked"] == 0 and page.source_label.text()
                and "reading" not in page.source_label.text())
    win.ctx.add_timeline_markers([{"kind": "search", "label": "dog", "time": "2026-12-04T12:54:20"}])
    assert [m.label for m in page.visible if m.lane == "search"] == ["dog"]
    page._load_data()  # reloading events keeps them
    assert wait(app, lambda: "reading" not in page.source_label.text())
    assert page.data.lane_counts()["search"] == 1
    win.ctx.clear_timeline_markers()
    assert page.data.lane_counts()["search"] == 0
    win.close()


def test_copy_selected_rows(app):
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtCore import QItemSelectionModel
    from betterdashcams.gui.widgets import DataTable, table_text
    t = DataTable(["Time", "Clip", "Text"])
    t.set_rows([["12:00:01", "a", "hello\tthere"], ["12:00:05", "b", "turn left"],
                ["12:00:09", "c", "red light"]])
    t.selectRow(0)
    t.selectionModel().select(t.model().index(2, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    assert table_text(t) == "12:00:01\ta\thello there\n12:00:09\tc\tred light\n"
    assert table_text(t, headers=True).startswith("Time\tClip\tText\n")
    assert table_text(t, columns=[2]) == "hello there\nred light\n"
    t.setRowHidden(2, True)  # filtered out rows are not copied
    assert table_text(t) == "12:00:01\ta\thello there\n"
    t.actions()[0].trigger()  # the Cmd/Ctrl+C action
    assert QGuiApplication.clipboard().text() == "12:00:01\ta\thello there\n"


def test_viewer_incident_report_args(app, tmp_path):
    pytest.importorskip("PySide6.QtMultimedia")
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.viewer import ViewerPage
    from betterdashcams.viewer.timeline import from_clips
    from betterdashcams.clips import scan_card
    card = make_card(tmp_path / "card")
    win = MainWindow()
    page = next(p for p in win.pages if isinstance(p, ViewerPage))
    assert page.report_args() is None  # no trip yet
    page.set_timeline(from_clips(scan_card(card)[:2]))
    seg = page.tl.segments[1]
    args = page.report_args(seg.offset + 12.5)
    assert args[:4] == ["report", str(seg.source), "--at", "12.50"]
    win.close()
