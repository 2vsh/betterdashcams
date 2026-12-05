"""Export: highlight reels and clips with speed/time/map overlays."""
import json
import math
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from betterdashcams.export import overlay, telemetry
from betterdashcams.export.overlay import OverlayOptions, build_ass
from betterdashcams.export.telemetry import Sample

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _has_ass():
    from betterdashcams.export.render import has_filter
    return bool(shutil.which("ffmpeg")) and has_filter("ass")


def _has_pillow():
    from betterdashcams.export.overlay_image import available
    return bool(shutil.which("ffmpeg")) and available()


needs_overlay = pytest.mark.skipif(not (_has_ass() or _has_pillow()),
                                  reason="no overlay renderer (libass or Pillow)")
RENDERERS = [pytest.param("libass", marks=pytest.mark.skipif(not _has_ass(), reason="no libass")),
             pytest.param("pillow", marks=pytest.mark.skipif(not _has_pillow(), reason="no Pillow"))]

NAMES = ["2026_1204_165400_000001F.MP4", "2026_1204_165405_000002F.MP4",
         "2026_1204_165410_000003F.MP4"]


def _clip(path: Path, seconds=5, audio=True, size="320x180"):
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=f=440:r=16000:d={seconds}", "-c:a", "aac", "-ac", "1"]
    cmd += ["-c:v", "libx264", "-g", "15", "-pix_fmt", "yuv420p", "-shortest", str(path)]
    subprocess.run(cmd, check=True)


def make_library(root: Path, audio=(True, True, True), gps=True) -> Path:
    """Three back-to-back 5 s clips in a footage library, with a GPS fix every second."""
    from betterdashcams.clips import parse_name
    from betterdashcams.library import Library
    lib = Library(root)
    for k, name in enumerate(NAMES):
        p = root / "DCIM" / "Movie" / name
        _clip(p, audio=audio[k])
        cid = lib.record(parse_name(p), f"DCIM/Movie/{name}", p.stat().st_size, "x")
        with lib.db() as con:
            n = 0
            if gps:
                for s in range(5):
                    i = k * 5 + s
                    con.execute("INSERT INTO gps VALUES (?,?,?,?,?,?,?)",
                                (cid, float(s), None, 41.5 + 0.0003 * i,
                                 -87.75 + 0.0004 * i + 0.0002 * math.sin(i / 2), 40.0 + 3 * i, 0))
                    n += 1
            con.execute("UPDATE clips SET duration=5, gps_points=? WHERE id=?", (n, cid))
    return root


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,width,height", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


HL = {"moments": [
    {"start": "2026-12-04T16:54:03.000", "end": "2026-12-04T16:54:04.000", "score": 5.0,
     "kinds": ["braking"], "locked": False, "parking": False,
     "events": [{"kind": "braking", "detail": "0.45 g, 72 -> 40 km/h",
                 "clip": "x/2026_1204_165400_000001F.MP4"}]},
    {"start": "2026-12-04T16:54:12.000", "end": "2026-12-04T16:54:12.000", "score": 2.0,
     "kinds": ["keyword", "loud"], "locked": True, "parking": False,
     "events": [{"kind": "keyword", "detail": '"watch out"',
                 "clip": "x/2026_1204_165410_000003F.MP4"}]},
]}


# ------------------------------------------------------------------ pure logic
def test_overlay_options_parse():
    assert OverlayOptions.parse("all").spec() == "speed,time,map,label"
    assert OverlayOptions.parse("none").any is False
    o = OverlayOptions.parse("speed, map", "kmh")
    assert (o.speed, o.time, o.map, o.label, o.units) == (True, False, True, False, "kmh")
    with pytest.raises(ValueError):
        OverlayOptions.parse("speed,radar")


def test_ass_timestamps_and_scale_bar():
    assert overlay.ts(0) == "0:00:00.00"
    assert overlay.ts(3725.456) == "1:02:05.46"
    assert overlay._nice_scale(100, "kmh") == (100.0, "100 m")
    assert overlay._nice_scale(3000, "kmh")[1] == "2 km"
    assert overlay._nice_scale(70, "mph")[1] == "200 ft"
    assert overlay._nice_scale(2000, "mph")[1] == "1 mi"


def _samples(n=5, start=datetime(2026, 12, 4, 16, 54, 0)):
    from datetime import timedelta
    return [Sample(t=i, when=start + timedelta(seconds=i), lat=41.5 + 0.0003 * i,
                   lon=-87.75 + 0.0004 * i, kmh=80.0 + i, real=True) for i in range(n)]


