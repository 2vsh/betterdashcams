"""Where the program runs from: a normal Python install or the packaged app.

The packaged app (PyInstaller, see ``packaging/``) has no Python or pip the
user can reach, so this module handles the three things that differ there:

* **FFmpeg** ships inside the app (``<bundle>/ffmpeg``). ``setup()`` puts that
  folder first on PATH, so every ``ffmpeg``/``ffprobe`` call finds it. A copy on
  the system PATH is still used when the bundle has none (``pip`` installs).
* **The CLI**: the app has a second executable, ``bdc`` (``bdc.exe``), next to
  the GUI one. GUI jobs run it instead of ``python -m betterdashcams``.
* **Optional extras** (transcription, event search) are too big to ship
  (PyTorch alone is 1-4 GB), so they are downloaded on demand by pip, run inside
  the app, into a per-user folder that ``setup()`` adds to ``sys.path``. See
  ``extras.py``.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "betterdashcams"
FROZEN = bool(getattr(sys, "frozen", False))


def bundle_dir() -> Path | None:
    """Folder PyInstaller unpacked the app into, or None when not packaged."""
    if not FROZEN:
        return None
    return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))


def data_dir() -> Path:
    """Per-user folder for things the app downloads. BDC_DATA_DIR overrides."""
    if os.environ.get("BDC_DATA_DIR"):
        return Path(os.environ["BDC_DATA_DIR"])
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / APP_NAME


def extras_dir() -> Path:
    """Where the packaged app pip-installs optional extras.

    Keyed by Python version and platform: compiled wheels only load in the
    interpreter they were built for, and a new app release may bundle a newer
    Python, in which case the extras are simply installed again.
    """
    tag = f"py{sys.version_info.major}{sys.version_info.minor}-{sys.platform}"
    return data_dir() / "extras" / tag


def ffmpeg_dirs() -> list[Path]:
    """Folders holding a bundled FFmpeg, best first."""
    out = []
    b = bundle_dir()
    if b is not None:
        out.append(b / "ffmpeg")
    return [d for d in out if d.is_dir()]


def cli_command() -> list[str]:
    """argv prefix that runs the ``bdc`` command line from this install."""
    if FROZEN:
        exe = Path(sys.executable)
        name = "bdc.exe" if sys.platform == "win32" else "bdc"
        return [str(exe.with_name(name))]
    exe = Path(sys.executable)
    # On Windows the GUI runs under pythonw.exe, which has no stdout, so use the
    # python.exe next to it (Qt hides its console window).
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        exe = exe.parent / "python.exe"
    return [str(exe), "-m", "betterdashcams"]


_done = False


def setup() -> None:
    """Make bundled FFmpeg and downloaded extras visible. Safe to call twice."""
    global _done
    if _done:
        return
    _done = True
    dirs = [str(d) for d in ffmpeg_dirs()]
    if dirs:
        os.environ["PATH"] = os.pathsep.join(dirs + [os.environ.get("PATH", "")])
    if FROZEN:
        ex = extras_dir()
        try:
            ex.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if str(ex) not in sys.path:
            # Before the bundle's own modules: PyInstaller ships only the parts
            # of a package our code imports (e.g. a jinja2 without jinja2.meta),
            # and such a partial copy must not hide the complete one pip
            # installed. Still after base_library.zip / lib-dynload (stdlib core).
            b = str(bundle_dir())
            at = sys.path.index(b) if b in sys.path else len(sys.path)
            sys.path.insert(at, str(ex))
        # Hugging Face, Whisper and friends print progress bars to stderr; in
        # the windowed app that may be None, which crashes tqdm.
        for name in ("stdout", "stderr"):
            if getattr(sys, name) is None:
                setattr(sys, name, open(os.devnull, "w"))
