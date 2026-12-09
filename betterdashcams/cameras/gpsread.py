"""GPS readers for cameras other than the Novatek ``gps `` atom.

``read_other(path)`` tries each reader in turn and returns one ``GpsFix`` per
second of video (``index`` = second), or None when the file holds no GPS we
can read. ``highlights.gps.read_track`` calls it only when the Novatek atom is
missing, and runs the result through the shared glitch filter.

Formats (see ``docs/cameras.md`` for sources):

* Sidecar files next to the clip, same name: ``.gpx``, ``.nmea``, ``.gps``
  (NMEA text, BlackVue's ``.gps`` adds ``[unix ms]`` before each sentence).
* BlackVue and others: a ``gps `` / ``udat`` box holding NMEA text.
* A text / subtitle track carrying NMEA sentences.
* GoPro GPMF (``gpmd`` track): GPS5 / GPS9 records, also used by some dashcams.
* Novatek ``freeGPS `` blocks without the index atom (found by scanning).
* Tesla (firmware 2025.44.25+, HW3+): protobuf ``SeiMetadata`` in H.264 SEI
  user-data NAL units (github.com/teslamotors/dashcam).
* Insta360 (.insv / .mp4): GPS record 0x700 in the trailer at the end of the
  file (layout from ExifTool's ProcessInsta360).
* ExifTool, if installed: reads dozens more (Garmin, Thinkware, Nextbase,
  70mai, Kenwood, Azdome ...). Set ``BDC_EXIFTOOL=0`` to turn it off, or to
  the program's path if it isn't on PATH.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path
from typing import Callable, NamedTuple

from . import mp4
from .profiles import sidecars

KNOTS_TO_KMH = 1.852


class Point(NamedTuple):
    t: float                     # seconds from clip start
    utc: dt.datetime | None
    lat: float
    lon: float
    kmh: float | None = None
    bearing: float | None = None


def to_track(points: list[Point]):
    """One GpsFix per second: the first valid point in each second, gaps as
    "no fix" so ``index`` keeps matching the second of video."""
    from ..highlights.gps import GpsFix, plausible_position
    by_sec: dict[int, Point] = {}
    for p in points:
        if p.t < 0 or not math.isfinite(p.t) or not plausible_position(p.lat, p.lon):
            continue
        by_sec.setdefault(int(p.t), p)
    if not by_sec:
        return []
    out = []
    for i in range(max(by_sec) + 1):
        p = by_sec.get(i)
        if p is None:
            out.append(GpsFix(i, None, False, None, None, None, None))
        else:
            out.append(GpsFix(i, p.utc, True, p.lat, p.lon, p.kmh, p.bearing))
    return out


# ------------------------------------------------------------------ NMEA / GPX text
_NMEA = re.compile(r"(?:\[(\d+)\])?\$(?:GP|GN|GL|GA|BD)(RMC|GGA),([^*\r\n]*)")


def _nmea_deg(v: str, hemi: str) -> float | None:
    try:
        x = float(v)
    except ValueError:
        return None
    deg = int(x // 100)
    out = deg + (x - deg * 100) / 60.0
    return -out if hemi in ("S", "W") else out


def parse_nmea(text: str) -> list[tuple[int | None, dt.datetime | None, float, float, float | None, float | None]]:
    """(timecode ms or None, utc, lat, lon, km/h, bearing) per RMC fix (GGA
    when a log has no RMC)."""
    rmc, gga = [], []
    for m in _NMEA.finditer(text):
        tc = int(m[1]) if m[1] else None
        f = m[3].split(",")
        if m[2] == "RMC" and len(f) >= 9:
            if f[1] != "A":
                continue
            lat, lon = _nmea_deg(f[2], f[3]), _nmea_deg(f[4], f[5])
            if lat is None or lon is None:
                continue
            utc = None
            try:
                hh, mm, ss = int(f[0][:2]), int(f[0][2:4]), float(f[0][4:] or 0)
                d = f[8]
                utc = dt.datetime(2000 + int(d[4:6]), int(d[2:4]), int(d[:2]), hh, mm, int(ss),
                                  tzinfo=dt.timezone.utc)
            except (ValueError, IndexError):
                pass
            kmh = float(f[6]) * KNOTS_TO_KMH if _num(f[6]) else None
            brg = float(f[7]) if _num(f[7]) else None
            rmc.append((tc, utc, lat, lon, kmh, brg))
        elif m[2] == "GGA" and len(f) >= 6 and f[5] not in ("", "0"):
            lat, lon = _nmea_deg(f[1], f[2]), _nmea_deg(f[3], f[4])
            if lat is not None and lon is not None:
                gga.append((tc, None, lat, lon, None, None))
    return rmc or gga


def _num(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def _nmea_points(text: str) -> list[Point]:
    """Points from an NMEA log. Time from the ``[ms]`` timecodes when present,
    else from the UTC times, else one sentence per second."""
    fixes = parse_nmea(text)
    if not fixes:
        return []
    tcs = [f[0] for f in fixes if f[0] is not None]
    utcs = [f[1] for f in fixes if f[1] is not None]
    out = []
    for i, (tc, utc, lat, lon, kmh, brg) in enumerate(fixes):
        if tc is not None and tcs:
            t = (tc - min(tcs)) / 1000.0
        elif utc is not None and utcs:
            t = (utc - min(utcs)).total_seconds()
        else:
            t = float(i)
        out.append(Point(t, utc, lat, lon, kmh, brg))
    return out


_TRKPT = re.compile(r"<trkpt\b([^>]*)>(.*?)</trkpt>", re.S | re.I)
_ATTR = re.compile(r'(lat|lon)\s*=\s*"([^"]+)"', re.I)
_TIME = re.compile(r"<time>([^<]+)</time>", re.I)
_SPEED = re.compile(r"<(?:\w+:)?speed>([^<]+)</(?:\w+:)?speed>", re.I)
_COURSE = re.compile(r"<(?:\w+:)?course>([^<]+)</(?:\w+:)?course>", re.I)


def parse_gpx(text: str) -> list[Point]:
    """Track points; time is seconds after the first point. ``<speed>`` is m/s
    (GPX 1.0 / common extensions)."""
    raw = []
    for m in _TRKPT.finditer(text):
        attrs = {k.lower(): v for k, v in _ATTR.findall(m[1])}
        try:
            lat, lon = float(attrs["lat"]), float(attrs["lon"])
        except (KeyError, ValueError):
            continue
        utc = None
        if (tm := _TIME.search(m[2])):
            try:
                utc = dt.datetime.fromisoformat(tm[1].strip().replace("Z", "+00:00"))
                if utc.tzinfo is None:
                    utc = utc.replace(tzinfo=dt.timezone.utc)
            except ValueError:
                pass
        sp = _SPEED.search(m[2])
        co = _COURSE.search(m[2])
        kmh = float(sp[1]) * 3.6 if sp and _num(sp[1]) else None
        brg = float(co[1]) if co and _num(co[1]) else None
        raw.append((utc, lat, lon, kmh, brg))
    utcs = [r[0] for r in raw if r[0] is not None]
    t0 = min(utcs) if utcs else None
    return [Point((u - t0).total_seconds() if u and t0 else float(i), u, la, lo, k, b)
            for i, (u, la, lo, k, b) in enumerate(raw)]


def read_sidecar(path: str | os.PathLike) -> list[Point] | None:
    for sc in sidecars(path):
        ext = sc.suffix.lower()
        if ext == ".3gf":
            continue  # BlackVue accelerometer, no position
        try:
            text = sc.read_text(encoding="latin-1", errors="replace")
        except OSError:
            continue
        pts = parse_gpx(text) if ext == ".gpx" else _nmea_points(text)
        if pts:
            return pts
    return None


# ------------------------------------------------------------------ boxes with NMEA
def read_nmea_box(path: str | os.PathLike) -> list[Point] | None:
    """BlackVue-style ``gps `` box (top level, in moov or moov/udta) holding
    NMEA text, or a ``udat`` box."""
    try:
        with open(path, "rb") as f:
            for where in ([b"gps "], [b"moov", b"gps "], [b"moov", b"udta", b"gps "],
                          [b"udat"], [b"moov", b"udta", b"udat"]):
                for off, hl, size in mp4.find(f, where):
                    body = mp4.read_box(f, off, hl, size, 8 << 20)
                    if b"$G" not in body[:4096] and b"[" not in body[:16]:
                        continue  # binary (Novatek index) - not ours
                    pts = _nmea_points(body.decode("latin-1"))
                    if pts:
                        return pts
    except OSError:
        return None
    return None


def read_text_track(path: str | os.PathLike, tracks: list[mp4.Track]) -> list[Point] | None:
    """NMEA sentences in a text / subtitle track (one sample per second or so)."""
    for tr in tracks:
        if tr.handler not in (b"text", b"sbtl", b"subt") and tr.codec not in (b"tx3g", b"text"):
            continue
        pts = []
        for t, data in mp4.samples(path, tr, 4096):
            txt = data[2:] if tr.codec == b"tx3g" else data
            for _tc, utc, lat, lon, kmh, brg in parse_nmea(txt.decode("latin-1")):
                pts.append(Point(t, utc, lat, lon, kmh, brg))
        if pts:
            return pts
    return None


# ------------------------------------------------------------------ GoPro GPMF
def _gpmf(data: bytes, start: int = 0, end: int | None = None):
    """Yield (key, type, size, repeat, payload) for each KLV in data."""
    end = len(data) if end is None else end
    off = start
    while off + 8 <= end:
        key = data[off:off + 4]
        typ = data[off + 4:off + 5]
        size = data[off + 5]
        rep = struct.unpack(">H", data[off + 6:off + 8])[0]
        n = size * rep
        payload = data[off + 8:off + 8 + n]
        yield key, typ, size, rep, payload
        off += 8 + ((n + 3) & ~3)


def _gpmf_streams(data: bytes):
    """Yield dict(key -> (type, size, rep, payload)) for every STRM."""
    for key, typ, size, rep, payload in _gpmf(data):
        if key == b"DEVC":
            for k2, t2, s2, r2, p2 in _gpmf(payload):
                if k2 == b"STRM":
                    yield {k: (t, s, r, p) for k, t, s, r, p in _gpmf(p2)}
        elif key == b"STRM":
            yield {k: (t, s, r, p) for k, t, s, r, p in _gpmf(payload)}


def _scal(entry) -> list[float]:
    if entry is None:
        return [1.0]
    t, s, r, p = entry
    fmt = {b"l": "l", b"L": "L", b"s": "h", b"S": "H", b"f": "f"}.get(t, "l")
    w = struct.calcsize(">" + fmt)
    n = len(p) // w
    vals = list(struct.unpack(f">{n}{fmt}", p[:n * w]))
    return [float(v) or 1.0 for v in vals] or [1.0]


def parse_gpmf_sample(t: float, data: bytes) -> Point | None:
    """First fix in one GPMF sample (GPS5, or GPS9 on HERO11+)."""
    for s in _gpmf_streams(data):
        scal = _scal(s.get(b"SCAL"))
        utc = None
        if b"GPSU" in s:
            try:
                u = s[b"GPSU"][3].decode("ascii")[:16]
                utc = dt.datetime.strptime(u[:12], "%y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc)
            except ValueError:
                pass
        if b"GPS5" in s:
            typ, size, rep, p = s[b"GPS5"]
            if rep == 0 or size < 20:
                continue
            if b"GPSF" in s and s[b"GPSF"][3][:4] and struct.unpack(">L", s[b"GPSF"][3][:4])[0] < 2:
                continue  # no 2D/3D fix
            vals = struct.unpack(">5l", p[:20])
            sc = (scal * 5)[:5] if len(scal) == 1 else scal
            lat, lon, _alt, v2d = (vals[i] / sc[i] for i in range(4))
            return Point(t, utc, lat, lon, v2d * 3.6, None)
        if b"GPS9" in s:
            typ, size, rep, p = s[b"GPS9"]
            if rep == 0 or size < 32:
                continue
            vals = struct.unpack(">7l2H", p[:32])
            sc = scal + [1.0] * (9 - len(scal))
            if vals[8] / sc[8] < 2:
                continue
            lat, lon, v2d = vals[0] / sc[0], vals[1] / sc[1], vals[3] / sc[3]
            days, secs = vals[5] / sc[5], vals[6] / sc[6]
            utc = (dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)
                   + dt.timedelta(days=days, seconds=secs)).replace(microsecond=0)
            return Point(t, utc, lat, lon, v2d * 3.6, None)
    return None


def read_gpmf(path: str | os.PathLike, tracks: list[mp4.Track]) -> list[Point] | None:
    for tr in tracks:
        if tr.codec != b"gpmd":
            continue
        pts = [p for t, data in mp4.samples(path, tr) if (p := parse_gpmf_sample(t, data))]
        return pts
    return None


# ------------------------------------------------------------------ freeGPS scan
SCAN_LIMIT = 20 * 1024 * 1024


def read_freegps_scan(path: str | os.PathLike) -> list[Point] | None:
    """Novatek ``freeGPS `` blocks in a file without the ``gps `` index atom.
    Looks at the first 20 MB; if blocks are there, reads on to the end (as
    ExifTool does). Assumes one block per second."""
    from ..highlights.gps import parse_block
    pts, found, i = [], False, 0
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            pos, tail = 0, b""
            while pos < size and (found or pos < SCAN_LIMIT):
                buf = tail + f.read(1 << 20)
                if len(buf) <= len(tail):
                    break
                base = pos - len(tail)
                j = buf.find(b"freeGPS ")
                last = -1
                while j >= 4:
                    if j + 60 > len(buf):
                        break
                    found = True
                    fx = parse_block(i, buf[j - 4:j + 60])
                    if fx.valid:
                        pts.append(Point(float(i), fx.utc, fx.lat, fx.lon, fx.speed_kmh, fx.bearing))
                    i += 1
                    last = j
                    j = buf.find(b"freeGPS ", j + 8)
                pos = base + len(buf)
                keep = max(64, len(buf) - (last + 8) if last >= 0 else 64)
                tail = buf[-min(keep, 64):]
                f.seek(pos)
    except OSError:
        return None
    return pts if found else None


# ------------------------------------------------------------------ Tesla SEI
def _varint(b: bytes, i: int) -> tuple[int, int]:
    v = shift = 0
    while i < len(b):
        c = b[i]
        i += 1
        v |= (c & 0x7F) << shift
        if not c & 0x80:
            return v, i
        shift += 7
    raise ValueError("truncated varint")


def parse_protobuf(b: bytes) -> dict[int, object]:
    """Minimal protobuf decode: field number -> raw value (int for varints,
    bytes for fixed32/fixed64/length-delimited). Last value wins."""
    out, i = {}, 0
    while i < len(b):
        key, i = _varint(b, i)
        fn, wt = key >> 3, key & 7
        if wt == 0:
            out[fn], i = _varint(b, i)
        elif wt == 1:
            out[fn], i = b[i:i + 8], i + 8
        elif wt == 5:
            out[fn], i = b[i:i + 4], i + 4
        elif wt == 2:
            n, i = _varint(b, i)
            out[fn], i = b[i:i + n], i + n
        else:
            raise ValueError("unsupported wire type")
    return out


def _unescape(data: bytes) -> bytes:
    return data.replace(b"\x00\x00\x03", b"\x00\x00")


def tesla_sei(nal: bytes) -> dict | None:
    """Decode a Tesla SEI NAL (type 6, payload 5): ``42 42 .. 69`` marker,
    then a protobuf SeiMetadata (dashcam.proto)."""
    if len(nal) < 4 or (nal[0] & 0x1F) != 6 or nal[1] != 5:
        return None
    for i in range(3, len(nal) - 1):
        if nal[i] == 0x42:
            continue
        if nal[i] == 0x69 and i > 3:
            try:
                return parse_protobuf(_unescape(nal[i + 1:-1]))
            except (ValueError, IndexError):
                return None
        return None
    return None


def read_tesla(path: str | os.PathLike, tracks: list[mp4.Track]) -> list[Point] | None:
    """Tesla telemetry from the first NAL units of each video frame."""
    video = next((t for t in tracks if t.handler == b"vide"), None)
    if video is None:
        return None
    pts, seen = [], False
    with open(path, "rb") as f:
        for t, off, size in zip(video.times, video.offsets, video.sizes):
            f.seek(off)
            data = f.read(min(size, 2048))
            j = 0
            while j + 4 <= len(data):
                n = struct.unpack(">I", data[j:j + 4])[0]
                nal = data[j + 4:j + 4 + n]
                j += 4 + n
                if not nal or (nal[0] & 0x1F) != 6:
                    if nal and (nal[0] & 0x1F) in (1, 5):
                        break  # reached the picture; SEI comes before it
                    continue
                meta = tesla_sei(nal)
                if meta is None:
                    continue
                seen = True
                if 11 in meta and 12 in meta:
                    lat = struct.unpack("<d", meta[11])[0]
                    lon = struct.unpack("<d", meta[12])[0]
                    mps = struct.unpack("<f", meta[4])[0] if 4 in meta else None
                    hdg = struct.unpack("<d", meta[13])[0] if 13 in meta else None
                    pts.append(Point(t, None, lat, lon, mps * 3.6 if mps is not None else None, hdg))
    return pts if seen else None


# ------------------------------------------------------------------ Insta360
INSTA_MAGIC = b"8db42d694ccc418790edff439fe026bf"


def insta360_records(path: str | os.PathLike, want: set[int] | None = None) -> dict[int, bytes]:
    """Records of the Insta360 trailer (id -> data), walked from the end like
    ExifTool's ProcessInsta360: the last 78 bytes are (id, len) of the last
    record, the trailer length at byte 38 and a 32-byte magic; each record's
    data is followed by its 6-byte (id uint16 LE, len uint32 LE) footer.

    Newer cameras (X5, checked on a real card) end the chain after a few
    records: record 0x000 is then a directory of 10-byte entries (type, format,
    len uint32 LE, offset uint32 LE from the trailer start), where the record
    id is ``type << 8 | format`` (0x300 motion, 0x700 GPS ...).

    ``want``: only read these ids (the motion record of a long clip is tens of
    MB); None reads every record."""
    out: dict[int, bytes] = {}
    with open(path, "rb") as f:
        f.seek(0, 2)
        end = f.tell()
        if end < 78:
            return out
        f.seek(end - 78)
        tail = f.read(78)
        if tail[-32:] != INSTA_MAGIC:
            return out
        trailer_len = struct.unpack("<I", tail[38:42])[0]
        if trailer_len > end:
            return out
        footer = tail[:6]
        epos = -78
        for _ in range(256):
            rid, n = struct.unpack("<HI", footer)
            epos -= n
            if epos + trailer_len < 0 or n == 0:
                break
            if want is None or rid in want or rid == 0:
                f.seek(end + epos)
                out.setdefault(rid, f.read(n))
            epos -= 6
            if epos + trailer_len < 0:
                break
            f.seek(end + epos)
            footer = f.read(6)
            if len(footer) < 6:
                break
        start = end - trailer_len
        for rid, (n, off) in insta360_directory(out.get(0, b"")).items():
            if rid in out or (want is not None and rid not in want):
                continue
            if off + n > trailer_len:
                continue
            f.seek(start + off)
            out[rid] = f.read(n)
    if want is not None and 0 not in want:
        out.pop(0, None)
    return out


def insta360_directory(data: bytes) -> dict[int, tuple[int, int]]:
    """Record 0x000 of newer Insta360 trailers: id -> (length, offset from
    the trailer start). Empty entries are skipped."""
    out: dict[int, tuple[int, int]] = {}
    for i in range(0, len(data) - 9, 10):
        rtype, fmt, n, off = struct.unpack("<BBII", data[i:i + 10])
        if n and (rtype or fmt):
            out.setdefault(rtype << 8 | fmt, (n, off))
    return out


def insta360_tilt(data: bytes) -> float | None:
    """How far (degrees) the front lens looks above the horizon, from the
    camera's motion record (0x300) averaged over the clip: the mean
    accelerometer reading is gravity, as driving accelerates both ways.

    X5 layout (checked on a real card, about 1000 samples a second): 20-byte
    samples, uint64 timestamp then six offset-binary uint16 (accel x y z, gyro
    x y z). The front lens (the second video stream, the left half of the
    camera's own LRV preview) looks along -y. Other layouts: None."""
    import math
    from array import array
    import sys
    if len(data) < 2000 or len(data) % 20:
        return None
    a = array("H")
    a.frombytes(data)
    if sys.byteorder == "big":
        a.byteswap()
    step = 10 * max(1, len(data) // 20 // 20000)  # ~20000 samples is plenty
    sums = [0.0, 0.0, 0.0]
    count = 0
    for j in range(3):
        col = a[4 + j::step]
        sums[j] = sum(col) - 32768 * len(col)
        count = len(col)
    if not count:
        return None
    gx, gy, gz = (v / count for v in sums)
    g = math.sqrt(gx * gx + gy * gy + gz * gz)
    if not 300 <= g <= 5000:  # not a gravity reading in any sensible unit
        return None
    return round(math.degrees(math.asin(max(-1.0, min(1.0, -gy / g)))), 1)


def parse_insta360_gps(data: bytes) -> list[Point]:
    """Record 0x700: 53-byte fixes (unix time, ?, ms, A/V, lat, N/S, lon,
    E/W, speed m/s, track, altitude; doubles little-endian)."""
    rows = []
    for p in range(0, len(data) - 52, 53):
        r = data[p:p + 53]
        secs, _u, ms, fix = struct.unpack("<IIHc", r[:11])
        if fix != b"A":
            continue
        lat, ns = struct.unpack("<dc", r[11:20])
        lon, ew = struct.unpack("<dc", r[20:29])
        spd, trk, _alt = struct.unpack("<3d", r[29:53])
        if ns not in (b"N", b"S") or ew not in (b"E", b"W", b"O"):
            continue
        lat = -abs(lat) if ns == b"S" else lat
        lon = abs(lon) if ew == b"E" else -abs(lon)
        utc = dt.datetime.fromtimestamp(secs, dt.timezone.utc)
        rows.append((secs + ms / 1000.0, utc, lat, lon, spd * 3.6, trk))
    if not rows:
        return []
    t0 = min(r[0] for r in rows)
    return [Point(r[0] - t0, r[1], r[2], r[3], r[4], r[5]) for r in rows]


def read_insta360(path: str | os.PathLike) -> list[Point] | None:
    recs = insta360_records(path, {0x700})
    if not recs:
        return None
    return parse_insta360_gps(recs.get(0x700, b""))


# ------------------------------------------------------------------ ExifTool
def exiftool_path() -> str | None:
    env = os.environ.get("BDC_EXIFTOOL")
    if env == "0":
        return None
    if env:
        return env if Path(env).exists() else shutil.which(env)
    return shutil.which("exiftool")


def parse_exiftool_json(data) -> list[Point]:
    """Points from ``exiftool -j -n -ee -G3`` output (``DocN:`` groups)."""
    rec = data[0] if isinstance(data, list) and data else data
    docs: dict[str, dict] = {}
    for k, v in (rec or {}).items():
        if ":" not in k:
            continue
        g, tag = k.split(":", 1)
        if g.startswith("Doc"):
            docs.setdefault(g, {})[tag] = v
    rows = []
    for g in sorted(docs, key=lambda s: int(re.sub(r"\D", "", s) or 0)):
        d = docs[g]
        lat, lon = d.get("GPSLatitude"), d.get("GPSLongitude")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            continue
        utc = None
        if isinstance(d.get("GPSDateTime"), str):
            s = d["GPSDateTime"].replace("Z", "")
            try:
                utc = dt.datetime.strptime(s[:19], "%Y:%m:%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
            except ValueError:
                pass
        st = d.get("SampleTime")
        rows.append((st if isinstance(st, (int, float)) else None, utc, float(lat), float(lon),
                     d.get("GPSSpeed"), d.get("GPSTrack")))
    utcs = [r[1] for r in rows if r[1]]
    t0 = min(utcs) if utcs else None
    out = []
    for i, (st, utc, lat, lon, spd, trk) in enumerate(rows):
        t = st if st is not None else ((utc - t0).total_seconds() if utc and t0 else float(i))
        out.append(Point(float(t), utc, lat, lon,
                         float(spd) if isinstance(spd, (int, float)) else None,
                         float(trk) if isinstance(trk, (int, float)) else None))
    return out


def read_exiftool(path: str | os.PathLike) -> list[Point] | None:
    exe = exiftool_path()
    if not exe:
        return None
    cmd = [exe, "-j", "-n", "-ee", "-G3", "-api", "LargeFileSupport=1",
           "-SampleTime", "-GPSDateTime", "-GPSLatitude", "-GPSLongitude", "-GPSSpeed",
           "-GPSTrack", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=120, check=False)
        data = json.loads(r.stdout.decode("utf-8", "replace") or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    pts = parse_exiftool_json(data)
    return pts or None


# ------------------------------------------------------------------ dispatch
def _is_tesla(path: str | os.PathLike) -> bool:
    from .profiles import _TESLA
    return bool(_TESLA.match(Path(path).name))


def read_points(path: str | os.PathLike) -> tuple[str, list[Point]] | None:
    """(format name, points) from the first reader that recognises the file."""
    pts = read_sidecar(path)
    if pts:
        return "sidecar", pts
    from .profiles import _NOVATEK
    if _NOVATEK.match(Path(path).name):
        # The user's camera: GPS lives in the ``gps `` atom (read by
        # highlights.gps). A clip without it (parking) has none; don't scan
        # hundreds of MB looking.
        return None
    pts = read_nmea_box(path)
    if pts:
        return "nmea box", pts
    try:
        pts = read_insta360(path)
    except (OSError, struct.error, ValueError, OverflowError):
        pts = None
    if pts is not None:
        return "insta360", pts
    trs = mp4.tracks(path)
    steps: list[tuple[str, Callable[[], list[Point] | None]]] = [
        ("gpmf", lambda: read_gpmf(path, trs)),
        ("text track", lambda: read_text_track(path, trs)),
    ]
    if _is_tesla(path):
        steps.append(("tesla sei", lambda: read_tesla(path, trs)))
    else:
        steps.append(("freegps scan", lambda: read_freegps_scan(path)))
    steps.append(("exiftool", lambda: read_exiftool(path)))
    for name, fn in steps:
        try:
            pts = fn()
        except (OSError, struct.error, ValueError, IndexError):
            pts = None
        if pts is not None:
            return name, pts
    return None


def read_other(path: str | os.PathLike):
    """``list[GpsFix]`` (one per second) or None if no GPS format was found."""
    got = read_points(path)
    if got is None:
        return None
    return to_track(got[1])
