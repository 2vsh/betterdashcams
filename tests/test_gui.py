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
    from betterdashcams.gui.pages import CardPage, CombinePage
    card_page = next(p for p in win.pages if isinstance(p, CardPage))
    combine_page = next(p for p in win.pages if isinstance(p, CombinePage))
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
    assert "--dry-run" in job.args and job.args[job.args.index("--trip") + 1] == combine_page.trips[0].label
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
    win.ctx.set_card(str(tmp_path / "nope"))  # checked off the UI thread now
    assert wait(app, lambda: not win.ctx.scanning)
    assert win.scan_bar.isHidden()
    assert "not found" in win.statusBar().currentMessage()
    win.ctx.set_card("")
    assert not win.ctx.scanning
    assert "No card found" in win.statusBar().currentMessage()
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
    # While they're read the lanes say "…" rather than a misleading "(0)".
    assert page.lane_boxes["brake"].text().endswith("(…)")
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


def test_import_page_auto_imports_and_checks(app, tmp_path, monkeypatch):
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.importer import ImportPage
    from betterdashcams.importer import volumes
    from betterdashcams.library import Library
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    card = make_card(tmp_path / "card")
    lib_root = tmp_path / "lib"
    win = MainWindow()
    page = next(p for p in win.pages if isinstance(p, ImportPage))
    page.watch.setChecked(False)
    app.processEvents()  # let the first card poll start
    assert wait(app, lambda: not page.polling)
    page.library.set_path(str(lib_root))
    page.reserve.setValue(0)
    page.auto.setChecked(True)
    for box in (page.do_combine, page.do_transcribe, page.do_highlights):
        box.setChecked(False)
    before = sorted((p, p.stat().st_mtime) for p in card.rglob("*"))

    vol = volumes.Volume(card, "CARD")
    page._cards_found([vol], {str(card)})  # as if the card was just plugged in
    assert wait(app, lambda: not page.importing and Library(lib_root).history(), timeout=60)
    lib = Library(lib_root)
    assert len(lib.clips()) == 4
    assert "Import ok" in page.banner.text(), page.banner.text()
    assert sorted((p, p.stat().st_mtime) for p in card.rglob("*")) == before
    # Still plugged in: no second import.
    def imports():  # bdc subprocess jobs (in-app reads may come and go)
        return [j for j in win.ctx.jobs.jobs if not j.in_app]
    jobs = len(imports())
    page._cards_found([vol], {str(card)})
    app.processEvents()
    assert len(imports()) == jobs, [(j.title, j.args) for j in imports()]

    assert wait(app, lambda: page.plans.get(str(card)) is not None)
    assert page.card_table.rowCount() == 1
    page.card_table.selectRow(0)
    page._check_selected()
    assert wait(app, lambda: str(card) in page.checks, timeout=60)
    assert "safe to wipe" in page.banner.text()
    assert wait(app, lambda: page.history.rowCount() == 2)

    # Follow-up jobs are queued for new footage.
    page.do_combine.setChecked(True)
    (card / "DCIM/Movie/2026_1205_080000_034300F.MP4").write_bytes(b"n" * 10)
    win.ctx.jobs.program = [sys.executable, "-m", "betterdashcams"]
    page._import(vol)
    assert wait(app, lambda: any(j.title == "Combine 2026-12-05" for j in win.ctx.jobs.jobs),
                timeout=60)
    for j in win.ctx.jobs.active():
        win.ctx.jobs.cancel(j)
    assert wait(app, lambda: not win.ctx.jobs.running())
    win.close()


def _widest(win):
    """Which widgets make each too-wide page wide (for the failure message)."""
    hint = win.minimumSizeHint()
    out = {"window": (hint.width(), hint.height())}
    for p in win.pages:
        w = p.minimumSizeHint().width()
        if w > 1000 or p.minimumSizeHint().height() > 600:
            leaves = sorted(((c.minimumSizeHint().width(), type(c).__name__,
                              (c.text() if hasattr(c, "text") and callable(c.text) else "")[:30])
                             for c in p.findChildren(QtWidgets.QWidget)
                             if c.minimumSizeHint().width() > 150 and not c.children()),
                            reverse=True)[:6]
            out[p.title] = (w, leaves)
    return out


