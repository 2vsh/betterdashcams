"""Local models: the image-text embedder used to index and search frames.

Needs the optional packages from ``bdc search-setup`` (torch, transformers,
pillow). Model weights download from Hugging Face on first use and are cached
in ``~/.cache/huggingface``.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from dataclasses import dataclass

# Image-text embedding models, best default first. Sizes are the download.
EMBED_MODELS = {
    "google/siglip2-base-patch16-384": "SigLIP 2 base, 384 px (default, ~1.5 GB, good detail)",
    "google/siglip2-base-patch16-224": "SigLIP 2 base, 224 px (~1.5 GB, ~3x faster, less detail)",
    "google/siglip2-large-patch16-384": "SigLIP 2 large, 384 px (~3.5 GB, better, ~3x slower)",
    "google/siglip2-so400m-patch14-384": "SigLIP 2 so400m, 384 px (~4.5 GB, best, slowest)",
}
DEFAULT_EMBED_MODEL = next(iter(EMBED_MODELS))

# Vision-language models for re-checking the top results (see recheck.py).
VLM_MODELS = {
    "Qwen/Qwen3-VL-2B-Instruct": "Qwen3-VL 2B (default, ~4.5 GB, ~5 GB VRAM)",
    "Qwen/Qwen3-VL-4B-Instruct": "Qwen3-VL 4B (~9 GB, ~10 GB VRAM, more accurate)",
    "Qwen/Qwen3-VL-8B-Instruct": "Qwen3-VL 8B (~17 GB, needs >16 GB VRAM or a 32 GB+ Mac)",
    "HuggingFaceTB/SmolVLM2-2.2B-Instruct": "SmolVLM2 2.2B (~4.5 GB, alternative)",
}
DEFAULT_VLM = next(iter(VLM_MODELS))

# Wrapping the description in a sentence like the captions these models were
# trained on helps a little. Several wordings are averaged. (A guess at good
# templates; tune with real footage.)
PROMPTS = ["{}", "a photo of {}.", "a dashcam photo of {}.", "a view from a car of {}."]

REQUIRED = ("torch", "transformers", "PIL", "numpy")


class MissingDependency(RuntimeError):
    pass


def missing_packages() -> list[str]:
    """Optional packages event search needs that are not installed."""
    return [m for m in REQUIRED if importlib.util.find_spec(m) is None]


def require_deps() -> None:
    miss = missing_packages()
    if miss:
        raise MissingDependency(
            f"Event search needs {', '.join(miss)}. Install with: bdc search-setup "
            "(or click 'Install event search' in the app).")


def pick_device(device: str = "auto") -> str:
    import torch
    if device != "auto":
        return device
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def device_summary(device: str = "auto") -> str:
    """One line for the UI, e.g. 'cuda (NVIDIA GeForce RTX 4070 Ti, 12 GB)'."""
    try:
        import torch
    except ImportError:
        return "torch not installed"
    d = pick_device(device)
    if d == "cuda" and torch.cuda.is_available():
        p = torch.cuda.get_device_properties(0)
        return f"cuda ({p.name}, {p.total_memory / 2**30:.0f} GB)"
    if d == "cpu":
        cuda_build = torch.version.cuda
        hint = (" - torch is the CPU build; run bdc search-setup to get the CUDA one"
                if sys.platform != "darwin" and not cuda_build and _has_nvidia() else "")
        return f"cpu ({os.cpu_count()} threads){hint}"
    return d


def _has_nvidia() -> bool:
    import shutil
    return shutil.which("nvidia-smi") is not None


def _dtype_kw(torch, device: str) -> dict:
    if device == "cuda":
        dt = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    elif device == "mps":
        dt = torch.float16
    else:
        dt = torch.float32
    return {"dtype": dt}


def load_pretrained(cls, model_id: str, torch, device: str):
    """from_pretrained with the right dtype across transformers versions."""
    kw = _dtype_kw(torch, device)
    try:
        model = cls.from_pretrained(model_id, **kw)
    except TypeError:  # transformers < 4.56 calls it torch_dtype
        model = cls.from_pretrained(model_id, torch_dtype=kw["dtype"])
    return model.to(device).eval()


def _features(out):
    """get_*_features returns a tensor in older transformers and an output object in newer."""
    if hasattr(out, "pooler_output") and out.pooler_output is not None:
        return out.pooler_output
    if hasattr(out, "image_embeds"):
        return out.image_embeds
    if hasattr(out, "text_embeds"):
        return out.text_embeds
    return out


@dataclass
class Embedder:
    """Wraps a SigLIP / CLIP style model: images and text into one vector space."""

    model_id: str = DEFAULT_EMBED_MODEL
    device: str = "auto"

    def __post_init__(self):
        require_deps()
        import torch
        from transformers import AutoModel, AutoProcessor
        self.torch = torch
        self.device = pick_device(self.device)
        self.processor = AutoProcessor.from_pretrained(self.model_id)
        self.model = load_pretrained(AutoModel, self.model_id, torch, self.device)
        self.dtype = next(self.model.parameters()).dtype
        # SigLIP turns cosine similarity into a probability with a learnt scale and bias.
        ls = getattr(self.model, "logit_scale", None)
        lb = getattr(self.model, "logit_bias", None)
        self.logit_scale = float(ls.detach().exp()) if ls is not None else 100.0
        self.logit_bias = float(lb.detach()) if lb is not None else 0.0
        self.is_siglip = "siglip" in self.model_id.lower()

    def images(self, images) -> "np.ndarray":  # noqa: F821
        """Unit-length float16 vectors, one row per HxWx3 uint8 image."""
        import numpy as np
        torch = self.torch
        inputs = self._pixels(images)
        inputs = {k: (v.to(self.device, self.dtype) if v.is_floating_point() else v.to(self.device))
                  for k, v in inputs.items()}
        with torch.inference_mode():
            f = _features(self.model.get_image_features(**inputs)).float()
        f = torch.nn.functional.normalize(f, dim=-1)
        return f.cpu().numpy().astype(np.float16)

    _tensor_ok = True

    def _pixels(self, images) -> dict:
        """Model inputs. Same-size frames go to the processor as one uint8
        tensor on the model's device, so resizing runs on the GPU (the
        torchvision processors in transformers 5 give the same pixels as
        PIL images); anything else goes the PIL way."""
        import numpy as np
        from PIL import Image
        arrays = [im for im in images if isinstance(im, np.ndarray)]
        if self._tensor_ok and arrays and len(arrays) == len(images) \
                and len({a.shape for a in arrays}) == 1 and arrays[0].ndim == 3:
            try:
                x = self.torch.from_numpy(np.stack(arrays)).permute(0, 3, 1, 2)
                kw = {} if self.device == "cpu" else {"device": self.device}
                return dict(self.processor(images=x.to(self.device) if kw else x,
                                           return_tensors="pt", **kw))
            except Exception:  # older/PIL-only processor or an op missing on this GPU
                self._tensor_ok = False
        pil = [Image.fromarray(im) if not isinstance(im, Image.Image) else im for im in images]
        return dict(self.processor(images=pil, return_tensors="pt"))

    def text(self, query: str, prompts=PROMPTS) -> "np.ndarray":  # noqa: F821
        """One unit-length float32 vector for a description (averaged over prompt wordings)."""
        import numpy as np
        torch = self.torch
        texts = [p.format(query.strip()) for p in prompts]
        kw = {"padding": "max_length", "max_length": 64, "truncation": True} if self.is_siglip \
            else {"padding": True}
        inputs = self.processor(text=[t.lower() if self.is_siglip else t for t in texts],
                                return_tensors="pt", **kw)
        inputs = {k: v.to(self.device) for k, v in inputs.items()}
        with torch.inference_mode():
            f = _features(self.model.get_text_features(**inputs)).float()
        f = torch.nn.functional.normalize(f, dim=-1).mean(0)
        f = torch.nn.functional.normalize(f, dim=-1)
        return f.cpu().numpy().astype(np.float32)

    def probability(self, cosine):
        """SigLIP's own 'does the text describe this image' probability (0-1)."""
        import numpy as np
        return 1.0 / (1.0 + np.exp(-(np.asarray(cosine) * self.logit_scale + self.logit_bias)))


