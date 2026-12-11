"""Event search without the real models: a fake embedder that maps a frame to
its average colour, so 'red' finds red frames. Needs numpy, pillow and ffmpeg."""

import json
import os
import shutil
import subprocess
import time

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("PIL")
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")

from betterdashcams.search import build, frames, query  # noqa: E402
from betterdashcams.search.index import Index  # noqa: E402
from betterdashcams.search.setup import cuda_tags  # noqa: E402

COLORS = {"red": (1, 0, 0), "green": (0, 1, 0), "blue": (0, 0, 1)}


class FakeEmbedder:
    model_id = "fake/colour"
    device = "cpu"

    def images(self, images):
        v = np.array([im.reshape(-1, 3).mean(0) for im in images], np.float32) + 1e-3
        return (v / np.linalg.norm(v, axis=1, keepdims=True)).astype(np.float16)

    def text(self, q):
        v = np.array(next((c for k, c in COLORS.items() if k in q), (1, 1, 1)), np.float32) + 1e-3
        return v / np.linalg.norm(v)

    def probability(self, cos):
        return np.asarray(cos)


def _video(path, colors, secs_each=3):
    """A clip whose colour changes every few seconds, one keyframe per second."""
    parts = "".join(f"color=c={c}:size=320x180:rate=10:d={secs_each}[v{i}];"
                    for i, c in enumerate(colors))
    chain = "".join(f"[v{i}]" for i in range(len(colors)))
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-filter_complex",
                    f"{parts}{chain}concat=n={len(colors)}:v=1:a=0[out]", "-map", "[out]",
                    "-c:v", "libx264", "-g", "10", "-pix_fmt", "yuv420p", str(path)], check=True)


@pytest.fixture()
def card(tmp_path):
    movie = tmp_path / "card" / "DCIM" / "Movie"
    (movie / "RO").mkdir(parents=True)
    _video(movie / "2026_1204_125413_034200F.MP4", ["blue", "red", "blue"])
    _video(movie / "RO" / "2026_1204_125422_034201F.MP4", ["green", "green", "red"])
    return tmp_path / "card"


@needs_ffmpeg
def test_sample_keyframes_and_window(tmp_path):
    p = tmp_path / "a.mp4"
    _video(p, ["red", "blue"])
    f = frames.sample(p, 1.0)
    assert f.mode == "keyframes" and len(f.times) == 6
    assert f.times[:3] == [0.0, 1.0, 2.0]
    assert f.images[0][..., 0].mean() > 200  # red
    w = frames.window(p, 2.0, 5.0, count=3)
    assert len(w.images) == 3 and abs(w.times[0] - 2.0) < 0.01


def test_thin():
    assert frames.thin([0, 0.5, 1.0, 1.4, 2.0, float("nan"), 3.1], 1.0) == [0, 2, 4, 6]


