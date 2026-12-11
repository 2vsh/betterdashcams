"""File names and card folders of dashcam brands.

Each ``Profile`` turns a file name (plus the folders it sits in) into a
``NameInfo``: when the clip starts (camera local time), which camera, whether
it is locked/event or parking footage, and a running number if the camera has
one. ``parse`` tries the profiles in order; the first match wins.

Sources, checked Dec 2026 (see ``docs/cameras.md``):

* Novatek-based (Viofo, Vantrue, Rexing, Redtiger, many others):
  ``YYYY_MMDD_HHMMSS_NNNNNN[P]F.MP4`` in ``DCIM/Movie`` (+ ``RO``,
  ``Parking``). Verified on the user's Viofo card. Older/other firmware drops
  the running number or the camera letter: ``2023_0115_143022_001.MOV``,
  ``2023_0115_143022_F.MP4``.
* BlackVue: ``YYYYMMDD_HHMMSS_<type><dir>[S|L].mp4`` in ``BlackVue/Record``
  (BlackVue support "Video File Naming"). type N normal, P parking, M manual,
  E/I impact, others are fleet/ADAS events. dir F front, R rear, I IR, O option.
  S = low-res copy, L = live-upload copy (skipped: duplicates).
* Tesla: ``TeslaCam/{RecentClips,SavedClips,SentryClips}/[<event dir>/]``
  ``YYYY-MM-DD_HH-MM-SS-<camera>.mp4``.
* Nextbase (Series 2): ``YYMMDD_HHMMSS_NNN_<F|R><H|L>.MP4`` (Nextbase
  support "File Names"); ``Protected`` folder = locked. L = low quality copy
  (skipped).
* Garmin: ``DCIM/1xxXXXXX/GRMNnnnn.MP4``, folders 100EVENT, 102SAVED,
  103PARKM, 104TLPSE, 105UNSVD (Garmin manual). No time in the name.
* GoPro: ``DCIM/100GOPRO/GXccnnnn.MP4`` / ``GHccnnnn`` / ``GOPRnnnn``. No time
  in the name.
* 70mai and Thinkware: names from community reports, not verified on a card:
  ``NO20230115-143022-000123F.mp4`` (NO normal, EV event, PA parking) and
  ``REC_2023_01_15_14_30_22_F.MP4`` (REC/EVT/MAN/PAR/MOT/SOS prefixes).
* Insta360: ``DCIM/Camera01/VID_YYYYMMDD_HHMMSS_00_NNN.insv`` (360, lens
  ``00``/``10``), ``.mp4`` on flat models, ``LRV_`` low-res proxies skipped
  (community reports + ExifTool's Insta360 notes).
* Anything else with a date and time in its name (``20230115_143022``,
  ``2023-01-15_14-30-22``, ``2023_0115_143022`` ...) is read by the generic
  profile, and folder names decide locked/parking.

Clips with no time in the name take it from the file: modification time (the
camera's clock when it closed the file) minus the MP4 duration.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

VIDEO_EXTS = {".mp4", ".mov", ".ts", ".avi", ".mkv", ".insv"}
PHOTO_EXTS = {".jpg", ".jpeg", ".insp"}
# Per-clip GPS / sensor files some cameras write next to the video.
SIDECAR_EXTS = (".gps", ".nmea", ".gpx", ".3gf")

CAMERA_NAMES = {
    "F": "front", "R": "rear", "I": "interior", "O": "option",
    "LR": "left repeater", "RR": "right repeater",
    "LP": "left pillar", "RP": "right pillar",
}

# Folder names (any level, upper-cased) that mean "locked / event / protected".
LOCKED_DIRS = {"RO", "EVENT", "EVENTS", "EMR", "LOCK", "LOCKED", "PROTECTED", "EVT_REC",
               "MANUAL", "MANUAL_REC", "SOS_REC", "SAVEDCLIPS", "SENTRYCLIPS",
               "100EVENT", "102SAVED", "EMERGENCY", "EMER", "URGENT"}
PARKING_DIRS = {"PARKING", "PARK", "PARKING_REC", "MOTION_TIMELAPSE_REC", "103PARKM",
                "SENTRYCLIPS", "PARKINGEVENT"}


@dataclass
class NameInfo:
    start: datetime | None       # None: take it from the file (see ``file_time``)
    seq: int = 0                 # running number; 0 if the camera has none
    camera: str = "F"
    parking: bool = False
    locked: bool = False
    brand: str = ""
    has_seq: bool = False        # seq is a real running number (dedupe key)
    spherical: bool = False      # 360 footage (dual fisheye, e.g. Insta360 .insv)


@dataclass
class Profile:
    name: str                    # brand shown to the user
    parse: Callable[[str, list[str]], NameInfo | None]  # (file name, upper-cased dirs)
    detect: bool = True          # a card holding these files counts as a dashcam card


def _dt(*parts: str | int) -> datetime | None:
    try:
        vals = [int(p) for p in parts]
        if vals[0] < 100:
            vals[0] += 2000
        d = datetime(*vals)
    except (ValueError, TypeError):
        return None
    return d if 2000 <= d.year <= 2099 else None


def _folder_flags(dirs: list[str]) -> tuple[bool, bool]:
    return any(d in LOCKED_DIRS for d in dirs), any(d in PARKING_DIRS for d in dirs)


# ------------------------------------------------------------------ Novatek / Viofo
_NOVATEK = re.compile(
    r"^(?P<date>\d{4}_\d{4})_(?P<time>\d{6})_(?P<seq>\d{1,8})"
    r"(?P<parking>P?)(?P<cam>[FRI])\.[A-Za-z0-9]+$", re.I)
# Same family, other firmware: running number and/or camera letter missing.
_NOVATEK_LOOSE = re.compile(
    r"^(?P<date>\d{4}_\d{4})_(?P<time>\d{6})(?:_(?P<seq>\d{1,8}))?"
    r"(?:_?(?P<parking>P?)(?P<cam>[FRIAB]))?\.[A-Za-z0-9]+$", re.I)
_AB = {"A": "F", "B": "R"}


def _novatek(name: str, dirs: list[str]) -> NameInfo | None:
    m = _NOVATEK.match(name)
    if m:
        start = _dt(m["date"][:4], m["date"][5:7], m["date"][7:9],
                    m["time"][:2], m["time"][2:4], m["time"][4:])
        if start is None:
            return None
        locked = any(d in {"RO", "EVENT", "EMR", "LOCK"} for d in dirs)
        return NameInfo(start, int(m["seq"]), m["cam"].upper(), bool(m["parking"]), locked,
                        "Viofo / Novatek", has_seq=True)
    m = _NOVATEK_LOOSE.match(name)
    if not m:
        return None
    start = _dt(m["date"][:4], m["date"][5:7], m["date"][7:9],
                m["time"][:2], m["time"][2:4], m["time"][4:])
    if start is None:
        return None
    locked, parking = _folder_flags(dirs)
    cam = (m["cam"] or "F").upper()
    return NameInfo(start, int(m["seq"] or 0), _AB.get(cam, cam),
                    parking or bool(m["parking"]), locked, "Novatek-based",
                    has_seq=m["seq"] is not None)


# ------------------------------------------------------------------ BlackVue
_BLACKVUE = re.compile(r"^(\d{8})_(\d{6})_([A-Z])([FRIO])([SL]?)\.[A-Za-z0-9]+$", re.I)


def _blackvue(name: str, dirs: list[str]) -> NameInfo | None:
    m = _BLACKVUE.match(name)
    if not m:
        return None
    if m[5]:
        return NameInfo(None, brand="skip")  # low-res / live-upload duplicate
    d, t, typ, cam = m[1], m[2], m[3].upper(), m[4].upper()
    start = _dt(d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:])
    if start is None:
        return None
    return NameInfo(start, 0, cam, parking=typ in "PI", locked=typ not in "NP",
                    brand="BlackVue")


# ------------------------------------------------------------------ Tesla
_TESLA = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})-"
                    r"(front|back|left_repeater|right_repeater|left_pillar|right_pillar)"
                    r"\.mp4$", re.I)
_TESLA_CAMS = {"front": "F", "back": "R", "left_repeater": "LR", "right_repeater": "RR",
               "left_pillar": "LP", "right_pillar": "RP"}


def _tesla(name: str, dirs: list[str]) -> NameInfo | None:
    m = _TESLA.match(name)
    if not m:
        return None
    start = _dt(*m.groups()[:6])
    if start is None:
        return None
    return NameInfo(start, 0, _TESLA_CAMS[m[7].lower()], parking="SENTRYCLIPS" in dirs,
                    locked=bool({"SAVEDCLIPS", "SENTRYCLIPS"} & set(dirs)), brand="Tesla")


# ------------------------------------------------------------------ Nextbase
_NEXTBASE = re.compile(r"^(\d{6})_(\d{6})_(\d{3,6})_([FR])([HL])\.[A-Za-z0-9]+$", re.I)


def _nextbase(name: str, dirs: list[str]) -> NameInfo | None:
    m = _NEXTBASE.match(name)
    if not m:
        return None
    if m[5].upper() == "L":
        return NameInfo(None, brand="skip")  # low-quality copy of the H file
    d, t = m[1], m[2]
    start = _dt(d[:2], d[2:4], d[4:], t[:2], t[2:4], t[4:])
    if start is None:
        return None
    locked, parking = _folder_flags(dirs)
    return NameInfo(start, int(m[3]), m[4].upper(), parking, locked, "Nextbase", has_seq=True)


# ------------------------------------------------------------------ 70mai
_70MAI = re.compile(r"^(NO|EV|PA|EM|PE)(\d{8})-(\d{6})-(\d+)([FBR]?)\.[A-Za-z0-9]+$", re.I)


def _seventymai(name: str, dirs: list[str]) -> NameInfo | None:
    m = _70MAI.match(name)
    if not m:
        return None
    typ, d, t = m[1].upper(), m[2], m[3]
    start = _dt(d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:])
    if start is None:
        return None
    cam = m[5].upper() or ("R" if "BACK" in dirs or "REAR" in dirs else "F")
    locked, parking = _folder_flags(dirs)
    return NameInfo(start, int(m[4]), "R" if cam == "B" else cam,
                    parking or typ in {"PA", "PE"}, locked or typ in {"EV", "EM", "PE"},
                    "70mai", has_seq=True)


# ------------------------------------------------------------------ Thinkware
_THINKWARE = re.compile(r"^([A-Z]{3,4})_(\d{4})_(\d{2})_(\d{2})_(\d{2})_(\d{2})_(\d{2})_([FRI])"
                        r"\.[A-Za-z0-9]+$", re.I)


def _thinkware(name: str, dirs: list[str]) -> NameInfo | None:
    m = _THINKWARE.match(name)
    if not m:
        return None
    start = _dt(*m.groups()[1:7])
    if start is None:
        return None
    typ = m[1].upper()
    locked, parking = _folder_flags(dirs)
    return NameInfo(start, 0, m[8].upper(), parking or typ.startswith(("PAR", "MOT", "PRK")),
                    locked or typ in {"EVT", "MAN", "SOS", "INF"}, "Thinkware")


# ------------------------------------------------------------------ Garmin / GoPro
_GARMIN = re.compile(r"^GRMN(\d{4})\.MP4$", re.I)
_GOPRO = re.compile(r"^(?:G[HXP](\d{2})(\d{4})|GOPR(\d{4}))\.MP4$", re.I)


def _garmin(name: str, dirs: list[str]) -> NameInfo | None:
    m = _GARMIN.match(name)
    if not m:
        return None
    locked, parking = _folder_flags(dirs)
    return NameInfo(None, int(m[1]), "F", parking, locked, "Garmin", has_seq=True)


def _gopro(name: str, dirs: list[str]) -> NameInfo | None:
    m = _GOPRO.match(name)
    if not m:
        return None
    seq = int(m[2]) * 100 + int(m[1]) if m[2] else int(m[3]) * 100
    locked, parking = _folder_flags(dirs)
    return NameInfo(None, seq, "F", parking, locked, "GoPro", has_seq=True)


# ------------------------------------------------------------------ Insta360
# VID_20230115_143022_00_001.insv: lens 00 (front/main) or 10 (back lens of a
# dual-lens 360 camera; newer models keep both in one file). LRV_ = low-res
# proxy (skipped). Flat-video models (GO, Ace) write .mp4 with the same name.
_INSTA = re.compile(r"^(VID|PRO_VID|LRV|IMG)_(\d{8})_(\d{6})_(\d{2})_(\d+)\.(insv|mp4|insp|jpg)$", re.I)


def _insta360(name: str, dirs: list[str]) -> NameInfo | None:
    m = _INSTA.match(name)
    if not m:
        return None
    if m[1].upper() == "LRV":
        return NameInfo(None, brand="skip")
    d, t = m[2], m[3]
    start = _dt(d[:4], d[4:6], d[6:], t[:2], t[2:4], t[4:])
    if start is None:
        return None
    locked, parking = _folder_flags(dirs)
    cam = "R" if m[4] == "10" else "F"
    return NameInfo(start, int(m[5]), cam, parking, locked, "Insta360", has_seq=True,
                    spherical=m[6].lower() in ("insv", "insp"))


# ------------------------------------------------------------------ generic
_GENERIC = [
    # 2023-01-15_14-30-22, 2023_01_15_14_30_22, 20230115_143022, 20230115143022
    re.compile(r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})[-_T ]?(\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?!\d)"),
    # 2023_0115_143022 (Novatek style, anywhere in the name)
    re.compile(r"(?<!\d)(20\d{2})_(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?!\d)"),
    # 230115_143022 (two-digit year)
    re.compile(r"(?<!\d)(\d{2})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})(?!\d)"),
]
_CAM_TOKEN = re.compile(r"(?:^|[_\-. ])(F|R|I|A|B|FRONT|REAR|BACK|INSIDE|INTERIOR)(?=[_\-. ]|$)", re.I)
_CAM_WORDS = {"FRONT": "F", "REAR": "R", "BACK": "R", "INSIDE": "I", "INTERIOR": "I", "A": "F", "B": "R"}


def _generic(name: str, dirs: list[str]) -> NameInfo | None:
    stem = name.rsplit(".", 1)[0]
    for rx in _GENERIC:
        m = rx.search(stem)
        if m and (start := _dt(*m.groups())) is not None:
            break
    else:
        return None
    rest = stem[:m.start()] + "_" + stem[m.end():]
    cams = _CAM_TOKEN.findall(rest)
    cam = cams[-1].upper() if cams else "F"
    for d in dirs:
        if d in _CAM_WORDS:
            cam = d
    locked, parking = _folder_flags(dirs)
    return NameInfo(start, 0, _CAM_WORDS.get(cam, cam), parking, locked, "Generic")


PROFILES: list[Profile] = [
    Profile("Viofo / Novatek", _novatek),
    Profile("BlackVue", _blackvue),
    Profile("Tesla", _tesla),
    Profile("Nextbase", _nextbase),
    Profile("70mai", _seventymai),
    Profile("Thinkware", _thinkware),
    Profile("Garmin", _garmin),
    Profile("Insta360", _insta360),
    Profile("GoPro", _gopro),
    Profile("Generic", _generic, detect=False),
]


def parse(name: str, dirs: list[str] = ()) -> NameInfo | None:
    """First profile that recognises ``name``. ``dirs`` are the folders between
    the card's DCIM (or root) and the file, any case."""
    up = [d.upper() for d in dirs]
    for p in PROFILES:
        info = p.parse(name, up)
        if info is not None:
            if info.brand != "skip":
                info.brand = info.brand or p.name
            return info
    return None


