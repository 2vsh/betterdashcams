"""`bdc import`, `bdc import-check`, `bdc import-watch`, `bdc cards`."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from ..library import default_library
from .. import runtime
from . import core, volumes

RESULT_TAG = "BDC-IMPORT-RESULT"
CHECK_TAG = "BDC-CHECK-RESULT"
STEPS = ("combine", "transcribe", "highlights")


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _resolve_card(arg: str) -> volumes.Volume | None:
    if arg == "auto":
        cards = volumes.find_cards()
        if not cards:
            print("No dashcam card found. Is it plugged in? (`bdc cards` lists what is mounted)",
                  file=sys.stderr)
            return None
        if len(cards) > 1:
            print("Several cards found, using the first: "
                  + ", ".join(str(c.root) for c in cards), file=sys.stderr)
        return cards[0]
    p = Path(arg)
    if not p.is_dir():
        print(f"not found: {p}", file=sys.stderr)
        return None
    return volumes.volume_for(p)


def _steps(text: str | None) -> list[str]:
    if not text:
        return []
    if text == "all":
        return list(STEPS)
    out = [s.strip() for s in text.split(",") if s.strip()]
    bad = [s for s in out if s not in STEPS]
    if bad:
        raise SystemExit(f"--then: unknown step(s) {', '.join(bad)}; use {', '.join(STEPS)} or all")
    return out


def _run_followups(res: core.Result, steps: list[str], model: str) -> int:
    cmds = core.followup_commands(res, combine="combine" in steps,
                                  transcribe="transcribe" in steps,
                                  highlights="highlights" in steps, model=model)
    worst = 0
    for title, args in cmds:
        print(f"== {title}: bdc {' '.join(args)}", flush=True)
        r = subprocess.run([*runtime.cli_command(), *args])
        worst = worst or r.returncode
    return worst


def import_once(vol: volumes.Volume, args) -> int:
    lib = _library(args)
    if lib is None:
        return 2
    if _inside(lib.root, vol.root):
        print("Refusing to put the library on the card. Pick a folder on another drive.",
              file=sys.stderr)
        return 2
    print(f"Card: {vol.root} ({vol.label}{', serial ' + vol.serial if vol.serial else ''})")
    print(f"Library: {lib.root}")
    print("[0/1] Scanning card…", flush=True)
    plan = core.plan_import(vol.root, lib, photos=not args.no_photos,
                            parking=not args.no_parking, reserve_gb=args.reserve_gb)
    new = plan.by(core.NEW)
    print(f"{len(plan.items)} files on card: {len(new)} new "
          f"({core._gb(plan.copy_bytes)}), {len(plan.by(core.HAVE))} already in library, "
          f"{len(plan.by(core.MOVE))} newly locked, {len(plan.by(core.CONFLICT))} conflicts. "
          f"Library drive free: {core._gb(plan.free)}, keeping {core._gb(plan.reserve)} free.")
    if args.dry_run:
        for it in plan.items:
            if it.action != core.HAVE:
                print(f"  {it.action:8} {it.rel}  {it.note}")
        print("Dry run: nothing copied." + ("" if plan.fits else " NOT ENOUGH SPACE."))
        return 0 if plan.fits else 3
    try:
        res = core.run_import(plan, card_label=vol.label, card_id=vol.card_id,
                              log=lambda s: print(s, flush=True))
    except core.ImportError_ as e:
        print(f"error: {e}", file=sys.stderr)
        print(f"{RESULT_TAG} " + json.dumps({"status": "no space", "error": str(e)}), flush=True)
        return 3
    print(f"{RESULT_TAG} " + json.dumps(asdict(res)), flush=True)
    for c in res.conflicts:
        print(f"  conflict: {c}")
    for e in res.errors:
        print(f"  error: {e}")
    print("The card was not changed. Run `bdc import-check` before formatting it.")
    print(f"Done in {res.seconds:.0f}s: {core.summarize(res)}", flush=True)
    code = 0 if res.ok else 1
    steps = _steps(args.then)
    if steps and res.new_videos:
        code = code or _run_followups(res, steps, args.model)
    return code


def cmd_import(args) -> int:
    vol = _resolve_card(args.card)
    if vol is None:
        return 2
    return import_once(vol, args)


def cmd_check(args) -> int:
    vol = _resolve_card(args.card)
    if vol is None:
        return 2
    lib = _library(args)
    if lib is None:
        return 2
    res = core.check_card(vol.root, lib, deep=args.deep, log=lambda s: print(s, flush=True))
    rec = asdict(res)
    rec["safe"] = res.safe
    print(f"{CHECK_TAG} " + json.dumps(rec), flush=True)
    print(f"{res.files} camera files on the card ({core._gb(res.bytes)}): {res.verified} verified, "
          f"{len(res.missing)} missing from library, {len(res.mismatched)} different.")
    if res.unknown:
        print(f"{len(res.unknown)} other files on the card are not camera files and were not "
              f"imported: {', '.join(res.unknown[:10])}{' …' if len(res.unknown) > 10 else ''}")
    if res.safe:
        print("SAFE TO WIPE: every clip and photo on the card is in the library, byte for byte. "
              "Format the card in the camera's menu. (Nothing was deleted.)")
    else:
        print("NOT SAFE TO WIPE: import again, then re-check.", flush=True)
    return 1 if args.strict and not res.safe else 0


def cmd_cards(args) -> int:
    cards = volumes.find_cards()
    if not cards:
        print("No dashcam card mounted. Mounted volumes checked:")
        for v in volumes.mounted_volumes():
            print(f"  {v.root}  ({v.label})")
        return 1
    for c in cards:
        print(f"{c.root}  label={c.label}{'  serial=' + c.serial if c.serial else ''}")
    return 0


def cmd_watch(args) -> int:
    """Poll for cards; import each one once per insertion."""
    present: set[str] = set()
    print(f"Watching for dashcam cards every {args.interval:g}s. Ctrl+C to stop.", flush=True)
    while True:
        cards = {str(c.root): c for c in volumes.find_cards()}
        for root, vol in cards.items():
            if root not in present:
                print(f"Card inserted: {root}", flush=True)
                import_once(vol, args)
        for root in present - set(cards):
            print(f"Card removed: {root}", flush=True)
        present = set(cards)
        time.sleep(args.interval)


def cmd_index(args) -> int:
    """(Re)read duration and GPS for library clips into the library store."""
    lib = _library(args)
    if lib is None:
        return 2
    clips = lib.clips() if args.all else lib.unindexed()
    for i, c in enumerate(clips, 1):
        c = lib.index_clip(c.id)
        print(f"[{i}/{len(clips)}] {c.name}: {c.gps_points} GPS points, "
              f"{c.duration if c.duration is not None else '?'} s", flush=True)
    print(f"Indexed {len(clips)} clip(s) in {lib.root}")
    return 0


def _lib_args(p) -> None:
    p.add_argument("-l", "--library", default=None,
                   help="library folder on your computer or external drive (never the card). "
                        "Default: the one picked in the app, or $BDC_LIBRARY")


def _library(args) -> core.Library | None:
    root = args.library or default_library()
    if not root:
        print("No library folder: pass -l FOLDER (or pick one on the Import page).", file=sys.stderr)
        return None
    return core.Library(root)


def _import_args(p) -> None:
    _lib_args(p)
    p.add_argument("--no-photos", action="store_true", help="skip DCIM/Photo")
    p.add_argument("--no-parking", action="store_true", help="skip parking-mode clips")
    p.add_argument("--reserve-gb", type=float, default=core.DEFAULT_RESERVE_GB,
                   help=f"stop before the library drive has less than this free "
                        f"(default {core.DEFAULT_RESERVE_GB:g})")
    p.add_argument("--then", metavar="STEPS",
                   help="after copying, process new clips: comma list of "
                        f"{', '.join(STEPS)}, or all")
    p.add_argument("--model", default="small", help="Whisper model for --then transcribe")


def add_parser(sub) -> None:
    p = sub.add_parser(
        "import", help="copy new clips and photos from the card into a library, verified",
        description="Copy new clips and photos from the card into a library folder. Every copy "
                    "is read back and hash-checked. Files already in the library are skipped. "
                    "The card is never changed.")
    p.add_argument("card", help="card root, or 'auto' to use the mounted dashcam card")
    _import_args(p)
    p.add_argument("-n", "--dry-run", action="store_true", help="show the plan, copy nothing")
    p.set_defaults(func=cmd_import)

    c = sub.add_parser(
        "import-check", help="confirm every file on the card is safely in the library",
        description="Re-read every clip and photo on the card and confirm the library holds the "
                    "same bytes. Says whether the card is safe to format. Never deletes.")
    c.add_argument("card", help="card root, or 'auto'")
    _lib_args(c)
    c.add_argument("--deep", action="store_true", help="also re-hash the library copies")
    c.add_argument("--strict", action="store_true", help="exit with status 1 if not safe (for scripts)")
    c.set_defaults(func=cmd_check)

    w = sub.add_parser("import-watch", help="wait for the card and import it each time it's inserted")
    _import_args(w)
    w.add_argument("--interval", type=float, default=5.0, help="seconds between checks (default 5)")
    w.set_defaults(func=cmd_watch, dry_run=False)

    x = sub.add_parser("library-index", help="read GPS and durations of library clips into the library store")
    _lib_args(x)
    x.add_argument("--all", action="store_true", help="redo clips that were already indexed")
    x.set_defaults(func=cmd_index)

    k = sub.add_parser("cards", help="list mounted dashcam cards")
    k.set_defaults(func=cmd_cards)
