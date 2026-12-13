"""Render the README screenshots offscreen from a generated demo card.

    python tools/screenshots.py                 # -> docs/screenshots/*.png
    python tools/screenshots.py --out /tmp/shots --keep /tmp/demo

Needs the gui extra (PySide6) and FFmpeg. On a headless Linux box also
``libegl1 libgl1 libxkbcommon0 libfontconfig1``. Uses its own settings and
cache, so your own app settings are left alone. Map tiles are off (the shots
must not depend on the network), so routes are drawn on the plain grid.

Event Search needs PyTorch and a model, so its shot uses an index of the demo
frames with placeholder embeddings and a hand-made result list: it shows the
page, not real search quality.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import demo_card  # noqa: E402  (tools/ is on sys.path when run as a script)

SIZE = (1440, 900)


def wait(app, cond, timeout=30.0) -> bool:
    end = time.time() + timeout
    while time.time() < end and not cond():
        app.processEvents()
        time.sleep(0.02)
    app.processEvents()
    return bool(cond())


def settle(app, seconds=0.4) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def save(win, out: Path, name: str, video_patch=None) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter
    pix = win.grab()
    if video_patch is not None:  # offscreen Qt draws video widgets black
        widget, image = video_patch
        r = widget.rect()
        top_left = widget.mapTo(win, r.topLeft())
        scaled = image.scaled(r.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        p = QPainter(pix)
        p.fillRect(top_left.x(), top_left.y(), r.width(), r.height(), 0)
        p.drawImage(top_left.x() + (r.width() - scaled.width()) // 2,
                    top_left.y() + (r.height() - scaled.height()) // 2, scaled)
        p.end()
    out.mkdir(parents=True, exist_ok=True)
    pix.save(str(out / f"{name}.png"))
    print("wrote", out / f"{name}.png")


def build_search_index(paths: dict, index_dir: Path) -> None:
    """Index the evening drive with real thumbnails and placeholder embeddings."""
    import numpy as np

    from betterdashcams.clips import scan_card
    from betterdashcams.search.index import write_entry
    from betterdashcams.search.models import DEFAULT_EMBED_MODEL
    rng = np.random.default_rng(1)
    for c in scan_card(paths["card"]):
        if c.start.hour != 17:
            continue
        with tempfile.TemporaryDirectory() as td:
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(c.path), "-vf", "fps=1,scale=256:-2",
                            "-q:v", "5", f"{td}/%03d.jpg"], check=True)
            thumbs = [p.read_bytes() for p in sorted(Path(td).glob("*.jpg"))]
        n = len(thumbs)
        emb = rng.normal(size=(n, 16)).astype(np.float32)
        emb /= np.linalg.norm(emb, axis=1, keepdims=True)
        write_entry(index_dir, c.path.stem,
                    {"source": str(c.path), "start": c.start.isoformat(), "model": DEFAULT_EMBED_MODEL,
                     "step": 1.0, "mode": "keyframes", "kind": c.kind, "locked": c.locked, "braking": []},
                    times=[float(i) for i in range(n)], emb=emb, speed=[40.0] * n, thumbs=thumbs)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default=str(ROOT / "docs" / "screenshots"))
    ap.add_argument("--keep", help="folder for the demo card (reused if it exists)")
    args = ap.parse_args()
    out = Path(args.out)

    work = Path(args.keep) if args.keep else Path(tempfile.mkdtemp(prefix="bdc-shots-"))
    if (work / "card").is_dir():
        paths = {k: work / k for k in ("card", "transcripts", "highlights")}
    else:
        print("making demo card in", work)
        paths = demo_card.make(work)
    os.environ["BDC_CACHE_DIR"] = str(work / "cache")
    library = work / "library"
    os.environ["BDC_LIBRARY"] = str(library)
    if not library.is_dir():  # a real import, so the Import page has history
        subprocess.run([sys.executable, "-m", "betterdashcams", "import", str(paths["card"]),
                        "-l", str(library)], check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    index_dir = work / "search-index"
    if not index_dir.is_dir():
        build_search_index(paths, index_dir)

    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    app.setOrganizationName("betterdashcams-screenshots")
    app.setApplicationName("betterdashcams-screenshots")
    s = QSettings()
    s.clear()
    s.setValue("transcribe/out", str(paths["transcripts"]))
    s.setValue("highlights/out", str(paths["highlights"]))
    s.setValue("search/index", str(index_dir))
    s.setValue("map/tiles", "false")
    s.setValue("combine/output", str(work / "combined"))
    s.setValue("import/library", str(library))
    s.setValue("map/places", json.dumps([
        {"name": "Home", "lat": demo_card.HOME[0], "lon": demo_card.HOME[1], "radius_m": 300},
        {"name": "Work", "lat": demo_card.WORK[0], "lon": demo_card.WORK[1], "radius_m": 300}]))
    s.sync()

    # Pretend the search packages are installed (the shot shows the page, not torch).
    from betterdashcams.gui.search_service import service
    service().missing = lambda: []

    from betterdashcams.gui.app import MainWindow
    win = MainWindow()
    win.resize(*SIZE)
    win.show()
    win.ctx.set_card(str(paths["card"]))
    assert wait(app, lambda: win.ctx.scan is not None), "card scan timed out"
    page = {p.title: p for p in win.pages}

    # ---------------------------------------------------------------- Import
    if "Import" in page:
        win.show_page("Import")
        settle(app, 1.5)
        hist = getattr(page["Import"], "history", None)
        if hist is not None and hist.rowCount():
            hist.selectRow(0)
        settle(app)
        save(win, out, "import")

    # ---------------------------------------------------------------- Card
    win.show_page("Card")
    settle(app)
    save(win, out, "card")

    # ---------------------------------------------------------------- Trips & Combine
    win.show_page("Trips & Combine")
    settle(app, 1.0)
    combine = page["Trips & Combine"]
    table = combine.table
    # Combine the first two trips for real, so the Jobs panel shows a finished job.
    table.selectRow(0)
    from PySide6.QtCore import QItemSelectionModel as Sel
    table.selectionModel().select(table.model().index(1, 0), Sel.Select | Sel.Rows)
    combine._combine(selected=True)
    assert wait(app, lambda: win.ctx.jobs.jobs and not win.ctx.jobs.active(), 120), "combine hung"
    settle(app, 1.0)
    table.selectRow(2)
    jp = win.jobs_panel
    if hasattr(jp, "table") and jp.table.rowCount():
        jp.table.selectRow(0)
    settle(app)
    save(win, out, "combine")

    # ---------------------------------------------------------------- Transcribe
    win.show_page("Transcribe")
    tr = page["Transcribe"]
    settle(app, 1.0)
    if hasattr(tr, "query"):
        tr.query.setText("watch|light|go")
        tr.regex.setChecked(True)
    settle(app, 1.0)
    save(win, out, "transcribe")

    # ---------------------------------------------------------------- Trip Viewer
    viewer = page["Trip Viewer"]
    win.show_page("Trip Viewer")
    i = next(i for i in range(viewer.trip_box.count())
             if viewer.trip_box.itemData(i) and "17:21" in viewer.trip_box.itemText(i))
    viewer.trip_box.setCurrentIndex(i)
    viewer._trip_chosen()
    assert wait(app, lambda: viewer.tl is not None and viewer.data.markers, 60), "trip didn't load"
    brake = next((m for m in viewer.data.markers if m.lane == "brake"), None)
    viewer._seek(max(0.0, (brake.t if brake else 200) - 2))
    patch = None
    if viewer.player is not None:
        sink = lambda: viewer.player.active.player.videoSink()  # noqa: E731
        wait(app, lambda: sink().videoFrame().isValid(), 15)
        settle(app, 1.0)
        frame = sink().videoFrame()
        if frame.isValid():
            patch = (viewer.player.view, frame.toImage())
    settle(app, 0.5)
    save(win, out, "trip-viewer", patch)

    # ---------------------------------------------------------------- Event Search
    search = page["Event Search"]
    win.show_page("Event Search")
    from betterdashcams.search.index import Index
    from betterdashcams.search.query import Moment
    search.index = Index(index_dir)
    src = {x.stem: x for x in search.index.sources}
    picks = [  # stem suffix, offset, score, said, braking, recheck answer
        ("004214F", 52.0, 0.172, "Whoa, watch out!", "0.37 g, 58 -> 19 km/h",
         "Yes: a car pulls out from the right and the camera car brakes."),
        ("004212F", 34.0, 0.151, "", "", "Yes: a car crosses ahead at the junction."),
        ("004216F", 12.0, 0.139, "", "", "No: the road ahead is clear."),
        ("004213F", 40.0, 0.131, "", "", ""),
        ("004211F", 25.0, 0.124, "", "", ""),
        ("004215F", 48.0, 0.118, "", "", ""),
    ]
    moments = []
    for rank, (suffix, off, score, said, braking, answer) in enumerate(picks, 1):
        stem = next(k for k in src if k.endswith(suffix))
        sr = src[stem]
        start = dt.datetime.fromisoformat(sr.meta["start"])
        m = Moment(query="car pulling out in front of me", source=sr.path, stem=stem,
                   offset=off, start=off - 2, end=off + 3, score=score, raw_score=score,
                   prob=min(0.99, score * 4), rank=rank, frame=int(off),
                   time=(start + dt.timedelta(seconds=off)).isoformat(),
                   speed_kmh=[19.0, 34.0, 52.0, 47.0, 0.0, 55.0][rank - 1],
                   locked=suffix == "004214F", kind="drive", clip_source=sr.path, clip_offset=off,
                   braking=braking, said=said)
        if answer:
            m.recheck = {"yes": 0.93 if answer.startswith("Yes") else 0.08, "answer": answer,
                         "model": "Qwen/Qwen3-VL-2B-Instruct"}
        moments.append(m)
    search._check_deps()
    search._stats()
    search.moments = moments
    search.last_query = moments[0].query
    search.query.setText(moments[0].query)
    search._show()
    if search.gallery.count():
        search.gallery.setCurrentRow(0)
    search._set_status("“car pulling out in front of me”: 6 moments in 0.04 s, re-checked by "
                       "Qwen3-VL 2B (demo footage)")
    settle(app, 0.8)
    save(win, out, "search")

    # ---------------------------------------------------------------- Map
    mp = page["Map"]
    win.show_page("Map")
    assert wait(app, lambda: len(getattr(mp, "routes", [])) >= 3, 60), "map didn't load"
    from PySide6.QtCore import QDate
    mp.since.setDate(QDate(2026, 12, 1))
    mp.until.setDate(QDate(2026, 12, 31))
    settle(app, 0.5)
    mp._fit_shown()
    settle(app, 0.8)
    save(win, out, "map")

    # ---------------------------------------------------------------- Jobs
    # A GPS read for the Map still running while another page is open: it's a
    # global job (Jobs panel + status bar). Slowed down so the shot catches it.
    import betterdashcams.mapview.routes as routes_mod
    real_get = routes_mod.CachedGpsReader.get

    def slow_get(self, clip, brake_g=0.35):
        time.sleep(0.25)
        return real_get(self, clip, brake_g)

    gps_cache = work / "cache" / "gps_index.json"
    if gps_cache.exists():
        gps_cache.unlink()
    routes_mod.CachedGpsReader.get = slow_get
    try:
        mp.source_box.setCurrentText("card only")
        win.show_page("Trips & Combine")
        win.jobs_dock.show()
        jp = win.jobs_panel
        wait(app, lambda: any(j.in_app and j.state == "running" and j.done > 8
                              for j in win.ctx.jobs.jobs), 60)
        job = next((j for j in win.ctx.jobs.jobs if j.in_app), None)
        if job is None:  # the GPS read was already cached: nothing to catch
            print("skipped jobs.png: no in-app job ran")
        else:
            jp.select(job)
            settle(app, 0.3)
            save(win, out, "jobs")
    finally:
        routes_mod.CachedGpsReader.get = real_get
    wait(app, lambda: not win.ctx.jobs.tasks(), 120)
    mp.source_box.setCurrentText("card + library")
    wait(app, lambda: not win.ctx.jobs.tasks(), 120)

    # ---------------------------------------------------------------- Export
    if "Export" in page:
        ex = page["Export"]
        win.show_page("Export")
        ex.source.setCurrentText("Card")
        ex.output.set_path(str(work / "exports"))
        ex.hl_folder.set_path(str(paths["highlights"]))
        settle(app)
        from PySide6.QtCore import QItemSelectionModel
        sm = ex.moment_table.selectionModel()
        for r in range(min(3, ex.moment_table.rowCount())):
            sm.select(ex.moment_table.model().index(r, 0),
                      QItemSelectionModel.Select | QItemSelectionModel.Rows)
        if ex.moment_table.rowCount():
            ex._reel(still=True)
            wait(app, lambda: ex._preview_pix is not None, 120)
        settle(app, 0.8)
        ex._scale_preview()
        save(win, out, "export")

    # ---------------------------------------------------------------- Stats
    if "Stats" in page:
        st = page["Stats"]
        win.show_page("Stats")
        i = st.range_box.findText("All time") if hasattr(st, "range_box") else -1
        if i >= 0:
            st.range_box.setCurrentIndex(i)
        wait(app, lambda: getattr(st, "periods", None), 60)
        settle(app, 1.0)
        save(win, out, "stats")

    # ---------------------------------------------------------------- Updates
    if "Updates" in page:
        up = page["Updates"]
        win.show_page("Updates")
        up.mode.setCurrentIndex(up.mode.findData("notify"))  # so it doesn't install anything
        up._checked(updates_demo_status(), auto=False)
        settle(app, 0.5)
        save(win, out, "updates")

    # ---------------------------------------------------------------- Help
    win.show_page("Trip Viewer")
    win.show_help()
    settle(app, 0.5)
    save(win, out, "help")

    win.close()
    report_shot(paths, library, work, out)
    return 0


def updates_demo_status():
    """A git install a few commits behind main, from the real commit history
    (made-up commits when GitHub can't be reached)."""
    import time as _time

    from betterdashcams import updater
    st = updater.Status(kind="git", root=str(ROOT), branch="main", checked_at=_time.time())
    try:
        recent = [updater._api_commit(c) for c in
                  updater._api(f"repos/{updater.REPO}/commits?sha=main&per_page=8")]
        base, head = recent[-1], recent[0]
        st.behind, st.commits, st.files = updater._compare(base.sha, head.sha)
    except updater.UpdateError:
        base = updater.Commit("a" * 40, "2026-12-05T10:00:00Z", "Jace", "Older version")
        head = updater.Commit("b" * 40, "2026-12-07T10:00:00Z", "Jace", "Newer version")
        st.behind, st.commits, st.files = 1, [head], ["betterdashcams/cli.py"]
    st.current, st.current_date, st.current_message = base.sha, base.date, base.message
    st.latest = st.target = head.sha
    st.latest_date = head.date
    st.deps_changed = "pyproject.toml" in st.files
    return st


def report_shot(paths: dict, library: Path, work: Path, out: Path) -> None:
    """First page of a real `bdc report` PDF (needs pdftoppm from poppler)."""
    import shutil
    if not shutil.which("pdftoppm"):
        print("skipped report.png: pdftoppm not found")
        return
    rdir = work / "reports"
    if not list(rdir.rglob("*.pdf")):
        brake = next(p for p in (paths["card"] / "DCIM" / "Movie" / "RO").glob("*.MP4"))
        subprocess.run([sys.executable, "-m", "betterdashcams", "report", brake.stem, "--at", "52",
                        "--library", str(library), "--transcripts", str(paths["transcripts"]),
                        "--offline", "--no-clip", "-o", str(rdir),
                        "--title", "Car pulled out (demo footage)"],
                       check=True, cwd=ROOT, stdout=subprocess.DEVNULL)
    pdf = next(rdir.rglob("*.pdf"))
    from PIL import Image
    with tempfile.TemporaryDirectory() as td:  # pages 1 and 2 side by side
        subprocess.run(["pdftoppm", "-png", "-r", "80", "-f", "1", "-l", "2", str(pdf),
                        f"{td}/p"], check=True)
        pages = [Image.open(p) for p in sorted(Path(td).glob("p*.png"))]
        sheet = Image.new("RGB", (sum(p.width for p in pages) + 20 * (len(pages) + 1),
                                  max(p.height for p in pages) + 40), (200, 200, 200))
        x = 20
        for p in pages:
            sheet.paste(p, (x, 20))
            x += p.width + 20
        sheet.save(out / "report.png")
    print("wrote", out / "report.png")


if __name__ == "__main__":
    sys.exit(main())
