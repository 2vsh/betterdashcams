"""Make small fake dashcam cards for tests and demos.

The cards copy the layout of the real card (see ``clips.py``) closely enough
that every feature can run end to end on them, in CI or on a computer without
the camera:

* ``DCIM/Movie`` loop clips, ``DCIM/Movie/RO`` locked clips,
  ``DCIM/Movie/Parking`` parking clips and ``DCIM/Photo`` snapshots, named
  ``YYYY_MMDD_HHMMSS_NNNNNN[P]F.MP4`` with one running sequence number.
* Real MP4 files (tiny H.264 video, AAC 16 kHz mono audio) whose
  ``creation_time`` tag is the clip END, as the camera writes it.
* A Novatek ``gps `` atom in ``moov`` that indexes one 16 KB ``freeGPS ``
  block per second, in the layout ``highlights/gps.py`` reads. Each block is
  stored as its own top-level ``free`` box after ``moov`` (the camera puts
  them inside ``mdat``; the parser only follows the offsets, and players skip
  ``free`` boxes, so the file stays a valid MP4).
* Audio made of road noise, speech-like voiced syllables, loud spikes (a
  honk or bang) and clips with the mic muted.

``default_card(root)`` writes the standard scenario used by the end-to-end
tests and returns a :class:`Card` that says what is on it (where the hard
brake and the loud spike are), so tests check results against known truth.

Command line: ``bdc demo-card DIR`` writes the same card to try the app with.
"""
from __future__ import annotations

import datetime as dt
import math
import os
import random
import shutil
import struct
import subprocess
import tempfile
import wave
from array import array
from dataclasses import dataclass, field
from pathlib import Path

KNOTS_TO_KMH = 1.852
RATE = 16000
BLOCK_SIZE = 16384
EARTH_M_PER_DEG = 111_320.0


# ---------------------------------------------------------------- scenario

@dataclass
class Sound:
    """Something on the audio track. ``kind`` is "speech", "spike" or "tone"."""
    kind: str
    at: float          # seconds from clip start
    length: float      # seconds
    db: float = -8.0   # loudness (RMS dBFS) of a spike or tone; speech uses its own level


@dataclass
class ClipSpec:
    start: dt.datetime                # camera local time (the file name)
    seq: int
    seconds: int = 20
    folder: str = ""                  # "", "RO" or "Parking"
    camera: str = "F"
    # One speed (km/h) per second; None = no GPS fix that second. An empty
    # list means the clip has no fix at all (blocks present, all "V").
    speeds: list[float | None] = field(default_factory=list)
    sounds: list[Sound] = field(default_factory=list)
    noise_db: float = -34.0           # road noise RMS; about -65 for a muted mic
    has_gps_atom: bool = True

    @property
    def parking(self) -> bool:
        return self.folder == "Parking"

    @property
    def name(self) -> str:
        p = "P" if self.parking else ""
        return f"{self.start:%Y_%m%d_%H%M%S}_{self.seq:06d}{p}{self.camera}.MP4"

    @property
    def rel(self) -> str:
        parts = ["DCIM", "Movie"] + ([self.folder] if self.folder else []) + [self.name]
        return "/".join(parts)


@dataclass
class PhotoSpec:
    start: dt.datetime
    seq: int
    camera: str = "F"

    @property
    def rel(self) -> str:
        return f"DCIM/Photo/{self.start:%Y_%m%d_%H%M%S}_{self.seq:06d}{self.camera}.JPG"


@dataclass
class Card:
    """A written card plus the facts the tests check against."""
    root: Path
    clips: list[ClipSpec]
    photos: list[PhotoSpec]
    utc_offset: dt.timedelta
    origin: tuple[float, float]
    facts: dict = field(default_factory=dict)

    def path(self, spec: ClipSpec | PhotoSpec) -> Path:
        return self.root / spec.rel

    def clip(self, seq: int) -> ClipSpec:
        return next(c for c in self.clips if c.seq == seq)


# ---------------------------------------------------------------- GPS

def _nmea(deg: float) -> float:
    d = int(abs(deg))
    return d * 100 + (abs(deg) - d) * 60


