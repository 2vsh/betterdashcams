"""Camera profiles: other brands' names, folders and GPS formats, with
synthetic files built here (no real footage from those cameras)."""

import datetime as dt
import json
import os
import struct
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from betterdashcams import synthetic
from betterdashcams.cameras import gpsread, mp4, profiles
from betterdashcams.clips import parse_name, scan_card
from betterdashcams.highlights import gps
from betterdashcams.importer import core, volumes


# ------------------------------------------------------------------ tiny MP4 writer
def box(kind: bytes, payload: bytes = b"") -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def mvhd(seconds: float, scale: int = 1000) -> bytes:
    return box(b"mvhd", b"\0" * 12 + struct.pack(">II", scale, int(seconds * scale)) + b"\0" * 80)


def trak(handler: bytes, codec: bytes, offsets: list[int], sizes: list[int],
         delta: int, scale: int = 1000) -> bytes:
    stsd = box(b"stsd", struct.pack(">II", 0, 1) + box(codec, b"\0" * 8))
    stts = box(b"stts", struct.pack(">III", 0, 1, len(sizes)) + struct.pack(">I", delta))
    stsc = box(b"stsc", struct.pack(">II", 0, 1) + struct.pack(">III", 1, 1, 1))
    stsz = box(b"stsz", struct.pack(">III", 0, 0, len(sizes)) + struct.pack(f">{len(sizes)}I", *sizes))
    stco = box(b"stco", struct.pack(">II", 0, len(offsets)) + struct.pack(f">{len(offsets)}I", *offsets))
    stbl = box(b"stbl", stsd + stts + stsc + stsz + stco)
    mdhd = box(b"mdhd", b"\0" * 12 + struct.pack(">II", scale, delta * len(sizes)) + b"\0" * 4)
    hdlr = box(b"hdlr", b"\0" * 8 + handler + b"\0" * 13)
    return box(b"trak", box(b"mdia", mdhd + hdlr + box(b"minf", stbl)))


def write_mp4(path: Path, seconds: float = 3.0, tracks=(), extra_top: bytes = b"",
              extra_moov: bytes = b"") -> Path:
    """``tracks``: (handler, codec, [sample bytes], delta_ms)."""
    ftyp = box(b"ftyp", b"isom\0\0\0\0isom")
    data = b"".join(s for tr in tracks for s in tr[2])
    base = len(ftyp) + 8
    traks, pos = b"", base
    for handler, codec, samples, delta in tracks:
        offs = []
        for s in samples:
            offs.append(pos)
            pos += len(s)
        traks += trak(handler, codec, offs, [len(s) for s in samples], delta)
    moov = box(b"moov", mvhd(seconds) + traks + extra_moov)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ftyp + box(b"mdat", data) + moov + extra_top)
    return path


def nmea_rmc(t: dt.datetime, lat: float, lon: float, knots: float = 20.0) -> str:
    def dm(v, w):
        d = int(abs(v))
        return f"{d:0{w}d}{(abs(v) - d) * 60:07.4f}"
    body = (f"GPRMC,{t:%H%M%S}.00,A,{dm(lat, 2)},{'N' if lat >= 0 else 'S'},"
            f"{dm(lon, 3)},{'E' if lon >= 0 else 'W'},{knots:.1f},90.0,{t:%d%m%y},,,A")
    cs = 0
    for ch in body:
        cs ^= ord(ch)
    return f"${body}*{cs:02X}"


T0 = dt.datetime(2023, 1, 15, 20, 30, 22, tzinfo=dt.timezone.utc)
LAT, LON = 39.7392, -104.9903


def drive(n=5):
    return [(T0 + dt.timedelta(seconds=i), LAT + i * 0.0002, LON) for i in range(n)]


def assert_track(track, n=5, kmh=None):
    valid = [f for f in track if f.valid]
    assert len(valid) == n
    assert [f.index for f in valid] == list(range(n))
    assert valid[0].lat == pytest.approx(LAT, abs=1e-4)
    assert valid[0].lon == pytest.approx(LON, abs=1e-4)
    assert valid[-1].lat > valid[0].lat
    if kmh is not None:
        assert valid[1].speed_kmh == pytest.approx(kmh, rel=0.02)


