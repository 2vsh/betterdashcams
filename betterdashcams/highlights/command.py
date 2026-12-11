"""`bdc highlights` subcommand."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

from ..clips import filter_clips, scan_card
from ..library import is_library
from . import braking
from . import cut as cutter
from .detect import Settings, find_moments
from .keywords import DEFAULT_KEYWORDS, compile_keywords

KIND_LABEL = {"braking": "brake", "keyword": "words", "loud": "loud", "locked": "locked"}


def add_parser(sub) -> None:
    p = sub.add_parser(
        "highlights",
        help="find hard braking, loud moments and keywords, and cut short clips",
        description="Find highlight moments (hard braking from GPS speed, loud audio "
                    "spikes, keywords in transcripts, clips the camera locked) and cut "
                    "a short video around each one.")
    p.add_argument("card", help="card root, its DCIM folder, or any folder of clips")
    p.add_argument("-o", "--out", type=Path, default=Path("highlights"),
                   help="output folder (default: ./highlights). Never the card itself.")
    p.add_argument("--date", type=dt.date.fromisoformat, action="append", metavar="YYYY-MM-DD",
                   help="only clips from this day; repeat for several")
    p.add_argument("--since", metavar="WHEN",
                   help="only clips starting at/after this time, e.g. 2026-12-04T16:50")
    p.add_argument("--until", metavar="WHEN",
                   help="only clips starting before this time (a bare date includes that day)")
    p.add_argument("--kind", choices=["drive", "parking", "all"], default="drive",
                   help="which footage to scan (default: drive)")
    p.add_argument("--transcripts", type=Path, metavar="DIR",
                   help="folder of `bdc transcribe` JSON sidecars (default: ./transcripts if it exists)")
    p.add_argument("--keywords", metavar="WORDS",
                   help="comma separated phrases to look for, or @file with one per line")
    p.add_argument("--min-score", type=float, default=2.0,
                   help="skip moments scoring below this (default 2; one loud spike scores about 1)")
    p.add_argument("--top", type=int, metavar="N", help="keep only the N best moments")
    p.add_argument("--pre", type=float, default=10.0, help="seconds kept before a moment (default 10)")
    p.add_argument("--post", type=float, default=10.0, help="seconds kept after a moment (default 10)")
    p.add_argument("--max-length", type=float, default=60.0,
                   help="longest highlight clip in seconds (default 60)")
    p.add_argument("--brake-g", type=float, default=braking.HARD_BRAKE_G,
                   help="deceleration that counts as hard braking, in g (default %(default)s)")
    p.add_argument("--loud-db", type=float, default=-18.0,
                   help="minimum loudness of a spike in dBFS (default -18)")
    p.add_argument("--loud-over", type=float, default=15.0,
                   help="how far above the background a spike must be, in dB (default 15)")
    p.add_argument("--no-cut", action="store_true", help="only list moments, don't write videos")
    p.add_argument("--reencode", action="store_true",
                   help="re-encode instead of stream copy (exact cuts, much slower)")
    p.add_argument("--view", default="front", choices=["front", "rear", "left", "right"],
                   help="360 clips (Insta360): which flat view the highlight videos show "
                        "(default: front; 360 clips are always re-encoded)")
    p.set_defaults(func=run)


def _keyword_list(arg: str | None) -> list[str]:
    if not arg:
        return DEFAULT_KEYWORDS
    if arg.startswith("@"):
        return [l.strip() for l in Path(arg[1:]).read_text(encoding="utf-8-sig").splitlines() if l.strip()]
    return [w for w in (x.strip() for x in arg.split(",")) if w]


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _earlier_moments(path: Path, card: Path, clips, args) -> list[dict]:
    """Moments from the last run that this run didn't look at again.

    After an import only the new days are scanned (``--date``); without this,
    highlights.json would forget every earlier moment (and the Map, Trip
    Viewer and reels would lose those pins). Only for a run limited by date
    or time, on the same footage; a full run replaces the file."""
    if not (args.date or args.since or args.until) or not path.is_file():
        return []
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        same = Path(doc.get("card", "")).resolve() == card.resolve()
    except (OSError, ValueError, TypeError):
        return []
    if not same:
        return []
    scanned = {Path(c.path).stem.upper() for c in clips}
    keep = []
    for rec in doc.get("moments") or []:
        stems = {Path(str(e.get("clip", ""))).stem.upper() for e in rec.get("events") or []}
        if stems and not stems & scanned:
            keep.append(rec)
    return keep


def run(args) -> int:
    card = Path(args.card)
    if _inside(args.out, card) and not is_library(card):
        print("error: --out must not be on the card; the card is never written to.", file=sys.stderr)
        return 2
    kinds = ("drive", "parking") if args.kind == "all" else (args.kind,)
    timeline = filter_clips(scan_card(card), kinds=("drive", "parking"))
    clips = [c for c in timeline if c.kind in kinds]
    if args.date:
        days = set(args.date)
        clips = [c for c in clips if c.start.date() in days]
    from ..transcribe.cli import _parse_when
    since, until = _parse_when(args.since), _parse_when(args.until, end=True)
    if since:
        clips = [c for c in clips if c.start >= since]
    if until:
        clips = [c for c in clips if c.start < until]
    if not clips:
        print("No clips found.", file=sys.stderr)
        return 1

    transcripts = args.transcripts
    if transcripts is None and Path("transcripts").is_dir():
        transcripts = Path("transcripts")
    s = Settings(brake_g=args.brake_g, loud_min_db=args.loud_db, loud_over_db=args.loud_over,
                 transcripts=transcripts,
                 keyword_pattern=compile_keywords(_keyword_list(args.keywords)) if transcripts else None)

    def progress(i, n, clip):
        # "[i/n]" lines drive the GUI's progress bar.
        print(f"[{i + 1}/{n}] scanning {Path(clip.path).name}", file=sys.stderr, flush=True)

    out: Path = args.out
    moments = find_moments(clips, s, cache_dir=out / ".cache", progress=progress)
    moments = [m for m in moments if m.score >= args.min_score]
    if args.top:
        moments = sorted(moments, key=lambda m: -m.score)[: args.top]
    moments.sort(key=lambda m: m.start)

    out.mkdir(parents=True, exist_ok=True)
    records = []
    failed_cuts = 0
    for m in moments:
        rec = m.to_dict()
        start = m.start - dt.timedelta(seconds=args.pre)
        end = m.end + dt.timedelta(seconds=args.post)
        if (end - start).total_seconds() > args.max_length:
            end = start + dt.timedelta(seconds=args.max_length)
        label = "+".join(KIND_LABEL[k] for k in m.kinds)
        name = f"{m.start:%Y-%m-%d_%H%M%S}_{label}{'_parked' if m.parking else ''}.mp4"
        rec["video"] = None
        if not args.no_cut:
            cam = getattr(m.events[0].clip, "camera", None)
            pieces = cutter.pieces_for(start, end, timeline, anchor=m.start, camera=cam)
            if not pieces:
                print(f"  no footage found around {m.start:%H:%M:%S} to cut", file=sys.stderr)
            elif cutter.cut(pieces, out / name, reencode=args.reencode, view=args.view):
                rec["video"] = name
            if rec["video"] is None:
                failed_cuts += 1
        records.append(rec)
        detail = "; ".join(f"{e['kind']}: {e['detail']}" for e in rec["events"][:3])
        print(f"{m.start:%Y-%m-%d %H:%M:%S}  score {m.score:5.1f}  {label:<18} {detail}")

    kept = _earlier_moments(out / "highlights.json", card, clips, args)
    if kept:
        records = sorted(kept + records, key=lambda r: r.get("start", ""))
        print(f"Kept {len(kept)} earlier moment(s) from other days in highlights.json",
              file=sys.stderr)
    (out / "highlights.json").write_text(json.dumps(
        {"card": str(card), "generated": dt.datetime.now().isoformat(timespec="seconds"),
         "settings": {k: v for k, v in vars(args).items() if k not in ("func",)
                      and not isinstance(v, Path)} | {"transcripts": str(transcripts) if transcripts else None},
         "moments": records}, indent=2, default=str) + "\n")
    note = f", {failed_cuts} could not be cut (see above)" if failed_cuts else ""
    print(f"\n{len(records)} moments{note}. Details in {out / 'highlights.json'}", file=sys.stderr)
    return 0
