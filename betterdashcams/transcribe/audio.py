"""Pull the audio track out of a dashcam clip as 16 kHz mono float32."""

from __future__ import annotations

import shutil
import subprocess

import numpy as np

SAMPLE_RATE = 16000  # Whisper's native rate; the dashcam already records at 16 kHz mono.


class AudioError(RuntimeError):
    pass


def has_audio(path: str) -> bool:
    from ..ffmpeg import PROBE_TIMEOUT_S
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
             "stream=codec_type", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=PROBE_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return "audio" in out.stdout


def load_audio(path: str) -> np.ndarray:
    """The clip's audio as float32, via the shared decode cache (the card is never written).

    A clip that highlights or event search already read is not decoded again.
    """
    if shutil.which("ffmpeg") is None:
        raise AudioError("ffmpeg was not found on PATH")
    from ..decode import RATE, audio
    assert RATE == SAMPLE_RATE
    pcm, err = audio(path)
    if not pcm:
        raise AudioError(err or f"no audio decoded from {path}")
    return np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0
