"""Losslessly join clips with FFmpeg's concat demuxer (stream copy)."""

from __future__ import annotations

import json
import os
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path
from typing import Callable

from ..clips import Clip
from ..ffmpeg import FFmpegError, probe, require
from ..cameras.spherical import spherical_tag
from ..highlights import gps  # pure Python, reads only the moov box and GPS blocks
from .trips import Trip


@dataclass
class JoinResult:
    output: Path
    sidecar: Path
    clips: list[Clip]
    skipped: list[tuple[Clip, str]]
    duration: float


def _probe_all(clips: list[Clip]) -> list:
    """``probe`` of every clip, in order (an FFmpegError in place of a failure).
    ffprobe is a separate process taking ~50 ms a clip, so a few run at once:
    a 300 clip trip went from 15 s to a few seconds."""
    def one(clip: Clip):
        try:
            return probe(clip.path)
        except FFmpegError as e:
            return e
    if len(clips) < 4:
        return [one(c) for c in clips]
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 4)) as pool:
        return list(pool.map(one, clips))


def _split_compatible(clips: list[Clip], log) -> tuple[list[list[Clip]], list[tuple[Clip, str]]]:
    """Probe clips and split into runs that share codec parameters.

    Stream copy only works when every input has the same codecs, size and
    frame rate. A broken clip (e.g. the camera lost power mid-write) is
    skipped rather than failing the whole trip.
    """
    runs: list[list[Clip]] = []
    skipped: list[tuple[Clip, str]] = []
    last_sig = None
    for clip, info in zip(clips, _probe_all(clips)):
        if isinstance(info, FFmpegError):
            e = info
            skipped.append((clip, str(e)))
            log(f"  skip {clip.path.name}: {e}")
            continue
        if info.duration < 0.5:
            skipped.append((clip, "shorter than 0.5 s"))
            log(f"  skip {clip.path.name}: shorter than 0.5 s")
            continue
        clip.duration = info.duration
        if last_sig is None or info.streams != last_sig:
            runs.append([])
            last_sig = info.streams
        runs[-1].append(clip)
    return runs, skipped


def _concat_line(path: Path) -> str:
    escaped = str(path.resolve()).replace("'", "'\\''")
    return f"file '{escaped}'\n"


def _read_gps(clip: Clip) -> list:
    """The clip's GPS track, or [] when it has none or can't be read."""
    try:
        return gps.read_track(clip.path)
    except (OSError, ValueError, struct.error):
        return []


def _utc_offset(run: list[Clip], tries: int = 10) -> timedelta | None:
    """Camera clock minus UTC, from the GPS of the first clips that have a fix."""
    for clip in run[:tries]:
        try:
            off = gps.camera_utc_offset(gps.read_track(clip.path), clip.start)
        except (OSError, ValueError, struct.error):
            off = None
        if off is not None:
            return off
    return None


def creation_time_tag(start, offset: timedelta | None) -> str:
    """MP4 creation_time for a trip that starts at ``start`` (camera clock).

    With the camera's UTC offset known (from GPS) the tag is exact UTC. Without
    it, ffmpeg reads a time with no zone as this computer's local time, which
    is right only while the computer's zone matches the camera clock (it goes
    an hour off across daylight saving time if the camera does not change).
    """
    if offset is None:
        return f"{start:%Y-%m-%dT%H:%M:%S}"
    return f"{start - offset:%Y-%m-%dT%H:%M:%S}Z"


def output_name(trip: Trip, camera: str, part: int | None = None) -> str:
    suffix = f"_part{part}" if part else ""
    kind = "" if trip.kind == "drive" else f"_{trip.kind}"
    return f"trip_{trip.label}{kind}_{camera}{suffix}.mp4"


def _stale(out: Path, run: list[Clip]) -> bool:
    """True if ``out``'s sidecar lists other clips than ``run`` (the trip grew
    after more footage was imported). Compared by file name, so a library on
    another drive letter still matches."""
    try:
        doc = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
        had = [Path(c["file"]).name for c in doc.get("clips", [])]
    except (OSError, ValueError, KeyError, TypeError):
        return False  # no sidecar: can't tell, leave it alone
    return had != [c.path.name for c in run]


