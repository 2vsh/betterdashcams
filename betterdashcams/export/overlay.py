"""Write the burned-in overlay as an ASS subtitle file.

Everything is drawn by libass (FFmpeg's ``ass`` filter): text for speed, time
and the moment label, and ASS vector drawings for the mini-map (route, the
part already driven, a dot that glides between GPS fixes, a north mark and a
scale bar). ``PlayRes`` equals the output size, so all numbers are pixels.

Layout (scaled with the output height, 1080p reference):
  top left      moment label (reels)
  bottom left   speed, and under it the date and time from the camera clock
  bottom right  mini-map, north up, with the coordinates of the dot
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from .telemetry import Sample, speed

PARTS = ("speed", "time", "map", "label")
FONT = "DejaVu Sans"      # libass falls back to any installed sans font
MIN_SPAN_M = 150.0        # smallest map extent, so a parked car isn't a huge zoom

# ASS colours are &HAABBGGRR (alpha 00 = opaque).
WHITE, GREY, ROUTE, DONE, DOT = "&H00FFFFFF", "&H00B0B0B0", "&H00C8C8C8", "&H00FFB000", "&H003030FF"


@dataclass
class OverlayOptions:
    speed: bool = True
    time: bool = True
    map: bool = True
    label: bool = True
    units: str = "mph"            # mph / kmh

    @classmethod
    def parse(cls, text: str | None, units: str = "mph") -> "OverlayOptions":
        """``"speed,time,map,label"``, ``"all"`` or ``"none"``."""
        text = (text or "all").strip().lower()
        if text == "all":
            return cls(units=units)
        parts = {p.strip() for p in text.split(",") if p.strip()} - {"none"}
        bad = parts - set(PARTS)
        if bad:
            raise ValueError(f"unknown overlay part(s): {', '.join(sorted(bad))} "
                             f"(use {', '.join(PARTS)}, all or none)")
        return cls(**{p: p in parts for p in PARTS}, units=units)

    @property
    def any(self) -> bool:
        return self.speed or self.time or self.map or self.label

    def spec(self) -> str:
        on = [p for p in PARTS if getattr(self, p)]
        return ",".join(on) if on else "none"


def ts(t: float) -> str:
    """ASS timestamp H:MM:SS.cc."""
    t = max(0.0, t)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _esc(text: str) -> str:
    return text.replace("\\", "/").replace("{", "(").replace("}", ")").replace("\n", " ")


class _Projection:
    """Equirectangular metres around the route's centre, fitted into a box."""

    def __init__(self, pts: list[tuple[float, float]], x0: float, y0: float, w: float, h: float):
        lats = [p[0] for p in pts]
        lons = [p[1] for p in pts]
        self.lat0 = (min(lats) + max(lats)) / 2
        self.lon0 = (min(lons) + max(lons)) / 2
        self.kx = 111320.0 * math.cos(math.radians(self.lat0))
        self.ky = 110540.0
        self.m_per_px = max((max(lons) - min(lons)) * self.kx / w,
                            (max(lats) - min(lats)) * self.ky / h, MIN_SPAN_M / min(w, h))
        self.cx, self.cy = x0 + w / 2, y0 + h / 2

    def __call__(self, lat: float, lon: float) -> tuple[int, int]:
        x = self.cx + (lon - self.lon0) * self.kx / self.m_per_px
        y = self.cy - (lat - self.lat0) * self.ky / self.m_per_px
        return int(round(x)), int(round(y))


def _polyline(xy: list[tuple[int, int]]) -> str:
    """A stroked open line: trace it there and back so the fill has no area."""
    pts = [p for i, p in enumerate(xy) if i == 0 or p != xy[i - 1]]
    if len(pts) < 2:
        return ""
    path = pts + pts[-2::-1]
    return f"m {path[0][0]} {path[0][1]} l " + " ".join(f"{x} {y}" for x, y in path[1:])


_SCALES = {
    "mph": [(v * 0.3048, f"{v} ft") for v in (20, 50, 100, 200, 500, 1000, 2000)]
    + [(v * 1609.344, f"{v:g} mi") for v in (0.5, 1, 2, 5, 10, 20, 50, 100)],
    "kmh": [(float(v), f"{v} m") for v in (10, 20, 50, 100, 200, 500)]
    + [(v * 1000.0, f"{v} km") for v in (1, 2, 5, 10, 20, 50, 100)],
}


def _nice_scale(max_m: float, units: str) -> tuple[float, str]:
    """The longest round distance no longer than ``max_m``, and its label."""
    steps = _SCALES["mph" if units == "mph" else "kmh"]
    fit = [s for s in steps if s[0] <= max_m]
    return fit[-1] if fit else steps[0]