# A MacBook: 1280 wide, and the window (title bar and menu bar aside) must fit
# 1512x982 (Jace's) or a 13" Air. Qt's offscreen fonts on macOS measure bigger.
LAPTOP_W, LAPTOP_H = 1280, (880 if sys.platform == "darwin" else 800)


def assert_fits_laptop(win):
    hint = win.minimumSizeHint()
    assert hint.width() <= LAPTOP_W and hint.height() <= LAPTOP_H, _widest(win)
    # Pages scroll rather than grow the window; still, none should need a
    # sideways scrollbar on a laptop.
    nav = win.nav.width()
    for p in win.pages:
        assert p.minimumSizeHint().width() + nav <= LAPTOP_W, (p.title, _widest(win))


@pytest.mark.skipif(sys.platform == "win32", reason="Qt's offscreen platform on Windows "
                    "has no real fonts: text measures about twice as wide as on screen")
def test_window_fits_a_laptop_screen(app):
    # Every page must fit a 1280 px wide screen (the Trip Viewer once forced ~1600 px).
    from betterdashcams.gui.app import MainWindow
    QSettings().clear()
    QSettings().setValue("card", "C:/Users/someone/AppData/Local/Temp/a/rather/long/path/to/"
                                 "the/dashcam/card/that/must/not/widen/the/window")
    win = MainWindow()
    win.show()
    # The (missing) card is checked off the UI thread; wait for that to report.
    assert wait(app, lambda: "not found" in win.statusBar().currentMessage())
    assert_fits_laptop(win)
    # F1 still finds the page on screen inside its scroll area.
    win.show_page("Map")
    assert win.current_page().title == "Map"
    win.close()


def test_saved_window_bigger_than_the_screen_is_fitted(app):
    from betterdashcams.gui.app import MainWindow
    QSettings().clear()
    win = MainWindow()
    win.resize(4000, 3000)  # e.g. saved on a big monitor, or grown by a too-wide page
    win.move(-500, -500)
    win.fit_screen()
    avail, hint = win.screen().availableGeometry(), win.minimumSizeHint()
    # Offscreen "screens" are 800x600, smaller than the window can go: then its minimum.
    assert win.width() == max(avail.width(), hint.width())
    assert win.height() == max(avail.height() - 30, hint.height())
    assert win.x() >= avail.left() and win.y() >= avail.top()
    win.close()


def test_job_end_is_reported_and_layout_remembered(app):
    from PySide6.QtWidgets import QSplitter

    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.jobs import FAILED
    QSettings().clear()  # no card, so no scan message replaces the job's
    win = MainWindow()
    win.show()
    win.ctx.jobs.program = [sys.executable, "-c", "print('boom'); raise SystemExit(3)"]
    job = win.ctx.jobs.submit("Broken thing", [])
    assert wait(app, lambda: job.finished is not None)
    msg = win.statusBar().currentMessage()
    assert job.state == FAILED and "Broken thing" in msg and "failed" in msg and "boom" in msg
    assert "1 failed" in win.jobs_btn.text()
    assert win.jobs_panel.selected() is job  # its log is on screen

    # Ctrl+J hides the Jobs panel; the choice and splitter positions survive a restart.
    win.jobs_dock.toggleViewAction().trigger()
    assert not win.jobs_dock.isVisible()
    viewer = next(p for p in win.pages if p.title == "Trip Viewer")
    split = viewer.findChildren(QSplitter)[0]
    split.setSizes([900, 300])
    sizes = split.sizes()
    win.close()

    again = MainWindow()
    again.show()
    app.processEvents()
    assert not again.jobs_dock.isVisible()
    viewer = next(p for p in again.pages if p.title == "Trip Viewer")
    assert viewer.findChildren(QSplitter)[0].sizes() == sizes
    again.jobs_dock.show()
    again.close()
    QSettings().clear()


