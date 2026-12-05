"""Auto-import: verified copy into a library, dedup, RO moves, safe-to-wipe check."""

import json
import os
from pathlib import Path

import pytest

from betterdashcams.importer import core, volumes
from betterdashcams.importer import command


def make_card(root, extra=()):
    movie = root / "DCIM" / "Movie"
    (movie / "RO").mkdir(parents=True)
    (movie / "Parking").mkdir()
    (root / "DCIM" / "Photo").mkdir()
    files = {
        movie / "2026_1204_125413_034200F.MP4": b"a" * 1000,
        movie / "2026_1204_125513_034201F.MP4": b"b" * 1000,
        movie / "Parking" / "2026_1204_200000_034210PF.MP4": b"p" * 500,
        root / "DCIM" / "Photo" / "2026_1204_125520_034202F.JPG": b"j" * 100,
        movie / "._2026_1204_125413_034200F.MP4": b"junk",
    }
    for p, data in list(files.items()) + list(extra):
        p.write_bytes(data)
    return root


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime)
            for p in root.rglob("*") if p.is_file()}


def test_detects_card(tmp_path):
    card = make_card(tmp_path / "card")
    assert volumes.is_dashcam_card(card)
    assert not volumes.is_dashcam_card(tmp_path)
    other = tmp_path / "camera"
    (other / "DCIM" / "Movie").mkdir(parents=True)
    (other / "DCIM" / "Movie" / "IMG_0001.MP4").write_bytes(b"x")
    assert not volumes.is_dashcam_card(other)  # someone else's camera
    empty = tmp_path / "fresh"
    (empty / "DCIM" / "Movie").mkdir(parents=True)
    assert volumes.is_dashcam_card(empty)  # just formatted
    found = volumes.find_cards([card, tmp_path])
    assert [v.root for v in found] == [card]


def test_import_copies_verifies_and_never_touches_card(tmp_path):
    card = make_card(tmp_path / "card")
    before = snapshot(card)
    lib = core.Library(tmp_path / "lib")
    plan = core.plan_import(card, lib, reserve_gb=0)
    assert [i.action for i in plan.items] == ["new"] * 4
    res = core.run_import(plan, card_label="CARD", log=lambda s: None)
    assert res.ok and res.copied == 4 and res.new_photos == 1
    assert res.dates == ["2026-12-04"] and res.first_new == "2026-12-04T12:54:13"
    assert (lib.root / "DCIM/Movie/2026_1204_125413_034200F.MP4").read_bytes() == b"a" * 1000
    assert (lib.root / "DCIM/Movie/Parking/2026_1204_200000_034210PF.MP4").exists()
    assert not list(lib.root.rglob("*.part"))
    assert not list(lib.root.rglob("._*"))
    assert snapshot(card) == before
    assert len(lib.clips(photos=True)) == 4
    # Camera times are kept.
    src = card / "DCIM/Movie/2026_1204_125413_034200F.MP4"
    dst = lib.root / "DCIM/Movie/2026_1204_125413_034200F.MP4"
    assert int(src.stat().st_mtime) == int(dst.stat().st_mtime)

    # Second import: nothing new.
    res2 = core.run_import(core.plan_import(card, core.Library(lib.root), reserve_gb=0),
                           log=lambda s: None)
    assert res2.copied == 0 and res2.skipped == 4 and res2.new_videos == []
    hist = lib.history()
    assert [h["type"] for h in hist] == ["import", "import"]


def test_new_clips_and_camera_lock_move(tmp_path):
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    movie = card / "DCIM" / "Movie"
    # Camera locks a clip (moves it to RO) and records a new one.
    os.replace(movie / "2026_1204_125513_034201F.MP4", movie / "RO" / "2026_1204_125513_034201F.MP4")
    (movie / "2026_1205_080000_034300F.MP4").write_bytes(b"n" * 800)
    lib = core.Library(lib.root)
    plan = core.plan_import(card, lib, reserve_gb=0)
    acts = {i.clip.path.name: i.action for i in plan.items}
    assert acts["2026_1204_125513_034201F.MP4"] == "move"
    assert acts["2026_1205_080000_034300F.MP4"] == "new"
    res = core.run_import(plan, log=lambda s: None)
    assert res.moved == 1 and res.copied == 1 and res.dates == ["2026-12-05"]
    assert (lib.root / "DCIM/Movie/RO/2026_1204_125513_034201F.MP4").exists()
    assert not (lib.root / "DCIM/Movie/2026_1204_125513_034201F.MP4").exists()
    # The library reads like a card: the clip shows as locked.
    from betterdashcams.clips import scan_card
    locked = [c.path.name for c in scan_card(lib.root) if c.locked]
    assert locked == ["2026_1204_125513_034201F.MP4"]


