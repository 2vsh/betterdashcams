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
    from ..ffmpeg import PROBE_TIMEOUT_S
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                           timeout=PROBE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return NOMINAL_CLIP_S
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


def cut(pieces, dest: Path, reencode: bool = False, ffmpeg: str = "ffmpeg",
        log=None, view: str | None = None) -> bool:
    """Write ``pieces`` to ``dest``. Writes to ``<dest>.partial.mp4`` first, so
    a failed or cancelled cut never leaves a broken file under the real name.
    On failure, ffmpeg's error goes to ``log`` (default: stderr) and False is
    returned.

    360 footage (Insta360 .insv, joined 360 trips) can't be stream-copied
    into something a player shows: the first video stream is one raw fisheye
    lens (the back one on an X5). It is re-encoded into the flat ``view``
    (default front) instead, levelled like the Trip Viewer shows it."""
    if not pieces:
        return False
    import sys
    from ..cameras import spherical
    log = log or (lambda msg: print(msg, file=sys.stderr))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".partial.mp4")
    lay = spherical.layout(pieces[0][0].path)
    if lay is not None:
        video = ["-filter_complex",
                 spherical.filter_graph(lay, view or spherical.DEFAULT_VIEW, 0, "v",
                                        then="format=yuv420p"), "-map", "[v]"]
        reencode = True
    else:
        video = ["-map", "0:v:0"]
    codec = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac"] \
        if reencode else ["-c", "copy"]
    common = [*video, "-map", "0:a:0?", *codec, "-movflags", "+faststart",
              "-avoid_negative_ts", "make_zero", "-f", "mp4", "-y", str(tmp)]
    listfile = None
    if len(pieces) == 1:
        clip, a, b = pieces[0]
        inp = ["-ss", f"{a:.3f}", "-i", str(clip.path), "-t", f"{b - a:.3f}"]
    else:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            for clip, a, b in pieces:
                f.write(f"file {_q(clip.path)}\ninpoint {a:.3f}\noutpoint {b:.3f}\n")
            listfile = f.name
        inp = ["-f", "concat", "-safe", "0", "-i", listfile]
    # 360: decoding two 8K-class HEVC streams is the slow part; use the GPU
    # when there is one, and plain decoding if that fails.
    tries = [spherical.hwaccel_args(), []] if lay is not None else [[]]
    try:
        for hw in tries if tries[0] else [[]]:
            try:
                res = subprocess.run([ffmpeg, "-v", "error", "-nostdin", *hw, *inp, *common],
                                     capture_output=True, text=True, errors="replace")
            except OSError as e:
                res = None
                err = str(e)
            if res is not None and res.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                tmp.replace(dest)
                return True
    finally:
        if listfile:
            Path(listfile).unlink(missing_ok=True)
    tmp.unlink(missing_ok=True)
    if res is not None:
        lines = (res.stderr or "").strip().splitlines()
        err = lines[-1] if lines else f"ffmpeg exited with {res.returncode}"
    log(f"  cut failed for {dest.name}: {err}")
    return False
