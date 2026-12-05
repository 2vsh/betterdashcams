import json
import shutil
import subprocess

import pytest

from betterdashcams.cli import main

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def make_clip(path, seconds=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        "ffmpeg", "-v", "error", "-y",
        "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=30:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=16000:duration={seconds}",
        "-c:v", "libx264", "-g", "30", "-c:a", "aac", "-ac", "1", "-shortest", str(path),
    ], check=True)


def duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return float(out.stdout)


def test_combine_end_to_end(tmp_path):
    card = tmp_path / "card"
    movie = card / "DCIM" / "Movie"
    make_clip(movie / "2026_1204_100000_000001F.MP4")
    make_clip(movie / "RO" / "2026_1204_100002_000002F.MP4")
    make_clip(movie / "2026_1204_100004_000003F.MP4")
    (movie / "2026_1204_100006_000004F.MP4").write_bytes(b"\0" * 1024)  # broken clip
    out = tmp_path / "out"

    assert main(["combine", str(card), "-o", str(out), "--gap", "5"]) == 0
    videos = sorted(out.glob("*.mp4"))
    assert [v.name for v in videos] == ["trip_2026-12-04_100000_F.mp4"]
    assert abs(duration(videos[0]) - 6.0) < 0.2
    meta = json.loads(videos[0].with_suffix(".json").read_text())
    assert [c["offset"] for c in meta["clips"]] == pytest.approx([0, 2, 4], abs=0.1)
    assert meta["clips"][1]["locked"] is True
    assert len(meta["skipped"]) == 1


def test_refuses_output_on_card(tmp_path):
    card = tmp_path / "card"
    make_clip(card / "DCIM" / "Movie" / "2026_1204_100000_000001F.MP4")
    assert main(["combine", str(card), "-o", str(card / "out")]) == 2
