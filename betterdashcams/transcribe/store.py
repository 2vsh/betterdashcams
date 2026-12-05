"""Sidecar files, the searchable index, and search."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

INDEX = "index.jsonl"
READABLE = "transcript.txt"
_STEM_TIME = re.compile(r"^(\d{4})_(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_")


def start_from_stem(stem: str) -> datetime | None:
    """Filename time is the clip START in local time (YYYY_MMDD_HHMMSS_...)."""
    m = _STEM_TIME.match(stem)
    return datetime(*map(int, m.groups())) if m else None


def sidecar(out_dir: Path, stem: str, ext: str = ".json") -> Path:
    return Path(out_dir) / f"{stem}{ext}"


def _ts(sec: float, sep: str = ",") -> str:
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02}{sep}{ms:03}"


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_sidecars(out_dir: Path, doc: dict) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = doc["clip"]
    srt = "\n".join(
        f"{i}\n{_ts(s['start'])} --> {_ts(s['end'])}\n{s['text']}\n"
        for i, s in enumerate(doc["segments"], 1)
    )
    _atomic_write(sidecar(out_dir, stem, ".srt"), srt)
    path = sidecar(out_dir, stem)
    _atomic_write(path, json.dumps(doc, indent=2, ensure_ascii=False) + "\n")  # json last = "done" marker
    return path


def load_transcript(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def iter_transcripts(out_dir: str | Path) -> Iterator[dict]:
    for p in sorted(Path(out_dir).glob("*.json")):
        try:
            doc = load_transcript(p)
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and "segments" in doc and "clip" in doc:
            yield doc


def iter_segments(out_dir: str | Path) -> Iterator[dict]:
    """Every segment on the card, in wall-clock order, with absolute times added.

    Yields dicts with clip, source, start/end (seconds into the clip),
    time (ISO wall-clock of the segment start) and text.
    """
    rows = []
    for doc in iter_transcripts(out_dir):
        base = doc.get("clip_start")
        base = datetime.fromisoformat(base) if base else start_from_stem(doc["clip"])
        for s in doc["segments"]:
            wall = base + timedelta(seconds=s["start"]) if base else None
            rows.append({
                "time": wall.isoformat(timespec="seconds") if wall else None,
                "clip": doc["clip"],
                "source": doc.get("source"),
                "locked": doc.get("locked"),
                "start": s["start"],
                "end": s["end"],
                "text": s["text"],
            })
    rows.sort(key=lambda r: (r["time"] or "", r["clip"], r["start"]))
    return iter(rows)


def rebuild_index(out_dir: str | Path) -> int:
    out_dir = Path(out_dir)
    rows = list(iter_segments(out_dir))
    _atomic_write(out_dir / INDEX, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    lines, last_day = [], None
    for r in rows:
        day = (r["time"] or "")[:10]
        if day != last_day:
            lines.append(f"\n=== {day or 'unknown date'} ===")
            last_day = day
        clock = (r["time"] or "")[11:19] or "--:--:--"
        lines.append(f"{clock}  {r['clip']} @{_mmss(r['start'])}  {r['text']}")
    _atomic_write(out_dir / READABLE, "\n".join(lines).lstrip() + "\n")
    return len(rows)


def _mmss(sec: float) -> str:
    m, s = divmod(int(sec), 60)
    return f"{m}:{s:02}"


def search(out_dir: str | Path, query: str, regex: bool = False) -> list[dict]:
    """Case-insensitive search; plain queries match whole words/phrases."""
    pat = re.compile(query if regex else r"\b" + re.escape(query) + r"\b", re.I)
    idx = Path(out_dir) / INDEX
    if idx.exists():
        rows = (json.loads(l) for l in idx.read_text(encoding="utf-8").splitlines() if l.strip())
    else:
        rows = iter_segments(out_dir)
    return [r for r in rows if pat.search(r["text"])]