def gps_block(utc: dt.datetime | None, lat: float = 0.0, lon: float = 0.0,
              kmh: float = 0.0, bearing: float = 0.0) -> bytes:
    """One 16 KB ``freeGPS `` block. ``utc=None`` writes a no-fix block."""
    b = bytearray(BLOCK_SIZE)
    b[0:12] = struct.pack(">I", BLOCK_SIZE) + b"freeGPS "
    if utc is not None:
        b[12:16] = struct.pack("<I", 44)
        b[16:40] = struct.pack("<6I", utc.hour, utc.minute, utc.second,
                               utc.year - 2000, utc.month, utc.day)
        b[40:43] = b"A" + (b"N" if lat >= 0 else b"S") + (b"E" if lon >= 0 else b"W")
        b[44:60] = struct.pack("<4f", _nmea(lat), _nmea(lon), kmh / KNOTS_TO_KMH, bearing)
    return bytes(b)


def _top_boxes(data: bytes) -> list[tuple[bytes, int, int]]:
    out, off = [], 0
    while off + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[off:off + 8])
        if size == 1:
            size = struct.unpack(">Q", data[off + 8:off + 16])[0]
        elif size == 0:
            size = len(data) - off
        if size < 8:
            break
        out.append((kind, off, size))
        off += size
    return out


def add_gps(path: Path, blocks: list[bytes]) -> None:
    """Add a Novatek ``gps `` atom to ``moov`` and the blocks after it.

    ``moov`` must be the last box (ffmpeg's default without +faststart), so
    growing it moves no sample data and the stco offsets stay right.
    """
    data = path.read_bytes()
    boxes = _top_boxes(data)
    kind, moov_off, moov_size = boxes[-1]
    if kind != b"moov" or moov_off + moov_size != len(data):
        raise ValueError(f"{path}: moov is not the last box")
    gps_size = 8 + 8 + 8 * len(blocks)
    first = len(data) + gps_size
    entries = b"".join(struct.pack(">II", first + i * BLOCK_SIZE, BLOCK_SIZE)
                       for i in range(len(blocks)))
    gps_atom = struct.pack(">I4s", gps_size, b"gps ") + struct.pack(">II", 0x101, len(blocks)) + entries
    new_moov = struct.pack(">I", moov_size + gps_size) + data[moov_off + 4:] + gps_atom
    path.write_bytes(data[:moov_off] + new_moov + b"".join(blocks))


def track_points(spec: ClipSpec, start_pos: tuple[float, float], bearing: float,
                 utc_offset: dt.timedelta) -> tuple[list[bytes], tuple[float, float]]:
    """GPS blocks for ``spec`` driving from ``start_pos`` along ``bearing``.
    Returns the blocks and the position where the clip ends."""
    lat, lon = start_pos
    blocks = []
    rad = math.radians(bearing)
    for i in range(spec.seconds):
        kmh = spec.speeds[i] if i < len(spec.speeds) else None
        if kmh is None:
            blocks.append(gps_block(None))
        else:
            utc = spec.start - utc_offset + dt.timedelta(seconds=i)
            blocks.append(gps_block(utc, lat, lon, kmh, bearing))
        v = (kmh or 0.0) / 3.6
        lat += v * math.cos(rad) / EARTH_M_PER_DEG
        lon += v * math.sin(rad) / (EARTH_M_PER_DEG * math.cos(math.radians(lat)))
    return blocks, (lat, lon)


# ---------------------------------------------------------------- audio

def _amp(db: float) -> float:
    return 32768.0 * 10 ** (db / 20)


