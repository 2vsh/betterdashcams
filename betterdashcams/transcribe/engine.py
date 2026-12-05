"""Run faster-whisper on one clip and return a Whisper-shaped dict."""

from __future__ import annotations

import re
from dataclasses import dataclass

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


def load_model(s: Settings):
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
