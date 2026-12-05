import pytest


@pytest.fixture(autouse=True)
def _decode_cache(tmp_path_factory, monkeypatch):
    """Keep the shared decode cache out of the user's home folder during tests."""
    monkeypatch.setenv("BDC_DECODE_CACHE", str(tmp_path_factory.mktemp("decode-cache")))
