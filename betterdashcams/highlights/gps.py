"""Read the GPS track that Novatek-based dashcams embed in their MP4 files
(other cameras: ``cameras.gpsread``, reached through ``read_track``).

Layout found on this card (checked by hand, see README):
- ``moov`` holds a ``gps `` atom: 8 bytes of header (version, count), then
  one (uint32 BE offset, uint32 BE size) pair per second of video.
- Each pair points at a 16 KB ``freeGPS `` block inside ``mdat``:
    0   uint32 BE  block size
    4   b"freeGPS "
    12  uint32 LE  payload length
    16  uint32 LE  hour, minute, second, year-2000, month, day   (UTC)
    40  char       status: b"A" = fix, b"V" = no fix
    41  char       b"N" / b"S"
    42  char       b"E" / b"W"
    44  float32 LE latitude  as NMEA ddmm.mmmm
    48  float32 LE longitude as NMEA dddmm.mmmm
    52  float32 LE speed in knots
    56  float32 LE bearing in degrees
  Blocks with no fix are all zeros after the header.

No raw G-sensor samples are stored on this camera; the only G-sensor signal
is that triggered clips are moved to ``DCIM/Movie/RO``.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterator, Sequence, TypeVar

KNOTS_TO_KMH = 1.852

# Glitch filter (see ``drop_glitches``). The receiver sometimes reports a fix
# that is plainly wrong: (0, 0), a value out of range, or a position thousands
# of km away for a second or two. Drawn as-is that becomes a line across an
# ocean, so every reader of GPS goes through this filter.
MAX_PLAUSIBLE_KMH = 250.0   # implied speed between two fixes above this = glitch
SPIKE_M = 150.0             # a fix this far off both neighbours that agree = spike
STEP_S = 5.0                # neighbours further apart than this are a gap, not a spike
NEW_SEGMENT_S = 120.0       # after a gap this long any jump is fine (new segment)
SETTLE_FIXES = 3            # after this many drops in a row, the receiver has moved: follow it


@dataclass
class GpsFix:
    index: int                 # block number, roughly seconds from clip start
    utc: dt.datetime | None
    valid: bool
    lat: float | None          # decimal degrees
    lon: float | None
    speed_kmh: float | None
    bearing: float | None


def _atoms(f: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int, int]]:
    """Yield (type, offset, header_len, size) for the boxes in [start, end)."""
    off = start
    while off + 8 <= end:
        f.seek(off)
        head = f.read(8)
        if len(head) < 8:
            return
        size, kind = struct.unpack(">I4s", head)
        hl = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            hl = 16
        elif size == 0:
            size = end - off
        if size < hl:
            return
        yield kind, off, hl, size
        off += size


def _gps_index(f: BinaryIO, file_size: int) -> list[tuple[int, int]]:
    for kind, off, hl, size in _atoms(f, 0, file_size):
        if kind != b"moov":
            continue
        for k2, o2, hl2, s2 in _atoms(f, off + hl, off + size):
            if k2 == b"gps ":
                f.seek(o2 + hl2)
                body = f.read(s2 - hl2)
                return [struct.unpack(">II", body[i:i + 8])
                        for i in range(8, len(body) - 7, 8)]
    return []


def _nmea_to_deg(v: float, hemi: bytes) -> float:
    deg = int(v // 100)
    out = deg + (v - deg * 100) / 60.0
    return -out if hemi in (b"S", b"W") else out


def _nmea_ok(v: float, max_deg: int) -> bool:
    """A plausible NMEA ddmm.mmmm value: finite, degrees in range, minutes < 60."""
    if not math.isfinite(v) or v < 0:
        return False
    deg = int(v // 100)
    return deg <= max_deg and (v - deg * 100) < 60.0 and v <= max_deg * 100


def parse_block(index: int, block: bytes) -> GpsFix:
    empty = GpsFix(index, None, False, None, None, None, None)
    if len(block) < 60 or block[4:12] != b"freeGPS ":
        return empty
    h, m, s, y, mo, d = struct.unpack("<6I", block[16:40])
    status, ns, ew = block[40:41], block[41:42], block[42:43]
    if status != b"A" or ns not in (b"N", b"S") or ew not in (b"E", b"W"):
        return empty
    lat, lon, knots, bearing = struct.unpack("<4f", block[44:60])
    if lat == 0.0 or lon == 0.0 or not (_nmea_ok(lat, 90) and _nmea_ok(lon, 180)):
        # Corrupt block that still claims a fix. Seen on this camera: one
        # second mid-drive with lat cut to whole degrees+minutes, lon 0.0 and
        # speed 0, which drew a line to the prime meridian.
        return empty
    if not math.isfinite(knots) or knots < 0:
        knots = 0.0
    if not math.isfinite(bearing):
        bearing = 0.0
    try:
        utc = dt.datetime(2000 + y, mo, d, h, m, s, tzinfo=dt.timezone.utc)
    except ValueError:
        utc = None
    return GpsFix(index, utc, True, _nmea_to_deg(lat, ns), _nmea_to_deg(lon, ew),
                  knots * KNOTS_TO_KMH, bearing)


def read_track(path: str | os.PathLike) -> list[GpsFix]:
    """Return one GpsFix per second of video (``index`` = second).

    Novatek's ``gps `` atom (the user's camera) is read here and, when it is
    present, is the answer even if it holds no fix. Files without it go to
    ``cameras.gpsread`` (BlackVue, Tesla, GoPro, Insta360, sidecar files,
    ExifTool ...). Either way the result passes the shared glitch filter."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        index = _gps_index(f, size)
    if not index:
        from ..cameras.gpsread import read_other
        return clean_track(read_other(path) or [])
    with open(path, "rb") as f:
        out = []
        for i, (off, length) in enumerate(index):
            if off <= 0 or length <= 0 or off + 60 > size:
                out.append(GpsFix(i, None, False, None, None, None, None))
                continue
            f.seek(off)
            out.append(parse_block(i, f.read(min(length, 64))))
        return clean_track(out)


