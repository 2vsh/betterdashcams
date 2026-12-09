import pytest


@pytest.fixture(autouse=True)
def _decode_cache(tmp_path_factory, monkeypatch):
    """Keep the shared decode cache out of the user's home folder during tests."""
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path_factory.mktemp("decode-cache")))


@pytest.fixture(autouse=True)
def _no_real_cards(monkeypatch):
    """A card plugged into the test machine must not show up in tests (the
    app switches to cards it detects). Tests that want one patch it back."""
    from betterdashcams.importer import volumes
    monkeypatch.setattr(volumes, "mounted_volumes", lambda: [])