# ------------------------------------------------------------------ names
NAMES = [
    # name, folders, brand, start, seq, camera, locked, parking
    ("2026_1204_165445_034264F.MP4", ["Movie", "RO"], "Viofo / Novatek",
     datetime(2026, 12, 4, 16, 54, 45), 34264, "F", True, False),
    ("2026_1204_175347_034275PF.MP4", ["Movie", "Parking"], "Viofo / Novatek",
     datetime(2026, 12, 4, 17, 53, 47), 34275, "F", False, True),
    ("2023_0115_143022_001.MOV", ["Movie"], "Novatek-based", datetime(2023, 1, 15, 14, 30, 22), 1, "F", False, False),
    ("2023_0115_143022_R.MP4", ["EMR"], "Novatek-based", datetime(2023, 1, 15, 14, 30, 22), 0, "R", True, False),
    ("20230115_143022_NF.mp4", ["BlackVue", "Record"], "BlackVue", datetime(2023, 1, 15, 14, 30, 22), 0, "F", False, False),
    ("20230115_143022_ER.mp4", ["BlackVue", "Record"], "BlackVue", datetime(2023, 1, 15, 14, 30, 22), 0, "R", True, False),
    ("20230115_143022_PF.mp4", ["BlackVue", "Record"], "BlackVue", datetime(2023, 1, 15, 14, 30, 22), 0, "F", False, True),
    ("20230115_143022_IF.mp4", ["BlackVue", "Record"], "BlackVue", datetime(2023, 1, 15, 14, 30, 22), 0, "F", True, True),
    ("2023-01-15_14-30-22-front.mp4", ["TeslaCam", "RecentClips"], "Tesla", datetime(2023, 1, 15, 14, 30, 22), 0, "F", False, False),
    ("2023-01-15_14-30-22-left_repeater.mp4", ["TeslaCam", "SavedClips", "2023-01-15_14-31-00"],
     "Tesla", datetime(2023, 1, 15, 14, 30, 22), 0, "LR", True, False),
    ("2023-01-15_14-30-22-back.mp4", ["TeslaCam", "SentryClips", "2023-01-15_14-31-00"],
     "Tesla", datetime(2023, 1, 15, 14, 30, 22), 0, "R", True, True),
    ("240915_143027_001_FH.MP4", ["Protected"], "Nextbase", datetime(2024, 9, 15, 14, 30, 27), 1, "F", True, False),
    ("240915_143027_002_RH.MP4", [], "Nextbase", datetime(2024, 9, 15, 14, 30, 27), 2, "R", False, False),
    ("NO20230115-143022-000123F.mp4", ["Normal", "Front"], "70mai", datetime(2023, 1, 15, 14, 30, 22), 123, "F", False, False),
    ("EV20230115-143022-000124B.mp4", ["Event", "Back"], "70mai", datetime(2023, 1, 15, 14, 30, 22), 124, "R", True, False),
    ("PA20230115-143022-000125F.mp4", ["Parking"], "70mai", datetime(2023, 1, 15, 14, 30, 22), 125, "F", False, True),
    ("REC_2023_01_15_14_30_22_F.MP4", ["cont_rec"], "Thinkware", datetime(2023, 1, 15, 14, 30, 22), 0, "F", False, False),
    ("EVT_2023_01_15_14_30_22_R.MP4", ["evt_rec"], "Thinkware", datetime(2023, 1, 15, 14, 30, 22), 0, "R", True, False),
    ("VID_20230115_143022_00_001.insv", ["Camera01"], "Insta360", datetime(2023, 1, 15, 14, 30, 22), 1, "F", False, False),
    ("VID_20230115_143022_10_001.insv", ["Camera01"], "Insta360", datetime(2023, 1, 15, 14, 30, 22), 1, "R", False, False),
    ("VID_20230115_143022_00_002.mp4", ["Camera01"], "Insta360", datetime(2023, 1, 15, 14, 30, 22), 2, "F", False, False),
    ("dashcam 2023-01-15 14.30.22 rear.mp4", ["Event"], "Generic", datetime(2023, 1, 15, 14, 30, 22), 0, "R", True, False),
    ("20230115_143022_0001_N_B.MP4", [], "Generic", datetime(2023, 1, 15, 14, 30, 22), 0, "R", False, False),
]


@pytest.mark.parametrize("name,dirs,brand,start,seq,cam,locked,parking", NAMES)
def test_profile_names(name, dirs, brand, start, seq, cam, locked, parking):
    c = parse_name(Path("/card", *dirs, name), "/card")
    assert c is not None
    assert (c.brand, c.start, c.seq, c.camera, c.locked, c.parking) == \
        (brand, start, seq, cam, locked, parking)


