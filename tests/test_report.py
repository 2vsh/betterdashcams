"""Incident report (`bdc report`): end to end on generated footage, plus units."""
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("reportlab")
pytest.importorskip("PIL")

from betterdashcams.cli import main  # noqa: E402
from betterdashcams.report import incident as inc_mod  # noqa: E402
from betterdashcams.report.incident import Sample, sha256_file, utc_offset_from  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
T0 = datetime(2026, 12, 4, 12, 54, 0)
CLIP_S = 20


def _clip(path: Path, seconds=CLIP_S):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=size=160x90:rate=10:duration={seconds}", "-f", "lavfi", "-i",
                    f"sine=frequency=440:duration={seconds}:sample_rate=16000",
                    "-c:v", "libx264", "-g", "5", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-shortest", str(path)], check=True)


def _speed(g):
    """60 km/h, then a hard stop at 28 s (about 0.6 g)."""
    return 60.0 if g < 28 else max(0.0, 60.0 - (g - 28) * 20)


def make_library(root: Path) -> list[Path]:
    from betterdashcams.clips import parse_name
    from betterdashcams.library import Library
    movie = root / "DCIM" / "Movie"
    paths = []
    for i in range(3):
        st = T0 + timedelta(seconds=CLIP_S * i)
        p = (movie / "RO" if i == 1 else movie) / f"{st:%Y_%m%d_%H%M%S}_{34200 + i:06d}F.MP4"
        _clip(p)
        paths.append(p)
    lib = Library(root)
    for i, p in enumerate(paths):
        c = parse_name(p, root / "DCIM")
        cid = lib.record(c, p.relative_to(root).as_posix(), p.stat().st_size, "ab" * 32, "card1")
        rows = []
        for t in range(CLIP_S):
            g = i * CLIP_S + t
            utc = (c.start + timedelta(seconds=t, hours=6)).isoformat() + "+00:00"
            rows.append((cid, float(t), utc, 41.5 + g * 0.0002, -87.75 + g * 0.0001,
                         _speed(g), 30.0))
        with lib.db() as con:
            con.executemany("INSERT INTO gps VALUES (?,?,?,?,?,?,?)", rows)
            con.execute("UPDATE clips SET duration=?, gps_points=? WHERE id=?",
                        (CLIP_S, len(rows), cid))
    tr = root / "Transcripts"
    tr.mkdir()
    (tr / f"{paths[1].stem}.json").write_text(json.dumps({
        "clip": paths[1].stem,
        "segments": [{"start": 7.0, "end": 9.0, "text": "Whoa, watch out!"}]}))
    # said 26 s before the moment: outside a 20 s window
    (tr / f"{paths[0].stem}.json").write_text(json.dumps({
        "clip": paths[0].stem, "segments": [{"start": 2.0, "end": 3.0, "text": "far away"}]}))
    return paths


def _pdf_pages(pdf: Path) -> int:
    return len(re.findall(rb"/Type /Page\b", pdf.read_bytes()))


@needs_ffmpeg
def test_report_from_library_end_to_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    lib = tmp_path / "lib"
    paths = make_library(lib)
    rc = main(["report", paths[1].stem, "--at", "8", "--library", str(lib), "--offline",
               "--before", "20", "--after", "15", "--title", "Test incident"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "[7/7]" in out
    folder = lib / "Reports" / "Incident_2026-12-04_125428"
    pdf = folder / f"{folder.name}.pdf"
    clip = folder / f"{folder.name}.mp4"
    assert pdf.read_bytes().startswith(b"%PDF") and _pdf_pages(pdf) >= 4
    # the clip covers -20 s .. +15 s (stream copy snaps to keyframes)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", str(clip)], capture_output=True,
                               text=True).stdout)
    assert 33.5 <= dur <= 37
    stills = sorted(p.name for p in (folder / "stills").iterdir())
    assert len(stills) == 6 and "still_+0.0s_incident.jpg" in stills
    assert not (folder / "stills" / ".pdf").exists()
    assert (folder / "map.png").is_file()
    rows = (folder / "gps.csv").read_text().splitlines()
    assert rows[0].startswith("seconds_from_incident") and len(rows) > 36
    sums = (folder / "SHA256SUMS.txt").read_text().splitlines()
    listed = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in sums
              if not line.startswith("#")}
    for p in paths:  # every original clip in the window, hashed
        assert listed[str(p)] == sha256_file(p)
    assert listed[clip.name] == sha256_file(clip)
    assert listed[pdf.name] == sha256_file(pdf)


@needs_ffmpeg
def test_incident_data_from_library(tmp_path):
    lib = tmp_path / "lib"
    paths = make_library(lib)
    m = inc_mod.find_moment(paths[1].stem, 8.0, library=lib)
    assert m.clip.path == paths[1] and m.clip.locked
    inc = inc_mod.build_incident(m, before=20, after=15)
    assert inc.moment == T0 + timedelta(seconds=28)
    assert [s.name for s in inc.sources] == [p.name for p in paths]
    assert inc.sources[0].import_hash == "ab" * 32
    assert inc.utc_offset_hours == -6
    assert inc.moment_utc == datetime(2026, 12, 4, 18, 54, 28, tzinfo=timezone.utc)
    pos = inc.position()
    assert pos.rel == 0 and abs(pos.lat - (41.5 + 28 * 0.0002)) < 1e-9
    assert inc.sample_at(0).speed_kmh == 60
    assert inc.braking and -1 <= inc.braking[0]["rel"] <= 3
    assert [t.text for t in inc.transcript] == ["Whoa, watch out!"]
    assert inc.transcript[0].rel == -1.0
    c, at = inc.locate(-10)
    assert c.path == paths[0] and abs(at - 18) < 0.01
    # by camera-clock time instead of clip + offset
    m2 = inc_mod.find_moment(time=T0 + timedelta(seconds=45), library=lib)
    assert m2.clip.path == paths[2] and abs(m2.offset - 5) < 0.01


