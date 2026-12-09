"""Find mounted dashcam cards on macOS, Windows and Linux.

A card is any mounted volume holding files named the way a dashcam names
them (any brand in ``cameras.profiles``: DCIM/Movie, BlackVue/Record,
TeslaCam, Garmin DCIM/105UNSVD, Insta360 DCIM/Camera01 ...).
Detection only lists folders; it never writes to a volume.
"""

from __future__ import annotations

import os
import string
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path


CARD_FOLDERS = ("Movie", "Photo")


@dataclass(frozen=True)
class Volume:
    root: Path
    label: str  # volume name as the OS shows it
    serial: str = ""  # Windows volume serial; empty elsewhere
    # Camera brand found on it (``cameras.profiles``); "" if not checked or freshly formatted.
    brand: str = field(default="", compare=False)

    @property
    def card_id(self) -> str:
        return self.serial or self.label or str(self.root)


def _child(parent: Path, name: str) -> Path | None:
    """``parent/name`` matched without regard to case (FAT on Linux can mount
    case-sensitive)."""
    p = parent / name
    if p.is_dir():
        return p
    try:
        for e in os.scandir(parent):
            if e.name.lower() == name.lower() and e.is_dir():
                return Path(e.path)
    except OSError:
        pass
    return None


def _globbed(root: Path, pattern: tuple[str, ...]) -> list[Path]:
    """Folders under ``root`` matching ``pattern`` ("*" = any non-hidden
    folder), case-insensitive."""
    level = [root]
    for part in pattern:
        nxt = []
        for d in level:
            if part == "*":
                try:
                    nxt += [Path(e.path) for e in os.scandir(d)
                            if e.is_dir() and not e.name.startswith(".")]
                except OSError:
                    pass
            elif (c := _child(d, part)) is not None:
                nxt.append(c)
        level = nxt[:64]
    return level


# Folders only dashcams use: a file with just a date and time in its name
# counts as dashcam footage there (phones keep theirs in DCIM/Camera, 100APPLE ...).
DASHCAM_DIRS = {"MOVIE", "VIDEO", "RECORD", "NORMAL", "EVENT", "PARKING", "RO", "EMR",
                "FRONT", "REAR", "BACK", "INSIDE", "INTERIOR", "LOCKED", "PROTECTED",
                "CONT_REC", "EVT_REC", "PARKING_REC", "MANUAL_REC", "SOS_REC"}


def card_brand(root: str | os.PathLike, max_files: int = 200) -> str | None:
    """Camera brand whose files are on this card (``cameras.profiles``), or
    None. Only lists the folders cameras use (``profiles.CARD_FOLDERS``).
    Files with only a date in the name count ("Generic") when they sit in a
    folder only dashcams use (``DASHCAM_DIRS``)."""
    from ..cameras.profiles import CARD_FOLDERS, VIDEO_EXTS, detecting_profile, parse
    root = Path(root)
    seen: set[Path] = set()
    for pattern in CARD_FOLDERS:
        for folder in _globbed(root, pattern):
            if folder in seen:
                continue
            seen.add(folder)
            try:
                for n, e in enumerate(os.scandir(folder)):
                    if n >= max_files:
                        break
                    if e.name.startswith(".") or not e.is_file():
                        continue
                    brand = detecting_profile(e.name)
                    if brand:
                        return brand
                    if (folder.name.upper() in DASHCAM_DIRS
                            and Path(e.name).suffix.lower() in VIDEO_EXTS
                            and (info := parse(e.name)) is not None and info.brand == "Generic"):
                        return "Generic"
            except OSError:
                continue
    return None


def is_dashcam_card(root: str | os.PathLike) -> bool:
    """True if ``root`` holds files named the way a known dashcam names them
    (any brand in ``cameras.profiles``), or is the user's camera freshly
    formatted: DCIM/Movie or DCIM/Photo with nothing in them. Files with only
    a date in the name count only in dashcam folders (not phones)."""
    root = Path(root)
    try:
        if card_brand(root):
            return True
        dcim = _child(root, "DCIM")
        if dcim is None:
            return False
        folders = [f for f in (_child(dcim, n) for n in CARD_FOLDERS) if f is not None]
        if not folders:
            return False
        for folder in folders:
            for e in os.scandir(folder):
                if not e.name.startswith(".") and e.is_file():
                    return False  # files, but not a camera we know
        return True
    except OSError:
        return False