def test_insta360_is_spherical():
    assert parse_name("VID_20230115_143022_00_001.insv").spherical
    assert not parse_name("VID_20230115_143022_00_001.mp4").spherical


@pytest.mark.parametrize("name", [
    "20230115_143022_NFS.mp4",           # BlackVue low-res copy
    "240915_143027_001_FL.MP4",          # Nextbase low-quality copy
    "LRV_20230115_143022_11_001.insv",   # Insta360 proxy
    "IMG_0001.MP4", "random.mp4", "notes.txt", "._2026_1204_175347_034275PF.MP4",
])
def test_names_skipped(name):
    assert parse_name(name) is None


def test_file_time_cameras(tmp_path):
    """Garmin and GoPro names carry no time: modification time minus duration."""
    p = write_mp4(tmp_path / "DCIM" / "105UNSVD" / "GRMN0042.MP4", seconds=60)
    end = datetime(2023, 1, 15, 14, 31, 22)
    os.utime(p, (end.timestamp(), end.timestamp()))
    c = parse_name(p, tmp_path / "DCIM")
    assert c.brand == "Garmin" and c.time_from_file and c.seq == 42
    assert c.start == datetime(2023, 1, 15, 14, 30, 22)
    g = write_mp4(tmp_path / "DCIM" / "100GOPRO" / "GX020123.MP4", seconds=10)
    os.utime(g, (end.timestamp(), end.timestamp()))
    c = parse_name(g)
    assert c.brand == "GoPro" and c.seq == 12302 and c.start == datetime(2023, 1, 15, 14, 31, 12)
    saved = write_mp4(tmp_path / "DCIM" / "100EVENT" / "GRMN0043.MP4")
    assert parse_name(saved, tmp_path / "DCIM").locked


# ------------------------------------------------------------------ cards
def touch(p: Path, data: bytes = b"x") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_scan_blackvue_card(tmp_path):
    rec = tmp_path / "BlackVue" / "Record"
    for n in ("20230115_143022_NF.mp4", "20230115_143022_NR.mp4", "20230115_143122_NF.mp4",
              "20230115_143122_NFS.mp4", "20230115_143222_EF.mp4", "20230115_143022_NF.gps",
              "20230115_143022_NF.3gf", "20230115_143022_NF.thm"):
        touch(rec / n)
    clips = scan_card(tmp_path)
    assert [(c.start.minute, c.camera, c.locked) for c in clips] == \
        [(30, "F", False), (30, "R", False), (31, "F", False), (32, "F", True)]
    assert volumes.card_brand(tmp_path) == "BlackVue" and volumes.is_dashcam_card(tmp_path)


def test_scan_tesla_card(tmp_path):
    tc = tmp_path / "TeslaCam"
    name = "2023-01-15_14-30-22-{}.mp4"
    for cam in ("front", "back", "left_repeater"):
        touch(tc / "RecentClips" / name.format(cam))
        touch(tc / "SavedClips" / "2023-01-15_14-31-00" / name.format(cam))
    touch(tc / "SavedClips" / "2023-01-15_14-31-00" / "event.json", b"{}")
    touch(tc / "SentryClips" / "2023-01-15_22-00-00" / "2023-01-15_21-59-00-front.mp4")
    clips = scan_card(tmp_path)
    # RecentClips copies of saved clips are the same recording: kept once, locked.
    assert sorted((c.camera, c.locked, c.kind) for c in clips) == [
        ("F", True, "drive"), ("F", True, "parking"), ("LR", True, "drive"), ("R", True, "drive")]
    assert volumes.card_brand(tmp_path) == "Tesla"


def test_card_detection(tmp_path):
    garmin = tmp_path / "garmin"
    touch(garmin / "DCIM" / "105UNSVD" / "GRMN0001.MP4")
    assert volumes.card_brand(garmin) == "Garmin"
    insta = tmp_path / "insta"
    touch(insta / "DCIM" / "Camera01" / "VID_20230115_143022_00_001.insv")
    assert volumes.is_dashcam_card(insta)
    seventy = tmp_path / "70mai"
    touch(seventy / "Normal" / "Front" / "NO20230115-143022-000123F.mp4")
    assert volumes.card_brand(seventy) == "70mai"
    thinkware = tmp_path / "tw"
    touch(thinkware / "cont_rec" / "REC_2023_01_15_14_30_22_F.MP4")
    assert volumes.is_dashcam_card(thinkware)
    gopro = tmp_path / "gopro"
    touch(gopro / "DCIM" / "100GOPRO" / "GX010001.MP4")
    assert volumes.card_brand(gopro) == "GoPro"  # supported, so detected too
    # Phones are not dashcam cards.
    phone = tmp_path / "phone"
    touch(phone / "DCIM" / "100APPLE" / "IMG_0001.MOV")
    stamped = tmp_path / "stamped"
    touch(stamped / "DCIM" / "Camera" / "20230115_143022.mp4")
    for p in (phone, stamped):
        assert not volumes.is_dashcam_card(p), p