MODEL_FILES = ["*.json", "*.safetensors", "*.txt", "*.model", "*.jinja", "tokenizer*"]


def _dir_bytes(d) -> int:
    from pathlib import Path
    total = 0
    for p in Path(d).rglob("*"):
        try:
            if p.is_file() and not p.is_symlink():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def ensure_downloaded(model_id: str, log=print, every: float = 2.0) -> bool:
    """Download a model's files up front, printing a progress line every few
    seconds ("Downloading <id>: 340 / 1,500 MB (23%), 0:45"), so the app can
    show the first-run download instead of a silent wait. Returns True if a
    download happened. Never raises: loading the model reports real errors."""
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        return False
    try:
        snapshot_download(model_id, allow_patterns=MODEL_FILES, local_files_only=True)
        return False  # already cached
    except Exception:
        pass
    import fnmatch
    import threading
    import time
    from pathlib import Path
    total = None
    try:
        from huggingface_hub import HfApi
        info = HfApi().model_info(model_id, files_metadata=True)
        total = sum((s.size or 0) for s in info.siblings or []
                    if any(fnmatch.fnmatch(s.rfilename.split("/")[-1], pat) for pat in MODEL_FILES))
    except Exception:
        total = None
    try:
        from huggingface_hub.constants import HF_HUB_CACHE
        repo_dir = Path(HF_HUB_CACHE) / ("models--" + model_id.replace("/", "--"))
    except Exception:
        repo_dir = None
    base = _dir_bytes(repo_dir) if repo_dir and repo_dir.exists() else 0
    stop = threading.Event()
    t0 = time.monotonic()

    def line():
        got = max(0, (_dir_bytes(repo_dir) if repo_dir and repo_dir.exists() else 0) - base)
        mins, secs = divmod(int(time.monotonic() - t0), 60)
        tot = f"{total / 1e6:,.0f}" if total else "?"
        pct = f" ({min(100, got * 100 // total)}%)" if total else ""
        log(f"Downloading {model_id}: {got / 1e6:,.0f} / {tot} MB{pct}, {mins}:{secs:02d}")

    def loop():
        while not stop.wait(every):
            line()

    line()
    th = threading.Thread(target=loop, daemon=True)
    th.start()
    try:
        snapshot_download(model_id, allow_patterns=MODEL_FILES)
    except Exception as e:  # e.g. offline: from_pretrained gives the real error next
        log(f"Download of {model_id} did not finish: {e}")
        return False
    finally:
        stop.set()
        th.join(timeout=5)
    line()
    return True