@needs_ffmpeg
def test_index_search_and_markers(card, tmp_path):
    from betterdashcams.clips import scan_card
    idx_dir = tmp_path / "idx"
    items = build.items_from_clips(scan_card(card))
    logs = []
    c = build.build(items, idx_dir, FakeEmbedder(), log=logs.append)
    assert c["done"] == 2 and c["failed"] == 0 and any(l.startswith("[2/2]") for l in logs)
    # Second run skips everything.
    assert build.build(items, idx_dir, FakeEmbedder(), log=logs.append)["done"] == 0

    idx = Index(idx_dir)
    assert len(idx.sources) == 2 and len(idx) == 18
    moments = query.search(idx, FakeEmbedder(), "a red car", top=5)
    reds = moments[:2]
    # The two red stretches, merged into one moment each, best first.
    assert {(m.stem, int(m.start), int(m.end)) for m in reds} == {
        ("2026_1204_125413_034200F", 3, 6), ("2026_1204_125422_034201F", 6, 9)}
    m = next(m for m in reds if m.locked)
    # The peak is any frame of the red stretch (equal scores; which one wins
    # depends on the platform's decoder), the marker spans the whole stretch.
    assert "2026-12-04T12:54:28" <= m.time <= "2026-12-04T12:54:30" and m.kind == "drive"
    mk = m.marker()
    assert mk["kind"] == "search" and mk["label"] == "a red car" and mk["source"].endswith("034201F.MP4")
    assert mk["duration"] == pytest.approx(3.0)
    assert mk["offset"] == pytest.approx(6.0) and mk["time"] == "2026-12-04T12:54:28"

    only_locked = query.search(idx, FakeEmbedder(), "red", filters=query.Filters(locked_only=True))
    assert {m.stem for m in only_locked} == {"2026_1204_125422_034201F"}
    # No GPS in these clips, so any speed filter drops everything.
    assert query.search(idx, FakeEmbedder(), "red", filters=query.Filters(max_speed=5)) == []

    # Map onto a combined video via its sidecar.
    side = tmp_path / "trip_x_F.json"
    side.write_text(json.dumps({"clips": [
        {"file": str(items[0].path), "offset": 0.0, "start": "2026-12-04T12:54:13", "duration": 9},
        {"file": str(items[1].path), "offset": 9.0, "start": "2026-12-04T12:54:22", "duration": 9}]}))
    mapped = query.map_to_combined(query.search(idx, FakeEmbedder(), "red", top=2), side)
    offs = sorted(m.combined_offset for m in mapped)
    assert offs[0] in (3.0, 4.0, 5.0) and offs[1] >= 15.0
    assert query.combined_stems(side) == {items[0].stem, items[1].stem, "trip_x_F"}


@needs_ffmpeg
def test_index_combined_video_maps_back_to_clips(tmp_path):
    vid = tmp_path / "trip_2026-12-04_1254_F.mp4"
    _video(vid, ["blue", "blue", "red"])
    vid.with_suffix(".json").write_text(json.dumps({"start": "2026-12-04T12:54:13", "camera": "F", "clips": [
        {"file": "/card/2026_1204_125413_034200F.MP4", "offset": 0.0, "start": "2026-12-04T12:54:13",
         "duration": 5, "locked": False},
        {"file": "/card/2026_1204_125430_034201F.MP4", "offset": 5.0, "start": "2026-12-04T12:54:30",
         "duration": 4, "locked": True}]}))
    it = build.item_from_video(vid)
    assert it.meta["kind"] == "combined" and it.meta["locked"]
    build.build([it], tmp_path / "idx", FakeEmbedder(), log=lambda _: None)
    m = query.search(Index(tmp_path / "idx"), FakeEmbedder(), "red", top=1)[0]
    # Red starts 6 s into the video = 1 s into the second clip, whose own clock starts 12:54:30.
    assert m.clip_source.endswith("034201F.MP4") and m.clip_offset == pytest.approx(1.0)
    assert m.time == "2026-12-04T12:54:31"


def test_cuda_tags():
    assert cuda_tags((12, 8))[0] == "cu128"
    assert cuda_tags((13, 0))[0] == "cu130"
    assert cuda_tags(None)[0] == "cu132"
    assert cuda_tags((11, 0)) == ["cu124"]


