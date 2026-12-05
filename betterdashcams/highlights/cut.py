"""Cut a short video around each moment, joining neighbouring clips if the
moment runs across a clip boundary. Uses stream copy, so it is fast and
lossless; cut points snap to the nearest keyframe (every 0.5 s on this camera).
"""
from __future__ import annotations

import datetime as dt
import subprocess
import tempfile
from pathlib import Path

NOMINAL_CLIP_S = 60.0
GAP_TOLERANCE_S = 2.0


def probe_duration(path, ffprobe: str = "ffprobe") -> float:
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return NOMINAL_CLIP_S


def clip_duration(clip) -> float:
    d = getattr(clip, "duration", None)
    if not d:
        d = probe_duration(clip.path)
        try:
            clip.duration = d
        except AttributeError:
            pass
    return d


def pieces_for(window_start: dt.datetime, window_end: dt.datetime, timeline: list,
               anchor: dt.datetime | None = None, camera: str | None = None):
    """Return [(clip, in_s, out_s)] covering the window without crossing a gap.

    If the window spans a gap in recording (the end of one trip and the start
    of the next, or a parking clip just before driving resumed), only the
    unbroken run that holds ``anchor`` (the moment itself) is used, so the cut
    shows the moment rather than whatever came before the gap. ``camera``
    limits the timeline to one camera so front and rear never interleave.
    """
    if anchor is None:
        anchor = window_start + (window_end - window_start) / 2
    runs: list[list] = []
    for clip in timeline:
        if camera is not None and getattr(clip, "camera", camera) != camera:
            continue
        c_start = clip.start
        c_end = c_start + dt.timedelta(seconds=clip_duration(clip))
        if c_end <= window_start or c_start >= window_end:
            continue
        a = max(0.0, (window_start - c_start).total_seconds())
        b = min(clip_duration(clip), (window_end - c_start).total_seconds())
        if b - a <= 0.2:
            continue
        if runs:
            prev = runs[-1][-1][0]
            prev_end = prev.start + dt.timedelta(seconds=clip_duration(prev))
            if (c_start - prev_end).total_seconds() > GAP_TOLERANCE_S:
                runs.append([])
        else:
            runs.append([])
        runs[-1].append((clip, a, b))
    if not runs:
        return []

    def distance(run) -> float:
        first, last = run[0], run[-1]
        lo = first[0].start + dt.timedelta(seconds=first[1])
        hi = last[0].start + dt.timedelta(seconds=last[2])
        if lo <= anchor <= hi:
            return 0.0
        return min(abs((anchor - lo).total_seconds()), abs((anchor - hi).total_seconds()))

    return min(runs, key=distance)


def _q(p) -> str:
    return "'" + str(Path(p).resolve()).replace("'", "'\\''") + "'"


def cut(pieces, dest: Path, reencode: bool = False, ffmpeg: str = "ffmpeg") -> bool:
    if not pieces:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac"] \
        if reencode else ["-c", "copy"]
    common = ["-map", "0:v:0", "-map", "0:a:0?", *codec, "-movflags", "+faststart",
              "-avoid_negative_ts", "make_zero", "-y", str(dest)]
    if len(pieces) == 1:
        clip, a, b = pieces[0]
        cmd = [ffmpeg, "-v", "error", "-nostdin", "-ss", f"{a:.3f}", "-i", str(clip.path),
               "-t", f"{b - a:.3f}", *common]
        return subprocess.run(cmd).returncode == 0
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        for clip, a, b in pieces:
            f.write(f"file {_q(clip.path)}\ninpoint {a:.3f}\noutpoint {b:.3f}\n")
        listfile = f.name
    try:
        cmd = [ffmpeg, "-v", "error", "-nostdin", "-f", "concat", "-safe", "0",
               "-i", listfile, *common]
        return subprocess.run(cmd).returncode == 0
    finally:
        Path(listfile).unlink(missing_ok=True)
