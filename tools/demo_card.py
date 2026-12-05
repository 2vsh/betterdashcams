"""Generate a small demo SD card: real H.264/AAC clips with the camera's GPS.

Used by ``tools/screenshots.py`` for the README images. Three drives over two
days (with a hard brake, stops at lights and a locked clip), a parking clip,
transcripts, and a ``highlights.json`` from the real detector. The video is a
drawn road scene with a camera-style date stamp, 640x360 at 10 fps, so a card
takes under a minute to make.

    python tools/demo_card.py /tmp/demo     # -> /tmp/demo/card, transcripts, highlights
"""

from __future__ import annotations

import datetime as dt
import math
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from betterdashcams.transcribe import store  # noqa: E402

UTC_OFFSET = dt.timedelta(hours=-6)  # camera clock is local time
BLOCK = 16384  # one "freeGPS " block per second, as on the real camera

# Made-up places on a street grid (no real address).
HOME = (39.7392, -104.9903)
WORK = (39.7520, -104.9620)
STORE = (39.7290, -104.9700)
CHATTER = [(" Okay, let's go.", " Traffic looks light today."),
           (" Running a bit late this morning.", " Left at the next light."),
           (" Need to stop at the store on the way.", " That light is taking forever.")]


# ------------------------------------------------------------------ GPS atoms
def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _nmea(deg: float) -> float:
    d = int(abs(deg))
    return d * 100 + (abs(deg) - d) * 60


def _block(fix, utc: dt.datetime) -> bytes:
    b = bytearray(BLOCK)
    b[0:4] = struct.pack(">I", BLOCK)
    b[4:12] = b"freeGPS "
    if fix is None:
        return bytes(b)
    lat, lon, kmh, bearing = fix
    b[16:40] = struct.pack("<6I", utc.hour, utc.minute, utc.second, utc.year - 2000,
                           utc.month, utc.day)
    b[40:43] = b"A" + (b"N" if lat >= 0 else b"S") + (b"E" if lon >= 0 else b"W")
    b[44:60] = struct.pack("<4f", _nmea(lat), _nmea(lon), kmh / 1.852, bearing)
    return bytes(b)


def add_gps(path: Path, fixes: list, start_local: dt.datetime) -> None:
    """Append the camera's GPS layout to an MP4 whose ``moov`` is the last box:
    a ``gps `` index inside moov pointing at one block per second after it."""
    data = bytearray(path.read_bytes())
    off, moov = 0, None
    while off < len(data):
        size, kind = struct.unpack(">I4s", data[off:off + 8])
        if kind == b"moov":
            moov = off
        off += size
    assert moov is not None and off == len(data), "moov must be the last box"
    n = len(fixes)
    gps_box_len = 8 + 8 + 8 * n
    blocks_at = len(data) + gps_box_len + 8  # after moov grows, inside a 'free' box
    entries = b"".join(struct.pack(">II", blocks_at + i * BLOCK, BLOCK) for i in range(n))
    gps_box = _box(b"gps ", b"\0" * 8 + entries)
    struct.pack_into(">I", data, moov, struct.unpack(">I", data[moov:moov + 4])[0] + len(gps_box))
    utc0 = start_local - UTC_OFFSET
    blocks = b"".join(_block(f, utc0 + dt.timedelta(seconds=i)) for i, f in enumerate(fixes))
    path.write_bytes(bytes(data) + gps_box + _box(b"free", blocks))


# ------------------------------------------------------------------ driving
def _bearing(a, b) -> float:
    dy, dx = b[0] - a[0], (b[1] - a[1]) * math.cos(math.radians(a[0]))
    return (math.degrees(math.atan2(dx, dy)) + 360) % 360


def _dist_m(a, b) -> float:
    dy = (b[0] - a[0]) * 111_320
    dx = (b[1] - a[1]) * 111_320 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def grid_route(a, b, jog: float = 0.5) -> list[tuple[float, float]]:
    """Manhattan-style path: part of the way north/south, across, then the rest."""
    mid_lat = a[0] + (b[0] - a[0]) * jog
    return [a, (mid_lat, a[1]), (mid_lat, b[1]), b]


def drive(route, speeds_kmh: list[float]) -> list[tuple]:
    """Move along ``route`` at one speed per second; returns (lat, lon, kmh, bearing)."""
    seg, pos, out = 0, route[0], []
    for v in speeds_kmh:
        step = v / 3.6
        while step > 0 and seg < len(route) - 1:
            nxt = route[seg + 1]
            d = _dist_m(pos, nxt)
            if d <= step:
                step -= d
                pos, seg = nxt, seg + 1
            else:
                f = step / d
                pos = (pos[0] + (nxt[0] - pos[0]) * f, pos[1] + (nxt[1] - pos[1]) * f)
                step = 0
        b = _bearing(route[seg], route[min(seg + 1, len(route) - 1)])
        out.append((pos[0], pos[1], v, b))
    return out


def speed_profile(seconds: int, cruise: float, *, stops=(), brakes=()) -> list[float]:
    """Accelerate, cruise with a little wobble, stop at ``stops`` (second, length),
    and brake hard at ``brakes`` (second) from cruise to ~10 km/h."""
    v, out = 0.0, []
    for t in range(seconds):
        target = cruise + 4 * math.sin(t / 17)
        if any(s <= t < s + n for s, n in stops):
            target = 0
        if any(b <= t < b + 6 for b in brakes):
            v = max(10.0, v - 13) if t < min(b for b in brakes if b <= t) + 3 else 10
        elif t >= seconds - 12:
            v = max(0.0, v - 6)
        else:
            v += max(-8.0, min(3.5, target - v))
        out.append(max(0.0, round(v, 1)))
    return out