@needs_ffmpeg
def test_report_from_card_without_gps_or_library(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BDC_LIBRARY", "")
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    movie = tmp_path / "card" / "DCIM" / "Movie"
    a = movie / "2026_1204_165410_034200F.MP4"
    b = movie / "2026_1204_165430_034201F.MP4"
    _clip(a)
    _clip(b)
    rc = main(["report", str(b), "--at", "2", "--out", str(tmp_path / "out"), "--offline",
               "--before", "10", "--after", "5", "--paper", "a4", "--zip"])
    assert rc == 0, capsys.readouterr().err
    folder = tmp_path / "out" / "Incident_2026-12-04_165432"
    assert (folder / f"{folder.name}.pdf").is_file()
    assert not (folder / "map.png").exists()  # no GPS, no map
    assert (tmp_path / "out" / f"{folder.name}.zip").is_file()
    sums = (folder / "SHA256SUMS.txt").read_text()
    assert str(a) in sums and str(b) in sums


def test_report_errors(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("BDC_LIBRARY", "")
    assert main(["report", "nope_clip", "--offline"]) == 2
    assert "clip not found" in capsys.readouterr().err
    bad = tmp_path / "holiday.mp4"
    bad.write_bytes(b"x")
    assert main(["report", str(bad)]) == 2
    assert "not a dashcam clip name" in capsys.readouterr().err


def test_utc_offset_votes_and_ignores_bad_clock():
    t = datetime(2026, 12, 4, 12, 0, 0)
    s = [Sample(i, t + timedelta(seconds=i), datetime(2026, 12, 4, 18, 0, i, tzinfo=timezone.utc),
                0, 0, 0, 0, "x") for i in range(5)]
    assert utc_offset_from(s) == -6
    s.append(Sample(9, t, datetime(2026, 12, 4, 18, 7, 0, tzinfo=timezone.utc), 0, 0, 0, 0, "x"))
    assert utc_offset_from(s) == -6
    assert utc_offset_from([]) is None


def test_static_map_offline_grid(tmp_path):
    from betterdashcams.report.staticmap import Tiles, render_map
    ctx = [(r, 41.5 + r * 1e-4, -87.75 + r * 1e-4) for r in range(-40, 41)]
    img, info = render_map(ctx, (-20, 20), (41.5, -87.75), width=600, height=400,
                           tiles=Tiles(folder=tmp_path / "tiles", fetch=False))
    assert img.size == (600, 400) and info["tiles"] == 0 and info["attribution"] == ""
    # the incident pin is drawn red near the middle
    r, g, b = img.getpixel((300, 200))
    assert r > 180 and g < 80 and b < 80


def test_static_map_uses_cached_tiles(tmp_path):
    from PIL import Image
    from betterdashcams.mapview.geo import to_unit
    from betterdashcams.report.staticmap import Tiles, render_map
    folder = tmp_path / "tiles"
    lat, lon = 41.5, -87.75
    ctx = [(0, lat, lon), (1, lat + 1e-4, lon)]
    # put every tile around the point into the cache
    for z in range(10, 19):
        x, y = to_unit(lat, lon)
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                p = folder / str(z) / str(int(x * 2 ** z) + dx) / f"{int(y * 2 ** z) + dy}.png"
                p.parent.mkdir(parents=True, exist_ok=True)
                Image.new("RGB", (256, 256), (10, 200, 10)).save(p)
    img, info = render_map(ctx, (0, 1), (lat, lon), width=500, height=300,
                           tiles=Tiles(folder=folder, fetch=False))
    assert info["tiles"] > 0 and "OpenStreetMap" in info["attribution"]
    assert img.getpixel((5, 5)) == (10, 200, 10)


def test_pdf_formatting_helpers():
    from betterdashcams.report.pdf import compass, dms, fmt_offset, fmt_rel
    assert fmt_offset(-6) == "UTC-06:00" and fmt_offset(5.75) == "UTC+05:45"
    assert fmt_offset(None) == "unknown"
    assert fmt_rel(-2) == "-2 s" and fmt_rel(0.5) == "+0.5 s"
    assert compass(0) == "N" and compass(95) == "E" and compass(350) == "N"
    assert dms(41.5056, "N", "S") == "41°30'20.2\"N"


@needs_ffmpeg
def test_report_on_synthetic_card_reads_gps_from_the_clips(tmp_path, monkeypatch, capsys):
    """The generated card has real embedded Novatek GPS and a hard brake in the
    locked clip 101 at 8-11 s; no library, so everything is read from the MP4s."""
    from betterdashcams import synthetic
    monkeypatch.setenv("BDC_LIBRARY", "")
    card = synthetic.default_card(tmp_path / "card")
    clip = card.path(card.clip(101))
    m = inc_mod.find_moment(str(clip), 9.5)
    inc = inc_mod.build_incident(m, before=15, after=10)
    assert m.clip.locked and [s.name for s in inc.sources][1] == clip.name
    assert inc.utc_offset_hours == card.utc_offset.total_seconds() / 3600
    assert inc.position() is not None and inc.sample_at(-5).speed_kmh == pytest.approx(60, abs=1)
    assert any(-3 <= b["rel"] <= 2 for b in inc.braking)
    rc = main(["report", str(clip), "--at", "9.5", "--out", str(tmp_path / "out"), "--offline",
               "--before", "15", "--after", "10"])
    assert rc == 0, capsys.readouterr().err
    folder = next((tmp_path / "out").iterdir())
    assert (folder / "map.png").is_file() and (folder / f"{folder.name}.pdf").is_file()
