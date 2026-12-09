"""The search index: per video, sampled frame times, embeddings, thumbnails, speed.

Layout of the index folder (one pair of files per indexed video):

    <stem>.npz    t (float32 seconds), emb (float16, unit length), speed (float32
                  km/h, NaN = no GPS fix), thumbs (uint8, JPEGs back to back),
                  thumb_off (int64, len frames + 1)
    <stem>.json   source path, start time, model, step, braking events, ...
                  Written last, so it marks the video as done.

An index belongs to one embedding model: frames embedded by different models
can't be compared, so changing the model re-indexes (``needs_index``).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable

FORMAT = 1


def clip_key(path: str | Path) -> str:
    """The key an indexed video is stored under.

    Today: the file stem (``2026_1204_125413_034200F``), which already holds
    the start time and sequence number, so it stays the same when the card is
    mounted elsewhere or the clip is copied off it. This is the one place to
    switch to the shared clip library's stable clip IDs once that lands; every
    other module goes through it (``build.Item.stem``, ``Index.by_stem``).
    """
    return Path(path).stem


def video_key(stem: str) -> str:
    """The video an index entry belongs to: a 360 clip is indexed once per flat
    view ("<stem>@rear", see build.per_view), all four from the same file."""
    return stem.split("@", 1)[0]


def meta_path(index_dir: str | Path, stem: str) -> Path:
    return Path(index_dir) / f"{stem}.json"


def load_meta(index_dir: str | Path, stem: str) -> dict | None:
    p = meta_path(index_dir, stem)
    try:
        m = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return m if isinstance(m, dict) and m.get("format") == FORMAT else None


def clean_partial(index_dir: str | Path) -> int:
    """Delete files a stopped run left half-written (the app was closed or the
    job cancelled mid-clip). Each clip's .npz and then .json are written to a
    temporary name and renamed, the .json last, so a clip counts as indexed
    only once both are complete; these leftovers are never read. Returns how
    many were removed."""
    d = Path(index_dir)
    if not d.is_dir():
        return 0
    n = 0
    for p in [*d.glob("*.tmp.npz"), *d.glob("*.json.tmp")]:
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def needs_index(index_dir, stem: str, model_id: str, step: float) -> bool:
    m = load_meta(index_dir, stem)
    if m is None or not (Path(index_dir) / f"{stem}.npz").exists():
        return True
    return m.get("model") != model_id or abs(float(m.get("step", 0)) - step) > 1e-6


def gps_info(path: str | Path, n_seconds: int) -> tuple[list[float], list[dict]]:
    """Smoothed speed per second (NaN without a fix) and braking events. Never raises."""
    try:
        from ..highlights import braking, gps
        track = gps.read_track(path)
    except Exception:
        return [float("nan")] * n_seconds, []
    if not track:
        return [float("nan")] * n_seconds, []
    speed = [s if s is not None else float("nan") for s in braking.smooth_speed(track)]
    events = [{"offset": e.offset, **e.extra, "detail": e.detail}
              for e in braking.detect_braking(track)]
    return speed, events


def combined_sidecar(video: str | Path) -> dict | None:
    """The .json that `bdc combine` wrote next to a joined trip video, if any."""
    p = Path(video).with_suffix(".json")
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("clips"), list) else None


def write_entry(index_dir: str | Path, stem: str, meta: dict, *, times, emb, speed,
                thumbs: list[bytes]) -> None:
    import numpy as np
    index_dir = Path(index_dir)
    index_dir.mkdir(parents=True, exist_ok=True)
    off = np.zeros(len(thumbs) + 1, np.int64)
    off[1:] = np.cumsum([len(b) for b in thumbs])
    npz = index_dir / f"{stem}.npz"
    tmp = index_dir / f"{stem}.tmp.npz"
    np.savez(tmp, t=np.asarray(times, np.float32), emb=np.asarray(emb, np.float16),
             speed=np.asarray(speed, np.float32),
             thumbs=np.frombuffer(b"".join(thumbs), np.uint8), thumb_off=off)
    os.replace(tmp, npz)
    meta = {"format": FORMAT, **meta, "frames": len(times),
            "indexed_at": datetime.now().isoformat(timespec="seconds")}
    jtmp = index_dir / f"{stem}.json.tmp"
    jtmp.write_text(json.dumps(meta, indent=1) + "\n", encoding="utf-8")
    os.replace(jtmp, meta_path(index_dir, stem))


@dataclass
class Source:
    """One indexed video, loaded into memory."""

    stem: str
    meta: dict
    t: "np.ndarray"  # noqa: F821
    speed: "np.ndarray"  # noqa: F821
    row0: int  # first row of this video in Index.emb
    thumbs: "np.ndarray" = field(repr=False, default=None)  # noqa: F821
    thumb_off: "np.ndarray" = field(repr=False, default=None)  # noqa: F821

    @property
    def path(self) -> str:
        return self.meta.get("source", "")

    @property
    def start(self) -> datetime | None:
        s = self.meta.get("start")
        return datetime.fromisoformat(s) if s else None

    def wall(self, offset: float) -> datetime | None:
        """Camera-clock time of ``offset`` seconds into this video.

        For a combined trip video the clips' own starts are used, so gaps
        between clips don't shift later times."""
        clips = self.meta.get("clips")
        if clips:
            for c in reversed(clips):
                if offset >= c["offset"]:
                    return datetime.fromisoformat(c["start"]) + timedelta(seconds=offset - c["offset"])
        st = self.start
        return st + timedelta(seconds=offset) if st else None

    def thumb(self, i: int) -> bytes:
        return bytes(self.thumbs[self.thumb_off[i]:self.thumb_off[i + 1]])


