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
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Iterable

VIDEO_EXTS = {".mp4", ".mov", ".ts", ".avi"}
PHOTO_EXTS = {".jpg", ".jpeg"}

CAMERA_NAMES = {"F": "front", "R": "rear", "I": "interior"}

# Nominal loop length. Used only when a clip's real duration is unknown.
DEFAULT_CLIP_SECONDS = 60.0

_NAME_RE = re.compile(
    r"^(?P<date>\d{4}_\d{4})_(?P<time>\d{6})_(?P<seq>\d{1,8})"
    r"(?P<parking>P?)(?P<cam>[FRI])\.(?P<ext>[A-Za-z0-9]+)$",
    re.IGNORECASE,
)


@dataclass
class Clip:
    """One file from the card (a video clip or a photo)."""

    path: Path
    start: datetime
    seq: int
    camera: str  # "F", "R" or "I"
    parking: bool
    locked: bool  # stored in an RO (read-only / event) folder
    is_photo: bool
    duration: float | None = None  # seconds, filled in by probing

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


def parse_name(path: str | os.PathLike, root: str | os.PathLike | None = None) -> Clip | None:
    """Parse one file path. Returns None if the name doesn't match."""
    p = Path(path)
    m = _NAME_RE.match(p.name)
    if not m:
        return None
    ext = "." + m["ext"].lower()
    if ext not in VIDEO_EXTS and ext not in PHOTO_EXTS:
        return None
    try:
        start = datetime.strptime(f"{m['date']}_{m['time']}", "%Y_%m%d_%H%M%S")
    except ValueError:
        return None
    rel_parts = p.relative_to(root).parts if root else p.parts
    locked = any(part.upper() in {"RO", "EVENT", "EMR", "LOCK"} for part in rel_parts[:-1])
    return Clip(
        path=p,
        start=start,
        seq=int(m["seq"]),
        camera=m["cam"].upper(),
        parking=bool(m["parking"]),
        locked=locked,
        is_photo=ext in PHOTO_EXTS,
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
              progress: Callable[[int, str], None] | None = None) -> list[Clip]:
    """Return every recognised clip under ``root`` in recording order
    (start time, see ``sort_recording_order`` for clock changes).

    Hidden files (including macOS ``._*`` AppleDouble files) are skipped. If
    the same clip (same sequence number and camera) appears twice, for example
    in both the loop folder and RO, one copy is kept and it is marked locked if
    either copy is locked (the loop folder is walked before RO, so "first
    found" alone would drop the lock).

    ``progress(files_seen, folder)`` is called after each folder is listed.
    """
    base = find_dcim(root)
    found: dict[tuple[int, str, bool], Clip] = {}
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
            if clip is None or (clip.is_photo and not photos):
                continue
            key = (clip.seq, clip.camera, clip.is_photo)
            prev = found.get(key)
            if prev is None or (clip.locked and not prev.locked):
                found[key] = clip
    return sort_recording_order(found.values())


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