def test_build_ass_has_speed_time_map_and_label():
    doc = build_ass(_samples(), 5.0, 1920, 1080, OverlayOptions(units="mph"), label="Hard braking")
    assert "PlayResX: 1920" in doc and "PlayResY: 1080" in doc
    assert "50{\\fs40\\b0} mph" in doc            # 80 km/h -> 50 mph
    assert "Fri 04 Dec 2026  16:54:03" in doc
    assert "Hard braking" in doc
    assert doc.count("\\move(") == 5                # the dot glides once per second
    assert "41.50000, -87.75000" in doc
    kmh = build_ass(_samples(), 5.0, 1280, 720, OverlayOptions(units="kmh", map=False))
    assert "80{\\fs27\\b0} km/h" in kmh and "\\move(" not in kmh


def test_build_ass_without_gps_shows_dashes_and_no_fix():
    s = [Sample(t=i, when=datetime(2026, 12, 4, 12, 0, i)) for i in range(3)]
    doc = build_ass(s, 3.0, 1280, 720, OverlayOptions())
    assert "--{" in doc and "no GPS fix" in doc


def test_polyline_is_traced_there_and_back():
    assert overlay._polyline([(0, 0)]) == ""
    assert overlay._polyline([(0, 0), (10, 0), (10, 10)]) == "m 0 0 l 10 0 10 10 10 0 0 0"


def test_clean_fills_single_second_dropouts_and_holds_last_fix():
    s = [Sample(t=i, when=datetime(2026, 12, 4), lat=1.0, lon=2.0, kmh=v, real=True)
         for i, v in enumerate([50, 52, 0, 54])]
    s += [Sample(t=4 + i, when=datetime(2026, 12, 4)) for i in range(5)]
    telemetry.clean(s)
    assert s[2].kmh == pytest.approx(53)
    assert [x.has_pos for x in s[4:]] == [True, True, True, False, False]
    assert telemetry.coverage(s) == pytest.approx(4 / 9)
    assert telemetry.top_speed(s, "kmh") == 54


def test_label_for_moment():
    from betterdashcams.export.command import label_for
    assert label_for(HL["moments"][0]) == "Hard braking: 0.45 g, 72 -> 40 km/h"
    assert label_for(HL["moments"][1]) == 'Said + Loud: "watch out"'


# ------------------------------------------------------------------ end to end
@needs_overlay
def test_export_clip_with_overlay_across_clip_boundaries(tmp_path):
    from betterdashcams.cli import main
    lib = make_library(tmp_path / "lib")
    rc = main(["export", "clip", str(lib), "--from", "2026-12-04T16:54:02",
               "--to", "2026-12-04T16:54:13", "--label", "Test"])
    assert rc == 0
    out = lib / "Exports" / "clip_2026-12-04_165402_11s.mp4"
    info = _probe(out)
    assert abs(float(info["format"]["duration"]) - 11.0) < 0.15
    assert {s["codec_type"] for s in info["streams"]} == {"video", "audio"}
    side = json.loads(out.with_suffix(".json").read_text())
    assert side["kind"] == "clip" and side["overlay"] == "speed,time,map,label"
    seg = side["segments"][0]
    assert [Path(p["clip"]).name for p in seg["pieces"]] == NAMES
    assert seg["gps_coverage"] == 1.0
    # refuses to overwrite without --overwrite
    assert main(["export", "clip", str(lib), "--from", "2026-12-04T16:54:02",
                 "--to", "2026-12-04T16:54:13"]) == 2


@pytest.mark.parametrize("renderer", RENDERERS)
def test_overlay_is_burned_in(tmp_path, renderer):
    """The same frame with and without the overlay must differ where the speed sits."""
    from betterdashcams.cli import main
    lib = make_library(tmp_path / "lib")
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    base = ["export", "clip", str(lib), "--at", "2026-12-04T16:54:07", "--before", "2",
            "--after", "2", "--still-at", "1", "--renderer", renderer]
    assert main(base + ["--still", str(a)]) == 0
    assert main(base + ["--still", str(b), "--overlay", "none"]) == 0
    assert a.read_bytes() != b.read_bytes()


