"""Overlay renderer for FFmpeg builds without libass (Homebrew's ffmpeg has
none, nor freetype for drawtext): draw the same overlay with Pillow into
transparent PNG frames, which FFmpeg's built-in ``overlay`` filter lays over
the video. Same layout and colours as ``overlay.build_ass``.

Frames are written at ``FPS`` (the dot glides between GPS fixes); the text
changes once a second.
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

from .overlay import OverlayOptions, _nice_scale, _Projection
from .telemetry import Sample, speed

FPS = 5
WHITE = (255, 255, 255, 255)
GREY = (176, 176, 176, 255)
ROUTE = (200, 200, 200, 190)
DONE = (0, 176, 255, 255)
DOT = (255, 48, 48, 255)
SHADOW = (0, 0, 0, 255)

_FONTS = {
    False: ["DejaVuSans.ttf", "Arial.ttf", "arial.ttf", "Helvetica.ttc",
            "/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/Library/Fonts/Arial.ttf", "C:/Windows/Fonts/arial.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"],
    True: ["DejaVuSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf",
           "/System/Library/Fonts/Supplemental/Arial Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
           "C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"],
}


def available() -> bool:
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


@lru_cache(maxsize=32)
def _font(size: int, bold: bool = False):
    from PIL import ImageFont
    for name in _FONTS[bold] + (_FONTS[False] if bold else []):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow < 10.1
        return ImageFont.load_default()


class FrameRenderer:
    def __init__(self, samples: list[Sample], duration: float, width: int, height: int,
                 opts: OverlayOptions, label: str | None = None):
        from PIL import Image, ImageDraw
        self.samples, self.duration, self.w, self.h = samples, duration, width, height
        self.opts, self.label = opts, label
        u = self.u = height / 1080.0
        self.big, self.small, self.tiny = round(110 * u), round(40 * u), round(22 * u)
        self.margin = round(40 * u)
        self.stroke = max(1, round(3 * u))
        self.base = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        d = ImageDraw.Draw(self.base)
        self.proj = None
        if opts.label and label:
            f = _font(self.small, True)
            x = y = self.margin
            box = d.textbbox((x, y), label, font=f)
            pad = round(10 * u)
            d.rectangle((box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad), fill=(0, 0, 0, 144))
            d.text((x, y), label, font=f, fill=WHITE)
        if opts.map:
            self._map_base(d)

    # ------------------------------------------------------------------ map
    def _map_base(self, d) -> None:
        u = self.u
        size = round(320 * u)
        pad = round(16 * u)
        x0, y0 = self.w - self.margin - size, self.h - self.margin - size
        self.map_box = (x0, y0, size, pad)
        d.rectangle((x0, y0, x0 + size, y0 + size), fill=(0, 0, 0, 143))
        pts = [(s.lat, s.lon) for s in self.samples if s.has_pos]
        f = _font(self.tiny)
        if not pts:
            d.text((x0 + size / 2, y0 + size / 2), "no GPS fix", font=f, fill=GREY, anchor="mm")
            return
        top, bottom = round(44 * u), round(34 * u)
        self.proj = _Projection(pts, x0 + pad, y0 + top, size - 2 * pad, size - top - bottom)
        self.line_w = max(2, round(4 * u))
        xy = [self.proj(*p) for p in pts]
        if len(xy) > 1:
            d.line(xy, fill=ROUTE, width=self.line_w, joint="curve")
        d.text((x0 + size - round(22 * u), y0 + round(10 * u)), "N", font=_font(self.tiny, True),
               fill=WHITE, anchor="mt", stroke_width=1, stroke_fill=SHADOW)
        meters, text = _nice_scale(self.proj.m_per_px * size * 0.35, self.opts.units)
        bar = max(4, int(round(meters / self.proj.m_per_px)))
        bx, by = x0 + pad, y0 + pad + round(6 * u)
        hh = max(2, round(4 * u))
        d.rectangle((bx, by, bx + bar, by + hh), fill=WHITE)
        d.text((bx, by + hh + round(2 * u)), text, font=f, fill=WHITE, stroke_width=1,
               stroke_fill=SHADOW)

    # ------------------------------------------------------------------ frames
    def _index(self, t: float) -> int | None:
        if not self.samples:
            return None
        i = int(math.floor(t - self.samples[0].t))
        return min(max(i, 0), len(self.samples) - 1)

    def frame(self, t: float):
        from PIL import ImageDraw
        img = self.base.copy()
        i = self._index(t)
        if i is None:
            return img
        s = self.samples[i]
        d = ImageDraw.Draw(img)
        u, m = self.u, self.margin
        if self.opts.speed:
            v = speed(s.kmh, self.opts.units)
            num = f"{v:.0f}" if v is not None else "--"
            unit = " mph" if self.opts.units == "mph" else " km/h"
            fb, fs = _font(self.big, True), _font(self.small)
            y = self.h - m - self.small - round(14 * u)
            d.text((m, y), num, font=fb, fill=WHITE if s.kmh is not None else GREY, anchor="ls",
                   stroke_width=self.stroke, stroke_fill=SHADOW)
            x = d.textbbox((m, y), num, font=fb, anchor="ls")[2]
            d.text((x, y), unit, font=fs, fill=WHITE, anchor="ls", stroke_width=self.stroke,
                   stroke_fill=SHADOW)
        if self.opts.time:
            d.text((m, self.h - m), f"{s.when:%a %d %b %Y  %H:%M:%S}", font=_font(self.small),
                   fill=WHITE, anchor="ls", stroke_width=self.stroke, stroke_fill=SHADOW)
        if self.opts.map and self.proj is not None:
            done = [self.proj(x.lat, x.lon) for x in self.samples[: i + 1] if x.has_pos]
            if len(done) > 1:
                d.line(done, fill=DONE, width=self.line_w, joint="curve")
            if s.has_pos:
                here = self.proj(s.lat, s.lon)
                nxt = self.samples[i + 1] if i + 1 < len(self.samples) else None
                there = self.proj(nxt.lat, nxt.lon) if nxt is not None and nxt.has_pos else here
                f = min(max(t - s.t, 0.0), 1.0)
                cx, cy = here[0] + (there[0] - here[0]) * f, here[1] + (there[1] - here[1]) * f
                r = max(4, round(9 * u))
                d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=DOT if s.real else GREY,
                          outline=WHITE, width=max(1, round(2 * u)))
                x0, y0, size, pad = self.map_box
                d.text((x0 + pad, y0 + size - round(6 * u)), f"{s.lat:.5f}, {s.lon:.5f}",
                       font=_font(self.tiny), fill=WHITE, anchor="ls", stroke_width=1,
                       stroke_fill=SHADOW)
        return img


def write_frames(folder: str | Path, samples: list[Sample], duration: float, width: int,
                 height: int, opts: OverlayOptions, label: str | None = None,
                 at: float | None = None) -> str:
    """Write the overlay as PNG frames into ``folder``; returns the file pattern
    (relative to ``folder``) for FFmpeg. With ``at``, one frame for that time."""
    folder = Path(folder)
    r = FrameRenderer(samples, duration, width, height, opts, label)
    if at is not None:
        r.frame(at).save(folder / "ov_still.png", compress_level=1)
        return "ov_still.png"
    n = max(1, int(math.ceil(duration * FPS)))
    for k in range(n):
        r.frame(k / FPS).save(folder / f"ov_{k:06d}.png", compress_level=1)
    return "ov_%06d.png"
