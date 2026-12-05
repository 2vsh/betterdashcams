"""`bdc extras`: optional features that need big downloads.

From a pip/venv install these are ordinary pip extras (``.[transcribe]``,
``bdc search-setup``). In the packaged app there is no pip for the user to run,
so the app carries pip itself and installs the packages into a per-user folder
(``runtime.extras_dir()``), which it puts on ``sys.path`` at start-up.

    bdc extras                    # what is installed, and where
    bdc extras install transcribe # faster-whisper (+ CUDA libraries on NVIDIA PCs)
    bdc extras install search     # same as `bdc search-setup`
    bdc extras check              # import each installed extra (proves it loads)
    bdc extras reset              # delete every downloaded extra
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import runtime

TRANSCRIBE = ["faster-whisper>=1.0"]
TRANSCRIBE_GPU = ["nvidia-cublas-cu12", "nvidia-cudnn-cu12>=9,<10"]

# name -> (module that proves it is installed, what it is for)
EXTRAS = {
    "transcribe": ("faster_whisper", "speech-to-text with Whisper (about 300 MB, 1.3 GB with CUDA)"),
    "search": ("transformers", "natural-language event search (PyTorch, 1-4 GB)"),
}


def installed(name: str) -> bool:
    importlib.invalidate_caches()
    mod = EXTRAS[name][0]
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


def pip_install(*args: str) -> int:
    """``pip install *args`` into the right place for this install. Prints the command."""
    if not runtime.FROZEN:
        # The installers put uv in .venv: same packages, several times faster
        # (parallel downloads). Anything it can't do, pip gets a second try at.
        if _has_uv():
            cmd = [sys.executable, "-m", "uv", "pip", "install", "--python", sys.executable, *args]
            print("  $ " + " ".join(cmd), flush=True)
            if subprocess.call(cmd) == 0:
                return 0
            print("  uv could not install it; trying again with pip (slower)...", flush=True)
        cmd = [sys.executable, "-m", "pip", "install", *args]
        print("  $ " + " ".join(cmd), flush=True)
        return subprocess.call(cmd)
    target = runtime.extras_dir()
    target.mkdir(parents=True, exist_ok=True)
    _cleanup(target)
    # pip installs into an empty staging folder, then merge() moves it in. Not
    # `pip --target extras --upgrade`: that deletes the old copy first, and on
    # Windows a package this process (or the open app) has loaded, such as
    # numpy, cannot be deleted, which aborts pip half way through.
    staging = target.parent / f"_staging-{os.getpid()}"
    shutil.rmtree(staging, ignore_errors=True)
    # --only-binary: the app cannot compile anything.
    cmd = [*runtime.cli_command(), "_pip", "install", "--target", str(staging),
           "--only-binary=:all:", "--disable-pip-version-check", "--no-warn-script-location",
           *args]
    print("  $ " + " ".join(cmd), flush=True)
    try:
        rc = subprocess.call(cmd)
        if rc == 0:
            merge(staging, target)
        return rc
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _has_uv() -> bool:
    """uv is installed in this Python (`python -m uv` works). Off with BDC_NO_UV=1."""
    if os.environ.get("BDC_NO_UV"):
        return False
    try:
        return importlib.util.find_spec("uv") is not None
    except (ImportError, ValueError):
        return False


def merge(staging: Path, target: Path) -> list[str]:
    """Move every top-level entry of ``staging`` into ``target``, replacing old ones.

    An old entry that cannot be moved aside (Windows: a DLL in it is loaded) is
    kept, and the new copy dropped; returns those names. Restarting the app and
    installing again then updates them.
    """
    kept = []
    for item in sorted(staging.iterdir()):
        dest = target / item.name
        if dest.exists() or dest.is_symlink():
            aside = target / f"{item.name}{OLD_SUFFIX}{os.getpid()}"
            try:
                os.replace(dest, aside)
            except OSError:
                kept.append(item.name)
                continue
            _remove(aside)
        os.replace(item, dest)
    if kept:
        print(f"  In use, kept the installed copy of: {', '.join(kept)}. "
              "Close the app and install again to update them.", flush=True)
    return kept


OLD_SUFFIX = ".old-"


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    else:
        try:
            p.unlink()
        except OSError:
            pass


def _cleanup(target: Path) -> None:
    """Old copies a previous merge could not delete yet (they were loaded then)."""
    for p in target.glob(f"*{OLD_SUFFIX}*"):
        _remove(p)
    for p in target.parent.glob("_staging-*"):
        shutil.rmtree(p, ignore_errors=True)


def run_pip(argv: list[str]) -> int:
    """Hidden ``bdc _pip ...``: pip's own CLI, run inside the packaged app."""
    try:
        from pip._internal.cli.main import main as pip_main
    except ImportError:
        print("pip is not part of this build.", file=sys.stderr)
        return 1
    return pip_main(argv) or 0