@pytest.mark.parametrize("renderer", RENDERERS)
def test_export_reel_from_highlights_with_a_silent_clip(tmp_path, renderer):
    from betterdashcams.cli import main
    lib = make_library(tmp_path / "lib", audio=(True, True, False))
    hl = tmp_path / "hl" / "highlights.json"
    hl.parent.mkdir()
    hl.write_text(json.dumps(HL))
    out = tmp_path / "out" / "reel.mp4"
    rc = main(["export", "reel", str(lib), "--highlights", str(hl), "--pre", "2", "--post", "2",
               "-o", str(out), "--units", "kmh", "--renderer", renderer])
    assert rc == 0
    info = _probe(out)
    assert abs(float(info["format"]["duration"]) - 9.0) < 0.3     # 5 s + 4 s
    assert {s["codec_type"] for s in info["streams"]} == {"video", "audio"}
    side = json.loads(out.with_suffix(".json").read_text())
    assert [s["label"] for s in side["segments"]] == [label_for_hl(0), label_for_hl(1)]
    assert side["segments"][1]["start_in_output"] == pytest.approx(5.0)
    assert side["segments"][0]["top_speed"] is not None


def label_for_hl(i):
    from betterdashcams.export.command import label_for
    return label_for(HL["moments"][i])


@needs_ffmpeg
def test_reel_pick_top_and_stream_copy(tmp_path, capsys):
    from betterdashcams.cli import main
    lib = make_library(tmp_path / "lib", gps=False)
    (lib / "Highlights").mkdir()
    (lib / "Highlights" / "highlights.json").write_text(json.dumps(HL))   # found by default
    assert main(["export", "reel", str(lib), "--top", "1", "--dry-run"]) == 0
    err = capsys.readouterr().err
    assert "1 segment(s)" in err and "Hard braking" in err and "GPS   0%" in err
    out = tmp_path / "copy.mp4"
    assert main(["export", "reel", str(lib), "--pick", "2", "--copy", "-o", str(out)]) == 0
    assert _probe(out)["streams"][0]["width"] == 320
    assert main(["export", "reel", str(lib), "--pick", "7", "-o", str(out)]) == 2


def test_export_never_writes_to_the_card(tmp_path, capsys):
    from betterdashcams.cli import main
    movie = tmp_path / "card" / "DCIM" / "Movie"
    movie.mkdir(parents=True)
    for n in NAMES:
        (movie / n).write_bytes(b"\0" * 64)
    rc = main(["export", "clip", str(tmp_path / "card"), "--at", "2026-12-04T16:54:07",
               "-o", str(tmp_path / "card" / "out")])
    assert rc == 2 and "never written" in capsys.readouterr().err
    assert main(["export", "clip", str(tmp_path / "card"), "--at", "2026-12-05T10:00:00",
                 "-o", str(tmp_path / "o")]) == 1


# ------------------------------------------------------------------ GUI
@needs_overlay
def test_export_page_lists_moments_plans_previews_and_exports(tmp_path, monkeypatch):
    import os
    import time
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QDateTime, QItemSelectionModel, QSettings
    lib = make_library(tmp_path / "lib")
    (lib / "Highlights").mkdir()
    (lib / "Highlights" / "highlights.json").write_text(json.dumps(HL))
    monkeypatch.setenv("BDC_LIBRARY", str(lib))
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("betterdashcams-tests")
    app.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    QSettings().setValue("export/output", str(tmp_path / "exports"))

    def wait(cond, timeout=60):
        end = time.time() + timeout
        while time.time() < end and not cond():
            app.processEvents()
            time.sleep(0.01)
        return cond()

    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.export import ExportPage
    win = MainWindow()
    page = next(p for p in win.pages if isinstance(p, ExportPage))
    win.nav.setCurrentRow(win.pages.index(page))
    page.source.setCurrentText("Library")
    assert page.source_path() == str(lib)
    assert page.hl_folder.path() == str(lib / "Highlights")       # found by itself
    assert page.moment_table.rowCount() == 2
    sm = page.moment_table.selectionModel()
    for r in range(2):
        sm.select(page.moment_table.model().index(r, 0),
                  QItemSelectionModel.Select | QItemSelectionModel.Rows)
    assert "2 of 2 moments selected" in page.reel_sel.text()

    # Single clip: plan shows the pieces and GPS coverage before exporting.
    page._use_moment()
    assert page.tabs.currentIndex() == 1
    assert page.clip_label.text().startswith("Hard braking")
    page.clip_start.setDateTime(QDateTime(datetime(2026, 12, 4, 16, 54, 2)))
    page.clip_len.setValue(11)
    assert wait(lambda: page.pieces.rowCount() == 3)

    page._clip(still=True)
    assert wait(lambda: page._preview_pix is not None and not page._preview_pix.isNull())

    page._reel()
    assert wait(lambda: page.recent.rowCount() == 1)
    assert page.recent.item(0, 1).text() == "reel"
    assert list((tmp_path / "exports").glob("reel_*.mp4"))
    win.close()
    QSettings().clear()
