"""Flat front / rear / left / right views of 360 footage (FFmpeg ``v360``).

A 360 camera records everything around it, which as a picture is either:

* ``dfisheye``  both lenses side by side in one 2:1 frame (Insta360 .insv
  from older models),
* ``dual``      each lens its own square video stream in one .insv (newer
  Insta360 models): stacked side by side first, then as ``dfisheye``,
* ``fisheye``   one lens per file (Insta360 ONE X ``_00_`` / ``_10_`` files),
* ``equirect``  an exported 360 video (Insta360 Studio, YouTube style), marked
  by the MP4's spherical-video metadata.

``filter_graph`` turns one of those into an ordinary 16:9 picture looking
forward, back, left or right; the Trip Viewer (through ``flat_proxy``), Event
Search frames and Export all use it.

Not checked against real Insta360 files yet: lens field of view and which
half is the front lens come from the format descriptions. ``LENS_FOV`` and
``VIEWS`` are the knobs if a real file looks rotated or zoomed.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

# yaw, pitch in degrees; positive yaw turns right. Front = the first lens
# (left half of a dual-fisheye frame, or the first of two streams).
VIEWS: dict[str, tuple[float, float]] = {
    "front": (0.0, 0.0),
    "rear": (180.0, 0.0),
    "left": (-90.0, 0.0),
    "right": (90.0, 0.0),
}
DEFAULT_VIEW = "front"
FRONT_IS_FIRST_LENS = True  # flip if a real camera's "front" comes out as the rear
LENS_FOV = 200.0     # Insta360 lenses see a little more than a half sphere
OUT_H_FOV = 100.0    # flat view: horizontal field of view in degrees (16:9)
OUT_W, OUT_H = 1920, 1080
# ``comment`` tag bdc combine writes on joined .insv trips (the .mp4 loses the
# .insv name the layout is otherwise recognised by).
SPHERICAL_TAG = "bdc:360"


@dataclass(frozen=True)
class Layout:
    kind: str            # dfisheye | dual | fisheye | equirect
    width: int = 0       # first video stream
    height: int = 0


def v_fov(h_fov: float = OUT_H_FOV, w: int = OUT_W, h: int = OUT_H) -> float:
    """Vertical field of view that keeps a rectilinear picture undistorted."""
    return math.degrees(2 * math.atan(math.tan(math.radians(h_fov) / 2) * h / w))


def layout_from_probe(data: dict, name: str = "") -> Layout | None:
    """Projection from ``ffprobe -show_streams -of json`` output, or None for
    ordinary (flat) video."""
    vids = [s for s in data.get("streams", []) if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")]
    if not vids:
        return None
    v = vids[0]
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    for sd in v.get("side_data_list") or []:
        if "spherical" in str(sd.get("side_data_type", "")).lower():
            proj = str(sd.get("projection", "")).lower()
            if "equirect" in proj:
                return Layout("equirect", w, h)
            if "fisheye" in proj:
                return Layout("fisheye", w, h)
    tags = {k.lower(): str(v) for k, v in ((data.get("format") or {}).get("tags") or {}).items()}
    marked = SPHERICAL_TAG in tags.get("comment", "")
    if not (Path(name).suffix.lower() == ".insv" or marked) or not (w and h):
        return None
    if len(vids) >= 2 and abs(w - h) <= 8:
        return Layout("dual", w, h)
    if abs(w - 2 * h) <= 16:
        return Layout("dfisheye", w, h)
    if abs(w - h) <= 8:
        return Layout("fisheye", w, h)
    return Layout("dfisheye", w, h)


def probe_layout(path: str | os.PathLike) -> Layout | None:
    from ..ffmpeg import require
    try:
        out = subprocess.run([require("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json",
                              str(path)], capture_output=True, text=True, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return layout_from_probe(json.loads(out.stdout or "{}"), str(path))
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        return None


_cache: dict[tuple[str, float, int], Layout | None] = {}
_CACHE_MAX = 5000  # the GUI keeps this for days; one entry per clip looked at


def layout(path: str | os.PathLike) -> Layout | None:
    """``probe_layout`` remembered per file (path, mtime, size)."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError:
        return None
    key = (str(p), st.st_mtime, st.st_size)
    if key not in _cache:
        if len(_cache) >= _CACHE_MAX:
            _cache.clear()
        _cache[key] = probe_layout(p)
    return _cache.get(key)


def is_spherical(path: str | os.PathLike) -> bool:
    p = Path(path)
    return p.suffix.lower() == ".insv" or layout(p) is not None


def check_view(view: str) -> str:
    view = (view or DEFAULT_VIEW).lower()
    if view not in VIEWS:
        raise ValueError(f"unknown 360 view {view!r}; pick one of {', '.join(VIEWS)}")
    return view


