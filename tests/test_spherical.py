"""360 footage: flat front/rear/left/right views (FFmpeg v360) in search
frames, the Trip Viewer, Export and Combine. Synthetic "360" clips are
FFmpeg test patterns laid out like Insta360 files."""

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from betterdashcams.cameras import spherical
from betterdashcams.cameras.spherical import Layout, filter_graph, layout_from_probe
from betterdashcams.clips import parse_name, scan_card

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


def _probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def make_insv(path: Path, seconds: float = 3, dual: bool = False, size: int = 160) -> Path:
    """A fake Insta360 clip: one 2:1 dual-fisheye stream, or (``dual``) two
    square streams, one per lens. Different colours/patterns per lens so the
    views can be told apart."""
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f"testsrc2=s={size}x{size}:r=10:d={seconds}"
    back = f"color=c=red:s={size}x{size}:r=10:d={seconds}"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", front, "-f", "lavfi", "-i", back,
           "-f", "lavfi", "-i", f"sine=f=440:d={seconds}"]
    if dual:
        cmd += ["-map", "0:v", "-map", "1:v", "-map", "2:a"]
    else:
        cmd += ["-filter_complex", "[0:v][1:v]hstack=inputs=2[v]", "-map", "[v]", "-map", "2:a"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "10",
            "-c:a", "aac", "-shortest", "-f", "mp4", str(path)]
    subprocess.run(cmd, check=True)
    return path


# ------------------------------------------------------------------ layouts
def _streams(*sizes, side=None):
    out = []
    for w, h in sizes:
        s = {"codec_type": "video", "width": w, "height": h}
        if side:
            s["side_data_list"] = [side]
        out.append(s)
    return {"streams": out + [{"codec_type": "audio"}]}


def test_layout_from_probe():
    assert layout_from_probe(_streams((5760, 2880)), "VID_x_00_001.insv").kind == "dfisheye"
    assert layout_from_probe(_streams((2880, 2880), (2880, 2880)), "a.insv").kind == "dual"
    assert layout_from_probe(_streams((3008, 3008)), "VID_x_10_001.insv").kind == "fisheye"
    eq = {"side_data_type": "Spherical Mapping", "projection": "equirectangular"}
    assert layout_from_probe(_streams((5760, 2880), side=eq), "export.mp4").kind == "equirect"
    # Ordinary video, even 2:1, is not 360 unless named .insv or marked.
    assert layout_from_probe(_streams((3840, 1920)), "wide.mp4") is None
    assert layout_from_probe(_streams((1920, 1080)), "2026_1204_165445_034264F.MP4") is None
    marked = {**_streams((320, 160)), "format": {"tags": {"comment": spherical.SPHERICAL_TAG}}}
    assert layout_from_probe(marked, "trip_2023-01-15_143022_F.mp4").kind == "dfisheye"


def test_filter_graph():
    g = filter_graph(Layout("dual", 2880, 2880), "rear", 1, "r1", 1280, 720, "format=yuv420p")
    assert g.startswith("[1:v:0][1:v:1]hstack=inputs=2,v360=input=dfisheye:output=flat:yaw=0:")
    assert "w=1280:h=720" in g and g.endswith(",format=yuv420p[r1]")
    assert f"ih_fov={spherical.LENS_FOV:g}" in g
    assert ":yaw=-180:" in filter_graph(Layout("dfisheye"), "front")  # first lens, see VIEWS
    assert ":yaw=90:" in filter_graph(Layout("dfisheye"), "left")
    g = filter_graph(Layout("equirect"), "left")
    assert g.startswith("[0:v:0]v360=input=equirect:output=flat:yaw=-90") and "ih_fov" not in g
    assert spherical.v_fov(90, 16, 9) == pytest.approx(58.7, abs=0.1)
    with pytest.raises(ValueError):
        filter_graph(Layout("dfisheye"), "up")


# ------------------------------------------------------------------ search frames
@needs_ffmpeg
@pytest.mark.parametrize("dual", [False, True])
def test_search_frames_per_view(tmp_path, dual):
    from betterdashcams.search import frames as fr
    clip = make_insv(tmp_path / "VID_20230115_143022_00_001.insv", dual=dual)
    assert spherical.layout(clip).kind == ("dual" if dual else "dfisheye")
    views = {}
    for v in ("front", "rear"):
        f = fr.sample(clip, 1.0, fast=False, width=192, height=108, view=v)
        assert len(f.images) >= 2 and f.images[0].shape == (108, 192, 3)
        views[v] = f.images[0].astype(float)
    # The back lens is plain red; the front lens is the colourful test pattern.
    rear, front = views["rear"], views["front"]
    assert rear[..., 0].mean() > 150 and rear[..., 1].mean() < 60
    assert np.abs(front - rear).mean() > 30
    w = fr.window(clip, 0.5, 2.5, 3, width=192, height=108, view="right")
    assert len(w.images) == 3 and w.images[0].shape == (108, 192, 3)