def join_trip(
    trip: Trip,
    camera: str,
    out_dir: str | os.PathLike,
    *,
    overwrite: bool = False,
    update: bool = False,
    faststart: bool = False,
    log: Callable[[str], None] = print,
) -> list[JoinResult]:
    """Join one camera's clips of ``trip`` into ``out_dir``.

    Usually returns one result. If the camera changed resolution or codec
    mid-trip, returns one result per compatible part.
    """
    ffmpeg = require("ffmpeg")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    clips = trip.clips_for(camera)
    runs, skipped = _split_compatible(clips, log)
    results: list[JoinResult] = []
    for i, run in enumerate(runs, start=1):
        name = output_name(trip, camera, i if len(runs) > 1 else None)
        out = out_dir / name
        if out.exists() and not overwrite:
            if not (update and _stale(out, run)):
                log(f"  exists, skipping: {out} (use --overwrite)")
                continue
            log(f"  {out.name} is missing newer clips, joining again")
        tmp_out = out.with_suffix(".partial.mp4")
        utc_offset = _utc_offset(run)
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False,
                                         encoding="utf-8") as lst:
            for clip in run:
                lst.write(_concat_line(clip.path))
            list_path = lst.name
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "concat", "-safe", "0", "-i", list_path,
            # 360 .insv files can hold one video stream per lens: keep both.
            *(["-map", "0:v"] if all(c.path.suffix.lower() == ".insv" for c in run)
              else ["-map", "0:v:0"]),
            "-map", "0:a:0?",
            "-c", "copy",
            # +faststart moves the index to the front for web streaming, which
            # means writing the whole (multi-GB) file a second time. Local
            # players don't need it, so it is opt-in.
            *(["-movflags", "+faststart"] if faststart else []),
            # Players show this (converted to local time) as the recording date.
            "-metadata", f"creation_time={creation_time_tag(run[0].start, utc_offset)}",
            "-metadata", f"title=Trip {trip.label} ({run[0].camera_name})",
            # Marks the output as 360 so the viewer/search/export reframe it
            # (and level it: the clips' tilt sensor data isn't copied).
            *(["-metadata", f"comment={spherical_tag([c.path for c in run])}"]
              if all(c.path.suffix.lower() == ".insv" for c in run) else []),
            str(tmp_out),
        ]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True)
        finally:
            os.unlink(list_path)
        if res.returncode != 0:
            tmp_out.unlink(missing_ok=True)
            raise FFmpegError(f"ffmpeg failed joining {name}: {res.stderr.strip()}")
        tmp_out.replace(out)

        sidecar = out.with_suffix(".json")
        offset = 0.0
        entries = []
        gpx_points = []
        for clip in run:
            entry = {
                "file": str(clip.path),
                "seq": clip.seq,
                "start": clip.start.isoformat(),
                "offset": round(offset, 3),
                "duration": round(clip.duration or 0.0, 3),
                "locked": clip.locked,
            }
            # Keep the clip's GPS: the combined video has no GPS track, and the
            # original clip disappears when the camera loops over it.
            track = _read_gps(clip)
            if track:
                entry["gps"] = gps.track_to_rows(track)
                base = (clip.start - utc_offset).replace(tzinfo=timezone.utc) \
                    if utc_offset is not None else None
                for f in track:
                    if f.index <= (clip.duration or 0.0):
                        gpx_points.append((f, base + timedelta(seconds=f.index) if base else None))
            entries.append(entry)
            offset += clip.duration or 0.0
        sidecar.write_text(json.dumps({
            "trip": trip.label,
            "camera": camera,
            "kind": trip.kind,
            "start": run[0].start.isoformat(),
            "end": (run[-1].start + timedelta(seconds=run[-1].duration or 0)).isoformat(),
            "duration": round(offset, 3),
            # Camera clock minus UTC in hours, from GPS; null when no clip had a fix.
            "utc_offset_hours": utc_offset.total_seconds() / 3600 if utc_offset is not None else None,
            "clips": entries,
            "skipped": [{"file": str(c.path), "reason": r} for c, r in skipped],
        }, indent=2) + "\n")
        gpx = out.with_suffix(".gpx")
        n_gps = gps.write_gpx(gpx, gpx_points, name=f"Trip {trip.label} ({run[0].camera_name})")
        if n_gps:
            log(f"  GPS: {n_gps} points -> {gpx.name}")
        results.append(JoinResult(out, sidecar, run, skipped, offset))
    return results