# ------------------------------------------------------------ glitch filter

def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371008.8 * math.asin(min(1.0, math.sqrt(a)))


def plausible_position(lat: float | None, lon: float | None) -> bool:
    """In range, finite and not the receiver's (0, 0) "no position" value."""
    if lat is None or lon is None:
        return False
    try:
        if not (math.isfinite(lat) and math.isfinite(lon)):
            return False
    except TypeError:
        return False
    return (-90 <= lat <= 90 and -180 <= lon <= 180
            and not (abs(lat) < 1e-6 and abs(lon) < 1e-6))


T = TypeVar("T")


def drop_glitches(items: Sequence[T], key: Callable[[T], tuple[float, float, float]]
                  ) -> tuple[list[T], int]:
    """Drop GPS glitches from ``items`` (in time order); ``key(item)`` gives
    ``(t seconds, lat, lon)``. Returns (kept items, number dropped).

    1. Positions out of range or at (0, 0) go.
    2. Spikes: a fix far from both neighbours when those agree with each other.
    3. Impossible jumps: reaching a fix from the previous one would need more
       than ``MAX_PLAUSIBLE_KMH``. The track is first split at such jumps and
       the longest run of agreeing fixes is trusted; from there the filter walks
       forward and backward, dropping every fix that can't be reached from the
       last kept one. So a bad first fix is dropped too, not the good ones
       after it. After ``SETTLE_FIXES`` drops in a row the new position is
       accepted (the receiver settled somewhere else), and after a gap longer
       than ``NEW_SEGMENT_S`` any jump is fine.
    """
    pts = [(it, *key(it)) for it in items]
    ok = [p for p in pts if plausible_position(p[2], p[3])]
    dropped = len(pts) - len(ok)

    keep = []
    for i, f in enumerate(ok):
        if 0 < i < len(ok) - 1:
            a, b = ok[i - 1], ok[i + 1]
            if b[1] - a[1] <= 2 * STEP_S:
                # Almost every fix is near its neighbour, so one distance
                # usually settles it (this loop is hot on big libraries).
                da = haversine_m(a[2], a[3], f[2], f[3])
                if da > SPIKE_M:
                    db = haversine_m(f[2], f[3], b[2], b[3])
                    if db > SPIKE_M and haversine_m(a[2], a[3], b[2], b[3]) < min(da, db) / 2:
                        dropped += 1
                        continue
        keep.append(f)
    if len(keep) < 2:
        return [p[0] for p in keep], dropped

    def jump(a, b) -> bool:
        d = haversine_m(a[2], a[3], b[2], b[3])
        dt_s = b[1] - a[1]
        if dt_s > NEW_SEGMENT_S:
            return False
        if dt_s <= 0:
            return d > SPIKE_M
        return d / dt_s * 3.6 > MAX_PLAUSIBLE_KMH

    breaks = [jump(a, b) for a, b in zip(keep, keep[1:])]  # breaks[i]: keep[i] -> keep[i+1]
    if not any(breaks):
        return [p[0] for p in keep], dropped

    # Longest run of agreeing fixes = the anchor we trust.
    best_start, best_len, start = 0, 0, 0
    for i in range(len(keep)):
        if i == len(keep) - 1 or breaks[i]:
            if i - start + 1 > best_len:
                best_start, best_len = start, i - start + 1
            start = i + 1

    good = [False] * len(keep)
    for i in range(best_start, best_start + best_len):
        good[i] = True
    last, streak = best_start + best_len - 1, 0
    for j in range(last + 1, len(keep)):
        if (streak < SETTLE_FIXES and not (j - 1 == last and not breaks[last])
                and jump(keep[last], keep[j])):
            streak += 1
            continue
        good[j], last, streak = True, j, 0
    first, streak = best_start, 0
    for j in range(best_start - 1, -1, -1):
        if (streak < SETTLE_FIXES and not (j + 1 == first and not breaks[j])
                and jump(keep[j], keep[first])):
            streak += 1
            continue
        good[j], first, streak = True, j, 0
    dropped += good.count(False)
    return [p[0] for p, g in zip(keep, good) if g], dropped


