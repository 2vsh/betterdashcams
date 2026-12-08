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