def make_audio(spec: ClipSpec, seed: int) -> array:
    """16 kHz mono int16 samples: road noise plus ``spec.sounds``."""
    rnd = random.Random(seed)
    n = spec.seconds * RATE
    # Low-passed white noise ("road rumble"); the filter keeps RMS near noise_db.
    a_noise = _amp(spec.noise_db) * 5.2
    out = [0.0] * n
    y = 0.0
    for i in range(n):
        y += 0.2 * (rnd.uniform(-1.0, 1.0) * a_noise - y)
        out[i] = y
    for s in spec.sounds:
        i0, i1 = int(s.at * RATE), min(n, int((s.at + s.length) * RATE))
        if s.kind == "speech":
            # Voiced syllables: 140 Hz with harmonics, about 4 syllables a
            # second. Peaks near -20 dBFS: clearly heard, but under the loud
            # spike threshold (-18 dBFS).
            amp = _amp(-23.0)
            for i in range(i0, i1):
                t = (i - i0) / RATE
                env = max(0.0, math.sin(math.pi * 4.0 * t)) ** 2
                f0 = 140.0 + 20.0 * math.sin(2 * math.pi * 0.7 * t)
                ph = 2 * math.pi * f0 * t
                out[i] += amp * env * (math.sin(ph) + 0.5 * math.sin(2 * ph)
                                       + 0.3 * math.sin(3 * ph) + 0.2 * math.sin(5 * ph))
        elif s.kind == "spike":
            # A horn (two square-ish tones) over a burst of noise.
            amp = _amp(s.db)
            for i in range(i0, i1):
                t = (i - i0) / RATE
                horn = math.copysign(1.0, math.sin(2 * math.pi * 410 * t)) \
                    + math.copysign(1.0, math.sin(2 * math.pi * 510 * t))
                out[i] += amp * (0.4 * horn + 0.4 * rnd.uniform(-1.0, 1.0))
        elif s.kind == "tone":
            amp = _amp(s.db) * math.sqrt(2)
            for i in range(i0, i1):
                out[i] += amp * math.sin(2 * math.pi * 440 * (i - i0) / RATE)
        else:
            raise ValueError(f"unknown sound kind {s.kind!r}")
    return array("h", (max(-32767, min(32767, int(v))) for v in out))


# ---------------------------------------------------------------- writing

def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("ffmpeg is needed to make a synthetic card")
    return exe


def _video_codec() -> list[str]:
    """libx264 when this ffmpeg has it (like the camera), else MPEG-4 part 2."""
    out = subprocess.run([_ffmpeg(), "-hide_banner", "-encoders"],
                         capture_output=True, text=True).stdout
    if " libx264 " in out:
        return ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-g", "10"]
    return ["-c:v", "mpeg4", "-q:v", "8", "-g", "10"]


