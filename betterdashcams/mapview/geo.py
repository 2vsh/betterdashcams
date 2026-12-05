"""Small geo helpers: distances and Web Mercator ("slippy map") coordinates."""

from __future__ import annotations

import math
import os
import sys
from pathlib import Path

EARTH_R = 6371008.8
MAX_LAT = 85.05112878


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(min(1.0, math.sqrt(a)))


def to_unit(lat: float, lon: float) -> tuple[float, float]:
    """Web Mercator position in [0, 1) x [0, 1); multiply by 256 * 2**zoom for pixels."""
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    x = (lon + 180.0) / 360.0
    s = math.sin(math.radians(lat))
    y = 0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)
    return x, y


def from_unit(x: float, y: float) -> tuple[float, float]:
    lon = x * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y))))
    return lat, lon


def meters_per_pixel(lat: float, zoom: float) -> float:
    return 2 * math.pi * EARTH_R * math.cos(math.radians(lat)) / (256 * 2 ** zoom)


def cache_dir() -> Path:
    """Per-user cache folder for betterdashcams (GPS index, map tiles)."""
    if os.environ.get("BDC_CACHE_DIR"):
        base = Path(os.environ["BDC_CACHE_DIR"])
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "betterdashcams"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "betterdashcams"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "betterdashcams"
    return base