def clean_track(track: list[GpsFix]) -> list[GpsFix]:
    """``track`` with glitch fixes turned into "no fix" (same length, so a
    block's index still matches its second)."""
    valid = [f for f in track if f.valid]
    kept, dropped = drop_glitches(valid, lambda f: (float(f.index), f.lat, f.lon))
    if not dropped:
        return track
    ids = {id(f) for f in kept}
    return [f if (not f.valid or id(f) in ids)
            else GpsFix(f.index, f.utc, False, None, None, None, None) for f in track]


def camera_utc_offset(track: list[GpsFix], local_start: dt.datetime) -> dt.timedelta | None:
    """How far the camera's clock (file names) is from UTC, e.g. -6 h.

    Block ``i`` holds the fix for second ``i`` of the video, so the camera's
    local time of that fix is ``local_start + i`` seconds. The difference to the
    fix's UTC time is rounded to whole quarter hours (time zones are). Returns
    None when the clip has no fix with a usable time.
    """
    for f in track:
        if not f.valid or f.utc is None:
            continue
        local = local_start + dt.timedelta(seconds=f.index)
        diff = (local - f.utc.replace(tzinfo=None)).total_seconds()
        quarters = round(diff / 900)
        if abs(quarters) > 14 * 4 or abs(diff - quarters * 900) > 120:
            continue  # implausible zone, or the camera clock is minutes off
        return dt.timedelta(seconds=quarters * 900)
    return None


# ------------------------------------------------------------ saved tracks
#
# The track lives only inside the original clip, which the camera overwrites
# when the card loops and which `bdc combine` does not copy. These helpers turn
# a track into plain JSON rows (kept in the combine sidecar) and back.

def track_to_rows(track: list[GpsFix]) -> dict:
    """``{"blocks": n, "fixes": [[index, utc, lat, lon, kmh, bearing], ...]}``,
    valid fixes only; ``blocks`` keeps the length so gaps survive."""
    rows = []
    for f in track:
        if not f.valid or f.lat is None or f.lon is None:
            continue
        rows.append([f.index, f.utc.isoformat().replace("+00:00", "Z") if f.utc else None,
                     round(f.lat, 6), round(f.lon, 6),
                     round(f.speed_kmh, 2) if f.speed_kmh is not None else None,
                     round(f.bearing, 1) if f.bearing is not None else None])
    return {"blocks": len(track), "fixes": rows}


def track_from_rows(saved: dict) -> list[GpsFix]:
    """Inverse of ``track_to_rows``: one GpsFix per block, invalid where no fix was saved."""
    n = int(saved.get("blocks") or 0)
    rows = saved.get("fixes") or []
    n = max(n, max((int(r[0]) + 1 for r in rows), default=0))
    out = [GpsFix(i, None, False, None, None, None, None) for i in range(n)]
    for r in rows:
        i, utc, lat, lon, kmh, bearing = (list(r) + [None] * 6)[:6]
        when = None
        if utc:
            try:
                when = dt.datetime.fromisoformat(str(utc).replace("Z", "+00:00"))
            except ValueError:
                when = None
        out[int(i)] = GpsFix(int(i), when, True, lat, lon, kmh, bearing)
    return clean_track(out)


def write_gpx(path: str | os.PathLike, points: list[tuple[GpsFix, dt.datetime | None]],
              name: str = "") -> int:
    """Write a GPX 1.1 track. ``points`` = (fix, fallback UTC time) in order.
    Returns how many points were written (0 = no file written)."""
    from xml.sax.saxutils import escape
    pts = []
    for f, fallback in points:
        if not f.valid or f.lat is None or f.lon is None:
            continue
        when = f.utc or fallback
        t = f"<time>{when.astimezone(dt.timezone.utc):%Y-%m-%dT%H:%M:%SZ}</time>" if when else ""
        pts.append(f'      <trkpt lat="{f.lat:.6f}" lon="{f.lon:.6f}">{t}</trkpt>')
    if not pts:
        return 0
    text = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<gpx version="1.1" creator="betterdashcams" xmlns="http://www.topografix.com/GPX/1/1">\n'
            f"  <trk><name>{escape(name)}</name>\n    <trkseg>\n"
            + "\n".join(pts) + "\n    </trkseg>\n  </trk>\n</gpx>\n")
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return len(pts)
