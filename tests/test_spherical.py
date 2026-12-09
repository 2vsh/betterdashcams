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
    square streams, one per lens, the front lens second like a real X5.
    Different colours/patterns per lens so the views can be told apart."""
    path.parent.mkdir(parents=True, exist_ok=True)
    front = f"testsrc2=s={size}x{size}:r=10:d={seconds}"
    back = f"color=c=red:s={size}x{size}:r=10:d={seconds}"
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", front, "-f", "lavfi", "-i", back,
           "-f", "lavfi", "-i", f"sine=f=440:d={seconds}"]
    if dual:
        cmd += ["-map", "1:v", "-map", "0:v", "-map", "2:a"]
    else:
        cmd += ["-filter_complex", "[0:v][1:v]hstack=inputs=2[v]", "-map", "[v]", "-map", "2:a"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "10",
            "-c:a", "aac", "-shortest", "-f", "mp4", str(path)]
    subprocess.run(cmd, check=True)
    return path


def add_trailer(path: Path, trailer: bytes) -> Path:
    """Append an Insta360 trailer the way the X5 does: in a top-level
    ``inst`` box after ``moov``."""
    import struct
    with open(path, "ab") as f:
        f.write(struct.pack(">I4s", 8 + len(trailer), b"inst") + trailer)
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
    # Front lens = second stream (X5), laid out first (left half).
    assert g.startswith("[1:v:1][1:v:0]hstack=inputs=2,v360=input=dfisheye:output=flat:yaw=0:")
    assert "rorder" not in g
    assert "w=1280:h=720" in g and g.endswith(",format=yuv420p[r1]")
    assert f"ih_fov={spherical.LENS_FOV:g}" in g
    assert ":yaw=-180:" in filter_graph(Layout("dfisheye"), "front")  # first lens, see VIEWS
    assert ":yaw=90:" in filter_graph(Layout("dfisheye"), "left")
    # A camera mounted tilted back is levelled about its own side axis.
    g = filter_graph(Layout("dual", 1920, 1920, 60.0, 42.7), "left")
    assert ":yaw=90:pitch=42.7:rorder=pyr:" in g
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
def test_chunk_starts():
    assert spherical.chunk_starts(0) == [0.0]
    assert spherical.chunk_starts(3) == [0.0]
    assert spherical.chunk_starts(60) == [0.0, 30.0]
    assert spherical.chunk_starts(61) == [0.0, 30.0]  # a 1 s sliver joins the last piece
    assert spherical.chunk_starts(63) == [0.0, 30.0, 60.0]
    assert len(spherical.chunk_starts(1575.5)) == 53  # a 26-minute X5 clip


@needs_ffmpeg
def test_viewer_flat_pieces(tmp_path, monkeypatch):
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path / "cache" / "decode"))
    monkeypatch.setattr(spherical, "CHUNK_SECONDS", 2.0)
    from betterdashcams.viewer.timeline import (
        from_clips, make_view_chunk, missing_chunks, next_chunk, spherical_media, with_view)
    card = tmp_path / "card" / "DCIM" / "Camera01"
    make_insv(card / "VID_20230115_143022_00_001.insv", seconds=5)
    make_insv(card / "VID_20230115_143027_00_002.insv", seconds=3, dual=True)
    clips = scan_card(tmp_path / "card")
    assert all(c.spherical for c in clips)
    assert [round(c.duration) for c in clips] == [5, 3]  # real lengths, not 60 s
    tl = from_clips(clips, "360 trip")
    assert len(spherical_media(tl)) == 2
    flat = with_view(tl, "left")
    assert flat.view == "left" and [s.offset for s in flat.segments] == [s.offset for s in tl.segments]
    assert [s.media for s in flat.segments] == [s.media for s in tl.segments]  # GPS etc. unchanged
    pieces = flat.chunk_files
    assert len(pieces) == 2 + 1  # 5 s -> 0-2, 2-5 (1 s sliver joined); 3 s -> one piece
    assert all(p.parent == tmp_path / "cache" / "flat360" for p in pieces)
    assert missing_chunks(flat) == pieces  # planned, not made
    # Trip time -> piece and back.
    assert flat.media_at(3.0) == (pieces[1], 1.0)
    assert flat.time_in_media(pieces[1], 1.0) == pytest.approx(3.0)
    assert flat.chunk_span(pieces[1]) == (2.0, 5.0)
    assert flat.media_at(6.0) == (pieces[2], 1.0)
    # Watching at 3 s: the piece there first, then on, then wrap to the start.
    assert next_chunk(flat, 3.0, pieces) == pieces[1]
    assert next_chunk(flat, 3.0, [pieces[0], pieces[2]]) == pieces[2]
    assert next_chunk(flat, 6.0, [pieces[0]]) == pieces[0]
    got = []
    for p in pieces:
        assert make_view_chunk(flat, p, progress=got.append) == p
    assert got and missing_chunks(flat) == []
    for p, want in zip(pieces, (2.0, 3.0, 3.0)):
        info = _probe(p)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        assert (v["width"], v["height"]) == (1280, 720)
        assert any(s["codec_type"] == "audio" for s in info["streams"])
        assert abs(float(info["format"]["duration"]) - want) < 0.25
    # Cached: made again it is the same file (not encoded again).
    ino = pieces[0].stat().st_ino
    assert make_view_chunk(flat, pieces[0]) == pieces[0] and pieces[0].stat().st_ino == ino
    # Ordinary footage is left alone.
    flat_clip = tmp_path / "x" / "2026_1204_165445_034264F.MP4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=10:d=1",
                    "-pix_fmt", "yuv420p", str(flat_clip.parent.mkdir(parents=True) or flat_clip)],
                   check=True)
    tl2 = from_clips([parse_name(flat_clip)])
    assert with_view(tl2, "rear") is tl2


@needs_ffmpeg
def test_make_chunk_can_be_cancelled(tmp_path, monkeypatch):
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path / "cache" / "decode"))
    clip = make_insv(tmp_path / "VID_20230115_143022_00_001.insv", seconds=20, size=480)
    with pytest.raises(spherical.ChunkCancelled):
        spherical.make_chunk(clip, "front", 0, cancelled=lambda: True)
    assert not list((tmp_path / "cache" / "flat360").glob("*.mp4"))  # no half-made piece left
    assert not spherical._procs


@needs_ffmpeg
def test_same_piece_twice_at_once(tmp_path, monkeypatch):
    """Jace's X5 (Dec 2026): "could not make the front view ...: Error writing
    trailer: No such file or directory". A viewer job that was replaced (trip
    reopened, view picked again) was still encoding the piece the new job
    started on; both wrote one temp file, and the one that stopped deleted
    the other's output mid-write. Now the second waits for the first."""
    import threading
    import time as _time
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path / "cache" / "decode"))
    monkeypatch.setenv("BDC_HWACCEL", "0")
    clip = make_insv(tmp_path / "VID_20230115_143022_00_001.insv", seconds=30, size=480, dual=True)
    encodes = []
    real_encode = spherical._encode
    monkeypatch.setattr(spherical, "_encode", lambda *a, **k: encodes.append(1) or real_encode(*a, **k))
    old_running, new_started = threading.Event(), threading.Event()
    t_new = [0.0]
    errors, results = [], []

    def old_job_stopped():  # replaced 0.3 s after the new job started
        return new_started.is_set() and _time.monotonic() - t_new[0] > 0.3

    def run(cancelled, progress=None):
        try:
            results.append(spherical.make_chunk(clip, "front", 0, cancelled=cancelled,
                                                progress=progress))
        except spherical.ChunkCancelled:
            results.append("cancelled")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    old = threading.Thread(target=run, args=(old_job_stopped, lambda _s: old_running.set()))
    old.start()
    assert old_running.wait(60)  # the old job's ffmpeg is mid-piece
    t_new[0] = _time.monotonic()
    new_started.set()
    run(None)  # the new job, same piece
    old.join(60)
    assert not errors, errors
    dest = spherical.view_chunks(clip, "front")[0][1]
    assert results[-1] == dest or results[0] == dest
    assert set(results) <= {dest, "cancelled"}
    assert float(_probe(dest)["format"]["duration"]) > 25
    assert not list(dest.parent.glob("*.part.mp4"))
    # Both callers at once, neither cancelled: one encode, both get the piece.
    dest.unlink()
    encodes.clear()
    results.clear()
    both = [threading.Thread(target=run, args=(None,)) for _ in range(2)]
    for t in both:
        t.start()
    for t in both:
        t.join(120)
    assert not errors and results == [dest, dest] and len(encodes) == 1