def test_conflict_is_kept_aside_never_overwritten(tmp_path):
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    # A different card (counter reset) with a clip of the same name but other content.
    card2 = tmp_path / "card2"
    (card2 / "DCIM" / "Movie").mkdir(parents=True)
    (card2 / "DCIM/Movie/2026_1204_125413_034200F.MP4").write_bytes(b"Z" * 1234)
    lib = core.Library(lib.root)
    res = core.run_import(core.plan_import(card2, lib, reserve_gb=0), log=lambda s: None)
    assert len(res.conflicts) == 1 and res.copied == 0
    assert (lib.root / "DCIM/Movie/2026_1204_125413_034200F.MP4").read_bytes() == b"a" * 1000
    kept = list((lib.root / "Conflicts").rglob("*.MP4"))
    assert len(kept) == 1 and kept[0].read_bytes() == b"Z" * 1234
    # The check still finds both cards fully backed up.
    assert core.check_card(card2, lib, log=lambda s: None).safe
    assert core.check_card(card, lib, log=lambda s: None).safe


def test_adopts_hand_copied_files(tmp_path):
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    dst = lib.root / "DCIM/Movie/2026_1204_125413_034200F.MP4"
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"a" * 1000)
    res = core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    assert res.adopted == 1 and res.copied == 3


def test_refuses_when_disk_would_fill(tmp_path, monkeypatch):
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    monkeypatch.setattr(core.Library, "free_bytes", lambda self: 2000)
    plan = core.plan_import(card, lib, reserve_gb=0)
    assert not plan.fits
    with pytest.raises(core.ImportError_):
        core.run_import(plan, log=lambda s: None)
    assert not (lib.root / "DCIM").exists()
    assert lib.history()[-1]["status"] == "no space"


def test_failed_verify_leaves_no_file(tmp_path, monkeypatch):
    src = tmp_path / "src.MP4"
    src.write_bytes(b"x" * 100)
    monkeypatch.setattr(core, "hash_file", lambda p, progress=None: "bad")
    with pytest.raises(ValueError):
        core.copy_verified(src, tmp_path / "out" / "src.MP4")
    assert not list((tmp_path / "out").iterdir())


def test_check_card_reports_missing_and_damaged(tmp_path):
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    res = core.check_card(card, lib, log=lambda s: None)
    assert not res.safe and len(res.missing) == 4
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    lib = core.Library(lib.root)
    res = core.check_card(card, lib, log=lambda s: None)
    assert res.safe and res.verified == 4
    # Camera recorded more since the import: not safe.
    (card / "DCIM/Movie/2026_1205_090000_034400F.MP4").write_bytes(b"q")
    assert not core.check_card(card, lib, log=lambda s: None).safe
    (card / "DCIM/Movie/2026_1205_090000_034400F.MP4").unlink()
    # Library copy went bad: only --deep notices.
    (lib.root / "DCIM/Movie/2026_1204_125413_034200F.MP4").write_bytes(b"b" * 1000)
    assert core.check_card(card, lib, log=lambda s: None).safe
    deep = core.check_card(card, lib, deep=True, log=lambda s: None)
    assert not deep.safe and deep.mismatched == ["2026_1204_125413_034200F.MP4"]


def test_followup_commands(tmp_path):
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    res = core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    cmds = core.followup_commands(res, model="base")
    titles = [t for t, _ in cmds]
    assert titles == ["Combine 2026-12-04", "Transcribe new clips", "Highlights 2026-12-04"]
    assert cmds[0][1][:2] == ["combine", str(lib.root)] and "--update" in cmds[0][1]
    assert cmds[1][1][-4:] == ["--since", "2026-12-04T12:54:13", "--model", "base"]
    # The commands parse.
    from betterdashcams.cli import build_parser
    for _, args in cmds:
        build_parser().parse_args(args)
    assert core.followup_commands(res, combine=False, transcribe=False, highlights=False) == []


def test_cli_import_and_check(tmp_path, capsys):
    from betterdashcams.cli import main
    card = make_card(tmp_path / "card")
    lib = tmp_path / "lib"
    assert main(["import", str(card), "-l", str(lib), "--reserve-gb", "0", "-n"]) == 0
    assert not lib.exists()
    assert main(["import", str(card), "-l", str(lib), "--reserve-gb", "0", "--no-photos"]) == 0
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if l.startswith(command.RESULT_TAG))
    res = json.loads(line.split(" ", 1)[1])
    assert res["copied"] == 3 and res["status"] == "ok"
    assert "[3/3]" in out
    # Photo not imported yet -> not safe.
    assert main(["import-check", str(card), "-l", str(lib)]) == 0
    assert main(["import-check", str(card), "-l", str(lib), "--strict"]) == 1
    assert "NOT SAFE" in capsys.readouterr().out
    assert main(["import", str(card), "-l", str(lib), "--reserve-gb", "0"]) == 0
    assert main(["import-check", str(card), "-l", str(lib), "--strict"]) == 0
    assert "SAFE TO WIPE" in capsys.readouterr().out
    # Library on the card is refused.
    assert main(["import", str(card), "-l", str(card / "lib"), "--reserve-gb", "0"]) == 2


