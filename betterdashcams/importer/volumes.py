"""Find mounted dashcam cards on macOS, Windows and Linux.

A card is any mounted volume with a ``DCIM/Movie`` or ``DCIM/Photo`` folder
whose files are named the way the camera names them (see ``clips.py``).
Detection only lists folders; it never writes to a volume.
"""

from __future__ import annotations

import os
import string
import sys
from dataclasses import dataclass
from pathlib import Path

from ..clips import parse_name

CARD_FOLDERS = ("Movie", "Photo")


@dataclass(frozen=True)
class Volume:
    root: Path
    label: str  # volume name as the OS shows it
    serial: str = ""  # Windows volume serial; empty elsewhere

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


def is_dashcam_card(root: str | os.PathLike) -> bool:
    """True if ``root`` has DCIM/Movie or DCIM/Photo holding (or ready to
    hold) dashcam-named files. An empty Movie folder counts: a freshly
    formatted card is still the card."""
    root = Path(root)
    try:
        dcim = _child(root, "DCIM")
        if dcim is None:
            return False
        folders = [f for f in (_child(dcim, n) for n in CARD_FOLDERS) if f is not None]
        if not folders:
            return False
        any_file = False
        for folder in folders:
            for e in os.scandir(folder):
                if e.name.startswith(".") or not e.is_file():
                    continue
                any_file = True
                if parse_name(e.name) is not None:
                    return True
        # Folders exist but hold only unrecognised files: some other camera.
        return not any_file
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


def _linux_volumes() -> list[Volume]:
    seen: dict[str, Volume] = {}
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt = parts[1].replace("\\040", " ")
                if parts[2] in _LINUX_FS or mnt.startswith(("/media/", "/run/media/", "/mnt/")):
                    seen[mnt] = Volume(Path(mnt), Path(mnt).name)
    except OSError:
        pass
    # Also look one or two levels under the usual automount folders.
    user = os.environ.get("USER") or ""
    for base in ("/media", f"/media/{user}", f"/run/media/{user}", "/mnt"):
        try:
            for e in os.scandir(base):
                if e.is_dir() and e.path not in seen and not e.name.startswith("."):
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
    out, seen = [], set()
    for v in vols:
        key = os.path.normcase(str(v.root))
        if key in seen:
            continue
        seen.add(key)
        if is_dashcam_card(v.root):
            out.append(v)
    return out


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
