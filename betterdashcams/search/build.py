"""Build the search index: sample frames, embed them, store them (``bdc index``)."""

from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import frames as fr
from .index import clean_partial, clip_key, combined_sidecar, gps_info, needs_index, write_entry


@dataclass
class Item:
    """One video to index."""

    path: Path
    stem: str
    meta: dict  # source, start, kind, locked, camera, clips (combined videos), ...


# 360 clips are indexed once per flat view, so a search finds a car beside
# or behind you too. Each view is its own index entry: "<stem>@rear".
SEARCH_VIEWS = ("front", "rear", "left", "right")


def per_view(item: Item, spherical: bool | None = None) -> list[Item]:
    """``item`` as one Item per 360 view, or unchanged for ordinary video."""
    if spherical is None:
        from ..cameras.spherical import is_spherical
        spherical = is_spherical(item.path)
    if not spherical:
        return [item]
    return [Item(item.path, f"{item.stem}@{v}", {**item.meta, "view": v}) for v in SEARCH_VIEWS]


def items_from_clips(clips) -> list[Item]:
    out = []
    for c in clips:
        out += per_view(Item(Path(c.path), clip_key(c.path), {
            "source": str(c.path), "start": c.start.isoformat(timespec="seconds"),
            "kind": c.kind, "locked": c.locked, "camera": c.camera, "seq": c.seq,
        }), bool(getattr(c, "spherical", False)) or Path(c.path).suffix.lower() == ".insv")
    return out


def item_from_video(path: str | Path) -> Item:
    """A combined trip video (uses its `bdc combine` sidecar) or any other video file."""
    path = Path(path)
    side = combined_sidecar(path)
    meta = {"source": str(path), "kind": "combined" if side else "video", "locked": False}
    if side:
        meta.update(start=side.get("start"), camera=side.get("camera"), trip=side.get("trip"),
                    trip_kind=side.get("kind"),
                    locked=any(c.get("locked") for c in side["clips"]),
                    clips=[{k: c.get(k) for k in ("file", "seq", "start", "offset", "duration", "locked")}
                           for c in side["clips"]])
    else:
        from ..clips import parse_name
        clip = parse_name(path)
        if clip:
            meta.update(start=clip.start.isoformat(timespec="seconds"), kind=clip.kind,
                        camera=clip.camera, seq=clip.seq)
    return Item(path, clip_key(path), meta)


def decode_workers() -> int:
    """Videos decoded at once: BDC_INDEX_DECODERS, else 2-4 by core count."""
    import os
    try:
        n = int(os.environ.get("BDC_INDEX_DECODERS", "0"))
    except ValueError:
        n = 0
    return n if n > 0 else max(2, min(4, (os.cpu_count() or 4) // 4))


def build(items: list[Item], index_dir: str | Path, embedder, *, step: float = 1.0,
          fast: bool = True, force: bool = False, batch: int = 64,
          log: Callable[[str], None] = print) -> dict:
    """Index ``items`` that aren't indexed yet with this model and step. Returns counts."""
    index_dir = Path(index_dir)
    clean_partial(index_dir)
    todo = [it for it in items if force or needs_index(index_dir, it.stem, embedder.model_id, step)]
    log(f"{len(items)} videos selected, {len(items) - len(todo)} already indexed, {len(todo)} to do")
    counts = {"done": 0, "failed": 0, "frames": 0, "skipped": len(items) - len(todo)}
    if not todo:
        return counts

    def decode(it: Item):
        t0 = time.monotonic()
        # Shared decode: grabs the audio for highlights/transcription in the same read.
        from ..decode import frames as decode_frames
        f = decode_frames(it.path, step, fast=fast, view=it.meta.get("view"))
        thumbs = [fr.jpeg(im) for im in f.images]
        return f, thumbs, time.monotonic() - t0

    workers = decode_workers()
    if fast:
        hw = fr.hw_method(todo[0].path)
        log(f"decoding with {hw or 'software'} ({workers} videos at a time)")
    log(f"Indexing {len(todo)} video{'s' if len(todo) != 1 else ''}, starting with "
        f"{todo[0].stem} (the first one takes longest)")
    t_start = time.monotonic()
    video_secs = 0.0
    # Time left priced per MB over the recent clips (clips run from seconds to
    # 26 min, and the first one carries the model warm-up).
    from ..eta import Eta, file_units
    sizes = [file_units(it.path) for it in todo]
    eta = Eta(min_seconds=0)
    eta.plan(clip=sum(sizes))
    # Decode the next few videos while the model embeds the current one. Each
    # ffmpeg already uses several cores, but a few at once keep the disk, the
    # GPU decoder and the model busy between clips. At most ``workers`` decoded
    # videos wait in memory (~40 MB each for a minute of 1 fps frames).
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(decode, it) for it in todo[:workers]]
        for i, it in enumerate(todo, 1):
            if i - 1 + workers < len(todo):
                futures.append(pool.submit(decode, todo[i - 1 + workers]))
            try:
                f, thumbs, dec_s = futures[i - 1].result()
                futures[i - 1] = None  # free the frames
                if not f.images:
                    raise RuntimeError("no frames decoded (empty or broken file)")
                t1 = time.monotonic()
                embs = []
                for b in range(0, len(f.images), batch):
                    embs.append(embedder.images(f.images[b:b + batch]))
                import numpy as np
                emb = np.concatenate(embs)
                emb_s = time.monotonic() - t1
                from ..library import clip_duration
                duration = clip_duration(it.path) or f.times[-1] + step
                speed_s, braking = gps_info(it.path, int(math.ceil(duration)) + 1)
                speed = [speed_s[int(t)] if int(t) < len(speed_s) else float("nan") for t in f.times]
                write_entry(index_dir, it.stem, {
                    **it.meta, "model": embedder.model_id, "step": step, "mode": f.mode,
                    "duration": round(duration, 3), "braking": braking,
                }, times=f.times, emb=emb, speed=speed, thumbs=thumbs)
            except Exception as e:  # one bad clip must not stop a whole card
                eta.done("clip", sizes[i - 1])
                counts["failed"] += 1
                log(f"[{i}/{len(todo)}] {it.stem}: FAILED {e}")
                continue
            counts["done"] += 1
            counts["frames"] += len(f.times)
            video_secs += duration
            elapsed = time.monotonic() - t_start
            eta.done("clip", sizes[i - 1])
            left = eta.seconds_left()
            if left is None:
                left = elapsed / i * (len(todo) - i)
            log(f"[{i}/{len(todo)}] {it.stem}  {len(f.times)} frames ({f.mode}) "
                f"decode {dec_s:.1f}s embed {emb_s:.1f}s  "
                f"{video_secs / max(elapsed, 1e-6):.0f}x realtime  eta {left / 60:.0f} min")
    return counts
