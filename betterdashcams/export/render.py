"""Run FFmpeg for exports.

One segment = one stretch of footage (a moment of a reel, or the single clip),
made of pieces ``[(clip, in_s, out_s)]`` that may cross clip boundaries.

* Overlay / resize: each piece is an input with a frame-accurate ``-ss``/``-t``,
  joined with the ``concat`` filter, scaled, the ASS overlay burned in, and
  encoded. All segments use identical settings so the reel is then joined with
  the concat demuxer without a second encode.
* ``copy``: no overlay and source size; stream copy (fast, lossless, cuts snap
  to keyframes, every 0.5 s on this camera).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..ffmpeg import FFmpegError, probe, require
from ..highlights import cut as cutter
from .overlay import OverlayOptions, write_ass
from .telemetry import Sample

ENCODERS = ("libx264", "h264_nvenc", "h264_videotoolbox", "h264_qsv")
FADE_S = 0.4
AUDIO_ARGS = ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]


RENDERERS = ("auto", "libass", "pillow")


def pick_renderer(want: str = "auto") -> str:
    """libass when this FFmpeg has it (fast, crisp), else Pillow frames."""
    from . import overlay_image
    if want == "libass" or (want == "auto" and has_filter("ass")):
        if not has_filter("ass"):
            raise FFmpegError("this FFmpeg has no libass ('ass' filter); use --renderer pillow")
        return "libass"
    if overlay_image.available():
        return "pillow"
    raise FFmpegError(
        "can't draw the overlay: this FFmpeg has no libass and Pillow isn't installed. "
        "Run `pip install pillow`, install a full FFmpeg build, or use --overlay none.")


@dataclass
class EncodeOptions:
    height: int | None = 1080      # None = source height
    encoder: str = "libx264"
    crf: int = 21                  # quality: lower = better / bigger
    preset: str = "veryfast"
    copy: bool = False             # stream copy (only without overlay / resize)
    renderer: str = "auto"         # overlay: auto / libass / pillow
    view: str = "front"            # 360 clips: flat view to export (cameras.spherical.VIEWS)

    def video_args(self, height: int) -> list[str]:
        if self.encoder == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", str(self.crf),
                    "-b:v", "0", "-pix_fmt", "yuv420p"]
        if self.encoder == "h264_videotoolbox":
            mbps = 6 if height <= 720 else 12 if height <= 1080 else 20 if height <= 1440 else 40
            return ["-c:v", "h264_videotoolbox", "-b:v", f"{mbps}M", "-allow_sw", "1",
                    "-pix_fmt", "yuv420p"]
        if self.encoder == "h264_qsv":
            return ["-c:v", "h264_qsv", "-global_quality", str(self.crf), "-pix_fmt", "nv12"]
        return ["-c:v", "libx264", "-preset", self.preset, "-crf", str(self.crf),
                "-pix_fmt", "yuv420p"]


@dataclass
class Segment:
    pieces: list                   # [(clip, in_s, out_s)]
    samples: list[Sample] = field(default_factory=list)
    label: str | None = None
    moment: dict | None = None     # the highlight moment, for the sidecar

    @property
    def duration(self) -> float:
        return sum(b - a for _, a, b in self.pieces)


_probe_cache: dict[str, object] = {}
_filters: set[str] | None = None


def has_filter(name: str) -> bool:
    """Whether this FFmpeg build has a filter (``ass`` needs libass)."""
    global _filters
    if _filters is None:
        try:
            out = subprocess.run([require("ffmpeg"), "-hide_banner", "-filters"],
                                 capture_output=True, text=True, errors="replace",
                                 timeout=30).stdout
            _filters = {ln.split()[1] for ln in out.splitlines() if len(ln.split()) > 2}
        except (OSError, FFmpegError, subprocess.SubprocessError):
            _filters = set()
    return name in _filters


def _probe(path) -> object:
    key = str(path)
    if key not in _probe_cache:
        _probe_cache[key] = probe(path)
    return _probe_cache[key]


def output_size(src_w: int, src_h: int, height: int | None) -> tuple[int, int]:
    """Even width/height keeping the aspect ratio; never upscale."""
    h = min(height or src_h, src_h)
    h -= h % 2
    w = int(round(src_w * h / src_h / 2)) * 2
    return w, h


ProgressFn = Callable[[float], None]   # seconds of output written in this segment


def _run(cmd: list[str], cwd: str | None, progress: ProgressFn | None) -> None:
    """Run ffmpeg with ``-progress pipe:1`` and report output seconds."""
    proc = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                            errors="replace")
    import threading
    err: list[str] = []
    t = threading.Thread(target=lambda: err.extend(proc.stderr), daemon=True)
    t.start()
    for line in proc.stdout:
        if progress and line.startswith("out_time_us="):
            try:
                progress(max(0, int(line.split("=", 1)[1])) / 1e6)
            except ValueError:
                pass
    proc.wait()
    t.join(timeout=5)
    if proc.returncode != 0:
        tail = "".join(err[-15:]).strip()
        raise FFmpegError(f"ffmpeg failed ({proc.returncode}): {tail}")


def build_command(seg: Segment, dest: Path, *, overlay: OverlayOptions, enc: EncodeOptions,
                  ass_name: str | None, fade: bool, still_at: float | None = None,
                  ffmpeg: str = "ffmpeg", frames: str | None = None
                  ) -> tuple[list[str], tuple[int, int]]:
    """The ffmpeg command for one encoded segment (run it from the folder that
    holds ``ass_name``; a relative name avoids filter-path escaping, which is
    painful with Windows drive letters). ``frames``: Pillow-drawn overlay PNGs
    (a pattern at ``overlay_image.FPS``, or one still image) instead of ASS."""
    from ..cameras import spherical
    first = _probe(seg.pieces[0][0].path).streams
    layouts = [spherical.layout(c.path) for c, _, _ in seg.pieces]
    if any(layouts):
        # 360 footage: reframe to a flat 16:9 view at the asked height.
        w, h = output_size(spherical.OUT_W, spherical.OUT_H, enc.height or spherical.OUT_H)
    else:
        w, h = output_size(first.width or 1920, first.height or 1080, enc.height)
    audio = still_at is None and all(_probe(c.path).streams.audio_codec for c, _, _ in seg.pieces)
    cmd = [ffmpeg, "-hide_banner", "-v", "error", "-nostdin", "-y"]
    for clip, a, b in seg.pieces:
        cmd += ["-ss", f"{a:.3f}", "-t", f"{b - a:.3f}", "-i", str(Path(clip.path).resolve())]
    n = len(seg.pieces)
    total = seg.duration
    extra = n
    if frames:
        from .overlay_image import FPS
        if still_at is None:
            cmd += ["-framerate", str(FPS), "-i", frames]
        else:
            cmd += ["-i", frames]
        ov_in, extra = extra, extra + 1
    silent_in = extra
    if still_at is None and not audio:
        # Some piece has no audio: a silent track, so every reel segment has one.
        cmd += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    chain = []
    vin = []
    for i, lay in enumerate(layouts):
        if lay is not None:
            chain.append(spherical.filter_graph(lay, enc.view, i, f"r{i}", w, h))
            vin.append(f"[r{i}]")
        else:
            vin.append(f"[{i}:v:0]")
    if n > 1:
        ins = "".join(vin[i] + (f"[{i}:a:0]" if audio else "") for i in range(n))
        chain.append(f"{ins}concat=n={n}:v=1:a={1 if audio else 0}[cv]" + ("[ca]" if audio else ""))
        v, a = "[cv]", "[ca]" if audio else None
    else:
        v, a = vin[0], "[0:a:0]" if audio else None
    vf = [f"scale={w}:{h}:flags=bicubic", "setsar=1"]
    if ass_name:
        vf.append(f"ass={ass_name}")
    elif frames:
        chain.append(f"{v}{','.join(vf)}[sv]")
        v, vf = "[ov]", []
        chain.append(f"[sv][{ov_in}:v:0]overlay=0:0:eof_action=repeat:format=auto[ov]")
    if fade and still_at is None and total > 3 * FADE_S:
        vf += [f"fade=t=in:st=0:d={FADE_S}", f"fade=t=out:st={total - FADE_S:.3f}:d={FADE_S}"]
    vf.append("format=yuv420p")
    chain.append(f"{v}{','.join(vf)}[vo]")
    if a:
        af = ["aresample=48000"]
        if fade and total > 3 * FADE_S:
            af += [f"afade=t=in:st=0:d={FADE_S}", f"afade=t=out:st={total - FADE_S:.3f}:d={FADE_S}"]
        chain.append(f"{a}{','.join(af)}[ao]")
    cmd += ["-filter_complex", ";".join(chain), "-map", "[vo]"]
    if still_at is not None:
        cmd += ["-ss", f"{max(0.0, min(still_at, total - 0.05)):.3f}", "-frames:v", "1",
                "-update", "1", str(dest)]
        return cmd, (w, h)
    if a:
        cmd += ["-map", "[ao]"]
    else:
        cmd += ["-map", f"{silent_in}:a:0"]
    cmd += enc.video_args(h) + AUDIO_ARGS + ["-t", f"{total:.3f}", "-movflags", "+faststart",
                                            "-progress", "pipe:1", "-nostats", str(dest)]
    return cmd, (w, h)


def render_segment(seg: Segment, dest: Path, *, overlay: OverlayOptions, enc: EncodeOptions,
                   fade: bool = False, still_at: float | None = None,
                   progress: ProgressFn | None = None) -> tuple[int, int]:
    """Write one segment to ``dest`` (an .mp4, or a .png still with ``still_at``)."""
    ffmpeg = require("ffmpeg")
    dest = Path(dest).resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    if enc.copy and still_at is None:
        if overlay.any:
            raise FFmpegError("stream copy can't burn in an overlay; use --overlay none")
        if not cutter.cut(seg.pieces, dest, ffmpeg=ffmpeg, view=enc.view):
            raise FFmpegError(f"ffmpeg could not cut {dest.name}")
        first = _probe(dest).streams  # 360 footage comes out as a flat view
        return first.width or 0, first.height or 0
    with tempfile.TemporaryDirectory(prefix="bdc-export-") as tmp:
        first = _probe(seg.pieces[0][0].path).streams
        w, h = output_size(first.width or 1920, first.height or 1080, enc.height)
        ass = frames = None
        if overlay.any:
            if pick_renderer(enc.renderer) == "libass":
                ass = "overlay.ass"
                write_ass(Path(tmp) / ass, seg.samples, seg.duration, w, h, overlay, seg.label,
                          fade=FADE_S if fade else 0.0)
            else:
                from .overlay_image import write_frames
                at = None if still_at is None else max(0.0, min(still_at, seg.duration - 0.05))
                frames = write_frames(tmp, seg.samples, seg.duration, w, h, overlay, seg.label,
                                      at=at)
        cmd, size = build_command(seg, dest, overlay=overlay, enc=enc, ass_name=ass, fade=fade,
                                  still_at=still_at, ffmpeg=ffmpeg, frames=frames)
        _run(cmd, tmp, progress)
    return size


def concat(parts: list[Path], dest: Path) -> None:
    """Join encoded segments losslessly (they share codec settings)."""
    dest = Path(dest).resolve()
    if len(parts) == 1:
        shutil.move(str(parts[0]), dest)
        return
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        for p in parts:
            f.write("file '" + str(Path(p).resolve()).replace("'", "'\\''") + "'\n")
        listfile = f.name
    try:
        _run([require("ffmpeg"), "-hide_banner", "-v", "error", "-nostdin", "-y", "-f", "concat",
              "-safe", "0", "-i", listfile, "-map", "0", "-c", "copy", "-movflags", "+faststart",
              str(dest)], None, None)
    finally:
        os.unlink(listfile)
