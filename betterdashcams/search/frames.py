"""Pull sample frames out of a video with ffmpeg, as RGB numpy arrays.

Decoding every frame of 4K H.264 is the slow part of indexing. Dashcams
usually write a keyframe every second or so, so the fast path decodes only
keyframes (``-skip_frame nokey``), which is many times quicker, and falls back
to a full decode when keyframes are too far apart.
"""

from __future__ import annotations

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


def _run(cmd: list[str], w: int, h: int) -> tuple[list[float], list[np.ndarray], bytes]:
    """Run ffmpeg writing raw RGB frames to stdout; showinfo on stderr gives each pts."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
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
           view: str | None = None) -> Frames:
    """About one frame every ``step`` seconds of the whole video.

    ``view`` ("front", "rear", "left", "right") reframes 360 video into that
    flat view first (``cameras.spherical``); ordinary video ignores it.

    ``extra_output`` adds a second ffmpeg output to the first pass, so other
    data (the audio, see ``betterdashcams.decode``) comes out of the same read.
    """
    ffmpeg = require("ffmpeg")
    base = [ffmpeg, "-hide_banner", "-nostats", "-loglevel", "info", "-nostdin"]
    out = ["-an", "-sn", "-dn", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    extra = list(extra_output or [])
    if fast:
        cmd = base + ["-skip_frame", "nokey", "-i", str(path),
                      *_video(path, view, f"scale={width}:{height},showinfo"),
                      "-fps_mode", "passthrough"] + out + extra
        extra = []
        times, images, _ = _run(cmd, width, height)
        keep = thin(times, step)
        if len(keep) >= 2:
            span = times[keep[-1]] - times[keep[0]]
            # Keyframes close enough together to give roughly the asked rate?
            if span / (len(keep) - 1) <= step * 1.6:
                return Frames([times[i] for i in keep], [images[i] for i in keep], "keyframes")
    cmd = base + ["-i", str(path), *_video(path, view, f"fps=1/{step:g},scale={width}:{height},showinfo")
                  ] + out + extra
    times, images, _ = _run(cmd, width, height)
    times = [t if t == t else i * step for i, t in enumerate(times)]
    return Frames(times, images, "decode")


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
