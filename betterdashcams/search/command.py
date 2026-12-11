"""`bdc index`, `bdc search` and `bdc search-setup` subcommands."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

DEFAULT_INDEX = str(Path.home() / "dashcam" / "search-index")
VIDEO_EXTS = {".mp4", ".mov", ".insv"}


def _when(text: str | None, end: bool = False) -> datetime | None:
    if not text:
        return None
    w = datetime.fromisoformat(text.strip())
    return w + timedelta(days=1) if end and len(text.strip()) == 10 else w


def add_parser(sub) -> None:
    from .models import DEFAULT_EMBED_MODEL, DEFAULT_VLM

    p = sub.add_parser(
        "index", help="sample ~1 frame/s from clips and embed them for event search",
        description="Build the event-search index: about one frame per second from each clip, "
                    "embedded with a local image-text model. Already-indexed clips are skipped. "
                    "Accepts a card, a folder of combined trip videos, or video files.")
    p.add_argument("paths", nargs="+", help="card root / DCIM folder, folder of videos, or video files")
    p.add_argument("-o", "--index", default=DEFAULT_INDEX, help=f"index folder (default {DEFAULT_INDEX})")
    p.add_argument("--model", default=DEFAULT_EMBED_MODEL, help=f"embedding model (default {DEFAULT_EMBED_MODEL})")
    p.add_argument("--device", default="auto", help="auto, cuda, mps or cpu")
    p.add_argument("--step", type=float, default=1.0, help="seconds between sampled frames (default 1)")
    p.add_argument("--full-decode", action="store_true",
                   help="decode every frame instead of only keyframes (slower; exact spacing)")
    p.add_argument("--parking", action="store_true", help="also index parking-mode clips")
    p.add_argument("--locked-only", action="store_true", help="only locked (RO) clips")
    p.add_argument("--since", help="only clips starting at/after this date or time")
    p.add_argument("--until", help="only clips starting before this time (a bare date includes that day)")
    p.add_argument("--limit", type=int, help="stop after this many clips")
    p.add_argument("--batch", type=int, default=64, help="frames per model call (default 64)")
    p.add_argument("--hwaccel", help="video decoder: auto (default; VideoToolbox, NVDEC, D3D11VA "
                   "or VAAPI if one works, else software), none, or an ffmpeg -hwaccel name. "
                   "Same as BDC_HWACCEL")
    p.add_argument("--force", action="store_true", help="re-index clips that are already indexed")
    p.set_defaults(func=run_index)

    s = sub.add_parser(
        "search", help="find moments matching a description, e.g. 'a cyclist at night'",
        description="Search the event index with a plain-English description.")
    s.add_argument("query", help="what to look for")
    s.add_argument("-o", "--index", default=DEFAULT_INDEX, help="index folder")
    s.add_argument("--device", default="auto")
    s.add_argument("--top", type=int, default=30, help="how many moments (default 30)")
    s.add_argument("--not", dest="negative", help="push down frames that look like this")
    s.add_argument("--min-speed", type=float, help="km/h")
    s.add_argument("--max-speed", type=float, help="km/h, e.g. 2 for 'stopped'")
    s.add_argument("--braking", type=float, nargs="?", const=5.0, metavar="SECONDS",
                   help="only moments within SECONDS (default 5) of a hard brake")
    s.add_argument("--locked-only", action="store_true")
    kind = s.add_mutually_exclusive_group()
    kind.add_argument("--parking-only", dest="parking", action="store_const", const=True,
                      help="only parking-mode clips (and combined parking trips); "
                           "index them with `bdc index --parking`")
    kind.add_argument("--driving-only", dest="parking", action="store_const", const=False,
                      help="leave parking-mode clips out")
    s.add_argument("--since")
    s.add_argument("--until")
    s.add_argument("--combined", metavar="TRIP.mp4|.json",
                   help="only this combined trip video, with times inside it")
    s.add_argument("--transcripts", help="transcripts folder: shows what was said near each moment "
                   "and boosts moments where the words were said")
    s.add_argument("--no-boost", action="store_true",
                   help="with --transcripts: show what was said but don't boost scores")
    s.add_argument("--said", metavar="REGEX", help="only moments near speech matching this")
    s.add_argument("--recheck", type=int, nargs="?", const=10, default=0, metavar="N",
                   help="ask a vision-language model about the top N (default 10) and re-rank")
    s.add_argument("--vlm", default=DEFAULT_VLM, help=f"vision model for --recheck (default {DEFAULT_VLM})")
    s.add_argument("--recheck-frames", type=int, default=6)
    s.add_argument("--json", metavar="FILE", help="also write the results as JSON")
    s.set_defaults(func=run_search)

    st = sub.add_parser("search-setup", help="install the optional packages event search needs")
    st.add_argument("--download", action="store_true", help="also download the models now")
    st.add_argument("--model", help="embedding model to download")
    st.add_argument("--vlm", help="vision model to download")
    st.add_argument("--no-vlm", action="store_true", help="don't download the vision model")
    st.add_argument("--reinstall-torch", action="store_true")
    st.set_defaults(func=lambda a: __import__("betterdashcams.search.setup", fromlist=["run"]).run(a))


def collect_items(paths, args):
    from ..clips import filter_clips, find_dcim, scan_card
    from .build import item_from_video, items_from_clips, per_view
    items = []
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            items += per_view(item_from_video(p))
            continue
        if not p.is_dir():
            print(f"not found: {p}", file=sys.stderr)
            continue
        clips = scan_card(p)
        if clips:
            kinds = ("drive", "parking") if args.parking else ("drive",)
            clips = filter_clips(clips, kinds=kinds)
            since, until = _when(args.since), _when(args.until, end=True)
            clips = [c for c in clips if (not args.locked_only or c.locked)
                     and (not since or c.start >= since) and (not until or c.start < until)]
            items += items_from_clips(clips)
        else:  # e.g. the combine output folder
            items += [x for f in sorted(find_dcim(p).iterdir())
                      if f.suffix.lower() in VIDEO_EXTS and not f.name.startswith(".")
                      and not f.name.endswith(".partial.mp4")
                      for x in per_view(item_from_video(f))]
    return items[: args.limit] if args.limit else items


def run_index(args) -> int:
    from .build import build
    from .models import Embedder, MissingDependency, device_summary, ensure_downloaded
    print(f"Finding clips in {', '.join(map(str, args.paths))}...", flush=True)
    items = collect_items(args.paths, args)
    if not items:
        print("No videos found.", file=sys.stderr)
        return 1
    if getattr(args, "hwaccel", None):
        import os
        os.environ["BDC_HWACCEL"] = args.hwaccel
    try:
        ensure_downloaded(args.model, log=lambda m: print(m, flush=True))
        print(f"Loading {args.model} on {device_summary(args.device)} "
              "(the first run downloads it)...", flush=True)
        emb = Embedder(args.model, args.device)
    except MissingDependency as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    c = build(items, args.index, emb, step=args.step, fast=not args.full_decode,
              force=args.force, batch=args.batch, log=lambda m: print(m, flush=True))
    print(f"Indexed {c['done']} videos ({c['frames']} frames), {c['skipped']} already done, "
          f"{c['failed']} failed -> {args.index}", flush=True)
    return 0 if not c["failed"] or c["done"] else 1


def run_search(args) -> int:
    from .index import Index
    from .models import Embedder, MissingDependency
    from .query import Filters, combined_stems, load_transcripts, map_to_combined, search
    idx = Index(args.index)
    if not len(idx):
        print(f"The index at {args.index} is empty. Run `bdc index <card>` first.", file=sys.stderr)
        return 1
    try:
        emb = Embedder(idx.model_id, args.device)
    except MissingDependency as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    f = Filters(min_speed=args.min_speed, max_speed=args.max_speed, braking_within=args.braking,
                locked_only=args.locked_only, parking=args.parking,
                since=_when(args.since), until=_when(args.until, end=True),
                said=args.said)
    if args.combined:
        f.stems = combined_stems(args.combined)
    moments = search(idx, emb, args.query, top=args.top, filters=f, negative=args.negative,
                     transcripts=load_transcripts(args.transcripts), boost_said=not args.no_boost)
    if args.combined:
        moments = map_to_combined(moments, args.combined)
    if args.recheck and moments:
        from .recheck import Rechecker
        del emb  # free GPU memory for the bigger model
        print(f"Loading {args.vlm} to re-check the top {min(args.recheck, len(moments))}...", flush=True)
        rc = Rechecker(args.vlm, args.device, frames=args.recheck_frames)
        k = min(args.recheck, len(moments))
        checked = rc.check(moments[:k], log=lambda m: print(m, flush=True))
        moments = checked + moments[k:]
        for r, m in enumerate(moments, 1):
            m.rank = r
    for m in moments:
        when = (m.time or "?").replace("T", " ")
        rc = f"  vlm {m.recheck['yes']:.0%}" if m.recheck else ""
        sp = f"{m.speed_kmh:5.0f} km/h" if m.speed_kmh is not None else "     -    "
        where = f"{Path(m.clip_source).name} @{m.clip_offset:.0f}s"
        if m.combined_offset is not None:
            where += f"  (combined @{m.combined_offset:.0f}s)"
        print(f"{m.rank:3}  {when}  {m.score:.3f}{rc}  {sp}  {where}"
              + (f"  [{m.recheck['answer'][:60]}]" if m.recheck else ""))
    print(f"{len(moments)} moment(s); index: {len(idx.sources)} videos, {len(idx)} frames, "
          f"model {idx.model_id}", file=sys.stderr)
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps({
            "query": args.query, "index": str(args.index), "model": idx.model_id,
            "recheck_model": args.vlm if args.recheck else None,
            "moments": [m.to_dict() for m in moments]}, indent=1), encoding="utf-8")
    return 0 if moments else 1