def test_search_indexes_every_view(tmp_path):
    from betterdashcams.search.build import SEARCH_VIEWS, items_from_clips
    (tmp_path / "VID_20230115_143022_00_001.insv").write_bytes(b"x")
    (tmp_path / "2026_1204_165445_034264F.MP4").write_bytes(b"x")
    items = items_from_clips(scan_card(tmp_path))
    stems = sorted(it.stem for it in items)
    assert stems == sorted(["2026_1204_165445_034264F"]
                           + [f"VID_20230115_143022_00_001@{v}" for v in SEARCH_VIEWS])
    assert {it.meta.get("view") for it in items} == {None, *SEARCH_VIEWS}


# ------------------------------------------------------------------ viewer
@needs_ffmpeg
def test_viewer_flat_proxies(tmp_path, monkeypatch):
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path / "cache" / "decode"))
    from betterdashcams.viewer.timeline import from_clips, spherical_media, with_view
    card = tmp_path / "card" / "DCIM" / "Camera01"
    a = make_insv(card / "VID_20230115_143022_00_001.insv")
    make_insv(card / "VID_20230115_143025_00_002.insv", dual=True)
    clips = scan_card(tmp_path / "card")
    assert all(c.spherical for c in clips)
    tl = from_clips(clips, "360 trip")
    assert len(spherical_media(tl)) == 2
    seen = []
    flat = with_view(tl, "left", lambda d, n, name: seen.append((d, n)))
    assert seen[0] == (0, 2) and seen[-1] == (2, 2)
    assert flat.view == "left" and [s.offset for s in flat.segments] == [s.offset for s in tl.segments]
    assert [s.source for s in flat.segments] == [s.source for s in tl.segments]  # GPS still from originals
    for seg in flat.segments:
        info = _probe(seg.media)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        assert (v["width"], v["height"]) == (1280, 720)
        assert any(s["codec_type"] == "audio" for s in info["streams"])
        assert seg.media.parent == tmp_path / "cache" / "flat360"
    # Cached: a second call reuses the file (same inode: not encoded again; its
    # mtime is bumped so trim_proxies keeps recently watched clips).
    p = flat.segments[0].media
    ino = p.stat().st_ino
    assert spherical.flat_proxy(a, "left") == p and p.stat().st_ino == ino
    # Ordinary footage is left alone.
    flat_clip = tmp_path / "x" / "2026_1204_165445_034264F.MP4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=1",
                    "-pix_fmt", "yuv420p", str(flat_clip.parent.mkdir(parents=True) or flat_clip)],
                   check=True)
    tl2 = from_clips([parse_name(flat_clip)])
    assert with_view(tl2, "rear") is tl2


# ------------------------------------------------------------------ export + combine
@needs_ffmpeg
def test_export_360_view(tmp_path):
    from betterdashcams.cli import main
    card = tmp_path / "card" / "DCIM" / "Camera01"
    make_insv(card / "VID_20230115_143022_00_001.insv", seconds=3)
    make_insv(card / "VID_20230115_143025_00_002.insv", seconds=3)
    out = tmp_path / "out"
    rc = main(["export", "clip", str(tmp_path / "card"), "--from", "2023-01-15T14:30:23",
               "--to", "2023-01-15T14:30:27", "--overlay", "none", "--height", "720",
               "--view", "rear", "-o", str(out)])
    assert rc == 0
    (mp4,) = out.glob("*.mp4")
    info = _probe(mp4)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (1280, 720)
    assert abs(float(info["format"]["duration"]) - 4.0) < 0.3
    # The rear view is the red lens.
    frame = subprocess.run(["ffmpeg", "-v", "error", "-ss", "1", "-i", str(mp4), "-frames:v", "1",
                            "-vf", "scale=64:36", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True, check=True).stdout
    img = np.frombuffer(frame, np.uint8).reshape(36, 64, 3).astype(float)
    assert img[..., 0].mean() > 150 and img[..., 1].mean() < 60


@needs_ffmpeg
def test_combine_keeps_both_lenses_and_marks_360(tmp_path):
    from betterdashcams.cli import main
    card = tmp_path / "card" / "DCIM" / "Camera01"
    make_insv(card / "VID_20230115_143022_00_001.insv", dual=True)
    make_insv(card / "VID_20230115_143025_00_002.insv", dual=True)
    out = tmp_path / "combined"
    assert main(["combine", str(tmp_path / "card"), "-o", str(out)]) == 0
    (mp4,) = out.glob("*.mp4")
    info = _probe(mp4)
    assert sum(s["codec_type"] == "video" for s in info["streams"]) == 2
    lay = spherical.layout(mp4)
    assert lay is not None and lay.kind == "dual"
