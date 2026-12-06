"""`bdc export clip` and `bdc export reel`."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

from ..clips import filter_clips, parse_name, scan_card
from ..ffmpeg import FFmpegError
from ..highlights import cut as cutter
from .overlay import OverlayOptions
from .render import ENCODERS, RENDERERS, EncodeOptions, Segment, concat, render_segment
from .telemetry import coverage, gps_source, segment_samples, top_speed

KIND_TITLE = {"braking": "Hard braking", "keyword": "Said", "loud": "Loud", "locked": "Locked clip"}
HEIGHTS = {"2160": 2160, "1440": 1440, "1080": 1080, "720": 720, "source": None}
EXPORTS = "Exports"


# ------------------------------------------------------------------ parser
def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("source", help="card root, footage library, or any folder of clips")
    p.add_argument("-o", "--out", type=Path,
                   help="output .mp4 file or folder (default: <library>/Exports, or ./exports "
                        "for a card). Never the card itself.")
    p.add_argument("--overlay", default="all", metavar="PARTS",
                   help="burned-in overlay: comma list of speed,time,map,label, or all / none "
                        "(default: all)")
    p.add_argument("--units", choices=["mph", "kmh"], default="mph",
                   help="speed and scale-bar units (default: mph)")
    p.add_argument("--height", choices=list(HEIGHTS), default="1080",
                   help="output height; never upscales (default: 1080; 'source' keeps 4K)")
    p.add_argument("--encoder", choices=ENCODERS, default="libx264",
                   help="video encoder (default libx264; h264_nvenc = NVIDIA, "
                        "h264_videotoolbox = Mac, h264_qsv = Intel)")
    p.add_argument("--crf", type=int, default=21, help="quality, lower is better (default 21)")
    p.add_argument("--renderer", choices=RENDERERS, default="auto",
                   help="how the overlay is drawn: libass (FFmpeg, fastest) or pillow (for FFmpeg "
                        "builds without libass, e.g. Homebrew's); default auto")
    p.add_argument("--copy", action="store_true",
                   help="stream copy: fast and lossless, no overlay or resize, keyframe cuts")
    p.add_argument("--view", choices=["front", "rear", "left", "right"], default="front",
                   help="360 clips (Insta360): which flat view to export (default: front)")
    p.add_argument("--camera", type=str.upper, metavar="F|R|I|...",
                   help="camera (default: the moment's, else F)")
    p.add_argument("--still", type=Path, metavar="PNG",
                   help="write one preview frame (with overlay) of the first segment, no video")
    p.add_argument("--still-at", type=float, metavar="S",
                   help="preview frame time in seconds into the segment (default: middle)")
    p.add_argument("--dry-run", action="store_true", help="print the plan, write nothing")
    p.add_argument("--overwrite", action="store_true", help="replace an existing output")


def add_parser(sub) -> None:
    p = sub.add_parser(
        "export", help="export highlight reels and clips with speed/time/map overlays",
        description="Export a highlight reel or a single clip, optionally with the speed, "
                    "date/time and a mini-map burned into the video.")
    esub = p.add_subparsers(dest="export_command", required=True)

    c = esub.add_parser("clip", help="one stretch of footage, across clip boundaries",
                        description="Export one stretch of footage. Give --at (a moment, with "
                                    "--before/--after) or --from and --to (camera clock).")
    _common(c)
    c.add_argument("--at", metavar="WHEN", help="moment, e.g. 2026-12-04T16:54:50")
    c.add_argument("--before", type=float, default=10.0, help="seconds before --at (default 10)")
    c.add_argument("--after", type=float, default=20.0, help="seconds after --at (default 20)")
    c.add_argument("--from", dest="from_", metavar="WHEN", help="start time")
    c.add_argument("--to", metavar="WHEN", help="end time")
    c.add_argument("--label", help="text shown top left (with the label overlay)")
    c.set_defaults(func=run_clip)

    r = esub.add_parser("reel", help="join highlight moments into one video",
                        description="Join highlight moments (from `bdc highlights`) into one "
                                    "reel, each with a short lead-in and a label.")
    _common(r)
    r.add_argument("--highlights", type=Path, metavar="JSON",
                   help="highlights.json from `bdc highlights` (default: <library>/Highlights/"
                        "highlights.json or ./highlights/highlights.json)")
    r.add_argument("--pick", metavar="N,N", help="moment numbers to use (1 = earliest), e.g. 1,4,5")
    r.add_argument("--top", type=int, metavar="N", help="use the N best-scoring moments")
    r.add_argument("--min-score", type=float, default=0.0, help="skip moments below this score")
    r.add_argument("--moment", action="append", metavar="WHEN",
                   help="add a moment by time (repeatable; works without a highlights file)")
    r.add_argument("--pre", type=float, default=6.0, help="seconds before each moment (default 6)")
    r.add_argument("--post", type=float, default=6.0, help="seconds after each moment (default 6)")
    r.add_argument("--max-length", type=float, default=25.0,
                   help="longest segment in seconds (default 25)")
    r.add_argument("--no-fade", action="store_true", help="hard cuts between moments")
    r.set_defaults(func=run_reel)


# ------------------------------------------------------------------ helpers
def _when(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text.strip().replace(" ", "T"))


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _is_library(root: Path) -> bool:
    return (root / ".bdc" / "library.db").exists()


def _dest(args, default_name: str) -> Path | None:
    src = Path(args.source)
    out = args.out
    if out is None:
        out = src / EXPORTS if _is_library(src) else Path("exports")
    if out.suffix.lower() not in (".mp4", ".mov", ".mkv"):
        out = out / default_name
    if not _is_library(src) and _inside(out, src):
        print("error: --out must not be on the card; the card is never written to.", file=sys.stderr)
        return None
    if out.exists() and not args.overwrite and not args.dry_run and not args.still:
        print(f"error: {out} exists (use --overwrite)", file=sys.stderr)
        return None
    return out


def _timeline(source: Path):
    return filter_clips(scan_card(source), kinds=("drive", "parking"))


def label_for(moment: dict) -> str:
    kinds = moment.get("kinds") or []
    title = " + ".join(KIND_TITLE.get(k, k) for k in kinds) or "Moment"
    ev = next((e for e in moment.get("events", []) if e.get("detail")), None)
    return f"{title}: {ev['detail']}" if ev else title


def _camera_of(moment: dict, default: str | None) -> str | None:
    if default:
        return default
    for e in moment.get("events", []):
        c = parse_name(e.get("clip", ""))
        if c:
            return c.camera
    return None


def _make_segment(timeline, start, end, anchor, camera, source_gps, label=None, moment=None):
    cam = camera or "F"
    if not any(c.camera == cam for c in timeline):
        cam = None
    pieces = cutter.pieces_for(start, end, timeline, anchor=anchor, camera=cam)
    if not pieces:
        return None
    return Segment(pieces=pieces, samples=segment_samples(pieces, source_gps),
                   label=label, moment=moment)


def plan_segment(source, start: dt.datetime, end: dt.datetime, camera: str | None = None,
                 timeline=None, label: str | None = None) -> Segment | None:
    """The footage and telemetry an export of [start, end) would use (for the GUI)."""
    timeline = _timeline(Path(source)) if timeline is None else timeline
    gps = gps_source(source)
    seg = _make_segment(timeline, start, end, start + (end - start) / 2, camera, gps, label=label)
    if hasattr(gps, "save"):
        gps.save()
    return seg


def _plan_line(i: int, n: int, seg: Segment, units: str) -> str:
    first = seg.pieces[0]
    start = first[0].start + dt.timedelta(seconds=first[1])
    top = top_speed(seg.samples, units)
    names = ", ".join(Path(c.path).name for c, _, _ in seg.pieces)
    return (f"  {i}/{n}  {start:%Y-%m-%d %H:%M:%S}  {seg.duration:5.1f} s  "
            f"GPS {coverage(seg.samples) * 100:3.0f}%  top "
            f"{'--' if top is None else f'{top:.0f}'} {units}  {seg.label or ''}  [{names}]")


def _export(args, segments: list[Segment], dest: Path, kind: str, fade: bool) -> int:
    units = args.units
    try:
        overlay = OverlayOptions.parse(args.overlay, units)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    enc = EncodeOptions(height=HEIGHTS[args.height], encoder=args.encoder, crf=args.crf,
                        copy=args.copy, renderer=args.renderer, view=args.view)
    if args.copy:
        overlay = OverlayOptions(False, False, False, False, units)
        enc.height = None
    total = sum(s.duration for s in segments)
    print(f"{kind}: {len(segments)} segment(s), {total:.1f} s, overlay {overlay.spec()}, "
          f"{'stream copy' if enc.copy else f'up to {args.height}p ' + enc.encoder if args.height != 'source' else 'source size ' + enc.encoder}"
          f" -> {dest}", file=sys.stderr)
    for i, seg in enumerate(segments, 1):
        print(_plan_line(i, len(segments), seg, units), file=sys.stderr)
    if args.dry_run:
        return 0

    if args.still:
        seg = segments[0]
        at = args.still_at if args.still_at is not None else seg.duration / 2
        enc.copy = False
        render_segment(seg, args.still, overlay=overlay, enc=enc, still_at=at)
        print(f"[1/1] still written: {args.still}", file=sys.stderr)
        print(str(args.still))
        return 0

    dest.parent.mkdir(parents=True, exist_ok=True)
    done_s, last = 0.0, [-1]
    t0 = time.time()

    def report(i: int):
        def cb(sec: float):
            k = int(done_s + min(sec, segments[i].duration))
            if k != last[0]:
                last[0] = k
                # "[i/n]" lines drive the GUI's progress bar (seconds of output).
                print(f"[{k}/{int(round(total)) or 1}] segment {i + 1}/{len(segments)}",
                      file=sys.stderr, flush=True)
        return cb

    tmpdir = Path(tempfile.mkdtemp(prefix=".bdc-export-", dir=dest.parent))
    try:
        parts = []
        for i, seg in enumerate(segments):
            part = tmpdir / f"part{i:04d}.mp4"
            render_segment(seg, part, overlay=overlay, enc=enc, fade=fade, progress=report(i))
            done_s += seg.duration
            parts.append(part)
            if enc.copy:
                print(f"[{int(done_s)}/{int(round(total)) or 1}] segment {i + 1}/{len(segments)}",
                      file=sys.stderr, flush=True)
        tmp_out = tmpdir / ("out" + dest.suffix)
        concat(parts, tmp_out)
        tmp_out.replace(dest)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    reel_t = 0.0
    seg_docs = []
    for i, seg in enumerate(segments, 1):
        first = seg.pieces[0]
        seg_docs.append({
            "index": i, "start_in_output": round(reel_t, 3), "duration": round(seg.duration, 3),
            "camera_time": (first[0].start + dt.timedelta(seconds=first[1])).isoformat(),
            "label": seg.label, "gps_coverage": round(coverage(seg.samples), 3),
            "top_speed": None if top_speed(seg.samples, units) is None
            else round(top_speed(seg.samples, units), 1),
            "pieces": [{"clip": str(c.path), "in": round(a, 3), "out": round(b, 3)}
                       for c, a, b in seg.pieces],
            "moment": seg.moment,
        })
        reel_t += seg.duration
    side = dest.with_suffix(".json")
    side.write_text(json.dumps({
        "kind": kind, "source": str(Path(args.source).resolve()), "video": dest.name,
        "created": dt.datetime.now().isoformat(timespec="seconds"),
        "duration": round(total, 3), "overlay": overlay.spec(), "units": units,
        "height": args.height, "encoder": "copy" if enc.copy else enc.encoder,
        "segments": seg_docs}, indent=2, default=str) + "\n", encoding="utf-8")
    took = time.time() - t0
    print(f"Wrote {dest} ({total:.1f} s of video in {took:.0f} s). Details in {side.name}",
          file=sys.stderr)
    print(str(dest))
    return 0


# ------------------------------------------------------------------ commands
def run_clip(args) -> int:
    if args.at:
        anchor = _when(args.at)
        start = anchor - dt.timedelta(seconds=args.before)
        end = anchor + dt.timedelta(seconds=args.after)
    elif args.from_ and args.to:
        start, end = _when(args.from_), _when(args.to)
        anchor = start + (end - start) / 2
    else:
        print("error: give --at WHEN, or --from WHEN and --to WHEN", file=sys.stderr)
        return 2
    if end <= start:
        print("error: the end must be after the start", file=sys.stderr)
        return 2
    source = Path(args.source)
    timeline = _timeline(source)
    gps = gps_source(source)
    seg = _make_segment(timeline, start, end, anchor, args.camera, gps, label=args.label)
    if hasattr(gps, "save"):
        gps.save()
    if seg is None:
        print(f"No footage between {start:%Y-%m-%d %H:%M:%S} and {end:%H:%M:%S}.", file=sys.stderr)
        return 1
    dest = _dest(args, f"clip_{start:%Y-%m-%d_%H%M%S}_{int(round(seg.duration))}s.mp4")
    if dest is None:
        return 2
    return _export(args, [seg], dest, "clip", fade=False)


def _find_highlights(args) -> Path | None:
    if args.highlights:
        return args.highlights
    src = Path(args.source)
    for cand in (src / "Highlights" / "highlights.json", Path("highlights") / "highlights.json"):
        if cand.is_file():
            return cand
    return None


def load_moments(path: Path) -> list[dict]:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    moments = doc.get("moments", []) if isinstance(doc, dict) else doc
    return sorted(moments, key=lambda m: m.get("start", ""))


def run_reel(args) -> int:
    source = Path(args.source)
    moments: list[dict] = []
    hl = _find_highlights(args)
    if hl and (args.pick or args.top or not args.moment):
        if not hl.is_file():
            print(f"error: {hl} not found", file=sys.stderr)
            return 2
        moments = load_moments(hl)
        if args.pick:
            try:
                idx = [int(x) for x in args.pick.replace(" ", "").split(",") if x]
            except ValueError:
                print("error: --pick takes numbers like 1,4,5", file=sys.stderr)
                return 2
            bad = [i for i in idx if not 1 <= i <= len(moments)]
            if bad:
                print(f"error: no moment number {bad[0]} (1..{len(moments)})", file=sys.stderr)
                return 2
            moments = [moments[i - 1] for i in idx]
        moments = [m for m in moments if (m.get("score") or 0) >= args.min_score]
        if args.top:
            moments = sorted(moments, key=lambda m: -(m.get("score") or 0))[: args.top]
    for w in args.moment or []:
        t = _when(w).isoformat(timespec="milliseconds")
        moments.append({"start": t, "end": t, "kinds": [], "events": [], "score": None})
    if not moments:
        print("error: no moments. Run `bdc highlights` first, or pass --highlights / --moment.",
              file=sys.stderr)
        return 1
    moments.sort(key=lambda m: m["start"])

    timeline = _timeline(source)
    gps = gps_source(source)
    segments, skipped = [], 0
    for m in moments:
        ms, me = _when(m["start"]), _when(m.get("end") or m["start"])
        start = ms - dt.timedelta(seconds=args.pre)
        end = me + dt.timedelta(seconds=args.post)
        if (end - start).total_seconds() > args.max_length:
            end = start + dt.timedelta(seconds=args.max_length)
        seg = _make_segment(timeline, start, end, ms, _camera_of(m, args.camera), gps,
                            label=label_for(m) if m.get("kinds") else f"{ms:%H:%M:%S}",
                            moment={k: m.get(k) for k in ("start", "end", "score", "kinds")})
        if seg is None:
            skipped += 1
            print(f"skipped {ms:%Y-%m-%d %H:%M:%S}: footage not found", file=sys.stderr)
            continue
        segments.append(seg)
    if hasattr(gps, "save"):
        gps.save()
    if not segments:
        print("error: none of the moments' footage was found under the source.", file=sys.stderr)
        return 1
    first = _when(moments[0]["start"])
    dest = _dest(args, f"reel_{first:%Y-%m-%d_%H%M%S}_{len(segments)}moments.mp4")
    if dest is None:
        return 2
    return _export(args, segments, dest, "reel", fade=not args.no_fade)
