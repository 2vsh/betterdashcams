"""End-to-end tests on a generated dashcam card (see betterdashcams/synthetic.py).

The card is real MP4 footage with embedded Novatek GPS, a locked clip with a
hard brake and a horn, speech-like audio, a muted mic, a parking clip with a
bang, a photo and macOS junk. Each test runs a whole feature on it, the way
the app does, and checks the result against what the generator put there.
"""
import datetime as dt
import json
import shutil
import subprocess

import pytest

from betterdashcams import synthetic
from betterdashcams.cli import main
from betterdashcams.clips import filter_clips, scan_card
from betterdashcams.combine.trips import group_trips
from betterdashcams.highlights import audio, gps

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                reason="needs ffmpeg")


@pytest.fixture(scope="module")
def card(tmp_path_factory):
    return synthetic.default_card(tmp_path_factory.mktemp("synth") / "card")


@pytest.fixture()
def pristine(card):
    """Fails the test if anything wrote to the card."""
    def snap():
        return {str(p.relative_to(card.root)): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in card.root.rglob("*") if p.is_file()}
    before = snap()
    yield card
    assert snap() == before, "the card was modified"


def _duration(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return float(out.stdout)


def _streams(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    return sorted(out.stdout.split())


# ---------------------------------------------------------------- the card itself

def test_card_files_are_valid_dashcam_mp4s(card):
    for spec in card.clips:
        p = card.path(spec)
        assert _streams(p) == ["audio", "video"], p
        assert abs(_duration(p) - spec.seconds) < 0.3
        tag = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                              "format_tags=creation_time", "-of", "csv=p=0", str(p)],
                             capture_output=True, text=True).stdout.strip()
        end = spec.start + dt.timedelta(seconds=spec.seconds)
        assert tag.startswith(f"{end:%Y-%m-%dT%H:%M:%S}")  # clip END, like the camera
    assert card.path(card.photos[0]).read_bytes()[:2] == b"\xff\xd8"


def test_scan_finds_every_clip_in_recording_order(pristine):
    card = pristine
    clips = scan_card(card.root, photos=True)
    assert [c.seq for c in clips] == [100, 101, 102, 103, 104, 105, 106, 107]
    by = {c.seq: c for c in clips}
    assert by[101].locked and by[101].path.parent.name == "RO"
    assert by[106].kind == "parking" and by[103].kind == "photo"
    assert sum(c.locked for c in clips) == 1
    assert not any(c.path.name.startswith("._") for c in clips)


def test_embedded_gps_reads_back(card):
    for spec in card.clips:
        track = gps.read_track(card.path(spec))
        if not spec.has_gps_atom:
            assert track == []
            continue
        assert len(track) == spec.seconds
        want = [None] * spec.seconds if not spec.speeds else spec.speeds
        got = [round(f.speed_kmh, 1) if f.valid else None for f in track]
        assert got == pytest.approx(want, abs=0.05)
        valid = [f for f in track if f.valid]
        if valid:
            assert gps.camera_utc_offset(track, spec.start) == dt.timedelta(hours=-6)
            assert abs(valid[0].lat - card.origin[0]) < 0.05
            assert abs(valid[0].lon - card.origin[1]) < 0.05
            first = valid[0]
            assert first.utc.replace(tzinfo=None) == spec.start + dt.timedelta(hours=6, seconds=first.index)


def test_audio_levels(card):
    def events(seq):
        return audio.detect_loud(audio.loudness_db(card.path(card.clip(seq))))
    horn = events(101)
    assert len(horn) == 1 and abs(horn[0].offset - card.facts["horn"]["at"]) < 0.8
    bang = events(106)
    assert len(bang) == 1 and abs(bang[0].offset - card.facts["bang"]["at"]) < 0.8
    assert events(100) == []                      # speech is not a loud spike
    muted = audio.loudness_db(card.path(card.clip(card.facts["muted"])))
    assert max(muted) < -55


# ---------------------------------------------------------------- features

def test_trips(pristine):
    card = pristine
    clips = scan_card(card.root)
    drive = group_trips(filter_clips(clips))
    assert len(drive) == card.facts["drive_trips"]
    assert [len(t.clips) for t in drive] == [3, 2, 1]
    assert drive[0].locked_count == 1
    parking = group_trips(filter_clips(clips, kinds=("parking",)))
    assert len(parking) == card.facts["parking_trips"]


