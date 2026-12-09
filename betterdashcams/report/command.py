"""`bdc report`: one incident report (PDF + clip + stills + hashes) for a moment."""
from __future__ import annotations

import argparse
import csv
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from ..ffmpeg import FFmpegError, require
from .incident import ReportError, build_incident, find_moment, sha256_file

DEFAULT_STILLS = "-10,-5,-2,0,2,5"
STEPS = 7


def add_parser(sub) -> None:
    p = sub.add_parser(
        "report",
        help="make a PDF incident report (stills, map, speed, transcript, hashes) for insurance",
        description="Make an incident report around one moment: a PDF with stills before, "
                    "during and after, a map, a speed graph, GPS position, local and UTC time, "
                    "what was said, and SHA-256 hashes of the original files, plus the "
                    "exported clip, full-size stills and gps.csv in one folder.")
    p.add_argument("clip", nargs="?",
                   help="clip file, or a clip name / ID from the footage library")
    p.add_argument("--at", type=float, default=0.0, metavar="SECONDS",
                   help="the moment, in seconds into the clip (default 0)")
    p.add_argument("--time", metavar="WHEN",
                   help="the moment as camera clock time instead, e.g. 2026-12-04T12:55:30")
    p.add_argument("--camera", metavar="F|R", help="camera to use with --time (default: any)")
    p.add_argument("--card", type=Path, help="card or folder of clips (default: the library, or "
                                             "the card the clip file is on)")
    p.add_argument("--library", type=Path, help="footage library (default: the one set in the app)")
    p.add_argument("--transcripts", type=Path, metavar="DIR",
                   help="folder of `bdc transcribe` JSON sidecars (default: the library's "
                        "Transcripts, or ~/dashcam/transcripts)")
    p.add_argument("--before", type=float, default=30.0, help="seconds before (default 30)")
    p.add_argument("--after", type=float, default=30.0, help="seconds after (default 30)")
    p.add_argument("--stills", default=DEFAULT_STILLS, metavar="LIST",
                   help=f"seconds from the moment for stills (default {DEFAULT_STILLS})")
    p.add_argument("-o", "--out", type=Path,
                   help="folder to create the report folder in (default: the library's "
                        "Reports folder, or ~/dashcam/reports)")
    p.add_argument("--title", default="", help="title on the first page")
    p.add_argument("--paper", choices=["letter", "a4"], default="letter")
    p.add_argument("--no-clip", action="store_true", help="don't export the video clip")
    p.add_argument("--view", default="front", choices=["front", "rear", "left", "right"],
                   help="360 clips (Insta360): which flat view the clip and stills show "
                        "(default: front)")
    p.add_argument("--offline", action="store_true",
                   help="don't download map tiles (use cached ones or a plain grid)")
    p.add_argument("--zip", action="store_true", help="also pack the report folder into a .zip")
    p.set_defaults(func=run)


def _parse_time(s: str) -> datetime:
    try:
        return datetime.fromisoformat(s.strip().replace(" ", "T"))
    except ValueError:
        raise ReportError(f"can't read time {s!r}; use e.g. 2026-12-04T12:55:30")


def extract_still(ffmpeg: str, src: Path, at: float, dest: Path, view: str | None = None) -> bool:
    """One frame as a JPEG; 360 clips as their flat ``view`` (default front)."""
    from ..cameras.spherical import DEFAULT_VIEW, ffmpeg_video_args
    cmd = [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{max(at, 0):.3f}", "-i", str(src),
           *ffmpeg_video_args(src, view or DEFAULT_VIEW, ""),
           "-frames:v", "1", "-q:v", "2", "-y", str(dest)]
    r = subprocess.run(cmd, capture_output=True)
    return r.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def default_out(m) -> Path:
    if m.library is not None:
        return Path(m.library.root) / "Reports"
    return Path.home() / "dashcam" / "reports"


