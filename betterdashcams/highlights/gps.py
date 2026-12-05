"""Read the GPS track that Novatek-based dashcams embed in their MP4 files.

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
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator

KNOTS_TO_KMH = 1.852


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


def parse_block(index: int, block: bytes) -> GpsFix:
    empty = GpsFix(index, None, False, None, None, None, None)
    if len(block) < 60 or block[4:12] != b"freeGPS ":
        return empty
    h, m, s, y, mo, d = struct.unpack("<6I", block[16:40])
    status, ns, ew = block[40:41], block[41:42], block[42:43]
    if status != b"A":
        return empty
    lat, lon, knots, bearing = struct.unpack("<4f", block[44:60])
    try:
        utc = dt.datetime(2000 + y, mo, d, h, m, s, tzinfo=dt.timezone.utc)
    except ValueError:
        utc = None
    return GpsFix(index, utc, True, _nmea_to_deg(lat, ns), _nmea_to_deg(lon, ew),
                  knots * KNOTS_TO_KMH, bearing)


def read_track(path: str | os.PathLike) -> list[GpsFix]:
    """Return one GpsFix per embedded block (about one per second)."""
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        out = []
        for i, (off, length) in enumerate(_gps_index(f, size)):
            if off <= 0 or length <= 0 or off + 60 > size:
                out.append(GpsFix(i, None, False, None, None, None, None))
                continue
            f.seek(off)
            out.append(parse_block(i, f.read(min(length, 64))))
        return out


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
    return out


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
