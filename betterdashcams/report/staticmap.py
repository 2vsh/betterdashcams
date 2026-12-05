"""A still map image of the route around the incident (Pillow, no Qt).

Uses the same OpenStreetMap tile cache as the Map page (``<cache>/tiles``).
Missing tiles are fetched one at a time with an app User-Agent, as OSM's
tile policy asks; a report needs about 6 to 12 tiles. Offline, or with
``fetch=False``, the route is drawn on a plain coordinate grid instead.
"""
from __future__ import annotations

import io
import math
import time
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .. import __version__
from ..mapview.geo import cache_dir, from_unit, meters_per_pixel, to_unit

TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
ATTRIBUTION = "© OpenStreetMap contributors"
MAX_AGE_S = 30 * 24 * 3600
TILE = 256


def tile_folder() -> Path:
    return cache_dir() / "tiles" / "openstreetmap"


def _font(size: int):
    for name in ("DejaVuSans.ttf", "Arial.ttf", "arial.ttf", "Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


class Tiles:
    def __init__(self, folder: Path | None = None, fetch: bool = True, timeout: float = 8.0):
        self.folder = folder or tile_folder()
        self.fetch = fetch
        self.timeout = timeout
        self.fetched = self.missing = 0
        self._offline = False

    def get(self, z: int, x: int, y: int) -> Image.Image | None:
        n = 2 ** z
        if not (0 <= y < n):
            return None
        x %= n
        p = self.folder / str(z) / str(x) / f"{y}.png"
        img = None
        if p.is_file():
            try:
                img = Image.open(p).convert("RGB")
            except OSError:
                img = None
            if img is not None and time.time() - p.stat().st_mtime < MAX_AGE_S:
                return img
        if self.fetch and not self._offline:
            try:
                req = urllib.request.Request(TILE_URL.format(z=z, x=x, y=y), headers={
                    "User-Agent": f"betterdashcams/{__version__} (desktop dashcam footage viewer)"})
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    data = r.read()
                fresh = Image.open(io.BytesIO(data)).convert("RGB")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(data)
                self.fetched += 1
                return fresh
            except Exception:  # noqa: BLE001 - offline, blocked, bad data
                self._offline = True  # don't wait on every tile
        if img is None:
            self.missing += 1
        return img


def _zoom_for(points, width: int, height: int, pad: int, max_zoom: int = 18) -> int:
    xs, ys = zip(*(to_unit(lat, lon) for lat, lon in points))
    dx, dy = max(xs) - min(xs), max(ys) - min(ys)
    for z in range(max_zoom, 1, -1):
        scale = TILE * 2 ** z
        if dx * scale <= width - 2 * pad and dy * scale <= height - 2 * pad:
            return z
    return 2


def _nice_step(v: float) -> float:
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 5, 10):
        if m * e >= v:
            return m * e
    return 10 * e


def _floor_step(v: float) -> float:
    """Largest 1/2/5 x 10^n not above ``v`` (for a scale bar that fits)."""
    e = 10 ** math.floor(math.log10(v))
    return max(m * e for m in (1, 2, 5) if m * e <= v)