def test_unknown_camera_fallback(tmp_path):
    a = write_mp4(tmp_path / "DCIM" / "100MEDIA" / "CLIP0001.MP4", seconds=60)
    b = write_mp4(tmp_path / "DCIM" / "100MEDIA" / "Locked" / "CLIP0002.MP4", seconds=60)
    for i, p in enumerate((a, b)):
        ts = datetime(2023, 1, 15, 14, 31 + i).timestamp()
        os.utime(p, (ts, ts))
    clips = scan_card(tmp_path)
    assert [(c.path.name, c.start.minute, c.locked, c.brand) for c in clips] == [
        ("CLIP0001.MP4", 30, False, "Unknown camera"), ("CLIP0002.MP4", 31, True, "Unknown camera")]
    assert scan_card(tmp_path, fallback=False) == []
    # Once anything is recognised, unknown files are ignored as before.
    touch(tmp_path / "DCIM" / "Movie" / "2026_1204_165445_034264F.MP4")
    assert [c.brand for c in scan_card(tmp_path)] == ["Viofo / Novatek"]


# ------------------------------------------------------------------ GPS formats
def test_mp4_tracks_and_duration(tmp_path):
    p = write_mp4(tmp_path / "a.mp4", seconds=2.5,
                  tracks=[(b"meta", b"gpmd", [b"aaaa", b"bbbbbb"], 1000)])
    assert mp4.duration(p) == 2.5
    (tr,) = mp4.tracks(p)
    assert tr.handler == b"meta" and tr.codec == b"gpmd"
    assert [d for _t, d in mp4.samples(p, tr)] == [b"aaaa", b"bbbbbb"]
    assert tr.times == [0.0, 1.0]


def test_blackvue_sidecar_and_glitch_filter(tmp_path):
    clip = write_mp4(tmp_path / "BlackVue" / "Record" / "20230115_143022_NF.mp4")
    ms = int(T0.timestamp() * 1000)
    lines = []
    for i, (t, lat, lon) in enumerate(drive(6)):
        if i == 3:
            lat += 10  # a 1000 km jump for one second: a glitch
        lines.append(f"[{ms + i * 1000}]{nmea_rmc(t, lat, lon)}")
        lines.append(f"[{ms + i * 1000}]$GPGGA,{t:%H%M%S}.00,3944.352,N,10459.418,W,1,08,0.9,1609,M,,M,,*47")
    clip.with_suffix(".gps").write_text("\n".join(lines) + "\n")
    track = gps.read_track(clip)
    valid = [f for f in track if f.valid]
    assert [f.index for f in valid] == [0, 1, 2, 4, 5]  # glitch dropped by the shared filter
    assert valid[0].utc == T0 and valid[1].speed_kmh == pytest.approx(20 * 1.852, rel=0.01)


def test_gpx_sidecar(tmp_path):
    clip = write_mp4(tmp_path / "x" / "dashcam_20230115_143022.mp4")
    pts = "".join(f'<trkpt lat="{lat}" lon="{lon}"><time>{t:%Y-%m-%dT%H:%M:%SZ}</time>'
                  f"<speed>10</speed></trkpt>" for t, lat, lon in drive())
    clip.with_suffix(".gpx").write_text(f"<gpx><trk><trkseg>{pts}</trkseg></trk></gpx>")
    assert_track(gps.read_track(clip), kmh=36.0)


def test_nmea_box_in_file(tmp_path):
    ms = int(T0.timestamp() * 1000)
    text = "".join(f"[{ms + i * 1000}]{nmea_rmc(t, lat, lon)}\r\n" for i, (t, lat, lon) in enumerate(drive()))
    clip = write_mp4(tmp_path / "20230115_143022_NF.mp4", extra_top=box(b"gps ", text.encode()))
    assert_track(gps.read_track(clip), kmh=20 * 1.852)
    assert gpsread.read_points(clip)[0] == "nmea box"


