"""Moments where someone in the car says something worth a look.

Reads the per-clip JSON sidecars written by ``bdc transcribe``
(Whisper-shaped: {"segments": [{"start", "end", "text", "words": [...]}]}).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .events import Event

# A first guess; pass --keywords to replace it.
DEFAULT_KEYWORDS = [
    "watch out", "look out", "oh my god", "oh my gosh", "holy", "what the",
    "jesus", "whoa", "woah", "wow", "crash", "accident", "almost hit", "close call",
    "idiot", "dude", "are you kidding", "did you see", "look at that", "brake", "braking",
    "damn", "shit", "fuck", "police", "cop",
]


def compile_keywords(words: list[str]) -> re.Pattern:
    parts = sorted({w.strip().lower() for w in words if w.strip()}, key=len, reverse=True)
    if not parts:
        # An empty alternation would match at every word boundary.
        return re.compile(r"(?!x)x")
    # Allow only common word endings ("cops", "crashed", "fucking"), not any
    # longer word that starts the same way ("cop" must not match "copy").
    return re.compile(r"\b(" + "|".join(re.escape(p) for p in parts) + r")"
                      r"(?:s|es|d|ed|ing|in'?|er|ers)?\b", re.I)


def load_sidecar(transcripts_dir: str | Path, stem: str) -> dict | None:
    p = Path(transcripts_dir) / f"{stem}.json"
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def detect_keywords(doc: dict | None, pattern: re.Pattern) -> list[Event]:
    if not doc:
        return []
    events = []
    for seg in doc.get("segments", []):
        text = seg.get("text", "")
        seg_start = float(seg.get("start", 0.0))
        # Locate each timed word in the text, in order, so a match maps to the
        # word it starts in (the first word that merely contains the same
        # letters may be an earlier, unrelated one).
        spans, cursor = [], 0
        for w in seg.get("words") or []:
            token = str(w.get("word", "")).strip()
            if not token:
                continue
            i = text.find(token, cursor)
            if i < 0:
                continue
            spans.append((i, i + len(token), w))
            cursor = i + len(token)
        for m in pattern.finditer(text):
            at = seg_start
            for lo, hi, w in spans:
                if lo <= m.start() < hi:
                    at = float(w.get("start", at))
                    break
            events.append(Event("keyword", round(at, 2), 1.0,
                                f'"{text.strip()}"', {"keyword": m.group(1).lower()}))
    return events
