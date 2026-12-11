"""`bdc transcribe` and `bdc transcribe-search` subcommands."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import store
from .engine import Settings, load_model, transcribe_clip


def add_parser(subparsers) -> None:
    p = subparsers.add_parser(
        "transcribe", help="Transcribe clip audio locally with timestamps (faster-whisper)",
        description="Transcribe dashcam clips offline. Writes <clip>.json and <clip>.srt per clip "
                    "plus index.jsonl and transcript.txt. Already-done clips are skipped.",
    )
    p.add_argument("card", help="SD card root or a folder of clips, e.g. /Volumes/Untitled")
    p.add_argument("-o", "--out", default="transcripts", help="output folder (default: ./transcripts)")
    p.add_argument("--model", default="small",
                   help="Whisper model: tiny, base, small, medium, large-v3, distil-large-v3 (default: small)")
    p.add_argument("--language", default="en", help="language code, or 'auto' to detect (default: en)")
    p.add_argument("--device", default="auto", help="cpu, cuda or auto (default: auto)")
    p.add_argument("--compute-type", default="int8", help="int8, float16, ... (default: int8)")
    p.add_argument("--parking", action="store_true", help="also transcribe parking-mode clips")
    p.add_argument("--locked-only", action="store_true", help="only locked/event (RO) clips")
    p.add_argument("--since", help="only clips starting at/after this date or time, e.g. 2026-12-04 or 2026-12-04T13:00")
    p.add_argument("--until", help="only clips starting before this time, or on/before this date (a bare date includes that whole day)")
    p.add_argument("--limit", type=int, help="stop after this many clips")
    p.add_argument("--force", action="store_true", help="re-transcribe clips that already have a transcript")
    p.add_argument("--keep-noise", action="store_true", help="keep low-confidence segments Whisper may have imagined")
    p.add_argument("--no-words", action="store_true", help="skip per-word timestamps (a bit faster)")
    p.set_defaults(func=run)

    s = subparsers.add_parser("transcribe-search", help="Search transcripts, printing when each match was said")
    s.add_argument("query", help="word or phrase (case-insensitive)")
    s.add_argument("-o", "--out", default="transcripts", help="transcripts folder (default: ./transcripts)")
    s.add_argument("--regex", action="store_true", help="treat query as a regular expression")
    s.set_defaults(func=run_search)


def _parse_when(text: str | None, *, end: bool = False) -> datetime | None:
    """Parse --since/--until. A bare date given to --until (``end=True``)
    means the end of that day, so ``--until 2026-12-04`` includes the 4th."""
    if not text:
        return None
    text = text.strip()
    when = datetime.fromisoformat(text)
    if end and len(text) == 10:  # YYYY-MM-DD, no time part
        when += timedelta(days=1)
    return when


def _clip_start(clip) -> datetime | None:
    start = getattr(clip, "start", None)
    return start if isinstance(start, datetime) else store.start_from_stem(Path(clip.path).stem)


def select_clips(clips, args) -> list:
    since, until = _parse_when(args.since), _parse_when(args.until, end=True)
    chosen = []
    for c in clips:
        kind = getattr(c, "kind", "drive")
        locked = bool(getattr(c, "locked", False))
        if kind == "parking" and not args.parking:
            continue
        if args.locked_only and not locked:
            continue
        start = _clip_start(c)
        if since and (start is None or start < since):
            continue
        if until and (start is None or start >= until):
            continue
        chosen.append(c)
    return chosen[: args.limit] if args.limit else chosen


def run(args) -> int:
    from ..clips import scan_card  # shared scanner owned by the clip combiner

    out = Path(args.out)
    clips = select_clips(scan_card(args.card), args)
    todo = [c for c in clips if args.force or not store.sidecar(out, Path(c.path).stem).exists()]
    print(f"{len(clips)} clips selected, {len(clips) - len(todo)} already transcribed, {len(todo)} to do",
          file=sys.stderr)

    if todo:
        settings = Settings(
            model=args.model,
            language=None if args.language == "auto" else args.language,
            device=args.device,
            compute_type=args.compute_type,
            word_timestamps=not args.no_words,
            keep_noise=args.keep_noise,
        )
        from .engine import MODEL_SIZES, model_is_cached
        if model_is_cached(settings.model) is False:
            size = MODEL_SIZES.get(settings.model, "")
            print(f"downloading Whisper model '{settings.model}'"
                  f"{f' (about {size})' if size else ''}. This happens once and can take "
                  "several minutes; progress follows.", file=sys.stderr, flush=True)
        print(f"loading Whisper model '{settings.model}'...", file=sys.stderr, flush=True)
        model = load_model(settings)
        t0 = time.monotonic()
        failed = 0
        from ..eta import Eta, file_units
        sizes = [file_units(c.path) for c in todo]
        eta = Eta(min_seconds=0)
        eta.plan(clip=sum(sizes))
        for i, c in enumerate(todo, 1):
            stem = Path(c.path).stem
            try:
                result = transcribe_clip(model, c.path, settings)
            except Exception as e:  # keep going on one bad clip (e.g. a truncated file)
                failed += 1
                eta.done("clip", sizes[i - 1])
                print(f"[{i}/{len(todo)}] {stem}: FAILED {e}", file=sys.stderr)
                continue
            start = _clip_start(c)
            doc = {
                "clip": stem,
                "source": str(c.path),
                "clip_start": start.isoformat(timespec="seconds") if start else None,
                "kind": getattr(c, "kind", None),
                "locked": getattr(c, "locked", None),
                "model": settings.model,
                **result,
            }
            store.write_sidecars(out, doc)
            preview = " | ".join(s["text"] for s in doc["segments"])[:90] or "(no speech)"
            eta.done("clip", sizes[i - 1])
            left = eta.seconds_left()
            if left is None:
                left = (time.monotonic() - t0) / i * (len(todo) - i)
            print(f"[{i}/{len(todo)}] {stem}  {preview}  (eta {left/60:.0f} min)", file=sys.stderr)
        if failed:
            print(f"{failed} clip(s) failed", file=sys.stderr)

    n = store.rebuild_index(out)
    print(f"{n} spoken segments indexed -> {out / store.READABLE}", file=sys.stderr)
    return 0


def run_search(args) -> int:
    hits = store.search(args.out, args.query, regex=args.regex)
    for h in hits:
        when = (h["time"] or "?").replace("T", " ")
        print(f"{when}  {h['clip']} @{store._mmss(h['start'])}  {h['text']}")
    print(f"{len(hits)} match(es)", file=sys.stderr)
    return 0 if hits else 1


def main(argv=None) -> int:
    """Standalone entry point until the shared `bdc` CLI lands."""
    parser = argparse.ArgumentParser(prog="bdc")
    add_parser(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    return args.func(args)
