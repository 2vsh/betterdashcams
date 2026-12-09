"""Find and parse dashcam clips and photos on a card.

This module is shared by every feature (combine, transcribe, highlights), so
keep it free of feature-specific logic.

Card layout (checked on the user's card):

    DCIM/Movie/            normal loop recording
    DCIM/Movie/RO/         locked "event" clips, moved out of the loop folder
    DCIM/Movie/Parking/    parking-mode clips
    DCIM/Photo/            snapshots

File name: ``YYYY_MMDD_HHMMSS_NNNNNN[P]<cam>.<ext>``, for example
``2026_1204_165445_034264F.MP4``.

* The timestamp is the clip's START in the camera's local time.
* ``NNNNNN`` is a running sequence number shared by clips and photos.
* ``P`` marks parking-mode footage.
* ``<cam>`` is the camera. Only ``F`` (front) was seen on the card. ``R``
  (rear) and ``I`` (interior) are guesses for multi-channel models.

Other brands (BlackVue, Tesla, Garmin, Nextbase, 70mai, Thinkware, Insta360,
GoPro, any name with a date and time in it) are recognised by
``cameras.profiles``; the user's camera is the first profile tried, so its
files parse exactly as before.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

from .cameras.profiles import CAMERA_NAMES, PHOTO_EXTS, VIDEO_EXTS, file_time, parse as _parse_profile

# Nominal loop length. Used only when a clip's real duration is unknown.
DEFAULT_CLIP_SECONDS = 60.0

_UNKNOWN_TIME = datetime(1970, 1, 1)


@dataclass
class Clip:
    """One file from the card (a video clip or a photo)."""

    path: Path
    start: datetime
    seq: int
    camera: str  # "F", "R", "I" ... (see cameras.profiles.CAMERA_NAMES)
    parking: bool
    locked: bool  # stored in an RO (read-only / event) folder
    is_photo: bool
    duration: float | None = None  # seconds, filled in by probing
    brand: str = ""  # camera profile that recognised the name
    has_seq: bool = True  # seq is the camera's running number
    spherical: bool = False  # 360 footage (e.g. Insta360 .insv)
    time_from_file: bool = False  # no time in the name; taken from the file

    @property
    def end(self) -> datetime:
        secs = self.duration if self.duration is not None else DEFAULT_CLIP_SECONDS
        return self.start + timedelta(seconds=secs)

    @property
    def camera_name(self) -> str:
        return CAMERA_NAMES.get(self.camera, self.camera)

    @property
    def kind(self) -> str:
        if self.is_photo:
            return "photo"
        return "parking" if self.parking else "drive"

    @property
    def key(self) -> tuple:
        """Identity of the recording, the same for its copies in the loop and
        locked folders: the running number when the camera has one, else the
        start time."""
        if self.has_seq:
            return (self.seq, self.camera, self.is_photo)
        return (self.start, self.camera, self.is_photo)


def parse_name(path: str | os.PathLike, root: str | os.PathLike | None = None) -> Clip | None:
    """Parse one file path. Returns None if no camera profile recognises the
    name (see ``cameras.profiles``)."""
    p = Path(path)
    ext = p.suffix.lower()
    if p.name.startswith("."):
        return None  # hidden, e.g. macOS "._" AppleDouble junk
    if ext not in VIDEO_EXTS and ext not in PHOTO_EXTS:
        return None
    try:
        rel_parts = p.relative_to(root).parts if root else p.parts
    except ValueError:
        rel_parts = p.parts
    info = _parse_profile(p.name, list(rel_parts[:-1]))
    if info is None or info.brand == "skip":
        return None
    start, from_file = info.start, False
    if start is None:
        start, from_file = (file_time(p) or _UNKNOWN_TIME), True
    return Clip(
        path=p,
        start=start,
        seq=info.seq,
        camera=info.camera,
        parking=info.parking,
        locked=info.locked,
        is_photo=ext in PHOTO_EXTS,
        brand=info.brand,
        has_seq=info.has_seq,
        spherical=info.spherical,
        time_from_file=from_file,
    )


# A clock change (daylight saving time ending) moves the camera clock back an
# hour, so later clips can carry earlier times than the ones before them.
_MAX_CLOCK_STEP_BACK = timedelta(minutes=65)
_MAX_CLOCK_CHANGES = 2


def sort_recording_order(clips: Iterable[Clip]) -> list[Clip]:
    """Sort clips in the order they were recorded.

    Normally that is just time order. But when the clock goes back an hour the
    file names repeat that hour, and time order would interleave the two
    hours. The sequence number keeps counting through a clock change, so it is
    used when it only disagrees with the clock by a step back of about an hour
    (at most twice). Anything else, such as folders from two cards mixed
    together or the counter wrapping, falls back to time order.
    """
    clips = list(clips)
    by_time = sorted(clips, key=lambda c: (c.start, c.seq, c.camera))
    by_seq = sorted(clips, key=lambda c: (c.seq, c.start, c.camera))
    if by_seq == by_time:
        return by_time
    steps_back = 0
    for a, b in zip(by_seq, by_seq[1:]):
        if b.start < a.start:
            if a.start - b.start > _MAX_CLOCK_STEP_BACK:
                return by_time
            steps_back += 1
    if steps_back > _MAX_CLOCK_CHANGES:
        return by_time
    return by_seq


def find_dcim(root: str | os.PathLike) -> Path:
    """Accept a card root, its DCIM folder, or any folder inside it."""
    root = Path(root)
    if (root / "DCIM").is_dir():
        return root / "DCIM"
    return root


def scan_card(root: str | os.PathLike, *, photos: bool = False,
              progress: Callable[[int, str], None] | None = None,
              fallback: bool = True) -> list[Clip]:
    """Return every recognised clip under ``root`` in recording order
    (start time, see ``sort_recording_order`` for clock changes).

    Hidden files (including macOS ``._*`` AppleDouble files) are skipped. If
    the same clip (same sequence number and camera) appears twice, for example
    in both the loop folder and RO, one copy is kept and it is marked locked if
    either copy is locked (the loop folder is walked before RO, so "first
    found" alone would drop the lock).

    Cameras without a running number (BlackVue, Tesla ...) are matched by
    start time and camera instead of the sequence number.

    If no file has a name any camera profile knows and ``fallback`` is on,
    every video is used, timed by its modification time minus its duration.

    ``progress(files_seen, folder)`` is called after each folder is listed.
    """
    base = find_dcim(root)
    found: dict[tuple, Clip] = {}
    unnamed: list[Path] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        seen += len(filenames)
        if progress:
            progress(seen, dirpath)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            clip = parse_name(Path(dirpath) / name, base)
            if clip is None:
                if fallback and Path(name).suffix.lower() in VIDEO_EXTS:
                    unnamed.append(Path(dirpath) / name)
                continue
            if clip.is_photo and not photos:
                continue
            key = clip.key
            prev = found.get(key)
            if prev is None or (clip.locked and not prev.locked):
                found[key] = clip
    if not found and unnamed:
        # Nothing on the card has a name we know: some other camera. Use
        # every video with its time taken from the file.
        for p in unnamed:
            rel = p.relative_to(base).parts[:-1]
            from .cameras.profiles import _folder_flags
            locked, parking = _folder_flags([d.upper() for d in rel])
            c = Clip(p, file_time(p) or _UNKNOWN_TIME, 0, "F", parking, locked, False,
                     brand="Unknown camera", has_seq=False, time_from_file=True)
            found[(p,)] = c
    _insta360_times(found.values())
    return sort_recording_order(found.values())


def _insta360_times(clips: Iterable[Clip]) -> None:
    """Insta360 clips: the real length (an X5 clip can be 26 minutes, not the
    1 minute assumed for dashcams), and the real start of each later piece
    of a split recording (``chain_split_recordings``)."""
    insta = [c for c in clips if c.brand == "Insta360" and not c.is_photo]
    if not insta:
        return
    from .viewer.timeline import mp4_duration
    for c in insta:
        if c.duration is None:
            c.duration = mp4_duration(c.path)
    chain_split_recordings(insta)


def chain_split_recordings(clips: Iterable) -> int:
    """The X5 splits long recordings into ~8 GB files that all keep the
    recording's start time in their name (_002 and _003 both say 18:15:30);
    a piece starts where the one before it ends. Sets ``start`` of each later
    piece from the earlier one's ``duration``.

    Works on ``Clip`` and on ``library.LibClip`` (anything with path, start,
    seq, camera, duration); only Insta360 names are touched, and a start
    that is already chained stays as it is. Returns how many starts moved."""
    from .cameras.profiles import parse as parse_profile
    insta = []
    for c in clips:
        name = Path(c.path).name
        if getattr(c, "is_photo", False) or name[:4].upper() not in ("VID_", "PRO_"):
            continue  # cheap check first: a library can hold 100,000 dashcam clips
        info = parse_profile(name)
        if info is not None and info.brand == "Insta360" and info.start is not None:
            insta.append((info.start, c))
    insta.sort(key=lambda x: (x[1].camera, x[0], x[1].seq))
    prev = prev_name_start = None
    moved = 0
    for name_start, c in insta:
        if (prev is not None and prev.camera == c.camera and name_start == prev_name_start
                and c.seq == prev.seq + 1 and prev.duration):
            start = prev.start + timedelta(seconds=prev.duration)
            if start != c.start:
                c.start = start
                moved += 1
        prev, prev_name_start = c, name_start
    return moved


def filter_clips(
    clips: Iterable[Clip],
    *,
    kinds: Iterable[str] = ("drive",),
    cameras: Iterable[str] | None = None,
) -> list[Clip]:
    kinds = set(kinds)
    cams = {c.upper() for c in cameras} if cameras else None
    return [
        c for c in clips
        if c.kind in kinds and (cams is None or c.camera in cams)
    ]