class Index:
    """Every video in an index folder, embeddings stacked into one matrix."""

    def __init__(self, index_dir: str | Path, model_id: str | None = None):
        import numpy as np
        self.dir = Path(index_dir)
        self.sources: list[Source] = []
        metas = []
        for p in sorted(self.dir.glob("*.json")):
            m = load_meta(self.dir, p.stem)
            if m and (self.dir / f"{p.stem}.npz").exists():
                metas.append((p.stem, m))
        models = {}
        for _, m in metas:
            models[m.get("model")] = models.get(m.get("model"), 0) + 1
        self.models = models
        # Use the asked model, else whichever model indexed the most videos.
        self.model_id = model_id or (max(models, key=models.get) if models else None)
        self.skipped_other_model = sum(n for k, n in models.items() if k != self.model_id)
        embs, row = [], 0
        for stem, m in metas:
            if m.get("model") != self.model_id:
                continue
            try:
                with np.load(self.dir / f"{stem}.npz") as z:
                    t, e, sp = z["t"], z["emb"], z["speed"]
                    th, off = z["thumbs"], z["thumb_off"]
            except (OSError, ValueError, KeyError):
                continue
            if len(t) == 0:
                continue
            self.sources.append(Source(stem, m, t, sp, row, th, off))
            embs.append(e)
            row += len(t)
        self.emb = (np.concatenate(embs).astype(np.float32) if embs
                    else np.zeros((0, 1), np.float32))
        self.row_source = np.concatenate([np.full(len(s.t), i, np.int32)
                                          for i, s in enumerate(self.sources)]) \
            if self.sources else np.zeros(0, np.int32)
        self.by_stem = {s.stem: s for s in self.sources}
        self._views: dict[str, set[str]] = {}
        for s in self.sources:
            base, _, view = s.stem.partition("@")
            self._views.setdefault(base, set()).add(view)

    def __len__(self) -> int:
        return len(self.emb)

    def locate(self, row: int) -> tuple[Source, int]:
        s = self.sources[int(self.row_source[row])]
        return s, row - s.row0

    def views(self, stem: str) -> set[str]:
        """Which entries a video has: {""} for ordinary video, the 360 view
        names ("front", "rear", ...) for a 360 clip indexed per view."""
        return self._views.get(stem, set())

    def stats(self) -> dict:
        """Counts per video file: a 360 clip's four view entries are one video
        and its footage counts once ("views_360" says how many such clips)."""
        frames = len(self)
        secs: dict[str, float] = {}
        for s in self.sources:
            k = video_key(s.stem)
            secs[k] = max(secs.get(k, 0.0), float(s.meta.get("duration") or 0))
        size = sum(f.stat().st_size for f in self.dir.glob("*.npz")) if self.dir.is_dir() else 0
        return {"videos": len(secs), "frames": frames, "seconds": sum(secs.values()),
                "bytes": size, "model": self.model_id,
                "other_model_videos": self.skipped_other_model,
                "videos_360": sum(1 for v in self._views.values() if v - {""})}


def iter_index_stems(index_dir: str | Path) -> Iterable[str]:
    return (p.stem for p in Path(index_dir).glob("*.json"))
