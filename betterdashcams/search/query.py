"""Search the index with a typed description and return ranked "moments".

A moment is a run of neighbouring frames in one video that match. Each one
reports where it is three ways: in the video that was indexed (``source`` +
``offset``), in the original card clip (``clip_source`` + ``clip_offset``;
the same thing unless a combined video was indexed), and on the wall clock
(``time``). ``map_to_combined`` adds the position in a combined trip video.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .index import Index, Source

# Words ignored when matching the description against what was said.
_STOP = set("""a an the of in on at to and or with without from for by is are was be
being been this that these those it its my me i we you he she they them there here
car cars vehicle road street some any very near next into onto over under while when
""".split())


def is_parking(meta: dict) -> bool:
    """True for a parking-mode clip, or a combined trip video made of them.

    Card clips carry kind "parking"; combined videos carry the trip's kind
    (``trip_kind``, from the `bdc combine` sidecar). Older index entries of
    combined videos lack it, so fall back to the file names of their clips
    (the camera marks parking clips with P / a Parking folder)."""
    kind = meta.get("kind")
    if kind in ("parking", "drive"):
        return kind == "parking"
    if meta.get("trip_kind"):
        return meta["trip_kind"] == "parking"
    clips = meta.get("clips") or []
    if not clips:
        return False
    from ..clips import parse_name
    parsed = [parse_name(c.get("file") or "") for c in clips]
    return all(c is not None and c.parking for c in parsed)


@dataclass
class Filters:
    min_speed: float | None = None     # km/h, frames without GPS fail a speed filter
    max_speed: float | None = None
    braking_within: float | None = None  # seconds; only moments near a hard brake
    locked_only: bool = False
    parking: bool | None = None        # True: parking clips only, False: driving only
    kinds: tuple[str, ...] | None = None  # "drive", "parking", "combined", "video"
    since: datetime | None = None
    until: datetime | None = None
    stems: set[str] | None = None      # only these indexed videos / original clips
    said: str | None = None            # regex; only moments near a transcript line matching it
    said_within: float = 10.0          # seconds around a moment to look for speech


@dataclass
class Moment:
    query: str
    source: str            # indexed video file
    stem: str
    offset: float          # peak, seconds into ``source``
    start: float           # first matching frame
    end: float             # last matching frame + step
    score: float           # cosine similarity of the best frame (plus boosts)
    raw_score: float       # cosine similarity before boosts
    prob: float            # the model's own match probability (0-1), rough
    rank: int = 0
    frame: int = 0         # frame number within the source (for its thumbnail)
    time: str | None = None  # wall clock (camera time) of the peak, ISO
    speed_kmh: float | None = None
    locked: bool = False
    kind: str = ""
    clip_source: str = ""  # original card clip holding the peak
    clip_offset: float = 0.0
    combined: str | None = None        # combined video the moment was mapped onto
    combined_offset: float | None = None
    braking: str = ""      # nearby hard brake, if any
    said: str = ""         # nearby transcript text, if any
    boosts: list[str] = field(default_factory=list)
    recheck: dict | None = None        # {"yes": prob, "answer": text, "model": id}
    view: str | None = None            # 360 clips: which flat view matched (front/rear/left/right)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Moment":
        names = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in names})

    def marker(self) -> dict:
        """The dict AppContext.add_timeline_markers / the Trip Viewer takes."""
        bits = [f"match {self.score:.3f}"]
        if self.view:  # 360 footage: the view the hit was seen in may not be the one on screen
            bits.append(f"seen in the {self.view} view")
        if self.recheck:
            bits.append(f"vision check {self.recheck.get('yes', 0):.0%} yes: "
                        f"{self.recheck.get('answer', '')}")
        if self.speed_kmh is not None:
            bits.append(f"{self.speed_kmh:.0f} km/h")
        if self.said:
            bits.append(f"said: {self.said}")
        # The marker covers start..end, so it begins at ``start``, not at the
        # peak frame (which can be anywhere inside the merged stretch).
        lead = max(self.offset - self.start, 0.0)
        at = self.clip_offset if self.clip_source else self.offset
        lead = min(lead, at)  # stay inside the clip that holds the peak
        when = self.time
        if when and lead:
            when = (datetime.fromisoformat(when) - timedelta(seconds=lead)).isoformat(
                timespec="seconds")
        return {"kind": "search", "label": self.query, "time": when,
                "source": self.clip_source or self.source,
                "offset": round(at - lead, 2),
                "duration": round(max(self.end - self.start, 0.0), 2),
                "score": round(self.recheck["yes"] if self.recheck else self.prob, 3),
                "note": " · ".join(bits)}


# ------------------------------------------------------------------ helpers

def original_clip(src: Source, offset: float) -> tuple[str, float]:
    """(original clip path, seconds into it) for ``offset`` seconds into ``src``."""
    clips = src.meta.get("clips")
    if clips:
        for c in reversed(clips):
            if offset >= c["offset"]:
                return c["file"], offset - c["offset"]
    return src.path, offset


def map_to_combined(moments: list[Moment], sidecar: str | Path) -> list[Moment]:
    """Keep moments inside the combined trip video ``sidecar`` (.json or .mp4)
    and set ``combined`` / ``combined_offset`` on them."""
    p = Path(sidecar)
    side = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
    video = str(p.with_suffix(".mp4"))
    where = {Path(c["file"]).stem.upper(): float(c["offset"]) for c in side.get("clips", [])}
    out = []
    for m in moments:
        stem = Path(m.clip_source or m.source).stem.upper()
        if Path(m.source).stem.upper() == p.stem.upper():
            m.combined, m.combined_offset = video, m.offset
        elif stem in where:
            m.combined, m.combined_offset = video, round(where[stem] + m.clip_offset, 2)
        else:
            continue
        out.append(m)
    return out


def combined_stems(sidecar: str | Path) -> set[str]:
    """Stems to search for a combined video: its original clips and itself."""
    p = Path(sidecar)
    side = json.loads(p.with_suffix(".json").read_text(encoding="utf-8"))
    return {Path(c["file"]).stem for c in side.get("clips", [])} | {p.stem}


def load_transcripts(folder: str | Path | None) -> dict[str, list[dict]]:
    """Transcript segments per clip stem, from `bdc transcribe` output."""
    if not folder or not Path(folder).is_dir():
        return {}
    from ..transcribe import store
    out: dict[str, list[dict]] = {}
    for doc in store.iter_transcripts(folder):
        out[doc["clip"].upper()] = doc.get("segments", [])
    return out


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z']+", text.lower()) if len(w) > 2 and w not in _STOP}


def _near_speech(segs: list[dict], t: float, within: float) -> list[dict]:
    return [s for s in segs if s["start"] - within <= t <= s["end"] + within]


# ------------------------------------------------------------------ search

def search(index: Index, embedder, query: str, *, top: int = 40, filters: Filters | None = None,
           negative: str | None = None, transcripts: dict[str, list[dict]] | None = None,
           merge_gap: float = 4.0, text_vec=None) -> list[Moment]:
    """Best ``top`` moments for ``query``. ``embedder`` must match ``index.model_id``.

    Scoring (guesses, tune on real footage): cosine similarity of the frame to
    the description; minus half the similarity to ``negative``; plus 0.02 when
    a word of the description was also said within 10 s (needs transcripts).
    """
    import numpy as np
    f = filters or Filters()
    if len(index) == 0 or not query.strip():
        return []
    q = text_vec if text_vec is not None else embedder.text(query)
    raw = index.emb @ q
    score = raw.copy()
    if negative and negative.strip():
        score -= 0.5 * (index.emb @ embedder.text(negative))

    # Per-frame filters, done per video with numpy.
    keep = np.ones(len(score), bool)
    said_re = re.compile(f.said, re.I) if f.said else None
    qwords = _words(query)
    transcripts = transcripts or {}
    for s in index.sources:
        sl = slice(s.row0, s.row0 + len(s.t))
        m = s.meta
        ok = True
        if f.locked_only and not m.get("locked"):
            ok = False
        if f.kinds and m.get("kind") not in f.kinds:
            ok = False
        if f.parking is not None and is_parking(m) != f.parking:
            ok = False
        if f.stems is not None:
            names = ({s.stem, Path(s.path).stem}
                     | {Path(c["file"]).stem for c in m.get("clips") or []})
            if not names & f.stems:
                ok = False
        if not ok:
            keep[sl] = False
            continue
        k = keep[sl]
        if f.min_speed is not None:
            k &= ~np.isnan(s.speed) & (s.speed >= f.min_speed)
        if f.max_speed is not None:
            k &= ~np.isnan(s.speed) & (s.speed <= f.max_speed)
        if f.braking_within is not None:
            bt = np.array([b["offset"] for b in m.get("braking") or []], np.float32)
            k &= (np.abs(s.t[:, None] - bt[None, :]) <= f.braking_within).any(1) if len(bt) \
                else np.zeros(len(s.t), bool)
        if f.since or f.until or f.stems is not None:
            for i, t in enumerate(s.t):
                if not k[i]:
                    continue
                w = s.wall(float(t))
                if (f.since and (w is None or w < f.since)) or (f.until and (w is None or w >= f.until)):
                    k[i] = False
                elif f.stems is not None and m.get("clips"):
                    if Path(original_clip(s, float(t))[0]).stem not in f.stems and s.stem not in f.stems:
                        k[i] = False
        if said_re or (transcripts and qwords):
            for i, t in enumerate(s.t):
                if not k[i]:
                    continue
                cpath, coff = original_clip(s, float(t))
                segs = transcripts.get(Path(cpath).stem.upper(), [])
                near = _near_speech(segs, coff, f.said_within)
                if said_re and not any(said_re.search(x["text"]) for x in near):
                    k[i] = False
                elif qwords and any(qwords & _words(x["text"]) for x in near):
                    score[s.row0 + i] += 0.02
        keep[sl] = k

    order = np.argsort(-np.where(keep, score, -np.inf))
    n_keep = int(keep.sum())
    moments: list[Moment] = []
    open_: dict[int, list[Moment]] = {}
    examined = 0
    for row in order[:n_keep]:
        examined += 1
        src, i = index.locate(int(row))
        t = float(src.t[i])
        step = float(src.meta.get("step") or 1.0)
        si = int(index.row_source[row])
        hit = None
        for mo in open_.get(si, []):
            if mo.start - merge_gap <= t <= mo.end + merge_gap:
                hit = mo
                break
        if hit is not None:
            # Close to an accepted moment: widen it if the frame is nearly as good.
            if score[row] >= hit.score - 0.015:
                hit.start, hit.end = min(hit.start, t), max(hit.end, t + step)
            continue
        if len(moments) >= top:
            if examined > top * 50:
                break
            continue
        mo = _moment(index, embedder, query, src, i, float(score[row]), float(raw[row]), transcripts)
        moments.append(mo)
        open_.setdefault(si, []).append(mo)
    for r, mo in enumerate(moments, 1):
        mo.rank = r
    return moments


def _moment(index, embedder, query, src: Source, i: int, score: float, raw: float,
            transcripts) -> Moment:
    t = float(src.t[i])
    step = float(src.meta.get("step") or 1.0)
    w = src.wall(t)
    sp = float(src.speed[i])
    cpath, coff = original_clip(src, t)
    mo = Moment(query=query, source=src.path, stem=src.stem, offset=round(t, 2), start=t,
                end=t + step, score=round(score, 4), raw_score=round(raw, 4),
                prob=round(float(embedder.probability(raw)) if embedder else 0.0, 4),
                frame=i, time=w.isoformat(timespec="seconds") if w else None,
                speed_kmh=None if sp != sp else round(sp, 1),
                locked=bool(src.meta.get("locked")), kind=str(src.meta.get("kind") or ""),
                clip_source=cpath, clip_offset=round(coff, 2), view=src.meta.get("view"))
    brakes = [b for b in src.meta.get("braking") or [] if abs(b["offset"] - t) <= 6]
    if brakes:
        mo.braking = brakes[0].get("detail", "hard brake")
    segs = (transcripts or {}).get(Path(cpath).stem.upper(), [])
    near = _near_speech(segs, coff, 10)
    if near:
        mo.said = " ".join(x["text"].strip() for x in near)[:200]
    if score > raw + 1e-6:
        mo.boosts.append("said")
    return mo