def detecting_profile(name: str) -> str | None:
    """Brand that makes a card holding ``name`` a dashcam card, else None."""
    for p in PROFILES:
        info = p.parse(name, [])
        if info is not None:
            return p.name if p.detect and info.brand != "skip" else None
    return None


# ------------------------------------------------------------------ file time
def file_time(path: str | os.PathLike) -> datetime | None:
    """Clip start for cameras without a time in the name: the file's
    modification time (when the camera closed it, camera clock) minus its
    duration. None if the file can't be read."""
    try:
        mtime = datetime.fromtimestamp(os.stat(path).st_mtime)
    except OSError:
        return None
    from .mp4 import duration
    dur = duration(path) or 0.0
    return (mtime - timedelta(seconds=dur)).replace(microsecond=0)


def sidecars(path: str | os.PathLike, names: list[str] | None = None) -> list[Path]:
    """GPS / sensor files next to a clip with the same stem (any case).
    ``names``: the folder's listing, when the caller already has it (a loop
    over a whole card would otherwise list the folder once per clip)."""
    p = Path(path)
    out = []
    if names is None:
        try:
            names = os.listdir(p.parent)
        except OSError:
            return out
    stem = p.stem.upper()
    for n in sorted(names):
        q = Path(n)
        if q.stem.upper() == stem and q.suffix.lower() in SIDECAR_EXTS and not n.startswith("."):
            out.append(p.parent / n)
    return out


# Folders (relative to the card root, any case) where cameras keep footage.
# Used by card detection, which only looks at these.
CARD_FOLDERS = [
    ("DCIM", "*"),                 # Novatek DCIM/Movie, Garmin DCIM/105UNSVD, Nextbase ...
    ("DCIM", "*", "*"),            # DCIM/Movie/RO, DCIM/Movie/Front ...
    ("BlackVue", "Record"),
    ("TeslaCam", "*"),
    ("TeslaCam", "*", "*"),
    ("Normal",), ("Normal", "*"), ("Event",), ("Event", "*"), ("Parking",), ("Parking", "*"),
    ("cont_rec",), ("evt_rec",), ("parking_rec",), ("manual_rec",),
    ("Movie",), ("Video",), ("Record",), ("DCIM", "Camera01"),
]