# ------------------------------------------------------------------ mounts
def _mac_volumes() -> list[Volume]:
    vols = []
    base = Path("/Volumes")
    try:
        entries = list(os.scandir(base))
    except OSError:
        return vols
    for e in entries:
        # The boot disk shows up as a symlink to /.
        if e.is_symlink() or e.name.startswith("."):
            continue
        if e.is_dir():
            vols.append(Volume(Path(e.path), e.name))
    return vols


_LINUX_FS = {"vfat", "exfat", "msdos", "fat", "ntfs", "ntfs3", "fuseblk", "fuse.exfat"}
# Network and virtual file systems: never a card, and a dead server can hang a stat().
_SKIP_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "9p", "virtiofs", "fuse.sshfs", "sshfs",
            "fuse.rclone", "fuse.gcsfuse", "fuse.s3fs", "afs", "ceph", "glusterfs", "proc",
            "sysfs", "tmpfs", "overlay", "squashfs", "devtmpfs", "cgroup2", "autofs", "nsfs"}


def _linux_volumes() -> list[Volume]:
    seen: dict[str, Volume] = {}
    skip: set[str] = set()
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt = parts[1].replace("\\040", " ")
                if parts[2] in _SKIP_FS or parts[2].startswith("fuse.") and parts[2] not in _LINUX_FS:
                    skip.add(mnt)
                    continue
                if parts[2] in _LINUX_FS or mnt.startswith(("/media/", "/run/media/", "/mnt/")):
                    seen[mnt] = Volume(Path(mnt), Path(mnt).name)
    except OSError:
        pass
    # Also look one or two levels under the usual automount folders.
    user = os.environ.get("USER") or ""
    for base in ("/media", f"/media/{user}", f"/run/media/{user}", "/mnt"):
        try:
            for e in os.scandir(base):
                # No symlinks: following one can hang on a dead network mount.
                if (e.path not in seen and e.path not in skip and not e.name.startswith(".")
                        and e.is_dir(follow_symlinks=False)):
                    seen[e.path] = Volume(Path(e.path), e.name)
        except OSError:
            continue
    return list(seen.values())


def _windows_volumes() -> list[Volume]:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.windll.kernel32
    # No "There is no disk in the drive" popups for empty card readers.
    old = k32.SetErrorMode(0x0001 | 0x8000)  # SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX
    vols = []
    try:
        mask = k32.GetLogicalDrives()
        for i, letter in enumerate(string.ascii_uppercase):
            if not mask & (1 << i) or letter in "AB":
                continue
            root = f"{letter}:\\"
            kind = k32.GetDriveTypeW(root)
            # 2 removable (SD readers), 3 fixed (some USB adapters). Skip the system drive.
            if kind not in (2, 3):
                continue
            if os.environ.get("SystemDrive", "C:").upper().startswith(letter):
                continue
            name = ctypes.create_unicode_buffer(261)
            serial = wintypes.DWORD()
            ok = k32.GetVolumeInformationW(root, name, 261, ctypes.byref(serial),
                                           None, None, None, 0)
            if not ok:
                continue  # empty reader
            vols.append(Volume(Path(root), name.value or f"{letter}:", f"{serial.value:08X}"))
    finally:
        k32.SetErrorMode(old)
    return vols


def mounted_volumes() -> list[Volume]:
    if sys.platform == "darwin":
        return _mac_volumes()
    if sys.platform == "win32":
        return _windows_volumes()
    return _linux_volumes()


def find_cards(extra_roots: list[str | os.PathLike] | None = None) -> list[Volume]:
    """Every mounted volume that looks like a dashcam card. ``extra_roots``
    (e.g. a folder the user picked) are checked too, so the GUI and tests can
    point at any folder."""
    vols = mounted_volumes()
    for r in extra_roots or []:
        vols.append(Volume(Path(r), Path(r).name or str(r)))
    uniq, seen = [], set()
    for v in vols:
        key = os.path.normcase(str(v.root))
        if key not in seen and key not in _hung:
            seen.add(key)
            uniq.append(v)
    brands: list[str] = [""] * len(uniq)
    ok = check_cards(uniq, brands)
    return [replace(v, brand=b) for v, good, b in zip(uniq, ok, brands) if good]