def test_split_x5_recording_gets_real_starts(tmp_path, monkeypatch):
    """The X5 splits a long recording into ~8 GB files that all keep the
    recording's start time in the name; each later piece starts where the
    previous one ends."""
    from betterdashcams.viewer import timeline
    cam = tmp_path / "DCIM" / "Camera01"
    cam.mkdir(parents=True)
    for n in ("VID_20261208_181530_00_002.insv", "VID_20261208_181530_00_003.insv",
              "VID_20261208_181530_00_004.insv", "VID_20261208_190000_00_005.insv",
              "LRV_20261208_181530_01_002.lrv"):
        (cam / n).write_bytes(b"x")
    lengths = {"_002": 1800.0, "_003": 1800.0, "_004": 188.0, "_005": 60.0}
    monkeypatch.setattr(timeline, "mp4_duration",
                        lambda p: next(v for k, v in lengths.items() if k in Path(p).name))
    clips = scan_card(tmp_path)
    assert [c.path.name[-9:-5] for c in clips] == ["_002", "_003", "_004", "_005"]
    assert [c.start.strftime("%H:%M:%S") for c in clips] == ["18:15:30", "18:45:30", "19:15:30",
                                                             "19:00:00"][:3] + ["19:00:00"]
    assert [c.duration for c in clips] == [1800.0, 1800.0, 188.0, 60.0]


