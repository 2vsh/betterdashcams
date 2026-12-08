"""`bdc search-setup`: install what event search needs into this Python.

Plain ``pip install torch`` gives the CPU-only build on Windows, which would
make indexing many times slower on an NVIDIA card. So on machines with an
NVIDIA GPU this installs torch from PyTorch's CUDA wheel index, trying the
newest CUDA build first. Macs get the normal build, which uses the Apple GPU
(MPS). Linux without NVIDIA gets the much smaller CPU build.
"""

from __future__ import annotations

import importlib
import shutil
import subprocess
import sys

# PyTorch CUDA builds, newest first. Only builds the NVIDIA driver supports are
# tried (nvidia-smi reports the newest CUDA version the driver can run); the
# first one pip can install wins. Which builds PyTorch publishes changes over
# time, hence several. The RTX 40 series works with all of them.
CUDA_INDEXES = ["cu132", "cu131", "cu130", "cu129", "cu128", "cu126", "cu124"]
PT_INDEX = "https://download.pytorch.org/whl/{}"
PACKAGES = ["transformers>=4.57", "pillow", "numpy", "huggingface_hub"]

DISK_NOTE = (
    "Disk space: PyTorch takes about 2.5-4 GB with CUDA (about 1 GB on a Mac or CPU-only), "
    "the search model about 1.5 GB and the vision model about 4.5 GB (downloaded on first use "
    "into ~/.cache/huggingface). The index itself is about 25 MB per hour of footage."
)


def has_nvidia() -> bool:
    if sys.platform == "darwin" or not shutil.which("nvidia-smi"):
        return False
    try:  # nvidia-smi can hang when the driver is in a bad state
        r = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and "GPU" in r.stdout


def driver_cuda() -> tuple[int, int] | None:
    """Newest CUDA version the installed NVIDIA driver supports, e.g. (12, 8)."""
    import re
    try:
        out = subprocess.run(["nvidia-smi"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", out)
    return (int(m.group(1)), int(m.group(2))) if m else None


def cuda_tags(driver: tuple[int, int] | None) -> list[str]:
    """CUDA_INDEXES the driver can run (all of them when unknown)."""
    if driver is None:
        return CUDA_INDEXES
    ok = [t for t in CUDA_INDEXES if (int(t[2:-1]), int(t[-1])) <= driver]
    return ok or CUDA_INDEXES[-1:]


def torch_status() -> tuple[bool, bool]:
    """(torch importable, it can use CUDA)."""
    try:
        import torch
    except Exception:
        return False, False
    return True, bool(torch.version.cuda)


def pip(*args: str) -> int:
    from ..extras import pip_install  # the packaged app installs into its extras folder
    return pip_install(*args)


def run(args) -> int:
    print(DISK_NOTE, flush=True)
    nvidia = has_nvidia()
    have, cuda = torch_status()
    steps = 3 if args.download else 2
    print(f"[0/{steps}] NVIDIA GPU: {'yes' if nvidia else 'no'}; torch installed: "
          f"{'yes' if have else 'no'}{' (CUDA build)' if cuda else ''}", flush=True)

    if have and (cuda or not nvidia) and not args.reinstall_torch:
        print(f"[1/{steps}] torch already fine, keeping it", flush=True)
    elif nvidia:
        ok = False
        drv = driver_cuda()
        if drv:
            print(f"  Driver supports CUDA up to {drv[0]}.{drv[1]}", flush=True)
        for tag in cuda_tags(drv):
            print(f"[1/{steps}] Installing PyTorch with CUDA ({tag}) - a large download...", flush=True)
            if pip("--upgrade", "torch", "torchvision", "--index-url", PT_INDEX.format(tag)) == 0:
                ok = True
                break
            print(f"  {tag} build not available, trying the next one", flush=True)
        if not ok:
            print("Could not install a CUDA build of PyTorch. Falling back to the normal one "
                  "(search will run on the CPU).", flush=True)
            if pip("torch", "torchvision") != 0:
                return 1
    elif sys.platform.startswith("linux"):
        print(f"[1/{steps}] Installing PyTorch (CPU build)...", flush=True)
        if pip("torch", "torchvision", "--index-url", PT_INDEX.format("cpu")) != 0:
            return 1
    else:
        print(f"[1/{steps}] Installing PyTorch...", flush=True)
        if pip("torch", "torchvision") != 0:
            return 1

    print(f"[2/{steps}] Installing transformers, pillow, numpy...", flush=True)
    if pip(*PACKAGES) != 0:
        return 1
    importlib.invalidate_caches()
    try:
        import torch
        dev = ("cuda: " + torch.cuda.get_device_name(0)) if torch.cuda.is_available() else (
            "mps (Apple GPU)" if torch.backends.mps.is_available() else "cpu")
        print(f"  torch {torch.__version__}, will run on {dev}", flush=True)
    except Exception as e:  # report, the packages may still be usable after a restart
        print(f"  torch did not import: {e}", flush=True)

    if args.download:
        from huggingface_hub import snapshot_download
        from .models import DEFAULT_EMBED_MODEL, DEFAULT_VLM
        models = [args.model or DEFAULT_EMBED_MODEL] + ([] if args.no_vlm else [args.vlm or DEFAULT_VLM])
        print(f"[3/{steps}] Downloading models: {', '.join(models)}", flush=True)
        for m in models:
            snapshot_download(m, allow_patterns=["*.json", "*.safetensors", "*.txt",
                                                 "*.model", "*.jinja", "tokenizer*"])
            print(f"  got {m}", flush=True)
    print(f"[{steps}/{steps}] Event search is ready. Restart the app if it is open.", flush=True)
    return 0