def test_combine_update_detects_grown_trip(tmp_path):
    from pathlib import Path

    from betterdashcams.clips import parse_name
    from betterdashcams.combine.join import _stale
    out = tmp_path / "trip.mp4"
    out.write_bytes(b"")
    clips = [parse_name(Path("/x/2026_1204_125413_034200F.MP4")),
             parse_name(Path("/x/2026_1204_125513_034201F.MP4"))]
    out.with_suffix(".json").write_text(json.dumps(
        {"clips": [{"file": "/card/DCIM/Movie/2026_1204_125413_034200F.MP4"}]}))
    assert _stale(out, clips)
    assert not _stale(out, clips[:1])


def test_library_store(tmp_path, monkeypatch):
    from datetime import datetime

    from betterdashcams.library import Library, clip_id, default_library, set_default_library
    card = make_card(tmp_path / "card")
    lib = core.Library(tmp_path / "lib")
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    lib = Library(lib.root)
    assert clip_id("/x/RO/2026_1204_125413_034200f.mp4") == "2026_1204_125413_034200F"
    drive = lib.clips(kind="drive")
    assert [c.id for c in drive] == ["2026_1204_125413_034200F", "2026_1204_125513_034201F"]
    assert [c.kind for c in lib.clips()] == ["drive", "drive", "parking"]
    assert len(lib.clips(photos=True)) == 4
    assert lib.clips(since=datetime(2026, 12, 4, 12, 55)) [0].id == "2026_1204_125513_034201F"
    c = drive[0]
    assert c.path.read_bytes() == b"a" * 1000 and c.gps_points == 0 and not c.has_gps
    assert c.as_clip().seq == 34200
    # GPS stored by another reader shows up in track().
    with lib.db() as con:
        con.execute("INSERT INTO gps VALUES (?,?,?,?,?,?,?)", (c.id, 1.0, None, 30.1, -97.7, 50.0, 90.0))
        con.execute("UPDATE clips SET gps_points=1 WHERE id=?", (c.id,))
    assert [(p.lat, p.lon) for p in lib.track()] == [(30.1, -97.7)]
    lib.put_result(c.id, "events", {"n": 2})
    assert lib.result(c.path.name, "events") == {"n": 2}
    assert lib.results("events") == {c.id: {"n": 2}}
    # Default library location, shared by CLI and GUI.
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "cfg"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    monkeypatch.delenv("BDC_LIBRARY", raising=False)
    assert default_library() is None
    set_default_library(lib.root)
    assert default_library() == lib.root
    monkeypatch.setenv("BDC_LIBRARY", "/elsewhere")
    assert default_library() == Path("/elsewhere")


def test_import_stores_gps(tmp_path):
    import datetime as dt
    import struct

    def _block(knots):
        b = bytearray(16384)
        b[0:12] = struct.pack(">I", 16384) + b"freeGPS "
        b[16:40] = struct.pack("<6I", 19, 45, 1, 26, 12, 4)
        b[40:43] = b"ANW"
        b[44:60] = struct.pack("<4f", 4130.5, 8745.25, knots, 90.0)
        return bytes(b)

    blocks = [_block(10.0 + i) for i in range(3)]
    header = b"\x00\x00\x00\x10ftypmp42\x00\x00\x00\x00"
    mdat = struct.pack(">I4s", 8 + sum(map(len, blocks)), b"mdat") + b"".join(blocks)
    entries = b"".join(struct.pack(">II", len(header) + 8 + i * 16384, 16384) for i in range(3))
    gps_atom = struct.pack(">I4s", 8 + 8 + len(entries), b"gps ") + b"\x00" * 8 + entries
    moov = struct.pack(">I4s", 8 + len(gps_atom), b"moov") + gps_atom
    card = tmp_path / "card"
    (card / "DCIM" / "Movie").mkdir(parents=True)
    # Blocks say 19:45:01 UTC; camera clock 13:45 -> UTC-6.
    (card / "DCIM/Movie/2026_1204_134500_000001F.MP4").write_bytes(header + mdat + moov)
    lib = core.Library(tmp_path / "lib")
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    c = lib.get("2026_1204_134500_000001F")
    assert c.gps_points == 3 and c.utc_offset_hours == -6
    pts = lib.gps(c.id)
    assert [round(p.speed_kmh / 1.852) for p in pts] == [10, 11, 12]
    assert abs(pts[0].lat - 41.508333) < 1e-4 and pts[0].t == 0.0
    assert len(lib.track(since=dt.datetime(2026, 12, 4))) == 3


def test_hung_volume_does_not_block_detection(tmp_path, monkeypatch):
    import threading
    card = make_card(tmp_path / "card")
    stuck = tmp_path / "dead-share"
    stuck.mkdir()
    release = threading.Event()
    real = volumes.is_dashcam_card

    def fake(root):
        if root == stuck:
            release.wait(10)
        return real(root)

    monkeypatch.setattr(volumes, "is_dashcam_card", fake)
    monkeypatch.setattr(volumes, "mounted_volumes", lambda: [])
    monkeypatch.setattr(volumes, "_CHECK_TIMEOUT", 0.3)
    assert [v.root for v in volumes.find_cards([stuck, card])] == [card]
    # Still hung: skipped outright next time.
    assert [v.root for v in volumes.find_cards([stuck, card])] == [card]
    release.set()