# ------------------------------------------------------------------ tilt (X5 trailer)
def _x5_trailer(records: dict[int, bytes]) -> bytes:
    """An X5-style trailer: records, then the 0x000 directory, then the
    78-byte tail (chain stops at the directory)."""
    import struct
    from betterdashcams.cameras.gpsread import INSTA_MAGIC
    body = b""
    entries = b""
    for rid, data in records.items():
        entries += struct.pack("<BBII", rid >> 8, rid & 0xFF, len(data), len(body))
        body += data + struct.pack("<HI", rid, len(data))
    directory = entries + b"\0" * 10
    total = len(body) + len(directory) + 78
    tail = struct.pack("<HI", 0, len(directory)) + b"\0" * 32 + struct.pack("<I", total)
    tail += b"\0" * (78 - 32 - len(tail)) + INSTA_MAGIC
    return body + directory + tail


def _imu(up=(-0.735, -0.678, 0.02), n=5000) -> bytes:
    import struct
    rows = b""
    for i in range(n):
        wob = 80 * ((i % 7) - 3)  # driving shakes it about; the mean is gravity
        acc = [int(32768 + 1019 * u + wob) for u in up]
        rows += struct.pack("<Q6H", i * 1000, *acc, 32760, 32770, 32768)
    return rows


def test_x5_trailer_directory_gps_and_tilt(tmp_path):
    from betterdashcams.cameras.gpsread import insta360_records, insta360_tilt, read_insta360
    import struct
    gps = b""
    for k in range(3):
        gps += struct.pack("<IIHc", 1765000000 + k, 0, 0, b"A") + struct.pack("<dc", 34.5, b"N")
        gps += struct.pack("<dc", 86.9, b"W") + struct.pack("<3d", 10.0, 90.0, 200.0)
    imu = _imu()
    f = tmp_path / "VID_20261208_181530_00_003.insv"
    f.write_bytes(b"video" * 100 + _x5_trailer({0x101: b"info", 0x300: imu, 0x700: gps}))
    recs = insta360_records(f, {0x300})
    assert set(recs) == {0x300} and recs[0x300] == imu
    assert len(read_insta360(f)) == 3
    assert insta360_tilt(imu) == pytest.approx(42.7, abs=0.3)  # front lens looks up 42.7°
    assert insta360_tilt(_imu(up=(-1, 0, 0))) == 0.0
    assert insta360_tilt(b"\0" * 56 * 100) is None  # older 56-byte layout: not guessed
    assert spherical.read_tilt(f) == pytest.approx(42.7, abs=0.3)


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
    # Mounted tilted like Jace's X5: each clip's motion record says ~42.7°.
    for name in ("VID_20230115_143022_00_001.insv", "VID_20230115_143025_00_002.insv"):
        clip = make_insv(card / name, dual=True)
        add_trailer(clip, _x5_trailer({0x300: _imu(n=2000)}))
        assert spherical.layout(clip).tilt == pytest.approx(42.7, abs=0.3)
    out = tmp_path / "combined"
    assert main(["combine", str(tmp_path / "card"), "-o", str(out)]) == 0
    (mp4,) = out.glob("*.mp4")
    info = _probe(mp4)
    assert sum(s["codec_type"] == "video" for s in info["streams"]) == 2
    lay = spherical.layout(mp4)
    assert lay is not None and lay.kind == "dual"
    # The joined trip has no trailer; the tilt rides along in its tag so its
    # flat views are levelled like the clips'.
    assert lay.tilt == pytest.approx(42.7, abs=0.3)
    assert filter_graph(lay, "front") == filter_graph(spherical.layout(clip), "front")


