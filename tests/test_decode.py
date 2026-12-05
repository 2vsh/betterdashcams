"""Shared decode: each clip's audio is decoded once and reused by every feature."""
import shutil
import subprocess

import numpy as np
import pytest

from betterdashcams import decode
from betterdashcams.highlights.audio import loudness_db
from betterdashcams.transcribe.audio import AudioError, load_audio

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def _clip(path, audio=True, secs=4):
    cmd = ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
           f"testsrc=size=320x180:rate=10:d={secs}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:d={secs},volume=0.5",
                "-c:a", "aac", "-ac", "2"]
    cmd += ["-c:v", "libx264", "-g", "10", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(cmd, check=True)
    return path


def _direct_pcm(path):
    """What the features used to decode on their own."""
    return subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-vn",
                           "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                          capture_output=True, check=True).stdout


def _count_ffmpeg(monkeypatch):
    calls = []
    real = subprocess.run

    def run(cmd, *a, **kw):
        if "ffmpeg" in str(cmd[0]) and "ffprobe" not in str(cmd[0]):
            calls.append(cmd)
        return real(cmd, *a, **kw)
    monkeypatch.setattr(decode.subprocess, "run", run)
    return calls


@needs_ffmpeg
def test_audio_decoded_once_and_shared(tmp_path, monkeypatch):
    clip = _clip(tmp_path / "2026_1204_125413_034200F.MP4")
    calls = _count_ffmpeg(monkeypatch)
    levels = loudness_db(str(clip))
    samples = load_audio(str(clip))
    pcm, err = decode.audio(clip)
    assert len(calls) == 1 and err == ""
    assert pcm == _direct_pcm(clip)
    assert np.array_equal(samples, np.frombuffer(pcm, np.int16).astype(np.float32) / 32768.0)
    assert len(levels) == len(pcm) // 2 // 1600 and max(levels) > -40


@needs_ffmpeg
def test_frames_pass_fills_audio_cache(tmp_path, monkeypatch):
    clip = _clip(tmp_path / "2026_1204_125413_034200F.MP4")
    f = decode.frames(clip, 1.0)
    assert f.mode == "keyframes" and len(f.times) == 4
    calls = _count_ffmpeg(monkeypatch)
    pcm, _ = decode.audio(clip)
    assert calls == [] and pcm == _direct_pcm(clip)


@needs_ffmpeg
def test_no_audio_is_remembered(tmp_path, monkeypatch):
    clip = _clip(tmp_path / "2026_1204_125422_034201F.MP4", audio=False)
    assert decode.audio(clip) == (b"", "clip has no audio")
    calls = _count_ffmpeg(monkeypatch)
    assert loudness_db(str(clip)) == []
    with pytest.raises(AudioError):
        load_audio(str(clip))
    assert calls == []
    assert len(decode.frames(clip, 1.0).times) == 4


@needs_ffmpeg
def test_changed_file_is_decoded_again(tmp_path):
    clip = _clip(tmp_path / "2026_1204_125413_034200F.MP4", secs=2)
    first, _ = decode.audio(clip)
    _clip(clip, secs=4)
    second, _ = decode.audio(clip)
    assert len(second) > len(first)
    assert len(list(decode.cache_dir().glob("*.s16"))) == 1  # old version dropped


def test_trim_drops_oldest(tmp_path, monkeypatch):
    d = decode.cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    import os
    for i in range(3):
        f = d / f"C{i}.1.1.s16"
        f.write_bytes(b"\0" * 1024 * 1024)
        os.utime(f, (1000 + i, 1000 + i))
    decode.trim(limit_mb=2)
    assert sorted(p.name for p in d.glob("*.s16")) == ["C1.1.1.s16", "C2.1.1.s16"]
