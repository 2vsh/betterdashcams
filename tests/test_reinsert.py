"""A card that was imported before goes back in with new footage.

What the camera did meanwhile: recorded more of the last trip, a new day,
and locked a clip that had already been imported (moved it Movie -> RO).
The second import must copy only the new clips, move the locked one inside
the library, re-join the trip that grew, keep earlier highlights, and the
Map and Stats must show the new clips without a manual reload.
"""
import datetime as dt
import json
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from betterdashcams import synthetic
from betterdashcams.cli import main
from betterdashcams.library import Library

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="needs ffmpeg")


def snap(root):
    return {p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in root.rglob("*") if p.is_file()}


def camera_keeps_recording(card):
    """What the camera does between two imports (the card is the camera's,
    so this is the only place a test writes to it)."""
    t107 = card.clip(107).start
    new = [synthetic.ClipSpec(t107 + dt.timedelta(seconds=10), 108, 10, speeds=[30.0] * 10),
           synthetic.ClipSpec(t107 + dt.timedelta(seconds=20), 109, 10,
                              speeds=[30.0] * 5 + [10.0] * 5),
           synthetic.ClipSpec(dt.datetime(2026, 12, 6, 9, 0), 110, 10, speeds=[40.0] * 10)]
    synthetic.write_card(card.root, new, junk=False, origin=(41.9, -87.6))
    src = card.path(card.clip(102))
    (src.parent / "RO").mkdir(exist_ok=True)
    os.replace(src, src.parent / "RO" / src.name)


@pytest.fixture()
def card(tmp_path):
    return synthetic.default_card(tmp_path / "card", seconds=10)


def test_reinserted_card_imports_only_new_footage(card, tmp_path, capsys):
    lib_root = tmp_path / "lib"
    args = ["import", str(card.root), "-l", str(lib_root), "--reserve-gb", "0",
            "--then", "combine,highlights"]
    assert main(args) == 0
    first = capsys.readouterr().out
    assert "Refusing" not in first  # follow-ups may write into the library
    lib = Library(lib_root)
    combined = lib.combined / "trip_2026-12-05_080000_F.json"
    assert len(json.loads(combined.read_text())["clips"]) == 1
    moments = json.loads((lib.highlights / "highlights.json").read_text())["moments"]
    assert [m["start"][:10] for m in moments] == ["2026-12-04"]  # the hard brake
    old = snap(lib.dcim)

    camera_keeps_recording(card)
    card_before = snap(card.root)
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "3 copied" in out and "1 moved to RO" in out, out
    assert snap(card.root) == card_before  # the card is only read

    # Nothing already imported was copied again; the locked clip moved.
    now = snap(lib.dcim)
    name = card.clip(102).rel.split("/")[-1]
    moved_from, moved_to = f"Movie/{name}", f"Movie/RO/{name}"
    assert moved_from not in now and now[moved_to] == old[moved_from]
    assert all(now[k] == v for k, v in old.items() if k != moved_from)
    by_seq = {c.seq: c for c in lib.clips()}
    assert by_seq[102].locked and by_seq[102].rel.endswith(moved_to)
    assert all(by_seq[s].gps_points == 10 for s in (108, 109, 110))

    # The trip that grew was joined again; the new day got its own.
    assert len(json.loads(combined.read_text())["clips"]) == 3
    assert (lib.combined / "trip_2026-12-06_090000_F.mp4").exists()
    # Highlights of the new days were added, the earlier day's kept.
    moments = json.loads((lib.highlights / "highlights.json").read_text())["moments"]
    assert "2026-12-04" in [m["start"][:10] for m in moments]

    # Map and Stats read the new clips from the library (no file reads).
    from betterdashcams.mapview.routes import LibraryGpsSource, build_routes
    src = LibraryGpsSource(lib)
    routes = build_routes([c.as_clip() for c in lib.clips()], source=src)
    assert src.misses == 0
    trip = next(r for r in routes if r.clips[0].start.date() == dt.date(2026, 12, 5))
    assert [c.seq for c in trip.clips] == [107, 108, 109] and trip.points
    from betterdashcams.stats.core import compute_trips
    days = {t.clips[0].start.date() for t in compute_trips(lib)}
    assert dt.date(2026, 12, 6) in days

    # Safe to wipe once the new clips are in.
    assert main(["import-check", str(card.root), "-l", str(lib_root)]) == 0
    assert "SAFE TO WIPE" in capsys.readouterr().out


def wait(app, cond, timeout=60):
    end = time.time() + timeout
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.01)
    app.processEvents()
    return cond()


def test_app_imports_a_reinserted_card_by_itself(card, tmp_path, monkeypatch):
    """In the app: unplug, the camera records more, plug in again. Import
    starts on its own, follow-ups run, and the Map shows the new trip."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.jobs import DONE
    from betterdashcams.gui.pages.importer import ImportPage
    from betterdashcams.gui.pages.map import MapPage
    from betterdashcams.importer import volumes
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("betterdashcams-tests")
    app.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    lib_root = tmp_path / "lib"
    monkeypatch.setenv("BDC_LIBRARY", str(lib_root))
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    win = MainWindow()
    win.show()  # pages on screen refresh at once, as in the app
    win.ctx.jobs.program = [sys.executable, "-m", "betterdashcams"]
    page = next(p for p in win.pages if isinstance(p, ImportPage))
    mp = next(p for p in win.pages if isinstance(p, MapPage))
    mp.tiles_box.setChecked(False)
    mp.source_box.setCurrentText("library only")
    assert wait(app, lambda: not page.polling)
    page.library.set_path(str(lib_root))
    page.reserve.setValue(0)
    page.auto.setChecked(True)
    page.do_transcribe.setChecked(False)  # needs Whisper
    for box in (page.do_combine, page.do_highlights):
        box.setChecked(True)
    vol = volumes.Volume(card.root, "CARD")

    def imports():
        return [j for j in win.ctx.jobs.jobs if not j.in_app and j.args[:1] == ["import"]]

    def settled(n):
        return (len(imports()) == n and not page.importing and not win.ctx.jobs.running()
                and not win.ctx.jobs.active())

    page._cards_found([vol], {str(card.root)})  # plugged in
    assert wait(app, lambda: settled(1), timeout=120)
    page._cards_found([], set())  # pulled out
    camera_keeps_recording(card)
    win.show_page("Map")
    assert wait(app, lambda: not mp._building)
    shown = {c.seq for r in mp.routes for c in r.clips}
    assert 108 not in shown

    page._cards_found([vol], {str(card.root)})  # back in: imports by itself
    assert wait(app, lambda: settled(2), timeout=120)
    jobs = [j for j in win.ctx.jobs.jobs if not j.in_app]
    titles = [j.title for j in jobs[-4:]]
    assert any(t.startswith("Combine 2026-12-05") for t in titles), titles
    assert all(j.state == DONE for j in jobs), [(j.title, j.state, j.log[-3:]) for j in jobs]
    assert "3 copied" in page.banner.text() and "1 moved to RO" in page.banner.text()
    # The Map is on screen: it re-reads the library by itself.
    ok = wait(app, lambda: not mp._building and
                {108, 109, 110} <= {c.seq for r in mp.routes for c in r.clips})
    assert ok, (mp._stats, sorted(c.seq for r in mp.routes for c in r.clips), mp._dirty, mp.isVisible())
    win.close()
    QSettings().clear()
