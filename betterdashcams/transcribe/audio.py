"""Pull the audio track out of a dashcam clip as 16 kHz mono float32."""

from __future__ import annotations

import shutil
import subprocess

import numpy as np

SAMPLE_RATE = 16000  # Whisper's native rate; the dashcam already records at 16 kHz mono.


class AudioError(RuntimeError):
    pass


def has_audio(path: str) -> bool:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
         "stream=codec_type", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    return "audio" in out.stdout


def load_audio(path: str) -> np.ndarray:
    """Decode the clip's audio straight into memory (no temp files, the card is never written)."""
    if shutil.which("ffmpeg") is None:
        raise AudioError("ffmpeg was not found on PATH")
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn",
         "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        capture_output=True,
    )
    # Parking clips raise harmless AAC "reserved bit" warnings; only fail when nothing decoded.
    if not proc.stdout:
        msg = proc.stderr.decode(errors="replace").strip().splitlines()
        raise AudioError(msg[-1] if msg else f"no audio decoded from {path}")
    return np.frombuffer(proc.stdout, np.int16).astype(np.float32) / 32768.0
