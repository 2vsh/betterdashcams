"""`bdc trips` and `bdc combine` subcommands."""

from __future__ import annotations

import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from ..clips import filter_clips, scan_card
from ..library import is_library
from .join import join_trip, output_name
from .trips import DEFAULT_GAP_SECONDS, group_trips


def _fmt_dur(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("card", help="card root, its DCIM folder, or any folder of clips")
    p.add_argument("--gap", type=float, default=DEFAULT_GAP_SECONDS,
                   help=f"seconds of no recording that end a trip (default {DEFAULT_GAP_SECONDS:g})")
    p.add_argument("--kind", choices=["drive", "parking", "all"], default="drive",
                   help="which footage to use (default: drive)")
    p.add_argument("--camera", action="append", metavar="F|R|I",
                   help="only this camera; repeat for several (default: all)")
    p.add_argument("--date", type=date.fromisoformat, metavar="YYYY-MM-DD",
                   help="only trips that start on this day")
    p.add_argument("--trip", action="append", metavar="ID|N",
                   help="only this trip; repeat for several. ID is the trip's start as "
                        "`bdc trips` lists it (e.g. 2026-12-04_125413) and stays valid when "
                        "the card loops; N is its row number, which shifts as old clips "
                        "are overwritten")


def _select(args):
    kinds = ("drive", "parking") if args.kind == "all" else (args.kind,)
    clips = filter_clips(scan_card(args.card), kinds=kinds, cameras=args.camera)
    trips = group_trips(clips, gap=args.gap)
    if args.date:
        trips = [t for t in trips if t.start.date() == args.date]
    if args.trip:
        trips = [t for t in trips if any(_trip_matches(t, sel) for sel in args.trip)]
    return trips


def _parse_trip_id(text: str) -> datetime | None:
    for fmt in ("%Y-%m-%d_%H%M%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    return None


def _trip_matches(trip, sel: str) -> bool:
    """``sel`` is a row number or a trip ID (start time). A time also matches
    the trip that contains that moment. A trip the camera has overwritten
    matches nothing, rather than whichever trip now has its row number."""
    sel = str(sel).strip()
    if sel.isdigit():
        return trip.index == int(sel)
    when = _parse_trip_id(sel)
    if when is None:
        raise SystemExit(f"bdc: --trip {sel!r}: use a trip ID like 2026-12-04_125413 or a number")
    return trip.label == sel or trip.start <= when <= trip.end


def cmd_trips(args) -> int:
    if not Path(args.card).exists():
        print(f"not found: {args.card}", file=sys.stderr)
        return 2
    trips = _select(args)
    if not trips:
        print("No clips found.")
        return 1
    print(f"{'#':>4}  {'id':17}  {'length':>8}  {'clips':>5}  {'locked':>6}  cams  kind")
    for t in trips:
        length = (t.end - t.start).total_seconds()
        print(f"{t.index:>4}  {t.label:17}  {_fmt_dur(length):>8}  "
              f"{len(t.clips):>5}  {t.locked_count:>6}  {''.join(t.cameras):4}  {t.kind}")
    print(f"\n{len(trips)} trips. Lengths assume full 60 s clips; `bdc combine` measures the real ones.")
    return 0


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def cmd_combine(args) -> int:
    card = Path(args.card)
    out_dir = Path(args.output)
    if not card.exists():
        print(f"not found: {card}", file=sys.stderr)
        return 2
    if _inside(out_dir, card) and not is_library(card):
        print("Refusing to write inside the card folder. Pick an output folder elsewhere.",
              file=sys.stderr)
        return 2
    trips = _select(args)
    if not trips:
        print("No trips matched.")
        return 1
    total = 0
    steps = sum(len(t.cameras) for t in trips)
    step = 0
    for t in trips:
        for cam in t.cameras:
            n = len(t.clips_for(cam))
            step += 1
            # "[i/n]" prefix drives progress bars in the GUI (see gui/jobs.py).
            print(f"[{step}/{steps}] Trip {t.index} {t.start:%Y-%m-%d %H:%M} [{cam}] {n} clips -> "
                  f"{out_dir / output_name(t, cam)}")
            if args.dry_run:
                continue
            for r in join_trip(t, cam, out_dir, overwrite=args.overwrite,
                                  update=getattr(args, "update", False),
                                  faststart=getattr(args, "faststart", False)):
                total += 1
                note = f", skipped {len(r.skipped)} broken" if r.skipped else ""
                print(f"  wrote {r.output.name} ({_fmt_dur(r.duration)}{note})")
    if not args.dry_run:
        print(f"[{steps}/{steps}] Done: {total} video(s) in {out_dir}")
    return 0


def add_parser(subparsers) -> None:
    p = subparsers.add_parser("trips", help="list the trips found on a card")
    _add_common(p)
    p.set_defaults(func=cmd_trips)

    p = subparsers.add_parser("combine", help="join each trip's clips into one video, losslessly")
    _add_common(p)
    p.add_argument("-o", "--output", required=True, help="folder for the joined videos")
    p.add_argument("--overwrite", action="store_true", help="replace existing outputs")
    p.add_argument("--update", action="store_true",
                   help="re-join a trip whose existing output is missing clips added since "
                        "(e.g. after importing more footage); leave complete ones alone")
    p.add_argument("--faststart", action="store_true",
                   help="put the MP4 index at the front for web streaming (writes each file twice)")
    p.add_argument("-n", "--dry-run", action="store_true", help="show the plan, write nothing")
    p.set_defaults(func=cmd_combine)
