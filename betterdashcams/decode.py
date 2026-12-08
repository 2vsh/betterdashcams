"""Decode each clip once and share the result between features.

Highlights (loudness), transcription (Whisper) and event search (frames) all
need data that is only in the compressed video. Reading a 4K clip off the card
or library is the slow part, so:

* ``audio(path)`` returns the clip's audio as 16 kHz mono signed 16-bit PCM
  bytes. It is cached on disk, keyed by the library's ``clip_id`` plus the
  file's size and mtime, so the second and third feature to ask for it don't
  decode anything.
* ``frames(path, ...)`` samples frames for event search. While ffmpeg is
  reading the video anyway it also writes the audio track into the same cache,
  so indexing a clip first makes highlights and transcription free.

The cache lives in the user's cache folder (``BDC_DECODE_CACHE`` overrides it)
and is trimmed to ``BDC_DECODE_CACHE_MB`` (default 4096 MB), oldest first.
Audio is about 1.9 MB per minute of video. Numpy is not required here.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from .ffmpeg import PROBE_TIMEOUT_S, require
from .library import clip_id

RATE = 16000                 # Whisper's rate; the dashcam already records 16 kHz mono
DEFAULT_LIMIT_MB = 4096
_SUFFIX = ".s16"
_NO_AUDIO = ".none"          # marker: the clip has no audio track
_lock = threading.Lock()


def cache_dir() -> Path:
    env = os.environ.get("BDC_DECODE_CACHE")
    if env:
        return Path(env)
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "betterdashcams" / "decode"


def _key(path: Path) -> str:
    st = path.stat()
    return f"{clip_id(path.name)}.{st.st_size}.{st.st_mtime_ns}"


def _cached(path: Path) -> bytes | None:
    """Cached PCM for this exact file (b"" if it has no audio), or None."""
    d, key = cache_dir(), _key(path)
    f = d / (key + _SUFFIX)
    try:
        data = f.read_bytes()
        os.utime(f)  # mark as recently used for trimming
        return data
    except OSError:
        pass
    return b"" if (d / (key + _NO_AUDIO)).exists() else None


def _store_tmp(path: Path) -> Path:
    d = cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{_key(path)}.{uuid.uuid4().hex}.part"


def _commit(path: Path, tmp: Path) -> None:
    """Move a finished ffmpeg output into the cache, dropping older versions of the clip."""
    d, key = cache_dir(), _key(path)
    try:
        if tmp.stat().st_size >= 2:
            os.replace(tmp, d / (key + _SUFFIX))
        else:
            tmp.unlink()
            (d / (key + _NO_AUDIO)).touch()
    except OSError:
        return
    prefix = clip_id(path.name) + "."
    for old in d.glob(prefix + "*"):
        if not old.name.startswith(key) and not old.name.endswith(".part"):
            try:
                old.unlink()
            except OSError:
                pass
    trim()


def trim(limit_mb: float | None = None) -> None:
    """Delete least recently used audio until the cache fits ``limit_mb``."""
    if limit_mb is None:
        try:
            limit_mb = float(os.environ.get("BDC_DECODE_CACHE_MB", DEFAULT_LIMIT_MB))
        except ValueError:
            limit_mb = DEFAULT_LIMIT_MB
    with _lock:
        import time
        for part in cache_dir().glob("*.part"):  # left behind by a cancelled job
            try:
                if time.time() - part.stat().st_mtime > 86400:
                    part.unlink()
            except OSError:
                pass
        files = []
        for f in cache_dir().glob("*" + _SUFFIX):
            try:
                st = f.stat()
            except OSError:
                continue
            files.append((st.st_mtime, st.st_size, f))
        total = sum(s for _, s, _ in files)
        for _, size, f in sorted(files):
            if total <= limit_mb * 1024 * 1024:
                break
            try:
                f.unlink()
                total -= size
            except OSError:
                pass


def audio_args(out: str) -> list[str]:
    """ffmpeg output options for the shared audio format (first audio track, if any)."""
    return ["-map", "0:a:0?", "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(RATE),
            "-f", "s16le", out]


def audio(path: str | os.PathLike) -> tuple[bytes, str]:
    """The clip's audio as 16 kHz mono s16le PCM, and ffmpeg's last error line.

    Returns (b"", message) when nothing could be decoded (no audio track,
    broken file). Successful results come from the cache when possible.
    """
    path = Path(path)
    hit = _cached(path)
    if hit is not None:
        return hit, "" if hit else "clip has no audio"
    ffmpeg = require("ffmpeg")
    tmp = _store_tmp(path)
    proc = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(path)]
                          + audio_args(str(tmp)), capture_output=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        data = tmp.read_bytes()
    except OSError:
        data = b""
    lines = proc.stderr.decode(errors="replace").strip().splitlines()
    # Parking clips raise harmless AAC "reserved bit" warnings; only a failed
    # run with no output is an error, and only then is "no audio" remembered.
    if data or proc.returncode == 0:
        _commit(path, tmp)
        return data, "" if data else "clip has no audio"
    try:
        tmp.unlink()
    except OSError:
        pass
    if not has_audio_stream(path):  # ffmpeg refuses an output with no streams
        _mark_no_audio(path)
        return b"", "clip has no audio"
    return b"", lines[-1] if lines else f"no audio decoded from {path}"


def _mark_no_audio(path: Path) -> None:
    try:
        d = cache_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / (_key(path) + _NO_AUDIO)).touch()
    except OSError:
        pass


def _mp4_has_audio(path: str | os.PathLike) -> bool | None:
    """True/False from the MP4 header (a ``soun`` track), None if the file
    isn't an MP4/MOV we can read. Reads a few hundred bytes, no subprocess."""
    import struct

    from .cameras.mp4 import atoms, find, read_box
    try:
        with open(path, "rb") as f:
            moov = False
            for off, hl, size in find(f, [b"moov"]):
                moov = True
                for toff, thl, tsize in find(f, [b"trak", b"mdia"], off + hl, off + size):
                    for k, o, h, s in atoms(f, toff + thl, toff + tsize):
                        if k == b"hdlr" and read_box(f, o, h, s, 64)[8:12] == b"soun":
                            return True
            return False if moov else None
    except (OSError, ValueError, IndexError, struct.error):
        return None


def has_audio_stream(path: str | os.PathLike) -> bool:
    """Does the clip have an audio track? From the MP4 header when possible
    (about 0.1 ms), else ffprobe (tens of ms per clip)."""
    quick = _mp4_has_audio(path)
    if quick is not None:
        return quick
    try:
        out = subprocess.run([require("ffprobe"), "-v", "error", "-select_streams", "a",
                              "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=PROBE_TIMEOUT_S,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # includes TimeoutExpired: treat as no audio
        return False
    return "audio" in out.stdout


def frames(path: str | os.PathLike, step: float = 1.0, *, fast: bool = True, **kw):
    """Event-search frames (see ``search.frames.sample``), saving the audio on the way."""
    from .search import frames as fr
    path = Path(path)
    if _cached(path) is not None:
        return fr.sample(path, step, fast=fast, **kw)
    if not has_audio_stream(path):
        _mark_no_audio(path)
        return fr.sample(path, step, fast=fast, **kw)
    tmp = _store_tmp(path)
    out = fr.sample(path, step, fast=fast, extra_output=audio_args(str(tmp)), **kw)
    if tmp.exists():
        _commit(path, tmp)
    return out