# ------------------------------------------------------------------ cuts and stills
def _mean_rgb(video, at=1.0):
    frame = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(at), "-i", str(video), "-frames:v", "1",
                            "-vf", "scale=64:36", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True, check=True).stdout
    img = np.frombuffer(frame, np.uint8).reshape(36, 64, 3).astype(float)
    return img[..., 0].mean(), img[..., 1].mean()


@needs_ffmpeg
def test_highlight_cut_of_360_is_a_flat_view(tmp_path, monkeypatch):
    """A highlight / report clip / stream-copy export of an X5 clip used to
    copy the first video stream: the raw fisheye of the BACK lens."""
    from betterdashcams.highlights.cut import cut
    monkeypatch.setenv("BDC_HWACCEL", "0")
    card = tmp_path / "DCIM" / "Camera01"
    a = make_insv(card / "VID_20230115_143022_00_001.insv", seconds=3, dual=True)
    b = make_insv(card / "VID_20230115_143025_00_002.insv", seconds=3, dual=True)
    ca, cb = (parse_name(p) for p in (a, b))
    out = tmp_path / "front.mp4"
    assert cut([(ca, 1.0, 3.0), (cb, 0.0, 2.0)], out)
    info = _probe(out)
    vids = [s for s in info["streams"] if s["codec_type"] == "video"]
    assert len(vids) == 1 and (vids[0]["width"], vids[0]["height"]) == (1920, 1080)
    assert any(s["codec_type"] == "audio" for s in info["streams"])
    assert abs(float(info["format"]["duration"]) - 4.0) < 0.3
    red, green = _mean_rgb(out)
    assert green > 60  # the front lens (test pattern), not the all-red back lens
    rear = tmp_path / "rear.mp4"
    assert cut([(ca, 0.5, 2.5)], rear, view="rear")
    red, green = _mean_rgb(rear)
    assert red > 150 and green < 60


@needs_ffmpeg
def test_report_still_of_360_is_a_flat_view(tmp_path):
    from betterdashcams.report.command import extract_still
    clip = make_insv(tmp_path / "VID_20230115_143022_00_001.insv", seconds=3, dual=True)
    for view, red_lens in (("front", False), ("rear", True)):
        dest = tmp_path / f"{view}.jpg"
        assert extract_still("ffmpeg", clip, 1.0, dest, view=view)
        from PIL import Image
        with Image.open(dest) as im:
            assert im.size == (1920, 1080)
            px = np.asarray(im.convert("RGB").resize((32, 18)), dtype=float)
        r, g = px[..., 0].mean(), px[..., 1].mean()
        assert (r > 150 and g < 60) == red_lens


def test_library_split_recordings_get_real_starts(tmp_path):
    """Clips imported before PR 53 carry the first piece's start for every
    piece of a split X5 recording; Stats / Map / reports read them from the
    library, so the library chains them too."""
    from betterdashcams.library import Library
    lib = Library(tmp_path / "lib")
    cam = lib.root / "DCIM" / "Camera01"
    cam.mkdir(parents=True)
    lengths = {"VID_20261208_181530_00_002.insv": 1799.8, "VID_20261208_181530_00_003.insv": 188.0,
               "VID_20261208_190000_00_004.insv": 60.0}
    for n, dur in lengths.items():
        (cam / n).write_bytes(b"x")
        c = parse_name(cam / n, lib.root / "DCIM")
        cid = lib.record(c, f"DCIM/Camera01/{n}", 1, "h")
        lib.store_index(lib.get(cid), (dur, None, []))
    got = lib.clips()
    assert [c.start.strftime("%H:%M:%S.%f")[:10] for c in got] == ["18:15:30.0", "18:45:29.8",
                                                                   "19:00:00.0"]
    assert got[1].as_clip().start == got[1].start
    from betterdashcams.combine.trips import group_trips
    trips = group_trips([c.as_clip() for c in got])
    assert len(trips) == 2 and trips[0].end.strftime("%H:%M:%S") == "18:48:37"