def write_clip(path: Path, spec: ClipSpec, blocks: list[bytes] | None, seed: int = 0,
               size: str = "160x90", fps: int = 10, vcodec: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    end = spec.start + dt.timedelta(seconds=spec.seconds)
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        with wave.open(str(wav), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(make_audio(spec, seed).tobytes())
        # Each clip gets its own picture so frame-based features can tell them apart.
        hue = (spec.seq * 47) % 360
        subprocess.run([
            _ffmpeg(), "-v", "error", "-y", "-nostdin",
            "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={fps}:duration={spec.seconds}",
            "-i", str(wav),
            "-vf", f"hue=h={hue}",
            *(vcodec or _video_codec()),
            "-c:a", "aac", "-b:a", "32k", "-ar", str(RATE), "-ac", "1",
            "-shortest",
            # The camera tags the clip END, written as UTC but really local time.
            "-metadata", f"creation_time={end:%Y-%m-%dT%H:%M:%S}.000000Z",
            "-f", "mp4", str(path),
        ], check=True)
    if blocks is not None:
        add_gps(path, blocks)


def write_photo(path: Path, seq: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([_ffmpeg(), "-v", "error", "-y", "-nostdin", "-f", "lavfi",
                    "-i", f"testsrc2=size=160x90:rate=1:duration=1", "-vf", f"hue=h={seq % 360}",
                    "-frames:v", "1", "-f", "image2", str(path)], check=True)


def write_card(root: str | os.PathLike, clips: list[ClipSpec], photos: list[PhotoSpec] = (),
               *, utc_offset: dt.timedelta = dt.timedelta(hours=-6),
               origin: tuple[float, float] = (41.8800, -87.6300), bearing: float = 60.0,
               junk: bool = True) -> Card:
    """Write ``clips`` and ``photos`` under ``root``. GPS positions carry on
    from clip to clip in recording order, so a trip draws one line."""
    root = Path(root)
    (root / "DCIM" / "Movie").mkdir(parents=True, exist_ok=True)
    vcodec = _video_codec()
    pos = origin
    for spec in sorted(clips, key=lambda c: c.seq):
        blocks = None
        if spec.has_gps_atom:
            blocks, pos = track_points(spec, pos, bearing, utc_offset)
        write_clip(root / spec.rel, spec, blocks, seed=spec.seq, vcodec=vcodec)
    for ph in photos:
        write_photo(root / ph.rel, ph.seq)
    if junk and clips:
        # macOS AppleDouble file: every feature must ignore it.
        first = clips[0]
        (root / first.rel).with_name("._" + first.name).write_bytes(b"\0\x05\x16\x07junk")
    return Card(root, list(clips), list(photos), utc_offset, origin)


# ---------------------------------------------------------------- standard card

DAY = dt.datetime(2026, 12, 4)


def default_card(root: str | os.PathLike, seconds: int = 20) -> Card:
    """The standard test card (about 4 MB, a few seconds to write).

    Trip 1, 16:54:00, three back-to-back clips (seq 100-102):
      * 100: GPS fix after 3 s, 50 km/h with one 0 km/h glitch, speech at 6-11 s.
      * 101: locked (in RO). 60 km/h, hard brake to 5 km/h around 8-11 s,
        horn 9.0-9.6 s.
      * 102: speeds back up to 40 km/h; photo 103 taken during it.
    Trip 2, 17:10:00 (a 15 minute gap), two clips (104-105) with no GPS fix;
      105 has the mic muted.
    Parking, 21:00:00, one clip (106) in Parking with a bang at 12 s and no GPS.
    Next day, 2026-12-05 08:00:00, one clip (107) with GPS, for date filters.
    """
    s = seconds
    t1 = DAY.replace(hour=16, minute=54)
    brake = [60.0] * 8 + [45.0, 28.0, 15.0, 8.0, 5.0] + [5.0] * (s - 13)
    c100 = ClipSpec(t1, 100, s, speeds=[None] * 3 + [50.0] * 9 + [0.0] + [50.0] * (s - 13),
                    sounds=[Sound("speech", 6.0, 5.0)])
    c101 = ClipSpec(t1 + dt.timedelta(seconds=s), 101, s, folder="RO", speeds=brake,
                    sounds=[Sound("spike", 9.0, 0.6, -6.0)])
    c102 = ClipSpec(t1 + dt.timedelta(seconds=2 * s), 102, s,
                    speeds=[min(40.0, 5.0 + 3.0 * i) for i in range(s)])
    photo = PhotoSpec(c102.start + dt.timedelta(seconds=5), 103)
    t2 = DAY.replace(hour=17, minute=10)
    c104 = ClipSpec(t2, 104, s, speeds=[], sounds=[Sound("speech", 3.0, 4.0)])
    c105 = ClipSpec(t2 + dt.timedelta(seconds=s), 105, s, speeds=[], noise_db=-66.0)
    c106 = ClipSpec(DAY.replace(hour=21), 106, s, folder="Parking", has_gps_atom=False,
                    noise_db=-50.0, sounds=[Sound("spike", 12.0, 0.4, -4.0)])
    c107 = ClipSpec(dt.datetime(2026, 12, 5, 8, 0), 107, s, speeds=[30.0] * s)
    card = write_card(root, [c100, c101, c102, c104, c105, c106, c107], [photo])
    card.facts = {
        "drive_trips": 3,              # 16:54 (3 clips), 17:10 (2 clips), next day (1 clip)
        "parking_trips": 1,
        "brake": {"seq": 101, "at": (8.0, 11.0)},
        "horn": {"seq": 101, "at": 9.0},
        "bang": {"seq": 106, "at": 12.0},
        "speech": {"seq": 100, "at": (6.0, 11.0)},
        "muted": 105,
        "gps_seqs": [100, 101, 102, 107],
        "locked_seqs": [101],
    }
    return card


# ---------------------------------------------------------------- CLI

def add_parser(sub) -> None:
    p = sub.add_parser(
        "demo-card",
        help="write a small fake dashcam card (GPS, hard brake, horn, parking) to try the app",
        description="Write a small fake dashcam card with the real folder layout, embedded "
                    "GPS (including a hard brake), a locked clip, a horn, speech-like audio, "
                    "a parking clip and a photo. Used by the tests; handy to try features "
                    "without the camera.")
    p.add_argument("out", type=Path, help="folder to write the card into (created)")
    p.add_argument("--seconds", type=int, default=20, help="length of each clip (default 20)")
    p.set_defaults(func=_run)


def _run(args) -> int:
    card = default_card(args.out, seconds=args.seconds)
    n = len(card.clips)
    print(f"Wrote {n} clips and {len(card.photos)} photo to {card.root}")
    return 0