# Volumes whose last check never returned (a dead network share, a failing
# card). Skipped until that check finishes, so one bad volume can't stall
# detection of the others.
_hung: set[str] = set()
_CHECK_TIMEOUT = 3.0


def check_cards(vols: list[Volume], brands: list[str] | None = None) -> list[bool]:
    """``is_dashcam_card`` for each volume, at most ``_CHECK_TIMEOUT`` s in all;
    one that doesn't answer in time counts as no card (and is skipped while
    its check is still stuck). ``brands`` (same length as ``vols``) gets the
    camera brand of each card found."""
    skip = {i for i, v in enumerate(vols) if os.path.normcase(str(v.root)) in _hung}
    results: list[bool | None] = [None] * len(vols)

    def check(i: int, v: Volume, key: str) -> None:
        try:
            ok = is_dashcam_card(v.root)
            if ok and brands is not None:
                brands[i] = card_brand(v.root) or ""
            results[i] = ok
        finally:
            _hung.discard(key)

    threads = []
    for i, v in enumerate(vols):
        if i in skip:  # its last check is still stuck: don't start another
            continue
        key = os.path.normcase(str(v.root))
        _hung.add(key)
        t = threading.Thread(target=check, args=(i, v, key), daemon=True)
        t.start()
        threads.append(t)
    deadline = time.monotonic() + _CHECK_TIMEOUT
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    return [bool(r) for r in results]


# ------------------------------------------------------------------ one detector
@dataclass
class Detection:
    """One look for cards, shared by every page (``detect``)."""
    cards: list[Volume]          # mounted volumes holding dashcam footage
    current: str = ""            # the card/folder the app had picked when it looked
    current_exists: bool = False  # that folder is there
    current_is_card: bool = False  # ... and holds dashcam footage


def within(path: str | os.PathLike, root: str | os.PathLike) -> bool:
    """``path`` is ``root`` or inside it. String compare only: no disk access."""
    p = os.path.normcase(os.path.abspath(str(path)))
    r = os.path.normcase(os.path.abspath(str(root)))
    return p == r or p.startswith(r.rstrip("\\/") + os.sep)


def _timed(fn, default, timeout: float):
    """``fn()`` on a daemon thread; ``default`` if it doesn't answer in time
    (a pulled card or dead mount can block a stat for minutes)."""
    out = [default]

    def run():
        try:
            out[0] = fn()
        except OSError:
            pass
    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return out[0]


def detect(current: str = "") -> Detection:
    """Every mounted dashcam card, and whether ``current`` (the folder the app
    shows now) is still there. The single detector behind the card bar and
    the Import page. Never writes; each check is time-limited."""
    cards = find_cards()
    det = Detection(cards, current)
    if not current:
        return det
    if any(within(current, c.root) for c in cards):
        det.current_exists = det.current_is_card = True
        return det
    det.current_exists, det.current_is_card = _timed(
        lambda: (Path(current).is_dir(), is_dashcam_card(current)), (False, False),
        _CHECK_TIMEOUT)
    return det


def choose_card(det: Detection, arrived: list[Volume], *, force: bool = False) -> Volume | None:
    """Which detected card the app should switch to, or None to keep ``det.current``.

    * The current folder is on a card that is still plugged in: keep it.
    * A card was just plugged in (``arrived``): show it.
    * Nothing picked, or the picked folder is gone (card pulled, other drive
      letter): show the first card found.
    * ``force`` (the user pressed Detect): show a card if any is plugged in.
    """
    if not det.cards:
        return None
    if det.current and any(within(det.current, c.root) for c in det.cards):
        return None
    if arrived:
        return arrived[0]
    if not det.current or not det.current_exists or force:
        return det.cards[0]
    return None


def volume_for(path: str | os.PathLike) -> Volume:
    """Best-effort Volume (label, serial) for a card path the user typed."""
    p = Path(path)
    for v in mounted_volumes():
        try:
            p.resolve().relative_to(v.root.resolve())
            return v
        except (ValueError, OSError):
            continue
    return Volume(p, p.name or str(p))
