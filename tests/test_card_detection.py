"""Card auto-detection for every supported camera, on synthetic card layouts.

One detector (``volumes.detect`` / ``volumes.choose_card``) feeds the card bar
at the top of the app, which every page reads, and the Import page. These
tests make sure each camera's card is found, named, scanned, and picked by
the app on its own.
"""

from pathlib import Path

import pytest

from betterdashcams.clips import scan_card
from betterdashcams.importer import volumes


def touch(p: Path, data: bytes = b"\0") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# brand -> files on the card (relative to the card root), as each camera writes them.
CARDS = {
    "Viofo / Novatek": [
        "DCIM/Movie/2026_1204_125413_034200F.MP4",
        "DCIM/Movie/2026_1204_125413_034200R.MP4",
        "DCIM/Movie/RO/2026_1204_125513_034201F.MP4",
        "DCIM/Photo/2026_1204_125600_034202F.JPG",
    ],
    "Viofo / Novatek (older firmware)": [
        "DCIM/Movie/2023_0115_143022_001.MOV",
        "DCIM/Movie/2023_0115_143122_002.MOV",
    ],
    "BlackVue": [
        "BlackVue/Record/20230115_143022_NF.mp4",
        "BlackVue/Record/20230115_143022_NR.mp4",
        "BlackVue/Record/20230115_143022_NF.gps",
        "BlackVue/Record/20230115_143122_EF.mp4",
    ],
    "Tesla": [
        "TeslaCam/RecentClips/2023-01-15_14-30-22-front.mp4",
        "TeslaCam/RecentClips/2023-01-15_14-30-22-back.mp4",
        "TeslaCam/SavedClips/2023-01-15_14-31-00/2023-01-15_14-30-22-front.mp4",
        "TeslaCam/SavedClips/2023-01-15_14-31-00/event.json",
    ],
    "Tesla (Sentry only)": [
        "TeslaCam/SentryClips/2023-01-15_22-00-00/2023-01-15_21-59-00-front.mp4",
        "TeslaCam/SentryClips/2023-01-15_22-00-00/2023-01-15_21-59-00-left_repeater.mp4",
    ],
    "Nextbase": [
        "DCIM/Movie/230115_143022_001_FH.MP4",
        "DCIM/Movie/230115_143022_001_FL.MP4",
        "DCIM/Protected/230115_143122_002_FH.MP4",
    ],
    "70mai": [
        "Normal/Front/NO20230115-143022-000123F.mp4",
        "Normal/Back/NO20230115-143022-000123B.mp4",
        "Event/Front/EV20230115-143122-000124F.mp4",
    ],
    "Thinkware": [
        "cont_rec/REC_2023_01_15_14_30_22_F.MP4",
        "cont_rec/REC_2023_01_15_14_30_22_R.MP4",
        "evt_rec/EVT_2023_01_15_14_31_22_F.MP4",
    ],
    "Garmin": [
        "DCIM/105UNSVD/GRMN0001.MP4",
        "DCIM/100EVENT/GRMN0002.MP4",
    ],
    "Insta360": [  # X5 / X4 / X3: dual-lens .insv plus low-res proxies
        "DCIM/Camera01/LRV_20251201_101500_11_001.lrv",
        "DCIM/Camera01/VID_20251201_101500_00_001.insv",
        "DCIM/Camera01/VID_20251201_101500_10_001.insv",
        "DCIM/Camera01/IMG_20251201_101800_00_002.insp",
        "MISC/thumbnail.dat",
    ],
    "Insta360 (X5, as on a real card)": [  # file and folder names from Jace's X5, Dec 2026
        "DCIM/.editinfo_list.list",
        "DCIM/fileinfo_list.list",
        "DCIM/Camera01/LRV_20261116_144356_01_001.lrv",
        "DCIM/Camera01/LRV_20261208_181530_01_002.lrv",
        "DCIM/Camera01/VID_20261116_144356_00_001.insv",
        "DCIM/Camera01/VID_20261208_181530_00_002.insv",
        "DCIM/Camera01/VID_20261208_181530_00_003.insv",
        "MISC/RECRST_IDX0.SUCC",
        "MISC/Camera01/VID_20261208_181530_00_002.insv.pb",
        "MISC/Camera01/LRV_20261021_120451_01_003_1_1.yuv",
    ],
    "Insta360 (flat models)": [  # GO / Ace write .mp4 with the same names
        "DCIM/Camera01/VID_20251201_101500_00_001.mp4",
        "DCIM/Camera01/PRO_VID_20251201_101600_00_002.mp4",
    ],
    "GoPro": [
        "DCIM/100GOPRO/GX010001.MP4",
        "DCIM/100GOPRO/GX010001.THM",
        "DCIM/100GOPRO/GL010001.LRV",
        "DCIM/100GOPRO/GOPR0002.MP4",
    ],
    "Generic": [  # an unknown dashcam with a date and time in its names
        "DCIM/Movie/20230115_143022_F.mp4",
        "DCIM/Movie/20230115_143122_F.mp4",
    ],
    "Generic (Normal folder)": [
        "Normal/2023-01-15_14-30-22.mp4",
    ],
}