@needs_ffmpeg
def test_gui_search_page(card, tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    from betterdashcams.clips import scan_card
    from betterdashcams.gui import search_service
    from betterdashcams.gui.context import AppContext
    from betterdashcams.gui.pages.search import SearchPage

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("betterdashcams-tests")
    app.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    idx_dir = tmp_path / "idx"
    build.build(build.items_from_clips(scan_card(card)), idx_dir, FakeEmbedder(), log=lambda _: None)
    QSettings().setValue(search_service.SETTINGS_INDEX, str(idx_dir))

    svc = search_service.SearchService()
    svc.missing = lambda: []
    svc._embedder = lambda model_id, device: FakeEmbedder()
    monkeypatch.setattr(search_service, "_service", svc)

    ctx = AppContext()
    page = SearchPage(ctx)
    end = time.time() + 10
    while time.time() < end and page.index is None:
        app.processEvents()
    assert page.index is not None and len(page.index) == 18
    page.query.setText("red")
    page._search()
    end = time.time() + 10
    while time.time() < end and not page.moments:
        app.processEvents()
    assert page.gallery.count() == len(page.moments) >= 2
    assert page.table.rowCount() == page.gallery.count()
    got = []
    ctx.timeline_markers_added.connect(got.append)
    page.gallery.item(0).setSelected(True)
    page._add_to_timeline(page._selected())
    assert len(got) == 1 and got[0][0]["kind"] == "search" and len(ctx.timeline_markers) == 1

    # Parking only: this card has no parking clips, so nothing matches and
    # the status says how to index them.
    page.scope_kind.setCurrentText("Parking only")
    assert page._filters().parking is True
    page.moments = [None]
    page._search()
    end = time.time() + 10
    while time.time() < end and page.moments:
        app.processEvents()
    assert page.moments == [] and "Parking too" in page.status.text()
    page._save_settings()
    assert SearchPage(ctx).scope_kind.currentText() == "Parking only"
    QSettings().clear()


def test_is_parking():
    assert query.is_parking({"kind": "parking"})
    assert not query.is_parking({"kind": "drive"})
    assert query.is_parking({"kind": "combined", "trip_kind": "parking"})
    assert not query.is_parking({"kind": "combined", "trip_kind": "drive"})
    # Combined videos indexed before trip_kind was stored: judge by the clip names.
    assert query.is_parking({"kind": "combined", "clips": [
        {"file": "/c/DCIM/Movie/Parking/2026_1204_010000_000100PF.MP4"}]})
    assert not query.is_parking({"kind": "combined", "clips": [
        {"file": "/c/DCIM/Movie/2026_1204_010000_000100F.MP4"}]})
    assert not query.is_parking({"kind": "video"})


@needs_ffmpeg
def test_parking_only_scope(tmp_path):
    from betterdashcams.clips import scan_card
    movie = tmp_path / "card" / "DCIM" / "Movie"
    (movie / "Parking").mkdir(parents=True)
    _video(movie / "2026_1204_125413_034200F.MP4", ["red"], secs_each=2)
    _video(movie / "Parking" / "2026_1204_220000_034300PF.MP4", ["red"], secs_each=2)
    idx_dir = tmp_path / "idx"
    build.build(build.items_from_clips(scan_card(tmp_path / "card")), idx_dir, FakeEmbedder(),
                log=lambda _: None)
    idx = Index(idx_dir)

    def stems(parking):
        return {m.stem for m in query.search(idx, FakeEmbedder(), "red",
                                             filters=query.Filters(parking=parking))}
    assert stems(None) == {"2026_1204_125413_034200F", "2026_1204_220000_034300PF"}
    assert stems(True) == {"2026_1204_220000_034300PF"}
    assert stems(False) == {"2026_1204_125413_034200F"}


def test_search_cli_parking_flags():
    import argparse
    from betterdashcams.search.command import add_parser
    p = argparse.ArgumentParser()
    add_parser(p.add_subparsers())
    assert p.parse_args(["search", "x", "--parking-only"]).parking is True
    assert p.parse_args(["search", "x", "--driving-only"]).parking is False
    assert p.parse_args(["search", "x"]).parking is None
    with pytest.raises(SystemExit):
        p.parse_args(["search", "x", "--parking-only", "--driving-only"])


def test_gui_search_page_empty_index(tmp_path, monkeypatch):
    """No clips indexed: the page says so, offers Index card, and Search explains itself."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    from betterdashcams.gui import search_service
    from betterdashcams.gui.context import AppContext
    from betterdashcams.gui.pages.search import SearchPage

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    app.setOrganizationName("betterdashcams-tests")
    app.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    (tmp_path / "idx").mkdir()
    QSettings().setValue(search_service.SETTINGS_INDEX, str(tmp_path / "idx"))
    svc = search_service.SearchService()
    svc.missing = lambda: []
    svc._embedder = lambda model_id, device: FakeEmbedder()
    monkeypatch.setattr(search_service, "_service", svc)

    ctx = AppContext()
    page = SearchPage(ctx)
    end = time.time() + 10
    while time.time() < end and (page.index is None or page._index_loading):
        app.processEvents()
    assert page.index is not None and len(page.index) == 0
    assert not page.empty_box.isHidden() and "No clips indexed yet" in page.empty_msg.text()
    assert not page.search_btn.isEnabled() and page.empty_index_btn.isEnabled()

    bar = []
    ctx.status.connect(bar.append)
    page.query.setText("police")
    page._search()
    assert "no clips are indexed" in page.status.text() and bar and "Index card" in bar[-1]

    # No card picked: Index card now says what to do instead of silently failing.
    ctx.card = ""
    page._index_card()
    assert "Pick the card" in page.status.text()
    QSettings().clear()


# ------------------------------------------------------------------ faster decoding
def _clip(path, gop, secs=6, rate=10):
    """Colour changes each second; ``gop`` frames between keyframes."""
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=size=320x180:rate={rate}:d={secs}", "-c:v", "libx264",
                    "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0", "-bf", "0",
                    "-pix_fmt", "yuv420p", str(path)], check=True)


@needs_ffmpeg
def test_keyframe_plan_from_mp4_index(tmp_path):
    half, whole = tmp_path / "half.mp4", tmp_path / "whole.mp4"
    _clip(half, 5)    # keyframe every 0.5 s, like the Viofo
    _clip(whole, 10)  # every second
    assert frames.keyframe_plan(half, 1.0) == (0, 10, 2)
    assert frames.keyframe_plan(whole, 1.0) == (0, 10, 1)
    assert frames.keyframe_plan(whole, 0.3) is None  # sparser than asked
    bframes = tmp_path / "b.mp4"
    _video(bframes, ["red", "blue"])  # x264 default: B-frames -> keep the old path
    assert frames._video_track(bframes).reordered
    assert not frames._video_track(half).reordered
    (tmp_path / "x.mp4").write_bytes(b"not a video")
    assert frames.keyframe_plan(tmp_path / "x.mp4", 1.0) is None


@needs_ffmpeg
def test_dropping_extra_keyframes_gives_the_same_frames(tmp_path, monkeypatch):
    p = tmp_path / "half.mp4"
    _clip(p, 5)
    calls = []
    real = frames._run_pipe
    monkeypatch.setattr(frames, "_run_pipe", lambda *a, **k: calls.append(1) or real(*a, **k))
    fast = frames.sample(p, 1.0, hwaccel="none")
    assert calls, "packet-dropping path not used"
    monkeypatch.setitem(frames._pipe_ok, frames.require("ffmpeg"), False)
    plain = frames.sample(p, 1.0, hwaccel="none")
    assert fast.mode == plain.mode == "keyframes"
    assert fast.times == plain.times == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    assert all((a == b).all() for a, b in zip(fast.images, plain.images))


@needs_ffmpeg
def test_audio_still_saved_through_the_fast_path(tmp_path):
    from betterdashcams import decode
    p = tmp_path / "2026_1204_125413_034200F.MP4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=10:d=4", "-f", "lavfi", "-i",
                    "sine=frequency=440:sample_rate=16000:d=4", "-c:v", "libx264", "-g", "5", "-bf", "0",
                    "-c:a", "aac", "-shortest", str(p)], check=True)
    f = decode.frames(p, 1.0, hwaccel="none")
    assert len(f.times) == 4
    pcm, err = decode.audio(p)
    assert not err and len(pcm) > 16000 * 2 * 3


@needs_ffmpeg
def test_broken_hardware_decoder_falls_back_to_software(tmp_path, monkeypatch):
    p = tmp_path / "a.mp4"
    _clip(p, 5, secs=3)
    monkeypatch.setattr(frames, "_hw_bad", set())
    f = frames.sample(p, 1.0, hwaccel="no-such-decoder")
    assert len(f.times) == 3 and "no-such-decoder" in frames._hw_bad
    monkeypatch.setenv("BDC_HWACCEL", "no-such-decoder")
    assert frames.hw_method(p) is None  # remembered as broken
    monkeypatch.setenv("BDC_HWACCEL", "none")
    assert frames.hw_method(p) is None


@needs_ffmpeg
def test_auto_hwaccel_probe_is_cached(tmp_path, monkeypatch):
    p = tmp_path / "a.mp4"
    _clip(p, 10, secs=2)
    monkeypatch.setenv("BDC_HWACCEL", "auto")
    monkeypatch.setattr(frames, "_hw_cache", {})
    probes = []
    monkeypatch.setattr(frames, "_hw_works", lambda ff, m, path: probes.append(m) or False)
    assert frames.hw_method(p) is None and frames.hw_method(p) is None
    assert len(probes) == len(set(probes))  # each method probed once
    assert frames.hw_summary() == "software"


def test_decode_workers(monkeypatch):
    monkeypatch.setenv("BDC_INDEX_DECODERS", "3")
    assert build.decode_workers() == 3
    monkeypatch.setenv("BDC_INDEX_DECODERS", "junk")
    assert 2 <= build.decode_workers() <= 4


def test_embedder_tensor_preprocessing_matches_pil(tmp_path):
    torch = pytest.importorskip("torch")
    pytest.importorskip("torchvision")
    tf = pytest.importorskip("transformers")
    from betterdashcams.search.models import Embedder
    cfg = tf.SiglipConfig(
        text_config=dict(hidden_size=32, intermediate_size=64, num_hidden_layers=1,
                         num_attention_heads=2, vocab_size=100, max_position_embeddings=64),
        vision_config=dict(hidden_size=32, intermediate_size=64, num_hidden_layers=1,
                           num_attention_heads=2, image_size=64, patch_size=16))
    torch.manual_seed(0)
    tf.SiglipModel(cfg).save_pretrained(tmp_path)
    tokenizers = pytest.importorskip("tokenizers")
    tok = tokenizers.Tokenizer(tokenizers.models.WordLevel({"<pad>": 0, "<unk>": 1}, unk_token="<unk>"))
    tok.pre_tokenizer = tokenizers.pre_tokenizers.Whitespace()
    tf.SiglipProcessor(image_processor=tf.SiglipImageProcessor(size={"height": 64, "width": 64}),
                       tokenizer=tf.PreTrainedTokenizerFast(tokenizer_object=tok, pad_token="<pad>",
                                                           unk_token="<unk>")).save_pretrained(tmp_path)
    try:
        emb = Embedder(str(tmp_path), "cpu")
    except Exception as e:  # processor/tokenizer layout differs in this transformers
        pytest.skip(f"tiny model not loadable here: {e}")
    rng = np.random.default_rng(0)
    ims = [rng.integers(0, 255, (90, 160, 3), dtype=np.uint8) for _ in range(3)]
    a = emb.images(ims)
    emb._tensor_ok = False
    b = emb.images(ims)
    assert np.abs(a.astype(np.float32) - b.astype(np.float32)).max() < 2e-3


def test_360_clip_counts_once_in_index_stats(tmp_path):
    # A 360 clip is indexed once per flat view ("<stem>@rear"): the page still
    # counts it as one video with its footage once, and a card clip is "indexed"
    # only when every view is (a stopped run may have done just the front).
    from pathlib import Path

    from betterdashcams.clips import parse_name
    from betterdashcams.search.build import SEARCH_VIEWS
    from betterdashcams.search.index import video_key, write_entry

    def entry(stem, secs):
        write_entry(tmp_path, stem, {"model": FakeEmbedder.model_id, "duration": secs,
                                     "source": f"/card/{video_key(stem)}"},
                    times=[0.0, 1.0], emb=np.ones((2, 3)), speed=[np.nan, np.nan],
                    thumbs=[b"a", b"b"])
    entry("2026_1204_125413_034200F", 60)
    for v in SEARCH_VIEWS:
        entry(f"VID_20261208_181530_00_002@{v}", 900)
    entry("VID_20261208_182430_00_003@front", 600)
    idx = Index(tmp_path)
    st = idx.stats()
    assert (st["videos"], st["seconds"], st["videos_360"]) == (3, 60 + 900 + 600, 2)
    assert idx.views("VID_20261208_181530_00_002") == set(SEARCH_VIEWS)
    assert idx.views("2026_1204_125413_034200F") == {""}

    pytest.importorskip("PySide6.QtWidgets")
    from betterdashcams.gui.pages.search import _clip_name, card_clip_indexed
    cam = Path("/card/DCIM/Camera01")
    indexed = {n: card_clip_indexed(idx, parse_name(cam / n)) for n in (
        "VID_20261208_181530_00_002.insv", "VID_20261208_182430_00_003.insv",
        "2026_1204_125413_034200F.MP4", "2026_1204_125513_034201F.MP4")}
    assert list(indexed.values()) == [True, False, True, False]

    hit = query.Moment(query="a cyclist", source="/card/VID_20261208_181530_00_002.insv",
                       stem="VID_20261208_181530_00_002@rear", offset=5, start=5, end=6,
                       score=0.3, raw_score=0.3, prob=0.5, view="rear")
    assert _clip_name(hit) == "VID_20261208_181530_00_002.insv (rear view)"
    assert "seen in the rear view" in hit.marker()["note"]


# ---------------------------------------------------------------- Speed / Brake / Said columns

def _speed_entry(d, stem, start, speeds, kind="drive"):
    from betterdashcams.search.index import write_entry
    n = len(speeds)
    write_entry(d, stem, {"model": FakeEmbedder.model_id, "step": 1.0, "duration": float(n),
                          "source": f"/card/DCIM/Movie/{stem}.MP4", "start": start,
                          "kind": kind, "camera": "F", "braking": []},
                times=[float(i) for i in range(n)], emb=np.ones((n, 3)) / np.sqrt(3),
                speed=[np.nan if v is None else v for v in speeds], thumbs=[b"x"] * n)


def test_brake_across_two_clips_uses_the_trip_wide_detector(tmp_path):
    # 60 km/h to the end of one clip, then 30 -> 10 -> 5 in the next: on its
    # own the second clip only shows 0.35 g, over the trip it is a hard brake.
    _speed_entry(tmp_path, "2026_1204_125400_000100F", "2026-12-04T12:54:00", [60.0] * 10)
    _speed_entry(tmp_path, "2026_1204_125410_000101F", "2026-12-04T12:54:10",
                 [30.0, 10.0, 5.0] + [5.0] * 7)
    # Same speeds 10 minutes later in another trip: no brake there.
    _speed_entry(tmp_path, "2026_1204_130500_000102F", "2026-12-04T13:05:00",
                 [30.0, 10.0, 5.0] + [5.0] * 7)
    _speed_entry(tmp_path, "2026_1204_131000_000103F", "2026-12-04T13:10:00", [None] * 10)
    idx = Index(tmp_path)
    by_stem = dict(zip([s.stem for s in idx.sources], query.trip_brakes(idx)))
    b = by_stem["2026_1204_125410_000101F"]
    assert len(b) == 1 and b[0]["level"] in ("hard", "emergency") and -1 <= b[0]["offset"] <= 2
    # The clip before sees the same stop just past its end.
    assert by_stem["2026_1204_125400_000100F"][0]["offset"] == pytest.approx(b[0]["offset"] + 10)
    assert by_stem["2026_1204_130500_000102F"] == []

    near = query.search(idx, FakeEmbedder(), "x", top=10,
                        filters=query.Filters(braking_within=2.0))
    assert {m.stem for m in near} <= {"2026_1204_125400_000100F", "2026_1204_125410_000101F"}
    assert near and all(" brake 0." in m.braking and "km/h" in m.braking for m in near)

    pytest.importorskip("PySide6.QtWidgets")
    from betterdashcams.gui.pages.search import brake_text
    every = query.search(idx, FakeEmbedder(), "x", top=50, merge_gap=0)
    texts = {m.stem: brake_text(m) for m in every}
    assert texts["2026_1204_131000_000103F"] == "no GPS"
    assert texts["2026_1204_130500_000102F"] == "none within 6 s"
    assert all(m.speed_kmh is not None for m in every if m.stem != "2026_1204_131000_000103F")


def test_said_column_reads_transcripts_without_the_boost(tmp_path):
    from betterdashcams.transcribe.store import write_sidecars
    idx_dir = tmp_path / "idx"
    _speed_entry(idx_dir, "2026_1204_125400_000100F", "2026-12-04T12:54:00", [50.0] * 10)
    _speed_entry(idx_dir, "2026_1204_131000_000103F", "2026-12-04T13:10:00", [50.0] * 10)
    tdir = tmp_path / "tx"
    write_sidecars(tdir, {"clip": "2026_1204_125400_000100F", "segments": [
        {"start": 2.0, "end": 4.0, "text": " watch out for that truck"}]})
    idx = Index(idx_dir)
    tx = query.load_transcripts(tdir)
    assert query.load_transcripts(tmp_path / "nope") is None

    ms = {m.stem: m for m in query.search(idx, FakeEmbedder(), "truck", top=10,
                                          transcripts=tx, boost_said=False)}
    hit = ms["2026_1204_125400_000100F"]
    assert hit.said == "watch out for that truck" and hit.transcribed is True
    assert "said" not in hit.boosts and hit.score == hit.raw_score
    assert ms["2026_1204_131000_000103F"].transcribed is False
    # With the boost (CLI default) the clip where "truck" was said wins.
    boosted = query.search(idx, FakeEmbedder(), "truck", top=10, transcripts=tx)
    assert boosted[0].stem == "2026_1204_125400_000100F" and "said" in boosted[0].boosts
    no_tx = query.search(idx, FakeEmbedder(), "truck", top=10)
    assert all(m.transcribed is None for m in no_tx)

    pytest.importorskip("PySide6.QtWidgets")
    from betterdashcams.gui.pages.search import said_text
    assert said_text(hit) == "watch out for that truck"
    assert said_text(ms["2026_1204_131000_000103F"]) == "clip not transcribed"
    assert said_text(no_tx[0]) == "no transcripts yet"


@needs_ffmpeg
def test_speed_brake_said_on_the_synthetic_card(tmp_path):
    # The whole path on generated footage with real embedded GPS: index the
    # card, then search; speeds, the hard brake in clip 101 and speech in 100.
    from betterdashcams import synthetic
    from betterdashcams.clips import scan_card
    from betterdashcams.transcribe.store import write_sidecars
    card = synthetic.default_card(tmp_path / "card")
    idx_dir = tmp_path / "idx"
    build.build(build.items_from_clips(scan_card(card.root)), idx_dir, FakeEmbedder(),
                log=lambda _: None)
    idx = Index(idx_dir)
    c100, c101 = card.clip(100), card.clip(101)
    tdir = tmp_path / "tx"
    write_sidecars(tdir, {"clip": card.path(c100).stem, "segments": [
        {"start": 6.0, "end": 11.0, "text": "pull over here"}]})
    tx = query.load_transcripts(tdir)

    near = query.search(idx, FakeEmbedder(), "road", top=5, transcripts=tx, boost_said=False,
                        filters=query.Filters(braking_within=1.0))
    assert near and all(m.clip_source.endswith(card.path(c101).name) for m in near)
    lo, hi = card.facts["brake"]["at"]
    assert all(lo - 1 <= m.offset <= hi + 1 and "brake" in m.braking for m in near)
    assert all(m.speed_kmh is not None and m.transcribed is False for m in near)

    said = query.search(idx, FakeEmbedder(), "road", top=5, transcripts=tx, boost_said=False,
                        filters=query.Filters(said="pull over"))
    # Clip 100 gets its first GPS fix 3 s in, so only later frames have a speed.
    assert said and all(m.said == "pull over here" and m.gps for m in said)
    assert all(m.speed_kmh is not None for m in said if m.offset >= 5)

    no_gps = query.search(idx, FakeEmbedder(), "road", top=50, transcripts=tx,
                          filters=query.Filters(stems={card.path(card.clip(104)).stem}))
    assert no_gps and all(m.speed_kmh is None and m.gps is False for m in no_gps)
