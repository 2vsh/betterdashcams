"""Run faster-whisper on one clip and return a Whisper-shaped dict."""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from .audio import SAMPLE_RATE, load_audio

# Phrases Whisper tends to invent over road noise / silence. Dropped only when
# they are the *whole* segment, so a real "thank you" mid-sentence survives.
HALLUCINATIONS = {
    "thank you", "thanks for watching", "thank you for watching",
    "please subscribe", "subscribe", "you", "bye", "so", "uh", "um",
    "thank you so much for watching", "see you next time",
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z' ]", "", text.lower()).strip()


@dataclass
class Settings:
    model: str = "small"
    language: str | None = "en"
    device: str = "auto"
    compute_type: str = "int8"
    beam_size: int = 5
    word_timestamps: bool = True
    keep_noise: bool = False  # keep low-confidence / hallucination-looking segments


def _add_nvidia_dll_dirs() -> None:
    """Let CTranslate2 find the CUDA 12 / cuDNN 9 libraries from the pip `[gpu]` extra.

    `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` puts them in
    site-packages/nvidia/*/bin (Windows) or nvidia/*/lib (Linux), which the
    loader does not search by default. macOS has no CUDA, so it is a no-op there.
    """
    if sys.platform not in ("win32", "linux"):
        return
    try:
        import nvidia  # namespace package from the nvidia-* wheels
    except ImportError:
        return
    sub = "bin" if sys.platform == "win32" else "lib"
    dirs = [p / sub for root in nvidia.__path__ for p in Path(root).iterdir() if (p / sub).is_dir()]
    if not dirs:
        return
    if sys.platform == "win32":
        os.environ["PATH"] = os.pathsep.join(map(str, dirs)) + os.pathsep + os.environ.get("PATH", "")
        for d in dirs:
            os.add_dll_directory(str(d))
        return
    # Linux: LD_LIBRARY_PATH is only read at process start, so preload the
    # libraries globally; CTranslate2's later dlopen("libcublas.so.12") then
    # finds the already-loaded copy. Retry until no progress, since some of
    # them depend on each other.
    import ctypes

    pending = sorted(str(f) for d in dirs for f in d.glob("lib*.so*"))
    while pending:
        failed = []
        for f in pending:
            try:
                ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
            except OSError:
                failed.append(f)
        if len(failed) == len(pending):
            break
        pending = failed


# Approximate download sizes, so the first run doesn't look like a hang.
MODEL_SIZES = {"tiny": "75 MB", "base": "145 MB", "small": "480 MB", "medium": "1.5 GB",
               "large-v1": "3 GB", "large-v2": "3 GB", "large-v3": "3 GB",
               "large-v3-turbo": "1.6 GB", "turbo": "1.6 GB", "distil-large-v3": "1.5 GB"}


def model_is_cached(name: str) -> bool | None:
    """True if the model is already downloaded, False if not, None if unknown
    (a local folder, or faster-whisper missing)."""
    if Path(name).is_dir():
        return True
    try:
        from faster_whisper.utils import download_model
    except ImportError:
        return None
    try:
        download_model(name, local_files_only=True)
        return True
    except Exception:
        return False


def load_model(s: Settings):
    _add_nvidia_dll_dirs()
    try:
        from faster_whisper import WhisperModel
    except ImportError as e:  # pragma: no cover - exercised manually
        raise SystemExit(
            "faster-whisper is not installed. Run: pip install 'betterdashcams[transcribe]'"
        ) from e
    return WhisperModel(s.model, device=s.device, compute_type=s.compute_type)


def _keep(seg, keep_noise: bool) -> bool:
    if keep_noise:
        return True
    if not seg.text.strip():
        return False
    if getattr(seg, "no_speech_prob", 0.0) > 0.6 and getattr(seg, "avg_logprob", 0.0) < -1.0:
        return False
    if _norm(seg.text) in HALLUCINATIONS and getattr(seg, "avg_logprob", 0.0) < -0.5:
        return False
    return True


SILENCE_PEAK = 10 ** (-45 / 20)  # some clips (mic muted / parked) peak near -60 dB


def transcribe_audio(model, audio, s: Settings) -> dict:
    duration = round(len(audio) / SAMPLE_RATE, 2)
    if len(audio) == 0 or float(abs(audio).max()) < SILENCE_PEAK:
        return {"language": s.language, "duration": duration, "silent": True, "segments": []}
    segments, info = model.transcribe(
        audio,
        language=s.language,
        beam_size=s.beam_size,
        word_timestamps=s.word_timestamps,
        vad_filter=True,  # skip engine/road noise; big speed win on mostly-silent drives
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,  # stops one hallucination snowballing through a clip
    )
    out = []
    for seg in segments:
        if not _keep(seg, s.keep_noise):
            continue
        item = {
            "start": round(seg.start, 2),
            "end": round(seg.end, 2),
            "text": seg.text.strip(),
        }
        if s.word_timestamps and getattr(seg, "words", None):
            item["words"] = [
                {"start": round(w.start, 2), "end": round(w.end, 2),
                 "word": w.word, "probability": round(w.probability, 3)}
                for w in seg.words
            ]
        out.append(item)
    return {
        "language": getattr(info, "language", s.language),
        "duration": duration,
        "segments": out,
    }


def transcribe_clip(model, path: str, s: Settings) -> dict:
    return transcribe_audio(model, load_audio(path), s)


def gpu_selftest() -> int:
    """Load the tiny Whisper model on CUDA and transcribe 1 s of silence.

    Used by install.bat to prove cuBLAS/cuDNN actually load. Returns 0 on success.
    """
    _add_nvidia_dll_dirs()
    try:
        import numpy as np
        from faster_whisper import WhisperModel

        model = WhisperModel("tiny", device="cuda", compute_type="float16")
        list(model.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32), language="en")[0])
    except Exception as e:  # noqa: BLE001 - report anything to the installer
        print(f"  GPU check failed, run bdc transcribe with --device cpu. ({e})")
        return 1
    print("  GPU check passed: transcription will run on your NVIDIA card.")
    return 0