def test_combine_cli(pristine, tmp_path):
    card = pristine
    out = tmp_path / "combined"
    assert main(["combine", str(card.root), "-o", str(out), "--date", "2026-12-04"]) == 0
    videos = sorted(out.glob("*.mp4"))
    assert [v.name for v in videos] == ["trip_2026-12-04_165400_F.mp4",
                                        "trip_2026-12-04_171000_F.mp4"]
    assert abs(_duration(videos[0]) - 60) < 0.5 and abs(_duration(videos[1]) - 40) < 0.5
    assert _streams(videos[0]) == ["audio", "video"]
    meta = json.loads(videos[0].with_suffix(".json").read_text())
    assert [c["seq"] for c in meta["clips"]] == [100, 101, 102]
    assert [c["offset"] for c in meta["clips"]] == pytest.approx([0, 20, 40], abs=0.2)
    assert [c["locked"] for c in meta["clips"]] == [False, True, False]
    # The GPS survives combining: in the sidecar and as a GPX track.
    assert [len(c.get("gps", {}).get("fixes", [])) for c in meta["clips"]] == [17, 20, 20]
    assert videos[0].with_suffix(".gpx").read_text().count("<trkpt") == 57
    assert not videos[1].with_suffix(".gpx").exists()       # no fix on trip 2
    # Players show the recording date: the trip start in UTC (camera clock is UTC-6).
    tag = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags=creation_time",
                          "-of", "csv=p=0", str(videos[0])], capture_output=True, text=True).stdout
    assert tag.startswith("2026-12-04T22:54:00")


def test_highlights_cli(pristine, tmp_path):
    card = pristine
    out = tmp_path / "hl"
    assert main(["highlights", str(card.root), "-o", str(out), "--kind", "all",
                 "--pre", "3", "--post", "3"]) == 0
    doc = json.loads((out / "highlights.json").read_text())
    moments = doc["moments"]
    assert len(moments) == 2
    crash, parked = moments
    # Hard brake and horn in the locked clip merge into one moment.
    assert crash["kinds"] == ["braking", "loud"] and crash["locked"] and not crash["parking"]
    brake = next(e for e in crash["events"] if e["kind"] == "braking")
    lo, hi = card.facts["brake"]["at"]
    assert brake["clip"].endswith(card.clip(101).name) and lo <= brake["offset"] <= hi
    assert brake["extra"]["from_kmh"] == 60 and brake["extra"]["g"] > 0.35
    assert parked["kinds"] == ["loud"] and parked["parking"]
    for m in moments:
        video = out / m["video"]
        assert video.is_file() and 4 < _duration(video) < 12
    # Date filter: the next day has nothing worth a highlight.
    out2 = tmp_path / "hl2"
    assert main(["highlights", str(card.root), "-o", str(out2), "--date", "2026-12-05",
                 "--no-cut"]) == 0
    assert json.loads((out2 / "highlights.json").read_text())["moments"] == []


def test_import_into_library(pristine, tmp_path):
    from betterdashcams.importer import core
    card = pristine
    lib = core.Library(tmp_path / "lib")
    plan = core.plan_import(card.root, lib, reserve_gb=0)
    res = core.run_import(plan, card_label="SYNTH", log=lambda s: None)
    assert res.ok and res.copied == 8 and res.new_photos == 1
    assert res.dates == ["2026-12-04", "2026-12-05"]
    lib = core.Library(lib.root)
    assert sorted(c.name for c in lib.clips()) == sorted(c.name for c in card.clips)
    for spec in card.clips:
        lc = lib.get(spec.name[:-4])
        assert lc is not None, spec.name
        has_fix = spec.seq in card.facts["gps_seqs"]
        assert (lc.gps_points > 0) == has_fix, spec.name
        if has_fix:
            assert lc.utc_offset_hours == -6
    assert lib.get(card.clip(101).name[:-4]).locked
    assert core.check_card(card.root, lib, log=lambda s: None).safe
    # A second import finds nothing new.
    again = core.run_import(core.plan_import(card.root, lib, reserve_gb=0), log=lambda s: None)
    assert again.copied == 0 and again.skipped == 8