def test_text_track_nmea(tmp_path):
    samples = []
    for t, lat, lon in drive():
        s = nmea_rmc(t, lat, lon).encode()
        samples.append(struct.pack(">H", len(s)) + s)
    clip = write_mp4(tmp_path / "2023_0115_143022.MOV", tracks=[(b"sbtl", b"tx3g", samples, 1000)])
    assert_track(gps.read_track(clip))


def klv(key: bytes, typ: bytes, size: int, rep: int, payload: bytes) -> bytes:
    pad = (-len(payload)) % 4
    return key + typ + bytes([size]) + struct.pack(">H", rep) + payload + b"\0" * pad


def gpmf_sample(t, lat, lon, mps):
    scal = klv(b"SCAL", b"l", 4, 5, struct.pack(">5l", 10_000_000, 10_000_000, 1000, 1000, 100))
    gpsu = klv(b"GPSU", b"U", 16, 1, f"{t:%y%m%d%H%M%S}.000".encode())
    gpsf = klv(b"GPSF", b"L", 4, 1, struct.pack(">L", 3))
    rows = struct.pack(">5l", round(lat * 1e7), round(lon * 1e7), 1609000, round(mps * 1000), 0) * 3
    gps5 = klv(b"GPS5", b"l", 20, 3, rows)
    strm = klv(b"STRM", b"\0", 1, len(gpsf + gpsu + scal + gps5), gpsf + gpsu + scal + gps5)
    return klv(b"DEVC", b"\0", 1, len(strm), strm)


def test_gopro_gpmf(tmp_path):
    samples = [gpmf_sample(t, lat, lon, 10.0) for t, lat, lon in drive()]
    clip = write_mp4(tmp_path / "GX010001.MP4", tracks=[(b"meta", b"gpmd", samples, 1001)])
    track = gps.read_track(clip)
    assert_track(track, kmh=36.0)
    assert track[0].utc == T0


def test_freegps_without_index_atom(tmp_path):
    blocks = [synthetic.gps_block(t.replace(tzinfo=None), lat, lon, 40.0) for t, lat, lon in drive()]
    ftyp = box(b"ftyp", b"isom\0\0\0\0isom")
    # Blocks inside mdat between some "video" bytes, no ``gps `` atom in moov.
    mdat = box(b"mdat", b"\x11" * 5000 + b"".join(blocks) + b"\x22" * 3000)
    clip = tmp_path / "2023_0115_143022_001.MOV"
    clip.write_bytes(ftyp + mdat + box(b"moov", mvhd(5)))
    assert_track(gps.read_track(clip), kmh=40.0)


def test_novatek_names_never_scanned(tmp_path, monkeypatch):
    """The user's camera keeps its old path: no atom means no GPS, no scan."""
    monkeypatch.setattr(gpsread, "read_freegps_scan", lambda p: pytest.fail("scanned"))
    monkeypatch.setattr(gpsread, "read_exiftool", lambda p: pytest.fail("exiftool"))
    clip = write_mp4(tmp_path / "2026_1204_200000_034210PF.MP4")
    assert gps.read_track(clip) == []


def nal_sei(meta: bytes) -> bytes:
    payload = b"\x42\x42\x42\x69" + meta
    body = bytes([0x06, 0x05, len(payload)]) + payload + b"\x80"
    # emulation prevention: 00 00 0x -> 00 00 03 0x
    out, zeros = bytearray(), 0
    for b in body[:2]:
        out.append(b)
    for b in body[2:]:
        if zeros >= 2 and b <= 3:
            out.append(3)
            zeros = 0
        out.append(b)
        zeros = zeros + 1 if b == 0 else 0
    return bytes(out)


def tesla_meta(lat, lon, mps, heading):
    def tag(fn, wt):
        return bytes([(fn << 3) | wt])
    return (tag(1, 0) + b"\x01" + tag(4, 5) + struct.pack("<f", mps)
            + tag(11, 1) + struct.pack("<d", lat) + tag(12, 1) + struct.pack("<d", lon)
            + tag(13, 1) + struct.pack("<d", heading))


