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

Checked on a real Insta360 X5 card (Dec 2026): two 1920x1920 HEVC streams
per .insv; the second stream is the front lens (the left half of the
camera's own LRV preview), and the camera's accelerometer (trailer record
0x300) says how far it is tilted, which ``Layout.tilt`` levels out. Older
single-stream (dfisheye) files and ``LENS_FOV`` are still from the format
descriptions.

The Trip Viewer plays 30-second flat pieces (``make_chunk``): a 26-minute
X5 clip is 8.7 GB of 8K HEVC, so making the whole flat copy first took
longer than the clip itself; pieces let playback start within seconds.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from struct import error as struct_error
import os
import subprocess
import sys
import threading
import time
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
FRONT_IS_FIRST_LENS = True  # front = left half of a dual-fisheye frame
# Two-stream (.insv "dual") files: which stream is the front lens. 1 on the
# Insta360 X5 (checked on a real card: the camera's own LRV preview puts that
# lens on the left, and it faces where the camera's screen side doesn't).
DUAL_FRONT_STREAM = 1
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
    duration: float = 0.0
    # Degrees the front lens looks above the horizon (camera mounted tilted),
    # from the camera's accelerometer; 0 = level or unknown.
    tilt: float = 0.0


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
    try:
        dur = float((data.get("format") or {}).get("duration") or v.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0.0
    for sd in v.get("side_data_list") or []:
        if "spherical" in str(sd.get("side_data_type", "")).lower():
            proj = str(sd.get("projection", "")).lower()
            if "equirect" in proj:
                return Layout("equirect", w, h, dur)
            if "fisheye" in proj:
                return Layout("fisheye", w, h, dur)
    tags = {k.lower(): str(v) for k, v in ((data.get("format") or {}).get("tags") or {}).items()}
    comment = tags.get("comment", "")
    marked = SPHERICAL_TAG in comment
    if not (Path(name).suffix.lower() == ".insv" or marked) or not (w and h):
        return None
    # A combined trip keeps the clips' mount tilt in its tag (the .insv
    # trailer with the motion record isn't copied).
    m = re.search(r"\btilt=(-?\d+(?:\.\d+)?)", comment) if marked else None
    tilt = float(m[1]) if m else 0.0
    if len(vids) >= 2 and abs(w - h) <= 8:
        return Layout("dual", w, h, dur, tilt)
    if abs(w - 2 * h) <= 16:
        return Layout("dfisheye", w, h, dur, tilt)
    if abs(w - h) <= 8:
        return Layout("fisheye", w, h, dur)
    return Layout("dfisheye", w, h, dur, tilt)


def spherical_tag(paths: list[str | os.PathLike]) -> str:
    """The ``comment`` tag for a file joined from these 360 clips: the
    SPHERICAL_TAG and their usual mount tilt (median), so the joined file is
    levelled like the clips were."""
    tilts = sorted(t for t in (read_tilt(p) for p in paths) if t)
    if not tilts:
        return SPHERICAL_TAG
    return f"{SPHERICAL_TAG} tilt={tilts[len(tilts) // 2]:g}"


def probe_layout(path: str | os.PathLike) -> Layout | None:
    from ..ffmpeg import require
    try:
        out = subprocess.run([require("ffprobe"), "-v", "error", "-show_streams", "-show_format", "-of", "json",
                              str(path)], capture_output=True, text=True, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        lay = layout_from_probe(json.loads(out.stdout or "{}"), str(path))
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
        return None
    if lay is not None and lay.kind in ("dual", "dfisheye") and Path(path).suffix.lower() == ".insv":
        tilt = read_tilt(path)
        if tilt:
            lay = Layout(lay.kind, lay.width, lay.height, lay.duration, tilt)
    return lay


def read_tilt(path: str | os.PathLike) -> float:
    """``Layout.tilt`` from the .insv trailer's motion record (0 if none)."""
    from .gpsread import insta360_records, insta360_tilt
    try:
        rec = insta360_records(path, {0x300}).get(0x300, b"")
    except (OSError, ValueError, struct_error):
        return 0.0
    t = insta360_tilt(rec) if rec else None
    return t if t is not None and abs(t) >= 1.0 else 0.0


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
    rorder = []
    if lay.tilt and inp == "dfisheye":
        # Level a tilted camera: tip the picture about the camera's own
        # side axis before turning to the view (rorder pyr; checked on a real
        # X5 clip mounted 43 degrees back: front and side views come out level).
        pitch += lay.tilt
        rorder = ["rorder=pyr"]
    opts = [f"input={inp}", "output=flat", f"yaw={yaw:g}", f"pitch={pitch:g}", *rorder,
            f"h_fov={h_fov:g}", f"v_fov={v_fov(h_fov, width, height):.2f}",
            f"w={width}", f"h={height}", "interp=linear"]
    if inp in ("dfisheye", "fisheye"):
        opts += [f"ih_fov={LENS_FOV:g}", f"iv_fov={LENS_FOV:g}"]
    return "v360=" + ":".join(opts)


def filter_graph(lay: Layout, view: str, inp: int | str = 0, out: str = "flat",
                 width: int = OUT_W, height: int = OUT_H, then: str = "") -> str:
    """A ``-filter_complex`` chain from input ``inp``'s video to ``[out]``.
    ``then`` appends more filters (e.g. ``scale=..,showinfo``)."""
    if lay.kind == "dual":
        a, b = DUAL_FRONT_STREAM, 1 - DUAL_FRONT_STREAM
        src = f"[{inp}:v:{a}][{inp}:v:{b}]hstack=inputs=2,"
    else:
        src = f"[{inp}:v:0]"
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
CHUNK_SECONDS = 30.0
# Bump when the picture a proxy holds changes (lens order, levelling...), so
# old cached pieces are not shown again.
PROXY_VERSION = "2"
STALL_SECONDS = 120.0  # ffmpeg reporting no progress this long counts as hung
PART_SUFFIX = ".part.mp4"  # a piece being written
# A piece being written changes every few seconds; one untouched this long was
# left by a crash or a force-quit (they can be gigabytes) and is deleted.
STALE_PART_SECONDS = 3600.0


def proxy_dir() -> Path:
    from ..decode import cache_dir
    return cache_dir().parent / "flat360"


def _proxy_key(p: Path) -> str:
    st = p.stat()
    return hashlib.blake2b(f"{p.resolve()}|{st.st_size}|{st.st_mtime_ns}|{PROXY_VERSION}".encode(),
                           digest_size=8).hexdigest()


def chunk_starts(duration: float, chunk: float | None = None) -> list[float]:
    """Where each piece starts; a last sliver under 2 s joins the piece before."""
    chunk = chunk or CHUNK_SECONDS
    if duration <= 0:
        return [0.0]
    n = max(1, math.ceil(duration / chunk - 1e-9))
    if n > 1 and duration - (n - 1) * chunk < 2.0:
        n -= 1
    return [k * chunk for k in range(n)]


def view_chunks(path: str | os.PathLike, view: str) -> list[tuple[float, Path]]:
    """The flat ``view`` pieces of a 360 clip: (start in the clip, file).
    The files may not exist yet (``make_chunk``). Empty for flat video."""
    p = Path(path)
    lay = layout(p)
    if lay is None:
        return []
    key = _proxy_key(p)
    view = check_view(view)
    return [(s, proxy_dir() / f"{p.stem}.{view}.{key}.{k:04d}.mp4")
            for k, s in enumerate(chunk_starts(lay.duration))]


_hw: list[str] | None = None


def hwaccel_args() -> list[str]:
    """Hardware video decoding for ffmpeg, if this ffmpeg has it: decoding the
    X5's two 8K-class HEVC streams is most of the work. ``BDC_HWACCEL=0``
    turns it off."""
    global _hw
    if os.environ.get("BDC_HWACCEL", "").lower() in ("0", "off", "no", "false"):
        return []
    if _hw is None:
        from ..ffmpeg import require
        try:
            out = subprocess.run([require("ffmpeg"), "-hide_banner", "-hwaccels"], capture_output=True,
                                 text=True, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        except (OSError, subprocess.SubprocessError, RuntimeError):
            out = ""
        names = {ln.strip() for ln in out.splitlines()[1:] if ln.strip()}
        if sys.platform == "darwin" and "videotoolbox" in names:
            _hw = ["-hwaccel", "videotoolbox"]
        elif names & {"cuda", "d3d11va", "dxva2", "qsv", "vaapi"}:
            _hw = ["-hwaccel", "auto"]
        else:
            _hw = []
    return list(_hw)


_procs: set[subprocess.Popen] = set()


def _kill_all() -> None:
    for p in list(_procs):
        try:
            p.kill()
        except OSError:
            pass


import atexit  # noqa: E402

atexit.register(_kill_all)  # quitting mid-piece must not leave ffmpeg running


class ChunkCancelled(Exception):
    pass


# One encoder per piece in this process. A viewer job that was just replaced
# (new trip, view picked again) can still be finishing the piece the new job
# wants; two ffmpegs on one piece used to share one temp file, and whichever
# stopped first deleted or renamed the other's output mid-write ("Error
# writing trailer: No such file or directory").
_piece_locks: dict[Path, threading.Lock] = {}
_piece_locks_guard = threading.Lock()


def _piece_lock(dest: Path) -> threading.Lock:
    with _piece_locks_guard:
        if len(_piece_locks) > 2000:  # drop locks nobody holds
            for k in [k for k, v in _piece_locks.items() if not v.locked()]:
                del _piece_locks[k]
        return _piece_locks.setdefault(dest, threading.Lock())


def _ready(dest: Path) -> bool:
    try:
        return dest.stat().st_size > 0
    except OSError:
        return False


def make_chunk(path: str | os.PathLike, view: str, index: int, *, height: int = 720,
               progress: Callable[[float], None] | None = None,
               cancelled: Callable[[], bool] | None = None) -> Path:
    """Make piece ``index`` of ``view_chunks(path, view)`` (H.264 ``height``p
    with the clip's audio) unless it is cached; returns its file.

    ``progress(seconds done within the piece)``; ``cancelled()`` is polled
    twice a second and stops ffmpeg (raises ChunkCancelled). ffmpeg reporting
    nothing for STALL_SECONDS is killed and reported as an error, so a bad
    file can't hang the viewer. Tries hardware decoding first, then without.

    If another thread is making the same piece, waits for it and uses its
    result instead of encoding the piece a second time."""
    from ..ffmpeg import FFmpegError
    chunks = view_chunks(path, view)
    if not chunks:
        return Path(path)
    start, dest = chunks[index]
    lock = _piece_lock(dest)
    while not lock.acquire(timeout=0.5):
        if cancelled and cancelled():
            raise ChunkCancelled()
    try:
        if _ready(dest):
            try:
                os.utime(dest)  # recently used: trim_proxies keeps it
            except OSError:
                pass
            return dest
        lay = layout(path)
        length = (chunks[index + 1][0] - start) if index + 1 < len(chunks) else None
        hw = hwaccel_args()
        try:
            _encode(path, lay, view, start, length, dest, height, hw, progress, cancelled)
        except FFmpegError:
            if not hw or (cancelled and cancelled()):
                raise
            _encode(path, lay, view, start, length, dest, height, [], progress, cancelled)
    finally:
        lock.release()
    trim_proxies()
    return dest


def _encode(path, lay: Layout, view: str, start: float, length: float | None, dest: Path,
            height: int, hw: list[str], progress, cancelled) -> None:
    from ..ffmpeg import FFmpegError, require
    dest.parent.mkdir(parents=True, exist_ok=True)
    width = int(round(height * 16 / 9 / 2)) * 2
    # A temp name of its own (another app window or a `bdc` command may be
    # making the same piece): ffmpeg reopens it by name at the end
    # (+faststart), so nobody else may delete or rename it meanwhile.
    tmp = dest.with_name(f"{dest.name}.{os.getpid()}-{threading.get_ident()}-"
                         f"{os.urandom(3).hex()}{PART_SUFFIX}")
    cmd = [require("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y", *hw]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if length is not None:
        cmd += ["-t", f"{length:.3f}"]
    cmd += ["-filter_complex", filter_graph(lay, view, 0, "v", width, height, "format=yuv420p"),
            "-map", "[v]", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-g", "30", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
            "-progress", "pipe:1", "-nostats", str(tmp)]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True, errors="replace",
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _procs.add(proc)
    # Drain stderr on a thread while stdout is read: a damaged clip can print
    # an error per frame, and once the pipe is full (4 KB on Windows) ffmpeg
    # would wait for us while we wait for it, forever.
    errs: list[str] = []
    t = threading.Thread(target=lambda: errs.extend(proc.stderr), daemon=True)
    t.start()
    state = {"last": time.monotonic(), "why": ""}
    done = threading.Event()

    def watch():  # Cancel and stall checks, even while no output comes
        while not done.wait(0.5):
            if cancelled and cancelled():
                state["why"] = "cancelled"
            elif time.monotonic() - state["last"] > STALL_SECONDS:
                state["why"] = "stalled"
            else:
                continue
            try:
                proc.kill()
            except OSError:
                pass
            return

    threading.Thread(target=watch, daemon=True).start()
    try:
        for line in proc.stdout:
            if line.startswith("out_time_us=") and line.strip()[12:].isdigit():
                state["last"] = time.monotonic()
                if progress:
                    progress(int(line.strip()[12:]) / 1e6)
            elif line.startswith("progress="):
                state["last"] = time.monotonic()
        proc.wait()
    finally:
        done.set()
        if proc.poll() is None:  # the progress callback raised (task cancelled)
            proc.kill()
            proc.wait()
        _procs.discard(proc)
        t.join(timeout=5)
        if proc.returncode != 0 or state["why"]:
            try:
                tmp.unlink()
            except OSError:
                pass
    if state["why"] == "cancelled":
        raise ChunkCancelled()
    err = "".join(errs[-50:]).strip()
    if state["why"] == "stalled":
        raise FFmpegError(f"ffmpeg stopped making progress on the {view} view of "
                          f"{Path(path).name} (nothing for {STALL_SECONDS:.0f} s)")
    if proc.returncode != 0 or not tmp.exists():
        raise FFmpegError(f"could not make the {view} view of {Path(path).name}: "
                          f"{err.splitlines()[-1] if err else f'ffmpeg exit code {proc.returncode}'}")
    os.replace(tmp, dest)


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
    now = time.time()
    for f in proxy_dir().glob("*.mp4"):
        try:
            st = f.stat()
        except OSError:
            continue
        if f.name.endswith(PART_SUFFIX):  # being written, or left by a crash
            if now - st.st_mtime > STALE_PART_SECONDS:
                try:
                    f.unlink()
                except OSError:
                    pass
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
