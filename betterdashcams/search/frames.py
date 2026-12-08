"""Pull sample frames out of a video with ffmpeg, as RGB numpy arrays.

Decoding every frame of 4K H.264 is the slow part of indexing. Dashcams
usually write a keyframe every second or so, so the fast path decodes only
keyframes, which is many times quicker, and falls back to a full decode when
keyframes are too far apart. Keyframes are picked before the decoder
(``-discard:v nokey``, or a packet filter when the MP4 index shows more
keyframes than needed), so the decoder keeps all its threads, and a hardware
decoder (VideoToolbox, NVDEC, D3D11VA, VAAPI) is used when one works.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..ffmpeg import FFmpegError, require

# Size frames are decoded at. The embedding models resize again (to 224 or
# 384 px), so this only needs to be a bit larger than that. 16:9 like the camera.
WIDTH, HEIGHT = 640, 360

_PTS_RE = re.compile(rb"\bn:\s*\d+.*?\bpts_time:\s*(-?[\d.]+)")


@dataclass
class Frames:
    times: list[float]          # seconds from the start of the video
    images: list[np.ndarray]    # HxWx3 uint8 RGB
    mode: str                   # "keyframes", "decode" or "window"


def _run(cmd: list[str], w: int, h: int, stdin=None) -> tuple[list[float], list[np.ndarray], bytes]:
    """Run ffmpeg writing raw RGB frames to stdout; showinfo on stderr gives each pts."""
    proc = subprocess.Popen(cmd, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    err_chunks: list[bytes] = []
    # Drain stderr on a thread so a long video can't fill the pipe and stall ffmpeg.
    t = threading.Thread(target=lambda: err_chunks.extend(iter(lambda: proc.stderr.read(65536), b"")),
                         daemon=True)
    t.start()
    size = w * h * 3
    images = []
    while True:
        buf = proc.stdout.read(size)
        if len(buf) < size:
            break
        images.append(np.frombuffer(buf, np.uint8).reshape(h, w, 3))
    proc.wait()
    t.join()
    err = b"".join(err_chunks)
    times = [float(m.group(1)) for m in _PTS_RE.finditer(err)]
    if proc.returncode != 0 and not images:
        tail = err.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise FFmpegError(f"ffmpeg could not read frames: {' | '.join(tail)}")
    if len(times) != len(images):  # should not happen; fall back to even spacing
        times = times[:len(images)] + [float("nan")] * (len(images) - len(times))
    return times, images, err


def thin(times: list[float], step: float) -> list[int]:
    """Indexes of frames at least ~``step`` seconds apart (keeps the first)."""
    keep, last = [], None
    for i, t in enumerate(times):
        if t != t:  # NaN
            continue
        if last is None or t - last >= step * 0.9:
            keep.append(i)
            last = t
    return keep


def sample(path: str | Path, step: float = 1.0, *, fast: bool = True,
           width: int = WIDTH, height: int = HEIGHT, extra_output: list[str] | None = None,
           view: str | None = None, hwaccel: str | None = None) -> Frames:
    """About one frame every ``step`` seconds of the whole video.

    ``view`` ("front", "rear", "left", "right") reframes 360 video into that
    flat view first (``cameras.spherical``); ordinary video ignores it.

    ``extra_output`` adds a second ffmpeg output to the first pass, so other
    data (the audio, see ``betterdashcams.decode``) comes out of the same read.

    ``hwaccel`` is an ffmpeg ``-hwaccel`` method, "none", or None for the
    ``BDC_HWACCEL`` setting / the best one that works here (see ``hw_method``).
    """
    path = Path(path)
    hw = hw_method(path) if hwaccel is None else (None if hwaccel in ("", "none") else hwaccel)
    try:
        return _sample(path, step, fast, width, height, extra_output, view, hw)
    except FFmpegError:
        if not hw:
            raise
        _hw_failed(hw)  # a driver that probes fine but fails on real footage
        return _sample(path, step, fast, width, height, extra_output, view, None)


def _sample(path: Path, step: float, fast: bool, width: int, height: int,
            extra_output: list[str] | None, view: str | None, hw: str | None) -> Frames:
    ffmpeg = require("ffmpeg")
    base = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "info", "-nostdin", "-y"]
    hwa = ["-hwaccel", hw] if hw else []
    out = ["-an", "-sn", "-dn", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    extra = list(extra_output or [])
    vargs = _video(path, view, f"scale={width}:{height},showinfo")
    if fast:
        vid = _video_track(path)
        res = None
        if vid is not None and not vid.reordered:
            plan = keyframe_plan(path, step, vid) if vargs[:1] == ["-vf"] else None
            if plan is not None and plan[2] > 1 and _pipe_ok.get(ffmpeg, True):
                # Keyframes come more often than needed (Viofo: every 0.5 s): pass
                # only every ``stride``-th video packet to the decoder.
                first, stride, _ = plan
                res = _run_pipe(path, ffmpeg, first, stride, base, hwa, vargs, out, extra, width, height)
                if res is not None:
                    extra = []
            if res is None:
                # -discard:v nokey drops the other packets in the demuxer, so the
                # decoder still runs its frame threads (-skip_frame nokey ran on
                # one core). Only without B-frames: with them the decoder's
                # reorder delay would shift the timestamps.
                cmd = base + hwa + ["-discard:v", "nokey", "-i", str(path), *vargs,
                                    "-fps_mode", "passthrough"] + out + extra
                extra = []
                res = _run(cmd, width, height)[:2]
        if res is None:
            cmd = base + hwa + ["-skip_frame", "nokey", "-i", str(path), *vargs,
                                "-fps_mode", "passthrough"] + out + extra
            extra = []
            res = _run(cmd, width, height)[:2]
        times, images = res
        keep = thin(times, step)
        if len(keep) >= 2:
            span = times[keep[-1]] - times[keep[0]]
            # Keyframes close enough together to give roughly the asked rate?
            if span / (len(keep) - 1) <= step * 1.6:
                return Frames([times[i] for i in keep], [images[i] for i in keep], "keyframes")
    cmd = base + hwa + ["-i", str(path), *_video(path, view, f"fps=1/{step:g},scale={width}:{height},showinfo")
                        ] + out + extra
    times, images, _ = _run(cmd, width, height)
    times = [t if t == t else i * step for i, t in enumerate(times)]
    return Frames(times, images, "decode")


def _video_track(path):
    """The one video track of an MP4/MOV (sample table only), else None."""
    from ..cameras import mp4
    try:
        vids = [t for t in mp4.tracks(path) if t.handler == b"vide"]
    except Exception:
        return None
    return vids[0] if len(vids) == 1 else None


def keyframe_plan(path: str | Path, step: float, track=None) -> tuple[int, int, int] | None:
    """(first, stride, per_step): the video packet numbers of evenly spaced
    keyframes about ``step`` s apart, from the MP4 sync-sample table (no
    decoding), and how many keyframes there are per ``step``. None when the
    file isn't MP4, or the keyframes are irregular or too sparse."""
    t = track or _video_track(path)
    if t is None or not t.sync or len(t.sync) < 3:
        return None
    sync = [i for i in t.sync if 0 <= i < len(t.times)]
    if len(sync) < 3:
        return None
    gaps = {b - a for a, b in zip(sync, sync[1:])}
    if len(gaps) != 1:  # irregular GOP (or a cut): let ffmpeg pick
        return None
    gop = gaps.pop()
    period = t.times[sync[1]] - t.times[sync[0]]
    if period <= 0 or period > step * 1.6:
        return None
    mult = max(1, int(step / period + 0.1))  # keyframes per step (thin() keeps >= 0.9 step)
    return sync[0], gop * mult, mult


