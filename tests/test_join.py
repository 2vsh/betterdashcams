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


def add_gps(path, speeds_knots, lat=4130.5, lon=8745.25):
    """Give a test clip a Novatek-style GPS track: a `gps ` atom in moov that
    points at one freeGPS block per second, stored in a trailing `free` box."""
    import struct
    data = bytearray(path.read_bytes())
    off = 0
    moov = None
    while off + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[off:off + 8])
        if kind == b"moov":
            moov = off
        off += size
    assert moov is not None and moov + struct.unpack(">I", data[moov:moov + 4])[0] == len(data)
    n = len(speeds_knots)
    gps_atom_len = 8 + 8 + 8 * n
    free_start = len(data) + gps_atom_len
    blocks = []
    for i, kn in enumerate(speeds_knots):
        b = bytearray(16384)
        b[0:4] = struct.pack(">I", 16384)
        b[4:12] = b"freeGPS "
        if kn is not None:
            b[16:40] = struct.pack("<6I", 16, 0, i, 26, 12, 4)  # 16:00:0i UTC
            b[40:43] = b"ANW"
            b[44:60] = struct.pack("<4f", lat, lon, kn, 90.0)
        blocks.append(bytes(b))
    entries = b"".join(struct.pack(">II", free_start + 8 + i * 16384, 16384) for i in range(n))
    gps_atom = struct.pack(">I4s", gps_atom_len, b"gps ") + b"\0" * 8 + entries
    moov_size = struct.unpack(">I", data[moov:moov + 4])[0] + gps_atom_len
    data[moov:moov + 4] = struct.pack(">I", moov_size)
    free = struct.pack(">I4s", 8 + 16384 * n, b"free") + b"".join(blocks)
    path.write_bytes(bytes(data) + gps_atom + free)


def test_combine_keeps_gps_after_the_card_is_gone(tmp_path):
    from betterdashcams.viewer.markers import load_trip_data
    from betterdashcams.viewer.timeline import from_combined

    card = tmp_path / "card"
    movie = card / "DCIM" / "Movie"
    a = movie / "2026_1204_100000_000001F.MP4"   # camera clock UTC-6: 16:00 UTC
    b = movie / "2026_1204_100002_000002F.MP4"
    make_clip(a)
    make_clip(b)
    add_gps(a, [20.0, 21.0])
    add_gps(b, [None, 22.0])
    out = tmp_path / "out"
    assert main(["combine", str(card), "-o", str(out), "--gap", "5"]) == 0

    video = out / "trip_2026-12-04_100000_F.mp4"
    meta = json.loads(video.with_suffix(".json").read_text())
    assert meta["utc_offset_hours"] == -6
    assert [len(c["gps"]["fixes"]) for c in meta["clips"]] == [2, 1]
    gpx = video.with_suffix(".gpx").read_text()
    assert gpx.count("<trkpt") == 3
    assert "<time>2026-12-04T16:00:00Z</time>" in gpx

    shutil.rmtree(card)  # the camera looped over the clips
    data = load_trip_data(from_combined(video))
    assert data.gps_clips == 2
    assert [round(f.t) for f in data.fixes] == [0, 1, 3]


def test_combine_skips_faststart_unless_asked(tmp_path):
    card = tmp_path / "card"
    make_clip(card / "DCIM" / "Movie" / "2026_1204_100000_000001F.MP4")
    out = tmp_path / "out"
    assert main(["combine", str(card), "-o", str(out)]) == 0

    def first_box(p):
        data = p.read_bytes()
        off, kinds = 0, []
        while off + 8 <= len(data):
            size = int.from_bytes(data[off:off + 4], "big")
            kinds.append(data[off + 4:off + 8])
            off += size or len(data)
        return kinds

    assert first_box(out / "trip_2026-12-04_100000_F.mp4").index(b"moov") > \
        first_box(out / "trip_2026-12-04_100000_F.mp4").index(b"mdat")
    assert main(["combine", str(card), "-o", str(out), "--overwrite", "--faststart"]) == 0
    kinds = first_box(out / "trip_2026-12-04_100000_F.mp4")
    assert kinds.index(b"moov") < kinds.index(b"mdat")


def test_trip_id_survives_the_card_looping(tmp_path, capsys):
    card = tmp_path / "card"
    movie = card / "DCIM" / "Movie"
    for name in ("2026_1204_090000_000001F.MP4",                       # trip 1
                 "2026_1204_100000_000002F.MP4", "2026_1204_100002_000003F.MP4"):  # trip 2
        make_clip(movie / name)
    args = ["combine", str(card), "-o", str(tmp_path / "out"), "--gap", "5", "--dry-run"]
    assert main(args + ["--trip", "2026-12-04_100000"]) == 0
    assert "Trip 2 2026-12-04 10:00" in capsys.readouterr().out

    # The camera overwrites trip 1: the row numbers shift, the ID does not.
    (movie / "2026_1204_090000_000001F.MP4").unlink()
    assert main(args + ["--trip", "2026-12-04_100000"]) == 0
    assert "Trip 1 2026-12-04 10:00" in capsys.readouterr().out
    assert main(args + ["--trip", "2026-12-04_090000"]) == 1  # gone, not some other trip
    # Any moment inside a trip finds it too.
    assert main(args + ["--trip", "2026-12-04T10:00:03"]) == 0