def test_viewer_trip_data(pristine, tmp_path):
    from betterdashcams.viewer.markers import load_trip_data
    from betterdashcams.viewer.timeline import from_clips, from_combined
    card = pristine
    trip = group_trips(filter_clips(scan_card(card.root)))[0]
    tl = from_clips(trip.clips)
    assert tl.duration == pytest.approx(60, abs=0.5)
    hl = tmp_path / "hl"
    assert main(["highlights", str(card.root), "-o", str(hl), "--no-cut"]) == 0
    data = load_trip_data(tl, highlights=hl)
    lanes = {}
    for mk in data.markers:
        lanes.setdefault(mk.lane, []).append(mk)
    assert {"brake", "locked", "loud", "moment"} <= set(lanes)
    lo, hi = card.facts["brake"]["at"]
    assert 20 + lo <= lanes["brake"][0].t <= 20 + hi
    assert lanes["locked"][0].t == pytest.approx(20, abs=0.3)
    assert lanes["loud"][0].t == pytest.approx(20 + card.facts["horn"]["at"], abs=0.8)
    assert data.gps_clips == 3
    assert data.fix_at(1) is None                      # no fix yet in the first seconds
    assert data.fix_at(25).speed_kmh == pytest.approx(60, abs=0.1)
    # 50 km/h for 16 s, 60 then braking, then speeding up: about 0.7 km.
    assert 0.4 < data.distance_km < 1.0

    # Same trip through a combined video and its sidecar.
    out = tmp_path / "combined"
    assert main(["combine", str(card.root), "-o", str(out), "--date", "2026-12-04"]) == 0
    ctl = from_combined(out / "trip_2026-12-04_165400_F.mp4")
    assert [s.stem for s in ctl.segments] == [c.path.stem for c in trip.clips]
    cdata = load_trip_data(ctl, highlights=hl)
    assert [m.t for m in cdata.markers if m.lane == "brake"] == \
        [m.t for m in lanes["brake"]]


def test_map_routes(pristine, tmp_path, monkeypatch):
    from betterdashcams.mapview.routes import build_routes
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))
    card = pristine
    routes = build_routes(scan_card(card.root))
    assert len(routes) == 4                          # three drives and the parking clip
    first = routes[0]
    assert first.gps_clips == 3 and len(first.points) == 57   # 3 no-fix seconds
    assert first.max_kmh == pytest.approx(60, abs=0.1)
    assert [e.lane for e in first.events if e.lane == "brake"] == ["brake"]
    assert routes[1].points == []                    # trip with no GPS fix


def test_transcribe_audio_path(card):
    np = pytest.importorskip("numpy")
    from betterdashcams.transcribe.audio import load_audio
    from betterdashcams.transcribe.engine import Settings, transcribe_audio

    class Fake:
        calls = 0

        def transcribe(self, audio, **kw):
            Fake.calls += 1
            return iter(()), None

    speech = load_audio(card.path(card.clip(100)))
    assert len(speech) == pytest.approx(20 * 16000, rel=0.02)
    assert np.abs(speech).max() > 0.05
    assert not transcribe_audio(Fake(), speech, Settings()).get("silent")
    muted = load_audio(card.path(card.clip(card.facts["muted"])))
    assert transcribe_audio(Fake(), muted, Settings())["silent"]
    assert Fake.calls == 1                           # Whisper is skipped on the muted clip


def test_demo_card_cli(tmp_path):
    assert main(["demo-card", str(tmp_path / "demo"), "--seconds", "6"]) == 0
    clips = scan_card(tmp_path / "demo")
    assert len(clips) == 7 and all(abs(_duration(c.path) - 6) < 0.3 for c in clips)


# ---------------------------------------------------------------- desktop app

def test_gui_scans_card_and_viewer_shows_events(card, tmp_path, monkeypatch):
    import os
    import time
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    pytest.importorskip("PySide6.QtMultimedia")
    from PySide6.QtCore import QSettings
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.viewer import ViewerPage

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("betterdashcams-tests")
    app.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    monkeypatch.setenv("BDC_CACHE_DIR", str(tmp_path / "cache"))

    def wait(cond, timeout=20):
        end = time.time() + timeout
        while time.time() < end and not cond():
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        return cond()

    win = MainWindow()
    try:
        win.ctx.set_card(str(card.root))
        assert wait(lambda: win.ctx.scan is not None)
        assert len(win.ctx.scan.videos) == len(card.clips)
        from betterdashcams.gui.pages.combine import CombinePage
        combine_page = next(p for p in win.pages if isinstance(p, CombinePage))
        assert [len(t.clips) for t in combine_page.trips][:3] == [3, 2, 1]

        page = next(p for p in win.pages if isinstance(p, ViewerPage))
        win.nav.setCurrentRow(win.pages.index(page))
        first = next(i for i in range(page.trip_box.count())   # newest trip is listed first
                     if page.trip_box.itemText(i).startswith("#1 "))
        page.trip_box.setCurrentIndex(first)
        page._trip_chosen()
        assert wait(lambda: page.tl is not None)
        assert [s.locked for s in page.tl.segments] == [False, True, False]
        assert wait(lambda: page.data.lane_counts()["brake"] == 1)
        assert page.data.lane_counts()["locked"] == 1
        assert page.data.gps_clips == 3
    finally:
        win.close()
        QSettings().clear()