def test_tesla_sei(tmp_path):
    frames = []
    for t, lat, lon in drive():
        for k in range(3):  # 3 "frames" a second, each with its SEI
            sei = nal_sei(tesla_meta(lat, lon, 15.0, 92.5))
            pic = b"\x65" + b"\0\0\0\x01" * 4  # IDR slice, after the SEI
            frames.append(struct.pack(">I", len(sei)) + sei + struct.pack(">I", len(pic)) + pic)
    clip = write_mp4(tmp_path / "2023-01-15_14-30-22-front.mp4", seconds=5,
                     tracks=[(b"vide", b"avc1", frames, 333)])
    track = gps.read_track(clip)
    assert_track(track, kmh=54.0)
    assert track[0].bearing == pytest.approx(92.5)
    assert gpsread.read_points(clip)[0] == "tesla sei"


def test_tesla_without_sei_has_no_gps(tmp_path):
    pic = b"\x65" + b"\0" * 10
    clip = write_mp4(tmp_path / "2023-01-15_14-30-22-back.mp4",
                     tracks=[(b"vide", b"avc1", [struct.pack(">I", len(pic)) + pic] * 3, 333)])
    assert gps.read_track(clip) == []


def insta360_trailer(records: dict[int, bytes]) -> bytes:
    """Records laid out as data + (id, len) footer, last footer in the 78-byte tail."""
    body = b""
    items = list(records.items())
    for rid, data in items[:-1]:
        body += data + struct.pack("<HI", rid, len(data))
    rid, data = items[-1]
    body += data
    total = len(body) + 78
    tail = struct.pack("<HI", rid, len(data)) + b"\0" * 32 + struct.pack("<I", total)
    tail += b"\0" * (78 - 32 - len(tail)) + gpsread.INSTA_MAGIC
    assert len(tail) == 78
    return body + tail


def test_insta360_trailer_gps(tmp_path):
    recs = b""
    for t, lat, lon in drive():
        recs += struct.pack("<IIHc", int(t.timestamp()), 0, 0, b"A")
        recs += struct.pack("<dc", abs(lat), b"N") + struct.pack("<dc", abs(lon), b"W")
        recs += struct.pack("<3d", 12.5, 180.0, 1609.0)
    recs += struct.pack("<IIHc", 0, 0, 0, b"V") + b"\0" * 42  # no fix
    clip = write_mp4(tmp_path / "VID_20230115_143022_00_001.insv",
                     extra_top=insta360_trailer({0x101: b"\x0a\x03X3!", 0x700: recs}))
    track = gps.read_track(clip)
    assert_track(track, kmh=45.0)
    assert track[0].utc == T0


def test_exiftool_fallback(tmp_path, monkeypatch):
    clip = write_mp4(tmp_path / "GRMN0001.MP4")
    out = [{"SourceFile": str(clip),
            **{f"Doc{i + 1}:{k}": v for i, (t, lat, lon) in enumerate(drive())
               for k, v in (("SampleTime", float(i)), ("GPSLatitude", lat), ("GPSLongitude", lon),
                            ("GPSSpeed", 50.0), ("GPSDateTime", f"{t:%Y:%m:%d %H:%M:%S}Z"))}}]
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, json.dumps(out).encode(), b"")

    monkeypatch.setenv("BDC_EXIFTOOL", str(clip))  # any existing path
    monkeypatch.setattr(gpsread.subprocess, "run", fake_run)
    assert_track(gps.read_track(clip), kmh=50.0)
    assert "-ee" in calls[0]
    monkeypatch.setenv("BDC_EXIFTOOL", "0")
    assert gps.read_track(clip) == []


def test_import_keeps_gps_sidecars(tmp_path):
    card = tmp_path / "card"
    clip = write_mp4(card / "BlackVue" / "Record" / "20230115_143022_NF.mp4")
    ms = int(T0.timestamp() * 1000)
    clip.with_suffix(".gps").write_text(
        "".join(f"[{ms + i * 1000}]{nmea_rmc(t, lat, lon)}\n" for i, (t, lat, lon) in enumerate(drive())))
    lib = core.Library(tmp_path / "lib")
    res = core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    assert res.ok and res.copied == 1
    dst = lib.root / "DCIM" / "BlackVue" / "Record"
    assert (dst / "20230115_143022_NF.gps").exists()
    (c,) = lib.clips()
    assert c.gps_points == 5
    chk = core.check_card(card, lib, log=lambda s: None)
    assert chk.safe and not chk.unknown
    (dst / "20230115_143022_NF.gps").unlink()
    assert not core.check_card(card, lib, log=lambda s: None).safe
    # Importing again restores it.
    core.run_import(core.plan_import(card, lib, reserve_gb=0), log=lambda s: None)
    assert (dst / "20230115_143022_NF.gps").exists()