# ffmpeg builds whose noise bitstream filter has no 'drop' expression (< 6.0).
_pipe_ok: dict[str, bool] = {}


def _run_pipe(path: Path, ffmpeg: str, first: int, stride: int, base: list[str], hwa: list[str],
              vargs: list[str], out: list[str], extra: list[str], w: int, h: int):
    """Demux with packet dropping in one ffmpeg, decode in a second one."""
    drop = f"noise=drop=not(key)+lt(n\\,{first})+gt(mod(n-{first}\\,{stride})\\,0)"
    demux = base[:1] + ["-hide_banner", "-nostats", "-loglevel", "error", "-nostdin", "-y",
                        "-i", str(path), "-map", "0:v:0", "-c", "copy", "-bsf:v", drop,
                        "-f", "nut", "pipe:1"] + extra
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    a = subprocess.Popen(demux, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    a_err: list[bytes] = []
    ta = threading.Thread(target=lambda: a_err.extend(iter(lambda: a.stderr.read(65536), b"")),
                          daemon=True)
    ta.start()
    try:
        cmd = base + hwa + ["-f", "nut", "-i", "pipe:0", *vargs, "-fps_mode", "passthrough"] + out
        times, images, _ = _run(cmd, w, h, stdin=a.stdout)
    except FFmpegError:
        times, images = [], []
    finally:
        a.stdout.close()
        a.wait()
        ta.join()
    if a.returncode != 0 or not images:
        msg = b"".join(a_err).decode("utf-8", "replace")
        if a.returncode != 0 and ("drop" in msg or "noise" in msg or "Option" in msg):
            _pipe_ok[ffmpeg] = False  # this ffmpeg can't drop packets by expression
        return None
    return times, images


# ------------------------------------------------------------------ hardware decode
# Tried in order; the first that decodes this kind of clip is used for the rest
# of the run. All decode to system memory, so the filters stay the same.
HW_CANDIDATES = {
    "darwin": ("videotoolbox",),
    "win32": ("cuda", "d3d11va"),
    "linux": ("cuda", "vaapi"),
}
_hw_lock = threading.Lock()
_hw_cache: dict[tuple, str | None] = {}
_hw_bad: set[str] = set()


def hw_setting() -> str:
    """BDC_HWACCEL: "auto" (default), "none", or an ffmpeg -hwaccel method."""
    return (os.environ.get("BDC_HWACCEL") or "auto").strip().lower()


def hw_method(path: str | Path | None = None) -> str | None:
    """The hardware decoder to use for ``path``'s kind of video, or None for software."""
    want = hw_setting()
    if want in ("none", "off", "0", "no", "cpu"):
        return None
    if want != "auto":
        return None if want in _hw_bad else want
    import sys
    cands = HW_CANDIDATES.get(sys.platform, HW_CANDIDATES["linux"])
    try:
        ffmpeg = require("ffmpeg")
    except FFmpegError:
        return None
    codec = _codec(path) if path else ""
    key = (ffmpeg, codec)
    with _hw_lock:
        if key not in _hw_cache:
            _hw_cache[key] = next((m for m in cands if path and _hw_works(ffmpeg, m, path)), None)
        m = _hw_cache[key]
    return None if m in _hw_bad else m


def _codec(path) -> str:
    from ..cameras import mp4
    try:
        v = [t for t in mp4.tracks(path) if t.handler == b"vide"]
        return v[0].codec.decode("latin-1") if v else ""
    except Exception:
        return ""


_HW_FAIL = ("Failed setup for format", "hwaccel initialisation returned error",
            "Device creation failed", "No device available for decoder",
            "Cannot load lib", "Failed to create")


def _hw_works(ffmpeg: str, method: str, path) -> bool:
    """Decode one frame of ``path`` with ``method``; ffmpeg may silently fall
    back to software, so its log is checked too."""
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "verbose", "-nostdin",
           "-hwaccel", method, "-i", str(path), "-an", "-sn", "-dn", "-frames:v", "1",
           "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return False
    log = r.stderr.decode("utf-8", "replace")
    return r.returncode == 0 and not any(s in log for s in _HW_FAIL)


def _hw_failed(method: str) -> None:
    with _hw_lock:
        _hw_bad.add(method)


def hw_summary() -> str:
    """What the last runs decoded with, for logs: 'videotoolbox', 'software'..."""
    used = {m for m in _hw_cache.values() if m and m not in _hw_bad}
    return ", ".join(sorted(used)) or "software"


def _video(path, view: str | None, then: str) -> list[str]:
    from ..cameras.spherical import ffmpeg_video_args
    return ffmpeg_video_args(path, view, then)


def window(path: str | Path, start: float, end: float, count: int = 6,
           width: int = WIDTH, height: int = HEIGHT, view: str | None = None) -> Frames:
    """``count`` frames spread evenly over [start, end] seconds (for re-checking)."""
    ffmpeg = require("ffmpeg")
    start = max(0.0, start)
    span = max(end - start, 0.5)
    rate = count / span
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "info", "-nostdin",
           "-ss", f"{start:.3f}", "-i", str(path), "-t", f"{span:.3f}",
           *_video(path, view, f"fps={rate:.5f},scale={width}:{height},showinfo"),
           "-frames:v", str(count),
           "-an", "-sn", "-dn", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    times, images, _ = _run(cmd, width, height)
    times = [start + (t if t == t else i / rate) for i, t in enumerate(times)]
    return Frames(times, images, "window")


def jpeg(image: np.ndarray, width: int = 256, quality: int = 70) -> bytes:
    """Small JPEG thumbnail of one frame."""
    from io import BytesIO

    from PIL import Image
    im = Image.fromarray(image)
    h = round(im.height * width / im.width)
    im = im.resize((width, h), Image.BILINEAR)
    buf = BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()