def test_viewer_shows_360_clips_as_a_flat_view(app, tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtMultimedia")
    import shutil
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    from test_spherical import make_insv
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.viewer import ViewerPage
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path / "cache" / "decode"))
    cam = tmp_path / "card" / "DCIM" / "Camera01"
    make_insv(cam / "VID_20230115_143022_00_001.insv", seconds=2)
    make_insv(cam / "VID_20230115_143024_00_002.insv", seconds=2)
    win = MainWindow()
    win.ctx.set_card(str(tmp_path / "card"))
    assert wait(app, lambda: win.ctx.scan is not None)
    page = next(p for p in win.pages if isinstance(p, ViewerPage))
    win.nav.setCurrentRow(win.pages.index(page))
    page.trip_box.setCurrentIndex(1)
    page._trip_chosen()
    assert wait(app, lambda: page.tl is not None and page.tl.view == "front", timeout=60)
    assert page.view_box.isVisibleTo(page) and page.view_status.isVisibleTo(page)
    if sys.platform != "win32":  # offscreen Windows fonts measure twice as wide
        # The long trip line ("... 360 footage, front view (1/3 pieces ready)") wraps:
        # on a MacBook it once made the window 1901 pt wide, past the screen.
        app.processEvents()
        assert_fits_laptop(win)
    pieces = page.tl.chunk_files
    assert pieces and all(p.parent.name == "flat360" and ".front." in p.name for p in pieces)
    # Pieces are made as a visible job; the player picks each up when ready.
    assert wait(app, lambda: not page._not_ready and page._view_job is None, timeout=60)
    assert all(p.exists() for p in pieces)
    assert "view ready for the whole trip" in page.view_status.text()
    assert "360 footage, front view" in page.source_label.text()
    assert page.player.active.media in pieces and not page.player.active.waiting
    page.view_box.setCurrentText("rear")
    page._view_changed()
    assert wait(app, lambda: page.tl.view == "rear", timeout=60)
    assert all(".rear." in p.name for p in page.tl.chunk_files)
    assert wait(app, lambda: not page._not_ready and page._view_job is None, timeout=60)
    win.close()


def _contrast(a, b):
    def lum(c):
        ch = [x / 255 for x in (c.red(), c.green(), c.blue())]
        ch = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in ch]
        return 0.2126 * ch[0] + 0.7152 * ch[1] + 0.0722 * ch[2]
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def test_brake_red_stays_readable(app):
    from PySide6.QtGui import QColor, QPalette
    from betterdashcams.gui.timeline_bar import LANE_COLORS, lane_color
    assert LANE_COLORS["brake"].lower() == "#8a0303"  # blood red
    assert LANE_COLORS["brake"] != LANE_COLORS["locked"]
    for bg in ("#ffffff", "#ececec", "#e9ecef", "#1e1e1e", "#2d2d2d", "#353535"):  # light + dark UI
        pal = QPalette()
        pal.setColor(QPalette.Window, QColor(bg))
        for lane in ("brake", "locked"):
            assert _contrast(QColor(lane_color(lane, pal)), QColor(bg)) >= 4.5, (lane, bg)
    dark = QPalette()
    dark.setColor(QPalette.Window, QColor("#2d2d2d"))
    assert lane_color("brake", dark) != lane_color("locked", dark)


def _plug(monkeypatch, *roots):
    from betterdashcams.importer import volumes
    vols = [volumes.Volume(r, r.name) for r in roots]
    monkeypatch.setattr(volumes, "mounted_volumes", lambda: list(vols))
    return vols


@pytest.mark.parametrize("files,brand", [
    (["DCIM/Camera01/VID_20251201_101500_00_001.insv",
      "DCIM/Camera01/LRV_20251201_101500_11_001.lrv"], "Insta360"),
    (["DCIM/Movie/2026_1204_125413_034200F.MP4"], "Viofo / Novatek"),
    (["BlackVue/Record/20230115_143022_NF.mp4"], "BlackVue"),
    (["TeslaCam/RecentClips/2023-01-15_14-30-22-front.mp4"], "Tesla"),
    (["DCIM/100GOPRO/GX010001.MP4"], "GoPro"),
])
def test_card_bar_picks_up_a_plugged_in_card(app, tmp_path, monkeypatch, files, brand):
    """Every page reads the card at the top: it must find the card on its own,
    the way the Import page does (Jace's Insta360 X5 was only found there)."""
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages import CardPage
    from betterdashcams.gui.pages.importer import ImportPage
    QSettings().remove("card")
    QSettings().remove("card/present")
    card = tmp_path / "X5"
    for f in files:
        (card / f).parent.mkdir(parents=True, exist_ok=True)
        (card / f).write_bytes(b"\0")
    _plug(monkeypatch, card)
    win = MainWindow()
    try:
        assert wait(app, lambda: win.ctx.card == str(card) and win.ctx.scan is not None)
        assert win.card.path() == str(card)
        assert win.ctx.detected.cards[0].brand == brand
        assert len(win.ctx.scan.videos) >= 1
        card_page = next(p for p in win.pages if isinstance(p, CardPage))
        assert card_page.clips.rowCount() >= 1
        # The Import page shows the same card from the same detection.
        imp = next(p for p in win.pages if isinstance(p, ImportPage))
        imp.watch.setChecked(True)
        win.ctx.poll_cards()
        assert wait(app, lambda: [c.root for c in imp.cards] == [card])
    finally:
        win.close()