# ------------------------------------------------------------------ video
def write_clip(path: Path, start_local: dt.datetime, seconds: int, fixes, *, size="640x360",
               fps=10, night=False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = (int(x) for x in size.split("x"))
    sky = "0x1b2433" if night else "0x8fb3d9"
    ground = "0x2a2d31" if night else "0x55595e"
    grass = "0x1e2a1e" if night else "0x5d7f4a"
    epoch = int(start_local.replace(tzinfo=dt.timezone.utc).timestamp())
    speed = max((f[2] for f in fixes if f), default=40) if fixes else 40
    rate = max(30, speed * 3)
    vf = ",".join([
        f"drawbox=x=0:y=0:w={w}:h={h // 2}:color={sky}:t=fill",
        f"drawbox=x=0:y={h // 2}:w={w}:h={h // 2}:color={grass}:t=fill",
        f"drawbox=x={w // 4}:y={h // 2}:w={w // 2}:h={h // 2}:color={ground}:t=fill",
        f"drawbox=x={w // 2 - 3}:y='{h // 2}+mod(t*{rate}\\,{h // 2})':w=6:h={h // 10}"
        f":color=white@0.9:t=fill",
        f"drawbox=x={w // 2 - 3}:y='{h // 2}+mod(t*{rate}+{h // 4}\\,{h // 2})':w=6:h={h // 10}"
        f":color=white@0.9:t=fill",
        "drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
        f":text='%{{pts\\:gmtime\\:{epoch}\\:%Y/%m/%d %H\\\\\\:%M\\\\\\:%S}}'"
        f":x=12:y={h - 30}:fontsize=18:fontcolor=white:borderw=2",
        "drawtext=fontfile=/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        f":text='DEMO':x={w - 70}:y=12:fontsize=18:fontcolor=white@0.7:borderw=2",
    ])
    cmd = ["ffmpeg", "-v", "error", "-y",
           "-f", "lavfi", "-i", f"color=c={ground}:s={size}:r={fps}:d={seconds}",
           "-f", "lavfi", "-i", f"anoisesrc=d={seconds}:c=brown:r=16000:a=0.04",
           "-vf", vf, "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-g", str(fps), "-c:a", "aac", "-b:a", "32k", "-ac", "1", "-shortest", str(path)]
    subprocess.run(cmd, check=True)
    add_gps(path, fixes, start_local)


def clip_name(start: dt.datetime, seq: int, parking=False) -> str:
    return f"{start:%Y_%m%d_%H%M%S}_{seq:06d}{'P' if parking else ''}F.MP4"


# ------------------------------------------------------------------ the card
def make(out: Path, clip_seconds: int = 60) -> dict:
    """Write ``out/card``, ``out/transcripts`` and ``out/highlights``. Returns paths."""
    card, tr, hl = out / "card", out / "transcripts", out / "highlights"
    movie = card / "DCIM" / "Movie"
    trips = [
        # start, from, to, clips, cruise km/h, stops, brakes, locked clip #, night
        (dt.datetime(2026, 12, 3, 8, 2, 11), HOME, WORK, 5, 48, [(70, 25)], [], None, False),
        (dt.datetime(2026, 12, 4, 7, 58, 40), HOME, WORK, 6, 52, [(150, 30)], [], None, False),
        (dt.datetime(2026, 12, 4, 17, 21, 5), WORK, STORE, 7, 55, [(95, 28)], [232], 3, True),
    ]
    seq = 4200
    speech = {}  # clip stem -> segments
    for start, a, b, n, cruise, stops, brakes, locked, night in trips:
        secs = n * clip_seconds
        fixes = drive(grid_route(a, b), speed_profile(secs, cruise, stops=stops, brakes=brakes))
        for i in range(n):
            t0 = start + dt.timedelta(seconds=i * clip_seconds)
            folder = movie / "RO" if locked == i else movie
            name = clip_name(t0, seq)
            seq += 1
            chunk = fixes[i * clip_seconds:(i + 1) * clip_seconds]
            write_clip(folder / name, t0, clip_seconds, chunk, night=night)
            stem = Path(name).stem
            for bt in brakes:
                if i * clip_seconds <= bt < (i + 1) * clip_seconds:
                    off = bt - i * clip_seconds
                    speech[stem] = [
                        {"start": off + 1.5, "end": off + 3.0, "text": " Whoa, watch out!"},
                        {"start": off + 4.0, "end": off + 7.5,
                         "text": " He just pulled out right in front of me."}]
        first = Path(clip_name(start, seq - n)).stem
        lines = CHATTER[len(speech) % len(CHATTER)]
        speech.setdefault(first, [{"start": 6.0, "end": 9.0, "text": lines[0]},
                                  {"start": 31.0, "end": 35.0, "text": lines[1]}])
    # A parking clip in the evening.
    pk = dt.datetime(2026, 12, 4, 18, 40, 2)
    write_clip(movie / "Parking" / clip_name(pk, seq, parking=True), pk, 30,
               [(STORE[0], STORE[1], 0.0, 0.0)] * 30, night=True)

    for stem, segs in speech.items():
        segs = [{**s, "words": []} for s in segs]
        store.write_sidecars(tr, {"clip": stem, "language": "en", "segments": segs,
                                  "model": "small", "duration": float(clip_seconds)})
    store.rebuild_index(tr)
    # The real detector, so highlights.json has exactly the app's format.
    subprocess.run([sys.executable, "-m", "betterdashcams", "highlights", str(card), "--no-cut",
                    "-o", str(hl), "--transcripts", str(tr)], check=True, cwd=ROOT,
                   stdout=subprocess.DEVNULL)
    return {"card": card, "transcripts": tr, "highlights": hl}


if __name__ == "__main__":
    print(make(Path(sys.argv[1] if len(sys.argv) > 1 else "demo")))