def make_report(args) -> Path:
    import PIL  # noqa: F401 - fail early when the report extra is missing
    import reportlab  # noqa: F401

    ffmpeg = require("ffmpeg")
    when = _parse_time(args.time) if args.time else None

    def step(i, msg):
        print(f"[{i}/{STEPS}] {msg}", flush=True)

    step(1, "finding the clips")
    m = find_moment(args.clip, args.at, time=when, library=args.library, card=args.card,
                    camera=args.camera)
    stamp = m.clip.start + timedelta(seconds=m.offset)
    root = args.out or default_out(m)
    folder = root / f"Incident_{stamp:%Y-%m-%d_%H%M%S}"
    n = 2
    while folder.exists():
        folder = root / f"Incident_{stamp:%Y-%m-%d_%H%M%S}_{n}"
        n += 1
    (folder / "stills").mkdir(parents=True)

    try:
        return _write(args, m, folder, step, ffmpeg)
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def _write(args, m, folder: Path, step, ffmpeg: str) -> Path:
    from PIL import Image as PILImage

    from ..highlights import cut as cutter
    from .pdf import write_pdf
    from .staticmap import Tiles, render_map

    base = folder.name
    step(2, "hashing the original clips")
    inc = build_incident(m, before=args.before, after=args.after, transcripts=args.transcripts,
                         hash_progress=lambda i, k, name: print(f"    SHA-256 {i}/{k}: {name}",
                                                                flush=True))
    print(f"    moment {inc.moment:%Y-%m-%d %H:%M:%S} in {inc.clip.path.name} at "
          f"{inc.offset:.1f} s; footage {inc.start_rel:+.1f} to {inc.end_rel:+.1f} s from "
          f"{len(inc.sources)} clip(s); {len(inc.samples)} GPS readings; "
          f"{len(inc.transcript)} transcript lines", flush=True)

    clip_file, clip_sha = None, ""
    if not args.no_clip:
        step(3, "exporting the clip (stream copy)")
        clip_file = folder / f"{base}.mp4"
        if not cutter.cut(inc.pieces, clip_file, view=args.view):
            clip_file.unlink(missing_ok=True)
            raise FFmpegError("ffmpeg could not cut the clip")
        clip_sha = sha256_file(clip_file)
    else:
        step(3, "skipping the clip (--no-clip)")

    step(4, "extracting stills")
    stills = []
    try:
        offsets = sorted({float(x) for x in args.stills.split(",") if x.strip()})
    except ValueError:
        raise ReportError(f"--stills must be numbers separated by commas, not {args.stills!r}")
    if 0.0 not in offsets:
        offsets.append(0.0)
        offsets.sort()
    for rel in offsets:
        loc = inc.locate(rel)
        if loc is None:
            print(f"    no footage at {rel:+g} s, skipped", flush=True)
            continue
        clip, at = loc
        name = f"still_{rel:+05.1f}s.jpg" if rel else "still_+0.0s_incident.jpg"
        dest = folder / "stills" / name
        if extract_still(ffmpeg, clip.path, at, dest, view=args.view):
            with PILImage.open(dest) as im:
                w, h = im.size
            # a smaller copy for the PDF keeps it light enough to email
            small = folder / "stills" / ".pdf" / name
            small.parent.mkdir(exist_ok=True)
            with PILImage.open(dest) as im:
                im.thumbnail((1600, 1600))
                im.convert("RGB").save(small, quality=85)
            stills.append({"rel": rel, "path": small, "full": dest, "w": w, "h": h,
                           "clip": clip.path.name, "at": at})
        else:
            print(f"    ffmpeg could not read a frame at {rel:+g} s", flush=True)

    step(5, "drawing the map")
    map_path, map_info = None, {}
    if inc.context:
        pos = inc.position()
        try:
            img, map_info = render_map([(s.rel, s.lat, s.lon) for s in inc.context],
                                       (inc.start_rel, inc.end_rel),
                                       (pos.lat, pos.lon) if pos else None,
                                       tiles=Tiles(fetch=not args.offline))
            map_path = folder / "stills" / ".pdf" / "map.png"
            map_path.parent.mkdir(exist_ok=True)
            img.save(map_path)
            img.save(folder / "map.png")
            print(f"    zoom {map_info['zoom']}, {map_info['tiles']} map tiles"
                  f"{' (none: offline grid)' if not map_info['tiles'] else ''}", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"    map failed: {e}", flush=True)
    else:
        print("    no GPS, no map", flush=True)

    with open(folder / "gps.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["seconds_from_incident", "camera_clock", "utc", "lat", "lon", "speed_kmh",
                    "bearing_deg", "clip", "in_window"])
        for s in inc.context:
            w.writerow([f"{s.rel:.1f}", s.wall.isoformat(), s.utc.isoformat() if s.utc else "",
                        f"{s.lat:.7f}", f"{s.lon:.7f}",
                        "" if s.speed_kmh is None else f"{s.speed_kmh:.2f}",
                        "" if s.bearing is None else f"{s.bearing:.1f}", s.clip,
                        int(inc.start_rel - 0.5 <= s.rel <= inc.end_rel + 0.5)])

    step(6, "writing the PDF")
    extra = []
    for p in sorted(folder.rglob("*")):
        if p.is_file() and ".pdf" not in p.relative_to(folder).parts[:-1] \
                and p.suffix.lower() != ".pdf" and p != clip_file:
            extra.append((p.relative_to(folder).as_posix(), p.stat().st_size, sha256_file(p)))
    pdf = folder / f"{base}.pdf"
    write_pdf(inc, pdf, stills=stills, map_image=map_path, map_info=map_info,
              clip_file=clip_file, clip_sha=clip_sha, title=args.title, paper=args.paper,
              extra_files=extra)
    shutil.rmtree(folder / "stills" / ".pdf", ignore_errors=True)

    step(7, "writing SHA256SUMS.txt")
    lines = [f"# SHA-256 of the original clips (as read {datetime.now():%Y-%m-%d %H:%M}) and "
             "of every file in this report folder.",
             "# Check: shasum -a 256 -c SHA256SUMS.txt  (originals are listed by full path)"]
    for s in inc.sources:
        lines.append(f"{s.sha256}  {s.path}")
    for p in sorted(folder.rglob("*")):
        if p.is_file() and p.name != "SHA256SUMS.txt":
            lines.append(f"{sha256_file(p)}  {p.relative_to(folder).as_posix()}")
    (folder / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if args.zip:
        z = shutil.make_archive(str(folder), "zip", folder.parent, folder.name)
        print(f"    zip: {z}", flush=True)
    print(f"Report: {pdf}", flush=True)
    print(f"Folder: {folder}", flush=True)
    return folder


def run(args: argparse.Namespace) -> int:
    try:
        make_report(args)
    except ReportError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except ImportError as e:
        print(f"error: {e}. Install the report extra: pip install -e '.[report]'", file=sys.stderr)
        return 2
    return 0