def render_map(context: list[tuple[float, float, float]], window: tuple[float, float],
               moment: tuple[float, float] | None, *, width: int = 1400, height: int = 900,
               tiles: Tiles | None = None, min_zoom_span_m: float = 250.0):
    """Draw the route. ``context`` is [(rel_s, lat, lon)]; points whose rel_s is
    inside ``window`` are the incident window (bold), the rest is context.
    Returns (PIL image, info dict with zoom, tiles_used, attribution)."""
    tiles = tiles or Tiles()
    pts = [(lat, lon) for _, lat, lon in context]
    if moment:
        pts.append(moment)
    if not pts:
        raise ValueError("no GPS points to draw")
    pad = 70
    z = _zoom_for(pts, width, height, pad)
    # don't zoom in so far that a parked car fills the map with one street corner
    clat = (max(p[0] for p in pts) + min(p[0] for p in pts)) / 2
    while z > 2 and meters_per_pixel(clat, z) * width < min_zoom_span_m:
        z -= 1
    scale = TILE * 2 ** z
    xs, ys = zip(*(to_unit(lat, lon) for lat, lon in pts))
    cx, cy = (max(xs) + min(xs)) / 2 * scale, (max(ys) + min(ys)) / 2 * scale
    ox, oy = cx - width / 2, cy - height / 2

    def px(lat, lon):
        u, v = to_unit(lat, lon)
        return u * scale - ox, v * scale - oy

    img = Image.new("RGB", (width, height), (236, 236, 232))
    used = 0
    for tx in range(int(ox // TILE), int((ox + width) // TILE) + 1):
        for ty in range(int(oy // TILE), int((oy + height) // TILE) + 1):
            t = tiles.get(z, tx, ty)
            if t is not None:
                img.paste(t, (int(tx * TILE - ox), int(ty * TILE - oy)))
                used += 1
    d = ImageDraw.Draw(img, "RGBA")
    font, small = _font(22), _font(18)
    if used == 0:
        # plain grid with coordinate labels
        lat_top, lon_left = from_unit(ox / scale, oy / scale)
        lat_bot, lon_right = from_unit((ox + width) / scale, (oy + height) / scale)
        step = _nice_step(max(lon_right - lon_left, lat_top - lat_bot) / 6)
        lon = math.floor(lon_left / step) * step
        while lon <= lon_right:
            x, _ = px(lat_top, lon)
            d.line([(x, 0), (x, height)], fill=(200, 200, 195), width=1)
            d.text((x + 4, height - 26), f"{lon:.4f}", fill=(120, 120, 120), font=small)
            lon += step
        lat = math.floor(lat_bot / step) * step
        while lat <= lat_top:
            _, y = px(lat, lon_left)
            d.line([(0, y), (width, y)], fill=(200, 200, 195), width=1)
            d.text((6, y + 2), f"{lat:.4f}", fill=(120, 120, 120), font=small)
            lat += step

    lo, hi = window
    ctx_pts = [px(lat, lon) for _, lat, lon in context]
    win_pts = [px(lat, lon) for r, lat, lon in context if lo <= r <= hi]
    if len(ctx_pts) > 1:
        d.line(ctx_pts, fill=(90, 90, 90, 150), width=5, joint="curve")
    if len(win_pts) > 1:
        d.line(win_pts, fill=(255, 255, 255, 230), width=13, joint="curve")
        d.line(win_pts, fill=(25, 90, 210, 255), width=8, joint="curve")
    # a dot every 10 s in the window, labelled
    for r, lat, lon in context:
        if lo <= r <= hi and abs(r - round(r / 10) * 10) < 0.5 and round(r) != 0:
            x, y = px(lat, lon)
            d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=(25, 90, 210), outline="white", width=2)
            d.text((x + 9, y - 10), f"{r:+.0f}s", fill=(20, 40, 90), font=small,
                   stroke_width=3, stroke_fill="white")
    if win_pts:
        for (x, y), label, col in ((win_pts[0], "start", (40, 160, 70)),
                                   (win_pts[-1], "end", (90, 90, 90))):
            d.ellipse([x - 9, y - 9, x + 9, y + 9], fill=col, outline="white", width=3)
            d.text((x + 12, y + 4), label, fill=col, font=small, stroke_width=3, stroke_fill="white")
    if moment:
        x, y = px(*moment)
        d.ellipse([x - 16, y - 16, x + 16, y + 16], fill=(215, 30, 30), outline="white", width=4)
        d.text((x + 20, y - 30), "incident", fill=(180, 20, 20), font=font,
               stroke_width=4, stroke_fill="white")

    # scale bar
    mpp = meters_per_pixel(clat, z)
    target = _floor_step(mpp * width / 5)
    bar = target / mpp
    x0, y0 = 20, height - 50
    d.rectangle([x0 - 8, y0 - 30, x0 + bar + 70, y0 + 14], fill=(255, 255, 255, 200))
    d.line([(x0, y0), (x0 + bar, y0)], fill="black", width=4)
    d.line([(x0, y0 - 8), (x0, y0 + 6)], fill="black", width=3)
    d.line([(x0 + bar, y0 - 8), (x0 + bar, y0 + 6)], fill="black", width=3)
    label = f"{target / 1000:g} km" if target >= 1000 else f"{target:g} m"
    d.text((x0, y0 - 30), label, fill="black", font=small)
    # north arrow + attribution
    d.polygon([(width - 40, 20), (width - 52, 56), (width - 28, 56)], fill=(30, 30, 30))
    d.text((width - 46, 58), "N", fill=(30, 30, 30), font=small)
    if used:
        tw = d.textlength(ATTRIBUTION, font=small)
        d.rectangle([width - tw - 16, height - 28, width, height], fill=(255, 255, 255, 210))
        d.text((width - tw - 8, height - 26), ATTRIBUTION, fill=(40, 40, 40), font=small)
    return img, {"zoom": z, "tiles": used, "fetched": tiles.fetched,
                 "attribution": ATTRIBUTION if used else ""}