def test_card_bar_switches_when_saved_card_is_gone_or_new_card_arrives(app, tmp_path, monkeypatch):
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.importer import volumes
    viofo = make_card(tmp_path / "viofo")
    insta = tmp_path / "insta"
    (insta / "DCIM" / "Camera01").mkdir(parents=True)
    (insta / "DCIM" / "Camera01" / "VID_20251201_101500_00_001.insv").write_bytes(b"\0")
    lib = make_card(tmp_path / "library")

    # Saved card was on a drive letter that is gone; another card is plugged in.
    QSettings().setValue("card", str(tmp_path / "E-drive-gone"))
    QSettings().setValue("card/present", ["insta"])  # was already plugged in last time
    vols = _plug(monkeypatch, insta)
    win = MainWindow()
    try:
        assert wait(app, lambda: win.ctx.card == str(insta))

        # Browsing the library with the card left in: kept.
        win.ctx.set_card(str(lib))
        win.ctx.poll_cards()
        assert wait(app, lambda: not win.ctx.polling_cards)
        win.ctx.poll_cards()
        assert wait(app, lambda: not win.ctx.polling_cards)
        assert win.ctx.card == str(lib)

        # A card plugged in now: shown.
        vols.append(volumes.Volume(viofo, "viofo"))
        win.ctx.poll_cards()
        assert wait(app, lambda: win.ctx.card == str(viofo))

        # Detect button with the current card still in: stays.
        win.detect_btn.click()
        assert wait(app, lambda: not win.ctx.polling_cards)
        assert win.ctx.card == str(viofo)

        # Typed a folder that isn't there, nothing changed: left alone until Detect.
        win.ctx.set_card(str(tmp_path / "typo"))
        win.ctx.poll_cards()
        assert wait(app, lambda: not win.ctx.polling_cards)
        assert win.ctx.card == str(tmp_path / "typo")
        win.detect_btn.click()
        assert wait(app, lambda: win.ctx.card in (str(insta), str(viofo)))
    finally:
        win.close()
        QSettings().remove("card")
        QSettings().remove("card/present")


def test_card_page_counts_real_clip_lengths(app, tmp_path):
    # Insta360 X5 recordings are up to 26 min per file: the card overview once
    # counted every clip as one minute ("3 (0.1 h)", "Recorded 1 min").
    from pathlib import Path

    from betterdashcams.clips import parse_name
    from betterdashcams.gui.context import AppContext, CardScan
    from betterdashcams.gui.pages.card import CardPage
    cam = Path("/card/DCIM/Camera01")
    clips = [parse_name(cam / n) for n in ("VID_20261208_181530_00_002.insv",
                                           "VID_20261208_181530_00_003.insv",
                                           "VID_20261208_181530_00_004.insv")]
    for c, secs in zip(clips, (1575.0, 1575.0, 450.0)):
        c.duration = secs
    page = CardPage(AppContext())
    page.on_card_scanned(CardScan(Path("/card"), clips))
    stats = dict(zip(page.stats._keys, (v.text() for v in page.stats._values)))
    assert "3 (1.0 h)" in stats["Drive clips"]
    assert "read from the files" in stats["Lengths"]
    day = [page.days.item(0, c).text() for c in range(page.days.columnCount())]
    assert day[page.days.columnCount() - 2] == "1:00:00"  # Recorded
    lengths = [page.clips.item(r, 1).text() for r in range(page.clips.rowCount())]
    assert sorted(lengths) == ["26:15", "26:15", "7:30"]

    # A dashcam clip that was not probed still counts as a minute, and says so.
    dash = parse_name(Path("/card/DCIM/Movie/2026_1204_125413_034200F.MP4"))
    page.on_card_scanned(CardScan(Path("/card"), [dash]))
    stats = dict(zip(page.stats._keys, (v.text() for v in page.stats._values)))
    assert "1 (0.0 h)" in stats["Drive clips"] and "60 s assumed for 1 of 1" in stats["Lengths"]