def _install_transcribe(args) -> int:
    from .search.setup import has_nvidia
    gpu = has_nvidia() and not args.cpu
    print(f"[0/2] NVIDIA GPU: {'yes, adding CUDA 12 libraries' if gpu else 'no'}", flush=True)
    print("[1/2] Installing faster-whisper...", flush=True)
    if pip_install(*TRANSCRIBE, *(TRANSCRIBE_GPU if gpu else [])) != 0:
        return 1
    ok = installed("transcribe")
    print(f"[2/2] Transcription is {'ready' if ok else 'NOT importable (see the log above)'}. "
          "The Whisper model downloads on the first run.", flush=True)
    return 0 if ok else 1


def _install_search(args) -> int:
    from .search import setup
    ns = argparse.Namespace(download=False, reinstall_torch=False, model=None, vlm=None,
                            no_vlm=False)
    return setup.run(ns)


# What `check` imports for each extra, beyond the marker module.
CHECK_IMPORTS = {"transcribe": ["faster_whisper", "ctranslate2", "av"],
                 "search": ["torch", "torchvision", "transformers", "PIL", "huggingface_hub"]}


def check() -> int:
    """Import every installed extra; exit 1 if one is installed but will not load."""
    bad = 0
    for name in EXTRAS:
        if not installed(name):
            print(f"  {name:<11} not installed")
            continue
        for mod in CHECK_IMPORTS[name]:
            try:
                m = importlib.import_module(mod)
                print(f"  {name:<11} {mod} {getattr(m, '__version__', '')} OK", flush=True)
            except Exception as e:  # report every failure, not just the first
                bad += 1
                print(f"  {name:<11} {mod} FAILED: {type(e).__name__}: {e}", flush=True)
        if name == "search" and "torch" in sys.modules:
            t = sys.modules["torch"]
            x = t.ones(2, 2) @ t.ones(2, 2)
            dev = "cuda" if t.cuda.is_available() else (
                "mps" if t.backends.mps.is_available() else "cpu")
            print(f"  {'':<11} torch matmul ok ({float(x.sum())}), best device: {dev}")
    return 1 if bad else 0


def cmd(args) -> int:
    if args.action == "check":
        return check()
    if args.action == "install":
        return _install_transcribe(args) if args.name == "transcribe" else _install_search(args)
    if args.action == "reset":
        d = runtime.extras_dir()
        if not runtime.FROZEN:
            print("Not the packaged app: extras live in this Python's site-packages; "
                  "use pip uninstall.")
            return 1
        shutil.rmtree(d, ignore_errors=True)
        print(f"Deleted {d}")
        return 0
    print(f"Packaged app: {'yes' if runtime.FROZEN else 'no'}")
    if runtime.FROZEN:
        print(f"Extras folder: {runtime.extras_dir()}")
    ff = shutil.which("ffmpeg")
    print(f"ffmpeg: {ff or 'MISSING'}")
    for name, (_, what) in EXTRAS.items():
        print(f"  {name:<11} {'installed' if installed(name) else 'not installed':<14} {what}")
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("extras", help="list or install optional features (transcription, search)")
    p.add_argument("action", nargs="?", default="list", choices=["list", "install", "check", "reset"])
    p.add_argument("name", nargs="?", choices=list(EXTRAS), help="extra to install")
    p.add_argument("--cpu", action="store_true", help="transcribe: skip the CUDA libraries")
    p.set_defaults(func=_checked)


def _checked(args) -> int:
    if args.action == "install" and not args.name:
        print("Say which: bdc extras install transcribe | search", file=sys.stderr)
        return 2
    return cmd(args)