def expected_brand(case: str) -> str:
    return case.split(" (")[0] if not case.startswith("Viofo") else "Viofo / Novatek"


def make(root: Path, files: list[str]) -> Path:
    for f in files:
        touch(root / f)
    return root


@pytest.fixture
def plugged(monkeypatch):
    """Pretend these folders are the mounted volumes."""
    vols: list[volumes.Volume] = []
    monkeypatch.setattr(volumes, "mounted_volumes", lambda: list(vols))
    return vols


@pytest.mark.parametrize("case", list(CARDS))
def test_every_camera_is_detected(tmp_path, plugged, case):
    card = make(tmp_path / "card", CARDS[case])
    brand = expected_brand(case)
    assert volumes.card_brand(card) == brand
    assert volumes.is_dashcam_card(card)

    plugged.append(volumes.Volume(card, "CARD"))
    found = volumes.find_cards()
    assert [v.root for v in found] == [card]
    assert found[0].brand == brand

    # The app picks it when nothing was picked, or the old card is gone.
    det = volumes.detect("")
    assert volumes.choose_card(det, []).root == card
    det = volumes.detect(str(tmp_path / "old card, unplugged"))
    assert not det.current_exists
    assert volumes.choose_card(det, []).root == card

    # And the pages get clips out of it.
    assert scan_card(card, photos=True), f"{case}: no clips scanned"


@pytest.mark.parametrize("case", list(CARDS))
def test_detected_when_the_camera_is_the_card_root(tmp_path, plugged, case):
    """Some cameras mount as a USB drive named after the camera (e.g.
    "Insta360 X5"): the volume's folder name doesn't matter."""
    card = make(tmp_path / "Insta360 X5", CARDS[case])
    plugged.append(volumes.Volume(card, "Insta360 X5"))
    assert [v.brand for v in volumes.find_cards()] == [expected_brand(case)]


def test_folder_and_file_case_does_not_matter(tmp_path):
    card = make(tmp_path / "card", ["dcim/camera01/vid_20251201_101500_00_001.INSV"])
    assert volumes.card_brand(card) == "Insta360"
    card = make(tmp_path / "bv", ["BLACKVUE/RECORD/20230115_143022_NF.MP4"])
    assert volumes.card_brand(card) == "BlackVue"


def test_only_proxies_listed_first_still_detected(tmp_path):
    """Many skipped files (low-res proxies) before the first real clip."""
    files = [f"DCIM/Camera01/LRV_20251201_10{m:02d}00_11_{m:03d}.lrv" for m in range(60)]
    files.append("DCIM/Camera01/VID_20251201_110000_00_061.insv")
    card = make(tmp_path / "card", files)
    assert volumes.card_brand(card) == "Insta360"


def test_not_dashcam_cards(tmp_path):
    phone = make(tmp_path / "phone", ["DCIM/100APPLE/IMG_0001.MOV", "DCIM/100APPLE/IMG_0002.HEIC"])
    android = make(tmp_path / "android", ["DCIM/Camera/20230115_143022.mp4",
                                          "DCIM/Camera/PXL_20230115_143022123.mp4"])
    usb = make(tmp_path / "usb", ["Documents/report.pdf", "Videos/holiday.mp4"])
    for p in (phone, android, usb, tmp_path / "empty"):
        p.mkdir(exist_ok=True)
        assert not volumes.is_dashcam_card(p), p


def test_choose_card_rules(tmp_path, plugged):
    a = make(tmp_path / "a", CARDS["Insta360"])
    b = make(tmp_path / "b", CARDS["Viofo / Novatek"])
    lib = make(tmp_path / "library", CARDS["Viofo / Novatek"])
    va, vb = volumes.Volume(a, "A"), volumes.Volume(b, "B")
    plugged += [va, vb]

    # Showing a plugged-in card (or a folder inside it): keep it, even if another arrives.
    for cur in (a, a / "DCIM", b):
        det = volumes.detect(str(cur))
        assert det.current_exists and det.current_is_card
        assert volumes.choose_card(det, [va, vb]) is None
        assert volumes.choose_card(det, [], force=True) is None

    # Showing the library: a card plugged in just now is shown, one left in isn't.
    det = volumes.detect(str(lib))
    assert det.current_exists and det.current_is_card
    assert volumes.choose_card(det, [vb]).root == b
    assert volumes.choose_card(det, []) is None
    assert volumes.choose_card(det, [], force=True).root == a  # Detect button

    # No card plugged in: nothing to switch to.
    plugged.clear()
    det = volumes.detect("")
    assert det.cards == [] and volumes.choose_card(det, [], force=True) is None


def test_within_is_string_only():
    assert volumes.within("/Volumes/X5/DCIM", "/Volumes/X5")
    assert volumes.within("/Volumes/X5", "/Volumes/X5/")
    assert not volumes.within("/Volumes/X50", "/Volumes/X5")
    assert volumes.within("/anything", "/")
