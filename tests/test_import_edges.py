"""Import and safe-to-wipe edge cases: the paths where a wrong answer loses
footage. Each test pins down that the card is never written to, nothing in
the library is overwritten, and "safe to wipe" is only said when every camera
file is really in the library byte for byte."""
import os
from pathlib import Path

import pytest

from betterdashcams.importer import core

MOVIE = "DCIM/Movie"
A = "2026_1204_125413_034200F.MP4"
B = "2026_1204_125513_034201F.MP4"
C = "2026_1204_125613_034202F.MP4"


def card_with(root, files):
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def quiet(_):
    pass


def do_import(card, lib_root, **kw):
    lib = core.Library(lib_root)
    return core.run_import(core.plan_import(card, lib, reserve_gb=0, **kw), log=quiet), lib


def test_hand_copied_file_with_other_bytes_becomes_a_conflict(tmp_path):
    """Same name and size in the library folder, different content: the library
    file stays, the card copy is kept aside, and the card is still backed up."""
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000})
    lib_root = tmp_path / "lib"
    hand = lib_root / MOVIE / A
    hand.parent.mkdir(parents=True)
    hand.write_bytes(b"X" * 1000)
    before = snapshot(card)
    res, lib = do_import(card, lib_root)
    assert res.adopted == 0 and len(res.conflicts) == 1
    assert hand.read_bytes() == b"X" * 1000
    kept = list((lib_root / "Conflicts").rglob(A))
    assert len(kept) == 1 and kept[0].read_bytes() == b"a" * 1000
    assert snapshot(card) == before
    assert core.check_card(card, core.Library(lib_root), log=quiet).safe


def test_locked_clip_with_other_bytes_is_not_moved(tmp_path):
    """Camera moved a clip to RO, but the RO file isn't the clip we have. The
    library copy must not be moved or replaced, and the card is not safe."""
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000})
    _, lib = do_import(card, tmp_path / "lib")
    (card / MOVIE / A).unlink()
    card_with(card, {f"{MOVIE}/RO/{A}": b"Q" * 1000})
    res, lib = do_import(card, lib.root)
    assert res.moved == 0 and len(res.errors) == 1 and "differs" in res.errors[0]
    assert res.status == "failed"
    assert (lib.root / MOVIE / A).read_bytes() == b"a" * 1000
    assert not (lib.root / MOVIE / "RO" / A).exists()
    chk = core.check_card(card, core.Library(lib.root), log=quiet)
    assert not chk.safe and chk.mismatched == [A]


def test_locked_clip_whose_library_copy_vanished_is_copied_again(tmp_path):
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000})
    _, lib = do_import(card, tmp_path / "lib")
    (card / MOVIE / "RO").mkdir()
    (card / MOVIE / A).rename(card / MOVIE / "RO" / A)
    # The library still knows the clip at its old place, but the file is gone.
    (lib.root / MOVIE / A).unlink()
    plan = core.plan_import(card, core.Library(lib.root), reserve_gb=0)
    assert [i.action for i in plan.items] == [core.MOVE]
    res = core.run_import(plan, log=quiet)
    assert res.moved == 1 and not res.errors
    assert (lib.root / MOVIE / "RO" / A).read_bytes() == b"a" * 1000
    assert core.check_card(card, core.Library(lib.root), log=quiet).safe


def test_library_drive_fills_up_mid_import(tmp_path, monkeypatch):
    """The plan fit, but the drive filled during the copy (another program wrote
    to it). Import stops cleanly: earlier copies are complete and recorded, no
    partial file is left, and the card isn't safe to wipe."""
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000,
                                         f"{MOVIE}/{B}": b"b" * 1000,
                                         f"{MOVIE}/{C}": b"c" * 1000})
    lib = core.Library(tmp_path / "lib")
    plan = core.plan_import(card, lib, reserve_gb=0)
    assert plan.fits
    calls = {"n": 0}

    def free(self):
        calls["n"] += 1
        return 10 ** 9 if calls["n"] <= 1 else 0

    monkeypatch.setattr(core.Library, "free_bytes", free)
    res = core.run_import(plan, log=quiet)
    assert res.copied == 1 and res.status == "partial"
    assert any("full" in e for e in res.errors)
    files = sorted(p.name for p in (lib.root / MOVIE).iterdir())
    assert files == [A]
    assert not list(lib.root.rglob("*.part"))
    monkeypatch.undo()
    chk = core.check_card(card, core.Library(lib.root), log=quiet)
    assert not chk.safe and sorted(chk.missing) == [B, C]
    # Running import again finishes the job.
    res, lib = do_import(card, lib.root)
    assert res.copied == 2 and res.skipped == 1
    assert core.check_card(card, core.Library(lib.root), log=quiet).safe


