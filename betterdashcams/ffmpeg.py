"""Thin wrappers around the ffmpeg and ffprobe command line tools."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class FFmpegError(RuntimeError):
    pass


# ffprobe reads only a file's header, normally in well under a second. A card
# that is failing or a network share that went away can make it block forever,
# which would freeze a job (or a GUI worker) with no way to tell why.
PROBE_TIMEOUT_S = 60


def require(tool: str = "ffmpeg") -> str:
    exe = shutil.which(tool)
    if not exe:
        raise FFmpegError(
            f"{tool} was not found on PATH. Install FFmpeg (macOS: `brew install ffmpeg`, "
            "Windows: `winget install Gyan.FFmpeg`), or use the packaged app, which includes it."
        )
    return exe


@dataclass(frozen=True)
class StreamInfo:
    """What has to match between clips for a lossless join."""

    video_codec: str | None
    width: int | None
    height: int | None
    fps: str | None
    pix_fmt: str | None
    audio_codec: str | None
    sample_rate: str | None
    channels: int | None


@dataclass
class Probe:
    duration: float
    streams: StreamInfo


def probe(path: str | Path) -> Probe:
    """Read duration and stream parameters of a media file."""
    cmd = [
        require("ffprobe"), "-v", "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,pix_fmt,sample_rate,channels",
        "-of", "json", str(path),
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=PROBE_TIMEOUT_S,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise FFmpegError(f"ffprobe got no answer from {path} in {PROBE_TIMEOUT_S} s "
                          "(card or drive not responding?)")
    if res.returncode != 0:
        raise FFmpegError(f"ffprobe failed on {path}: {res.stderr.strip()}")
    data = json.loads(res.stdout or "{}")
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    try:
        duration = float(data.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        raise FFmpegError(f"no duration for {path} (file may be truncated)")
    if not v:
        raise FFmpegError(f"no video stream in {path}")
    return Probe(
        duration=duration,
        streams=StreamInfo(
            video_codec=v.get("codec_name"),
            width=v.get("width"),
            height=v.get("height"),
            fps=v.get("r_frame_rate"),
            pix_fmt=v.get("pix_fmt"),
            audio_codec=a.get("codec_name"),
            sample_rate=a.get("sample_rate"),
            channels=a.get("channels"),
        ),
    )
