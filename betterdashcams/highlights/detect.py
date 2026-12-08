"""Run every detector over a set of clips and merge the hits into moments."""
from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import audio, braking, gps, keywords
from .events import Event

CACHE_VERSION = 1

# How much each kind of signal counts towards a moment's score. First guesses.
WEIGHTS = {"braking": 3.0, "keyword": 2.0, "loud": 1.0, "locked": 2.0}
LOCKED_BONUS = 2.0   # added when a moment falls inside a clip the camera locked


@dataclass
class Settings:
    brake_g: float = braking.HARD_BRAKE_G
    brake_window_s: int = 2
    brake_min_kmh: float = 20.0
    loud_min_db: float = -18.0
    loud_over_db: float = 15.0
    keyword_pattern: object = None          # compiled regex or None
    transcripts: Path | None = None
    merge_s: float = 6.0


@dataclass
class TimedEvent:
    clip: object
    event: Event

    @property
    def time(self) -> dt.datetime:
        return self.clip.start + dt.timedelta(seconds=self.event.offset)


@dataclass
class Moment:
    events: list[TimedEvent] = field(default_factory=list)
    score: float = 0.0

    @property
    def start(self) -> dt.datetime:
        return min(e.time for e in self.events)

    @property
    def end(self) -> dt.datetime:
        return max(e.time for e in self.events)

    @property
    def kinds(self) -> list[str]:
        order = ["braking", "keyword", "loud", "locked"]
        got = {e.event.kind for e in self.events}
        return [k for k in order if k in got]

    @property
    def locked(self) -> bool:
        return any(getattr(e.clip, "locked", False) for e in self.events)

    @property
    def parking(self) -> bool:
        return all(getattr(e.clip, "parking", False) for e in self.events)

    def to_dict(self) -> dict:
        return {
            "start": self.start.isoformat(timespec="milliseconds"),
            "end": self.end.isoformat(timespec="milliseconds"),
            "score": round(self.score, 2),
            "kinds": self.kinds,
            "locked": self.locked,
            "parking": self.parking,
            "events": [dict(e.event.to_dict(), clip=str(e.clip.path),
                            time=e.time.isoformat(timespec="milliseconds"))
                       for e in sorted(self.events, key=lambda e: e.time)],
        }


# ---------------------------------------------------------------- features

def _features(clip, cache_dir: Path | None) -> dict:
    """GPS speed and audio loudness for one clip, cached on disk because
    decoding audio is the slow part (about 1-2 s per minute of 4K video)."""
    path = Path(clip.path)
    st = path.stat()
    key = {"v": CACHE_VERSION, "size": st.st_size, "mtime": int(st.st_mtime)}
    cache_file = cache_dir / f"{path.stem}.json" if cache_dir else None
    if cache_file and cache_file.is_file():
        try:
            data = json.loads(cache_file.read_text())
            if data.get("key") == key:
                return data
        except (OSError, ValueError):
            pass
    track = gps.read_track(path)
    data = {
        "key": key,
        "gps": [[f.speed_kmh, f.lat, f.lon] if f.valid else None for f in track],
        "loudness": [round(x, 2) for x in audio.loudness_db(str(path))],
    }
    if cache_file:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        os.replace(tmp, cache_file)
    return data


def _track_from_cache(rows: list) -> list[gps.GpsFix]:
    return [gps.GpsFix(i, None, r is not None, r and r[1], r and r[2], r and r[0], None)
            for i, r in enumerate(rows)]


def clip_events(clip, s: Settings, cache_dir: Path | None = None) -> list[Event]:
    feats = _features(clip, cache_dir)
    out: list[Event] = []
    if not getattr(clip, "parking", False):
        out += braking.detect_braking(_track_from_cache(feats["gps"]), s.brake_g,
                                      s.brake_window_s, s.brake_min_kmh)
    levels = feats["loudness"]
    out += audio.detect_loud(levels, min_db=s.loud_min_db, over_background_db=s.loud_over_db)
    if s.keyword_pattern is not None and s.transcripts:
        doc = keywords.load_sidecar(s.transcripts, Path(clip.path).stem)
        out += keywords.detect_keywords(doc, s.keyword_pattern)
    if getattr(clip, "locked", False) and not out:
        # The camera's G-sensor (or the lock button) saved this clip, but we
        # don't know when inside it. Point at its loudest moment, else the middle.
        if levels:
            i = max(range(len(levels)), key=levels.__getitem__)
            at = i * 0.1
        else:
            at = 30.0
        out.append(Event("locked", round(at, 2), 1.0,
                         "camera locked this clip (G-sensor or button)", {}))
    return out


# ---------------------------------------------------------------- moments

def group_moments(timed: Iterable[TimedEvent], merge_s: float) -> list[Moment]:
    moments: list[Moment] = []
    for te in sorted(timed, key=lambda t: t.time):
        if moments and (te.time - moments[-1].end).total_seconds() <= merge_s:
            moments[-1].events.append(te)
        else:
            moments.append(Moment([te]))
    for m in moments:
        # Strongest event of each kind counts; a mix of kinds scores higher.
        best: dict[str, float] = {}
        for te in m.events:
            k = te.event.kind
            best[k] = max(best.get(k, 0.0), WEIGHTS.get(k, 1.0) * max(te.event.score, 1.0))
        m.score = sum(best.values()) + (LOCKED_BONUS if m.locked and "locked" not in best else 0)
    return moments


def workers() -> int:
    """Clips analysed at once: BDC_HIGHLIGHT_WORKERS, else up to 4. Each one
    is mostly an ffmpeg audio decode reading the whole clip, so more than a
    few just queue up on the disk."""
    from ..parallel import workers as _w
    return _w("BDC_HIGHLIGHT_WORKERS", 4, cap=8)


def find_moments(clips: list, s: Settings, cache_dir: Path | None = None,
                 progress: Callable[[int, int, object], None] | None = None,
                 n_workers: int | None = None) -> list[Moment]:
    """Detect events in every clip (a few clips at a time) and merge them into
    moments. ``progress(i, n, clip)`` is called in clip order, from this thread,
    before each clip's events are taken; it may raise to cancel."""
    from ..parallel import ordered
    timed: list[TimedEvent] = []
    n = len(clips)
    run = ordered(lambda c: clip_events(c, s, cache_dir), clips,
                  workers() if n_workers is None else n_workers, "bdc-highlights")
    try:
        for i, (clip, events, err) in enumerate(run):
            if progress:
                progress(i, n, clip)
            if err is not None:
                raise err
            for ev in events:
                timed.append(TimedEvent(clip, ev))
    finally:
        run.close()
    return group_moments(timed, s.merge_s)