def test_file_still_growing_while_copied(tmp_path, monkeypatch):
    """The camera is still writing a clip (card read in the car): the copy is
    refused rather than recorded short, and no partial file is left."""
    src = tmp_path / A
    src.write_bytes(b"a" * 1000)
    real_fsync = os.fsync

    def fsync_then_grow(fd):
        real_fsync(fd)
        with open(src, "ab") as f:
            f.write(b"late bytes")

    monkeypatch.setattr(core.os, "fsync", fsync_then_grow)
    dst = tmp_path / "lib" / A
    with pytest.raises(ValueError, match="size changed"):
        core.copy_verified(src, dst)
    assert not list((tmp_path / "lib").iterdir())


def test_unreadable_card_file_does_not_stop_the_rest(tmp_path, monkeypatch):
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000,
                                         f"{MOVIE}/{B}": b"b" * 1000})
    real = core.copy_verified

    def flaky(src, dst, progress=None):
        if src.name == A:
            raise OSError(5, "Input/output error")
        return real(src, dst, progress)

    monkeypatch.setattr(core, "copy_verified", flaky)
    res, lib = do_import(card, tmp_path / "lib")
    assert res.copied == 1 and res.status == "partial"
    assert len(res.errors) == 1 and A in res.errors[0]
    monkeypatch.undo()
    chk = core.check_card(card, core.Library(lib.root), log=quiet)
    assert not chk.safe and chk.missing == [A]


def test_safe_to_wipe_lists_other_files_on_the_card(tmp_path):
    """Files that aren't camera clips aren't imported; the check must name
    them so a wipe doesn't silently delete them."""
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000,
                                         f"{MOVIE}/notes.txt": b"hi",
                                         f"{MOVIE}/IMG_0001.MP4": b"x",
                                         f"{MOVIE}/._{A}": b"junk"})
    _, lib = do_import(card, tmp_path / "lib")
    chk = core.check_card(card, core.Library(lib.root), log=quiet)
    assert chk.safe and chk.verified == 1
    assert sorted(Path(u).name for u in chk.unknown) == ["IMG_0001.MP4", "notes.txt"]


def test_card_clip_rerecorded_under_same_name(tmp_path):
    """Same name and size, different bytes on the card than in the library
    (e.g. a second card whose counter restarted, or a bad card read): the check
    says DIFFERENT, never safe."""
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000})
    _, lib = do_import(card, tmp_path / "lib")
    (card / MOVIE / A).write_bytes(b"z" * 1000)
    chk = core.check_card(card, core.Library(lib.root), log=quiet)
    assert not chk.safe and chk.mismatched == [A]


def test_empty_card_is_never_safe(tmp_path):
    card = tmp_path / "card"
    (card / MOVIE).mkdir(parents=True)
    chk = core.check_card(card, core.Library(tmp_path / "lib"), log=quiet)
    assert chk.files == 0 and not chk.safe


def test_summary_mentions_everything():
    r = core.Result(id="x", card="c", card_label="", library="l", started="s",
                    copied=2, copied_bytes=2 * 1024 ** 3, skipped=3, moved=1, adopted=1,
                    conflicts=["a"], errors=["b"])
    text = core.summarize(r)
    for part in ("2 copied (2.0 GB)", "3 already", "1 moved", "1 matched", "1 name conflicts",
                 "1 errors"):
        assert part in text


def test_reimporting_a_conflict_does_not_pile_up_copies(tmp_path):
    """Auto-import runs on every card insert: a name conflict must be kept
    aside once, not once per import."""
    card = card_with(tmp_path / "card", {f"{MOVIE}/{A}": b"a" * 1000})
    _, lib = do_import(card, tmp_path / "lib")
    card2 = card_with(tmp_path / "card2", {f"{MOVIE}/{A}": b"Z" * 1234})
    first, lib = do_import(card2, lib.root)
    assert len(first.conflicts) == 1
    for _ in range(2):
        res, lib = do_import(card2, lib.root)
    assert res.conflicts == [] and res.skipped == 1
    assert len(list((lib.root / "Conflicts").rglob(A))) == 1
    assert core.check_card(card2, core.Library(lib.root), log=quiet).safe
