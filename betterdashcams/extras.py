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
import shutil
import subprocess
import sys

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
    if runtime.FROZEN:
        target = runtime.extras_dir()
        target.mkdir(parents=True, exist_ok=True)
        # --only-binary: the app cannot compile anything. --upgrade: with
        # --target pip otherwise skips packages whose folder already exists.
        cmd = [*runtime.cli_command(), "_pip", "install", "--target", str(target),
               "--upgrade", "--only-binary=:all:", "--disable-pip-version-check",
               "--no-warn-script-location", *args]
    else:
        cmd = [sys.executable, "-m", "pip", "install", *args]
    print("  $ " + " ".join(cmd), flush=True)
    return subprocess.call(cmd)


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