def v360(lay: Layout, view: str, width: int = OUT_W, height: int = OUT_H,
         h_fov: float = OUT_H_FOV) -> str:
    """The ``v360`` filter (with ``hstack`` for two-stream files handled by
    ``filter_graph``) for one view."""
    yaw, pitch = VIEWS[check_view(view)]
    inp = {"dual": "dfisheye", "dfisheye": "dfisheye", "fisheye": "fisheye",
           "equirect": "equirect"}[lay.kind]
    if inp == "dfisheye" and FRONT_IS_FIRST_LENS:
        # FFmpeg's dfisheye looks at the right-hand lens for yaw 0 (checked
        # with a test pattern); our front is the first lens (left half /
        # first stream). Positive yaw turns right.
        yaw = (yaw + 360) % 360 - 180
    opts = [f"input={inp}", "output=flat", f"yaw={yaw:g}", f"pitch={pitch:g}",
            f"h_fov={h_fov:g}", f"v_fov={v_fov(h_fov, width, height):.2f}",
            f"w={width}", f"h={height}", "interp=linear"]
    if inp in ("dfisheye", "fisheye"):
        opts += [f"ih_fov={LENS_FOV:g}", f"iv_fov={LENS_FOV:g}"]
    return "v360=" + ":".join(opts)


def filter_graph(lay: Layout, view: str, inp: int | str = 0, out: str = "flat",
                 width: int = OUT_W, height: int = OUT_H, then: str = "") -> str:
    """A ``-filter_complex`` chain from input ``inp``'s video to ``[out]``.
    ``then`` appends more filters (e.g. ``scale=..,showinfo``)."""
    src = f"[{inp}:v:0][{inp}:v:1]hstack=inputs=2," if lay.kind == "dual" else f"[{inp}:v:0]"
    tail = f",{then}" if then else ""
    return f"{src}{v360(lay, view, width, height)}{tail}[{out}]"


def ffmpeg_video_args(path: str | os.PathLike, view: str | None, then: str) -> list[str]:
    """Arguments that pick and filter the video of input 0: ``-vf then`` for
    ordinary video (or when ``view`` is None), a reframing ``-filter_complex``
    for 360 video."""
    lay = layout(path) if view else None
    if lay is None:
        return ["-vf", then] if then else []
    return ["-filter_complex", filter_graph(lay, view, 0, "v", then=then), "-map", "[v]"]


# ------------------------------------------------------------------ viewer proxies
def proxy_dir() -> Path:
    from ..decode import cache_dir
    return cache_dir().parent / "flat360"


def proxy_path(path: str | os.PathLike, view: str) -> Path:
    p = Path(path)
    st = p.stat()
    key = hashlib.blake2b(f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode(),
                          digest_size=8).hexdigest()
    return proxy_dir() / f"{p.stem}.{check_view(view)}.{key}.mp4"


def flat_proxy(path: str | os.PathLike, view: str, *, height: int = 720,
               progress: Callable[[float], None] | None = None) -> Path:
    """A playable flat-view copy of a 360 clip for the Trip Viewer (Qt can't
    reframe while playing). H.264 ``height``p with the clip's audio, cached
    and reused until the clip changes. Returns ``path`` itself for flat video."""
    from ..ffmpeg import FFmpegError, require
    lay = layout(path)
    if lay is None:
        return Path(path)
    dest = proxy_path(path, view)
    if dest.exists() and dest.stat().st_size > 0:
        try:
            os.utime(dest)  # recently used: trim_proxies keeps it
        except OSError:
            pass
        return dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    width = int(round(height * 16 / 9 / 2)) * 2
    tmp = dest.with_name(dest.name + ".part.mp4")
    cmd = [require("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y", "-i", str(path),
           "-filter_complex", filter_graph(lay, view, 0, "v", width, height, "format=yuv420p"),
           "-map", "[v]", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
           "-g", "30", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart"]
    if progress:
        cmd += ["-progress", "pipe:1", "-nostats"]
    cmd.append(str(tmp))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE if progress else subprocess.DEVNULL,
                            stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                            errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # Drain stderr on a thread while stdout is read: a damaged clip can print
    # an error per frame, and once the pipe is full (4 KB on Windows) ffmpeg
    # would wait for us while we wait for it, forever.
    errs: list[str] = []
    t = threading.Thread(target=lambda: errs.extend(proc.stderr), daemon=True)
    t.start()
    if progress and proc.stdout:
        for line in proc.stdout:
            if line.startswith("out_time_us=") and line.strip()[12:].isdigit():
                progress(int(line.strip()[12:]) / 1e6)
    proc.wait()
    t.join(timeout=5)
    err = "".join(errs[-50:])
    if proc.returncode != 0 or not tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
        raise FFmpegError(f"could not make the {view} view of {Path(path).name}: "
                          f"{err.strip().splitlines()[-1] if err.strip() else proc.returncode}")
    os.replace(tmp, dest)
    trim_proxies()
    return dest


DEFAULT_PROXY_LIMIT_MB = 20480


def trim_proxies(limit_mb: float | None = None) -> None:
    """Delete least recently used flat-view copies until the folder fits
    ``limit_mb`` (env BDC_FLAT360_CACHE_MB, default 20 GB). Each is about
    40 MB per minute of 360 footage, and nothing else ever removed them."""
    if limit_mb is None:
        try:
            limit_mb = float(os.environ.get("BDC_FLAT360_CACHE_MB", DEFAULT_PROXY_LIMIT_MB))
        except ValueError:
            limit_mb = DEFAULT_PROXY_LIMIT_MB
    files = []
    for f in proxy_dir().glob("*.mp4"):
        if f.name.endswith(".part.mp4"):  # being written
            continue
        try:
            st = f.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, f))
    total = sum(size for _, size, _ in files)
    for _, size, f in sorted(files):
        if total <= limit_mb * 1024 * 1024:
            break
        try:
            f.unlink()
            total -= size
        except OSError:
            pass
