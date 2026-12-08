"""Just enough MP4/QuickTime parsing to find metadata: boxes, the movie
duration, and the samples of a track (for GPS kept in a metadata or subtitle
track). Pure Python, reads only headers and the samples asked for."""

from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from typing import BinaryIO, Iterator

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"udta", b"edts", b"dinf"}


def atoms(f: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int, int]]:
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
            ext = f.read(8)
            if len(ext) < 8:
                return
            size = struct.unpack(">Q", ext)[0]
            hl = 16
        elif size == 0:
            size = end - off
        if size < hl:
            return
        yield kind, off, hl, size
        off += size


def find(f: BinaryIO, path: list[bytes], start: int = 0, end: int | None = None
         ) -> Iterator[tuple[int, int, int]]:
    """Yield (offset, header_len, size) of every box at ``path`` (e.g.
    [b"moov", b"udta", b"gps "])."""
    if end is None:
        f.seek(0, 2)
        end = f.tell()
    for kind, off, hl, size in atoms(f, start, end):
        if kind != path[0]:
            continue
        if len(path) == 1:
            yield off, hl, size
        else:
            yield from find(f, path[1:], off + hl, off + size)


def read_box(f: BinaryIO, off: int, hl: int, size: int, limit: int = 64 << 20) -> bytes:
    f.seek(off + hl)
    return f.read(min(size - hl, limit))


def duration(path: str | os.PathLike) -> float | None:
    """Seconds, from ``moov/mvhd``."""
    try:
        with open(path, "rb") as f:
            for off, hl, size in find(f, [b"moov", b"mvhd"]):
                body = read_box(f, off, hl, size, 64)
                if body[0] == 1:
                    scale, dur = struct.unpack(">IQ", body[20:32])
                else:
                    scale, dur = struct.unpack(">II", body[12:20])
                return dur / scale if scale else None
    except (OSError, struct.error, IndexError):
        return None
    return None


@dataclass
class Track:
    handler: bytes = b""             # hdlr type: vide, soun, meta, text, sbtl ...
    codec: bytes = b""               # first stsd entry type: avc1, gpmd, tx3g, text ...
    timescale: int = 0
    sizes: list[int] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)   # file offset per sample
    times: list[float] = field(default_factory=list)   # seconds from start per sample
    sync: list[int] | None = None    # 0-based keyframe sample numbers (stss); None = all
    reordered: bool = False          # has composition offsets (ctts): B-frames


def tracks(path: str | os.PathLike) -> list[Track]:
    """Every track in the file with its sample table resolved."""
    out = []
    try:
        with open(path, "rb") as f:
            for off, hl, size in find(f, [b"moov", b"trak"]):
                t = _track(f, off + hl, off + size)
                if t is not None:
                    out.append(t)
    except (OSError, struct.error, IndexError, ValueError):
        return out
    return out


def _track(f: BinaryIO, start: int, end: int) -> Track | None:
    t = Track()
    stbl = {}
    for off, hl, size in find(f, [b"mdia"], start, end):
        for k, o, h, s in atoms(f, off + hl, off + size):
            if k == b"mdhd":
                body = read_box(f, o, h, s, 64)
                t.timescale = struct.unpack(">I", body[20:24] if body[0] == 1 else body[12:16])[0]
            elif k == b"hdlr":
                t.handler = read_box(f, o, h, s, 64)[8:12]
        for o, h, s in find(f, [b"minf", b"stbl"], off + hl, off + size):
            for k, o2, h2, s2 in atoms(f, o + h, o + s):
                if k in (b"stsd", b"stsz", b"stco", b"co64", b"stsc", b"stts", b"stss", b"ctts"):
                    stbl[k] = read_box(f, o2, h2, s2)
    if b"stsd" not in stbl or not t.timescale:
        return None
    sd = stbl[b"stsd"]
    t.codec = sd[12:16] if len(sd) >= 16 else b""
    # sample sizes
    sz = stbl.get(b"stsz", b"")
    if len(sz) < 12:
        return t
    uniform, count = struct.unpack(">II", sz[4:12])
    t.sizes = [uniform] * count if uniform else list(struct.unpack(f">{count}I", sz[12:12 + 4 * count]))
    # chunk offsets
    if b"co64" in stbl:
        c = stbl[b"co64"]
        n = struct.unpack(">I", c[4:8])[0]
        chunks = list(struct.unpack(f">{n}Q", c[8:8 + 8 * n]))
    else:
        c = stbl.get(b"stco", b"\0" * 8)
        n = struct.unpack(">I", c[4:8])[0]
        chunks = list(struct.unpack(f">{n}I", c[8:8 + 4 * n]))
    # samples per chunk
    sc = stbl.get(b"stsc", b"")
    runs = []
    if len(sc) >= 8:
        n = struct.unpack(">I", sc[4:8])[0]
        runs = [struct.unpack(">III", sc[8 + 12 * i:20 + 12 * i]) for i in range(n)]
    if not runs:
        runs = [(1, 1, 1)]
    i = 0
    for ci, chunk_off in enumerate(chunks, 1):
        per = next((r[1] for r in reversed(runs) if r[0] <= ci), 1)
        pos = chunk_off
        for _ in range(per):
            if i >= len(t.sizes):
                break
            t.offsets.append(pos)
            pos += t.sizes[i]
            i += 1
    t.sizes = t.sizes[:len(t.offsets)]
    # sample times
    ts = stbl.get(b"stts", b"")
    now = 0
    if len(ts) >= 8:
        n = struct.unpack(">I", ts[4:8])[0]
        for k in range(n):
            cnt, delta = struct.unpack(">II", ts[8 + 8 * k:16 + 8 * k])
            for _ in range(cnt):
                t.times.append(now / t.timescale)
                now += delta
    while len(t.times) < len(t.offsets):
        t.times.append(now / t.timescale)
    t.times = t.times[:len(t.offsets)]
    t.reordered = b"ctts" in stbl
    ss = stbl.get(b"stss", b"")
    if len(ss) >= 8:
        n = struct.unpack(">I", ss[4:8])[0]
        t.sync = [i - 1 for i in struct.unpack(f">{n}I", ss[8:8 + 4 * n])]
    return t


def samples(path: str | os.PathLike, track: Track, limit: int = 1 << 20) -> Iterator[tuple[float, bytes]]:
    """(seconds, bytes) for each sample of ``track`` (each capped at ``limit``)."""
    with open(path, "rb") as f:
        for t, off, size in zip(track.times, track.offsets, track.sizes):
            f.seek(off)
            yield t, f.read(min(size, limit))