def build_ass(samples: list[Sample], duration: float, width: int, height: int,
              opts: OverlayOptions, label: str | None = None, fade: float = 0.0) -> str:
    """The whole ASS document for one segment ``duration`` seconds long."""
    u = height / 1080.0
    big, small, tiny = round(110 * u), round(40 * u), round(28 * u)
    margin = round(40 * u)
    outline = max(1, round(3 * u))
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
        "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
        "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Speed,{FONT},{big},{WHITE},{WHITE},&H00000000,&H80000000,1,0,0,0,100,100,0,0,1,"
        f"{outline},{max(1, round(2 * u))},1,{margin},{margin},{margin + small + round(14 * u)},1",
        f"Style: Time,{FONT},{small},{WHITE},{WHITE},&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,"
        f"{outline},{max(1, round(2 * u))},1,{margin},{margin},{margin},1",
        f"Style: Label,{FONT},{small},{WHITE},{WHITE},&H00000000,&H90000000,1,0,0,0,100,100,0,0,3,"
        f"{round(10 * u)},0,7,{margin},{margin},{margin},1",
        f"Style: Draw,{FONT},{tiny},{WHITE},{WHITE},&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,"
        f"0,0,7,0,0,0,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    ev: list[str] = []

    def add(layer, t0, t1, style, text):
        t0, t1 = max(0.0, t0), min(duration, t1)
        if t1 - t0 > 0.005:
            ev.append(f"Dialogue: {layer},{ts(t0)},{ts(t1)},{style},,0,0,0,,{text}")

    fad = f"{{\\fad({int(fade * 1000)},{int(fade * 1000)})}}" if fade else ""
    if opts.label and label:
        add(5, 0, duration, "Label", fad + _esc(label))

    unit = "mph" if opts.units == "mph" else "km/h"
    for i, s in enumerate(samples):
        t0, t1 = s.t, s.t + 1
        if opts.speed:
            v = speed(s.kmh, opts.units)
            num = f"{v:.0f}" if v is not None else "--"
            col = "" if s.kmh is not None else f"\\1c{GREY}"
            add(5, t0, t1, "Speed", f"{{{col}}}{num}{{\\fs{small}\\b0}} {unit}")
        if opts.time:
            add(5, t0, t1, "Time", f"{s.when:%a %d %b %Y  %H:%M:%S}")

    if opts.map:
        _map(samples, duration, width, height, u, opts.units, add)
    return "\n".join(head + ev) + "\n"


def _map(samples, duration, width, height, u, units, add) -> None:
    size = round(320 * u)
    margin = round(40 * u)
    pad = round(16 * u)
    x0, y0 = width - margin - size, height - margin - size
    box = f"m {x0} {y0} l {x0 + size} {y0} {x0 + size} {y0 + size} {x0} {y0 + size}"
    add(0, 0, duration, "Draw", f"{{\\an7\\pos(0,0)\\1c&H000000&\\1a&H70&\\bord0\\p1}}{box}{{\\p0}}")
    pts = [(s.lat, s.lon) for s in samples if s.has_pos]
    if len(pts) < 1:
        add(4, 0, duration, "Draw",
            f"{{\\an5\\pos({x0 + size // 2},{y0 + size // 2})\\1c{GREY}\\bord1}}no GPS fix")
        return
    top, bottom = round(44 * u), round(34 * u)   # room for the scale bar / N and the coordinates
    proj = _Projection(pts, x0 + pad, y0 + top, size - 2 * pad, size - top - bottom)
    bord = max(2, round(4 * u))
    full = _polyline([proj(*p) for p in pts])
    if full:
        add(1, 0, duration, "Draw",
            f"{{\\an7\\pos(0,0)\\1a&HFF&\\3c{ROUTE}\\3a&H40&\\bord{bord}\\p1}}{full}{{\\p0}}")

    # North mark and scale bar.
    nx, ny = x0 + size - round(22 * u), y0 + round(10 * u)
    add(4, 0, duration, "Draw", f"{{\\an8\\pos({nx},{ny})\\bord1\\b1}}N")
    meters, text = _nice_scale(proj.m_per_px * size * 0.35, units)
    bar = max(4, int(round(meters / proj.m_per_px)))
    bx, by = x0 + pad, y0 + pad + round(6 * u)
    h = max(2, round(4 * u))
    add(4, 0, duration, "Draw",
        f"{{\\an7\\pos(0,0)\\1c{WHITE}\\bord0\\p1}}m {bx} {by} l {bx + bar} {by} {bx + bar} {by + h} "
        f"{bx} {by + h}{{\\p0}}")
    add(4, 0, duration, "Draw", f"{{\\an7\\pos({bx},{by + h + round(2 * u)})\\bord1\\fs{round(22 * u)}}}{text}")

    # Driven part (grows each second) and the moving dot.
    r = max(4, round(9 * u))
    dot = (f"m {-r} 0 b {-r} {-r * 1.33:.0f} {r} {-r * 1.33:.0f} {r} 0 "
           f"b {r} {r * 1.33:.0f} {-r} {r * 1.33:.0f} {-r} 0")
    done: list[tuple[int, int]] = []
    for i, s in enumerate(samples):
        t0, t1 = s.t, s.t + 1
        if not s.has_pos:
            continue
        here = proj(s.lat, s.lon)
        done.append(here)
        line = _polyline(done)
        if line:
            add(2, t0, t1, "Draw",
                f"{{\\an7\\pos(0,0)\\1a&HFF&\\3c{DONE}\\bord{bord}\\p1}}{line}{{\\p0}}")
        nxt = samples[i + 1] if i + 1 < len(samples) else None
        there = proj(nxt.lat, nxt.lon) if nxt is not None and nxt.has_pos else here
        col = DOT if s.real else GREY
        add(3, t0, t1, "Draw",
            f"{{\\an7\\move({here[0]},{here[1]},{there[0]},{there[1]})\\1c{col}\\3c{WHITE}"
            f"\\bord{max(1, round(2 * u))}\\p1}}{dot}{{\\p0}}")
        add(4, t0, t1, "Draw",
            f"{{\\an1\\pos({x0 + pad},{y0 + size - round(6 * u)})\\bord1\\fs{round(22 * u)}}}"
            f"{s.lat:.5f}, {s.lon:.5f}")


def write_ass(path: str | Path, *args, **kwargs) -> Path:
    path = Path(path)
    path.write_text(build_ass(*args, **kwargs), encoding="utf-8")
    return path