def test_map_explains_trips_without_gps():
    from pathlib import Path
    from types import SimpleNamespace

    from betterdashcams.gui.pages.map import empty_map_text

    def route(name, points=()):
        return SimpleNamespace(points=list(points), clips=[SimpleNamespace(path=Path(name))])
    x5 = [route("VID_20261208_181530_00_002.insv"), route("VID_20261208_190000_00_005.insv")]
    text = empty_map_text(x5, no_gps=2)
    assert "None of the 2 trips has GPS" in text and "GPS remote" in text
    assert "Insta360" not in empty_map_text([route("2026_1204_125413_034200F.MP4")], 1)
    assert "Loosen the filters" in empty_map_text([route("a.MP4", [1])], 0)
    assert "Pick the card" in empty_map_text([], 0)


def test_clips_from_any_page_open_in_their_trip(app, tmp_path):
    """Card, Trips & Combine, Transcribe and Event Search rows play in the Trip
    Viewer inside the clip's card trip (not the system player at 0:00), and
    a trip key from Map/Stats selects that trip in the viewer's list."""
    pytest.importorskip("PySide6.QtMultimedia")
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.card import CardPage
    from betterdashcams.gui.pages.viewer import ViewerPage
    movie = tmp_path / "card" / "DCIM" / "Movie"
    _real_clip(movie / "2026_1204_165410_034200F.MP4", 2, 400)
    _real_clip(movie / "2026_1204_165412_034201F.MP4", 2, 600)
    _real_clip(movie / "2026_1204_185410_034300F.MP4", 2, 500)  # a later trip
    win = MainWindow()
    win.ctx.set_card(str(tmp_path / "card"))
    assert wait(app, lambda: win.ctx.scan is not None)
    viewer = next(p for p in win.pages if isinstance(p, ViewerPage))
    card = next(p for p in win.pages if isinstance(p, CardPage))
    win.nav.setCurrentRow(win.pages.index(card))
    assert viewer.trip_box.count() == 3  # placeholder + two trips

    row = next(r for r in range(card.clips.rowCount())
               if card.clips.payload(r).path.name.endswith("034201F.MP4"))
    actions = [label for label, _ in card.clips.row_actions([card.clips.payload(row)])]
    assert actions[0] == "Play in the Trip Viewer"
    assert any("system player" in a for a in actions)
    card._open(row)  # = double-click
    assert win.current_page() is viewer
    assert wait(app, lambda: viewer.tl is not None and len(viewer.tl.segments) == 2)
    assert viewer.trip_box.currentData() == viewer.trip_of(movie / "2026_1204_165412_034201F.MP4")
    from betterdashcams.gui.app import NAV_STATUS
    assert win.nav.item(win.pages.index(viewer)).data(NAV_STATUS).endswith("0:04")

    # A trip key as Map/Stats send it (QComboBox.findData can't match tuples).
    other = viewer.trip_of(movie / "2026_1204_185410_034300F.MP4")
    win.ctx.open_in_viewer({"key": other, "clips": [], "source": "", "offset": 0})
    assert viewer.trip_box.currentData() == other
    assert wait(app, lambda: len(viewer.tl.segments) == 1)
    win.close()


def test_sidebar_shows_what_each_page_has(app, tmp_path):
    from betterdashcams.gui.app import NAV_STATUS, MainWindow
    card = make_card(tmp_path / "card")
    win = MainWindow()
    win.ctx.set_card(str(card))
    assert wait(app, lambda: win.ctx.scan is not None)
    status = {p.title: win.nav.item(i).data(NAV_STATUS) for i, p in enumerate(win.pages)}
    assert status["Card"].startswith("4 clips · 1 day")
    assert "locked" in status["Card"]
    assert status["Trips & Combine"].startswith("2 trips")
    assert "Card" in win.nav.item(1).text() and status["Card"] in win.nav.item(1).toolTip()
    win.ctx.update_notice.emit("Update available: 3 new commit(s) on main")
    i = next(i for i, p in enumerate(win.pages) if p.title == "Updates")
    assert win.nav.item(i).data(NAV_STATUS) == "⬆ 3 new commit(s)"
    if sys.platform != "win32":  # offscreen Windows fonts measure ~2x (see the test above)
        assert_fits_laptop(win)
    win.close()
