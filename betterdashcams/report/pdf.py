"""Lay out the incident report PDF (reportlab)."""
from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

from reportlab.graphics.shapes import Drawing, Line, PolyLine, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from .. import __version__
from .incident import MAP_CONTEXT_S, Incident

COMPASS = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
BLUE = colors.HexColor("#1a5ad2")
RED = colors.HexColor("#d71e1e")
GREY = colors.HexColor("#666666")
LIGHT = colors.HexColor("#eef1f6")


# ------------------------------------------------------------------ fonts
def _fonts() -> tuple[str, str, str]:
    """A Unicode TTF if one is around (transcripts may hold any text), else Helvetica."""
    import os
    dirs = ["/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/dejavu",
            "/Library/Fonts", "/System/Library/Fonts/Supplemental",
            os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")]
    pairs = [("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSansMono.ttf"),
             ("Arial.ttf", "Arial Bold.ttf", "Courier New.ttf"),
             ("arial.ttf", "arialbd.ttf", "cour.ttf")]
    for d in dirs:
        for reg, bold, mono in pairs:
            r, b, m = (os.path.join(d, x) for x in (reg, bold, mono))
            if os.path.isfile(r) and os.path.isfile(b):
                try:
                    pdfmetrics.registerFont(TTFont("BDC", r))
                    pdfmetrics.registerFont(TTFont("BDC-Bold", b))
                    mono_name = "Courier"
                    if os.path.isfile(m):
                        pdfmetrics.registerFont(TTFont("BDC-Mono", m))
                        mono_name = "BDC-Mono"
                    return "BDC", "BDC-Bold", mono_name
                except Exception:  # noqa: BLE001
                    continue
    return "Helvetica", "Helvetica-Bold", "Courier"


# ------------------------------------------------------------------ formatting
def fmt_offset(hours: float | None) -> str:
    if hours is None:
        return "unknown"
    sign = "+" if hours >= 0 else "-"
    m = int(round(abs(hours) * 60))
    return f"UTC{sign}{m // 60:02}:{m % 60:02}"


def fmt_rel(r: float) -> str:
    return f"{r:+.1f} s" if abs(r - round(r)) > 0.05 else f"{r:+.0f} s"


def compass(bearing: float | None) -> str:
    if bearing is None:
        return ""
    return COMPASS[int((bearing % 360) / 22.5 + 0.5) % 16]


def dms(v: float, pos: str, neg: str) -> str:
    h = pos if v >= 0 else neg
    v = abs(v)
    d = int(v)
    m = (v - d) * 60
    s = (m - int(m)) * 60
    return f"{d}°{int(m):02}'{s:04.1f}\"{h}"


def mph(kmh: float | None) -> str:
    return "" if kmh is None else f"{kmh:.0f} km/h ({kmh / 1.609344:.0f} mph)"


def esc(t: str) -> str:
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


# ------------------------------------------------------------------ speed graph
def speed_chart(inc: Incident, width: float, height: float, font: str) -> Drawing:
    d = Drawing(width, height)
    left, right, bottom, top = 42, 10, 30, 14
    pw, ph = width - left - right, height - bottom - top
    lo, hi = inc.start_rel, inc.end_rel
    if hi - lo < 1:
        hi = lo + 1
    speeds = [s.speed_kmh for s in inc.samples if s.speed_kmh is not None]
    vmax = max(speeds + [10.0])
    step = 10 if vmax <= 60 else 20 if vmax <= 140 else 50
    ymax = math.ceil(vmax * 1.1 / step) * step

    def X(r):
        return left + (r - lo) / (hi - lo) * pw

    def Y(v):
        return bottom + v / ymax * ph

    d.add(Rect(left, bottom, pw, ph, fillColor=colors.white, strokeColor=colors.HexColor("#999999"),
               strokeWidth=0.6))
    v = 0
    while v <= ymax + 0.01:
        d.add(Line(left, Y(v), left + pw, Y(v), strokeColor=colors.HexColor("#e2e2e2"),
                   strokeWidth=0.5))
        d.add(String(left - 4, Y(v) - 3, f"{v:g}", fontName=font, fontSize=7, textAnchor="end",
                     fillColor=GREY))
        v += step
    tstep = 5 if hi - lo <= 40 else 10 if hi - lo <= 90 else 30
    t = math.ceil(lo / tstep) * tstep
    while t <= hi + 0.01:
        d.add(Line(X(t), bottom, X(t), bottom - 3, strokeColor=GREY, strokeWidth=0.5))
        d.add(String(X(t), bottom - 12, f"{t:+g}" if t else "0", fontName=font, fontSize=7,
                     textAnchor="middle", fillColor=GREY))
        t += tstep
    d.add(String(left + pw / 2, 2, "seconds from the incident", fontName=font, fontSize=7.5,
                 textAnchor="middle", fillColor=GREY))
    d.add(String(4, bottom + ph + 4, "km/h", fontName=font, fontSize=7.5, fillColor=GREY))
    for b in inc.braking:
        x = X(b["rel"])
        d.add(Rect(x - 4, bottom, 8, ph, fillColor=colors.Color(1, 0.6, 0, 0.18), strokeColor=None))
    # line, broken where a second of GPS is missing
    run: list[float] = []
    prev = None
    for s in inc.samples:
        if s.speed_kmh is None:
            continue
        if prev is not None and s.rel - prev > 1.6 and len(run) >= 4:
            d.add(PolyLine(run, strokeColor=BLUE, strokeWidth=1.6))
            run = []
        elif prev is not None and s.rel - prev > 1.6:
            run = []
        run += [X(s.rel), Y(min(s.speed_kmh, ymax))]
        prev = s.rel
    if len(run) >= 4:
        d.add(PolyLine(run, strokeColor=BLUE, strokeWidth=1.6))
    for s in inc.samples:
        if s.speed_kmh is not None:
            d.add(Rect(X(s.rel) - 1, Y(min(s.speed_kmh, ymax)) - 1, 2, 2, fillColor=BLUE,
                       strokeColor=None))
    d.add(Line(X(0), bottom, X(0), bottom + ph, strokeColor=RED, strokeWidth=1.2,
               strokeDashArray=[3, 2]))
    d.add(String(X(0) + 3, bottom + ph - 9, "incident", fontName=font, fontSize=7.5, fillColor=RED))
    if not speeds:
        d.add(String(left + pw / 2, bottom + ph / 2, "no GPS speed in this window",
                     fontName=font, fontSize=10, textAnchor="middle", fillColor=GREY))
    return d


# ------------------------------------------------------------------ document
def write_pdf(inc: Incident, dest: Path, *, stills: list[dict], map_image: Path | None,
              map_info: dict, clip_file: Path | None, clip_sha: str, title: str = "",
              paper: str = "letter", generated: datetime | None = None,
              extra_files: list[tuple[str, int, str]] | None = None) -> Path:
    font, bold, mono = _fonts()
    ss = getSampleStyleSheet()
    body = ParagraphStyle("b", parent=ss["Normal"], fontName=font, fontSize=9, leading=12)
    small = ParagraphStyle("s", parent=body, fontSize=7.5, leading=9.5, textColor=GREY)
    cell = ParagraphStyle("c", parent=body, fontSize=8, leading=10)
    cellmono = ParagraphStyle("cm", parent=cell, fontName=mono, fontSize=6.8, leading=8.5)
    h1 = ParagraphStyle("h1", parent=body, fontName=bold, fontSize=17, leading=21, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=body, fontName=bold, fontSize=11.5, leading=14,
                        spaceBefore=8, spaceAfter=4, textColor=colors.HexColor("#1b2a4a"))
    page = LETTER if paper.lower() == "letter" else A4
    doc = SimpleDocTemplate(str(dest), pagesize=page, leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=title or "Dashcam incident report",
                            author="betterdashcams", subject="Dashcam incident report",
                            creator=f"betterdashcams {__version__}")
    W = page[0] - 28 * mm
    generated = generated or datetime.now().astimezone()
    pos = inc.position()
    at0 = inc.sample_at(0.0, 1.5)
    utc = inc.moment_utc
    off = fmt_offset(inc.utc_offset_hours)
    story: list = []

    def footer(canvas, _doc):
        canvas.saveState()
        canvas.setFont(font, 7)
        canvas.setFillColor(GREY)
        canvas.drawString(14 * mm, 8 * mm,
                          f"Incident {inc.moment:%Y-%m-%d %H:%M:%S} · generated "
                          f"{generated:%Y-%m-%d %H:%M %Z} by betterdashcams {__version__}")
        canvas.drawRightString(page[0] - 14 * mm, 8 * mm, f"Page {canvas.getPageNumber()}")
        canvas.restoreState()

    def table(rows, widths, style=None, header=False):
        t = Table(rows, colWidths=widths, hAlign="LEFT")
        st = [("VALIGN", (0, 0), (-1, -1), "TOP"),
              ("FONTNAME", (0, 0), (-1, -1), font), ("FONTSIZE", (0, 0), (-1, -1), 8),
              ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
              ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
              ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#dddddd"))]
        if header:
            st += [("BACKGROUND", (0, 0), (-1, 0), LIGHT), ("FONTNAME", (0, 0), (-1, 0), bold)]
        t.setStyle(TableStyle(st + (style or [])))
        return t

    # ---------------------------------------------------------------- page 1
    story.append(Paragraph(esc(title or "Dashcam incident report"), h1))
    story.append(Paragraph(
        f"{inc.moment:%A, %B} {inc.moment.day}, {inc.moment:%Y} at {inc.moment:%H:%M:%S} "
        f"(camera clock, {off})", body))
    story.append(Spacer(1, 5))

    loc = "unknown (no GPS fix within 5 s)"
    link = ""
    if pos:
        loc = (f"{pos.lat:.6f}, {pos.lon:.6f}  ({dms(pos.lat, 'N', 'S')} "
               f"{dms(pos.lon, 'E', 'W')})")
        if abs(pos.rel) > 1.5:
            loc += f", fix from {fmt_rel(pos.rel)}"
        url = f"https://www.openstreetmap.org/?mlat={pos.lat:.6f}&mlon={pos.lon:.6f}#map=18/{pos.lat:.6f}/{pos.lon:.6f}"
        gurl = f"https://www.google.com/maps/search/?api=1&query={pos.lat:.6f},{pos.lon:.6f}"
        link = (f'<link href="{esc(url)}" color="blue">OpenStreetMap</link> · '
                f'<link href="{esc(gurl)}" color="blue">Google Maps</link>')
    speeds = [s.speed_kmh for s in inc.samples if s.speed_kmh is not None]
    before = [s.speed_kmh for s in inc.samples if s.speed_kmh is not None and -10 <= s.rel <= 0]
    brakes = "; ".join(f"{fmt_rel(b['rel'])}: {b['detail']}" for b in inc.braking) or \
        ("none detected" if speeds else "unknown (no GPS speed)")
    utc_txt = f"{utc:%Y-%m-%d %H:%M:%S} UTC" if utc else "unknown (no GPS time)"
    if utc and at0 and at0.utc:
        utc_txt += " (from the GPS clock)"
    elif utc:
        utc_txt += f" (camera clock {off})"
    locked = any(s.locked for s in inc.sources)
    rows = [
        ["Local time", f"{inc.moment:%Y-%m-%d %H:%M:%S}  ({off}, camera clock)"],
        ["UTC time", utc_txt],
        ["Location", Paragraph(esc(loc) + (f"<br/>{link}" if link else ""), cell)],
        ["Speed at incident", mph(at0.speed_kmh) if at0 and at0.speed_kmh is not None else
         "unknown"],
        ["Heading", f"{at0.bearing:.0f}° {compass(at0.bearing)}" if at0 and at0.bearing is not None
         else "unknown"],
        ["Speed 10 s before", f"{min(before):.0f} to {max(before):.0f} km/h" if before else "unknown"],
        ["Top speed in window", mph(max(speeds)) if speeds else "unknown"],
        ["Hard braking (GPS)", Paragraph(esc(brakes), cell)],
        ["Camera", f"{'Front' if inc.camera == 'F' else 'Rear' if inc.camera == 'R' else inc.camera}"
         f" · {'locked by the camera (G-sensor / button)' if locked else 'normal loop recording'}"],
        ["Footage covered", f"{fmt_rel(inc.start_rel)} to {fmt_rel(inc.end_rel)} around the "
         f"incident, from {len(inc.sources)} original clip(s)"],
        ["Incident point", f"{inc.clip.path.name} at {inc.offset:.1f} s"],
    ]
    if clip_file:
        rows.append(["Exported clip", Paragraph(f"{esc(clip_file.name)}<br/>"
                                                f"<font name='{mono}' size='6.8'>SHA-256 {clip_sha}</font>", cell)])
    story.append(table([[Paragraph(f"<b>{esc(a)}</b>", cell) if isinstance(a, str) else a, b]
                        for a, b in rows], [38 * mm, W - 38 * mm]))
    story.append(Spacer(1, 6))
    hero = next((s for s in stills if abs(s["rel"]) < 0.01), stills[0] if stills else None)
    if hero:
        iw = W
        ih = iw * hero["h"] / hero["w"]
        maxh = page[1] - 28 * mm - 115 * mm
        if ih > maxh:
            ih, iw = maxh, maxh * hero["w"] / hero["h"]
        story.append(Image(str(hero["path"]), width=iw, height=ih))
        story.append(Paragraph(_still_caption(hero, inc), small))

    # ---------------------------------------------------------------- map + speed
    story.append(PageBreak())
    story.append(Paragraph("Route and speed", h2))
    if map_image:
        from PIL import Image as PILImage
        with PILImage.open(map_image) as im:
            mw, mh = im.size
        story.append(Image(str(map_image), width=W, height=W * mh / mw))
        cap = (f"Blue: the {fmt_rel(inc.start_rel)} to {fmt_rel(inc.end_rel)} window (dots every 10 s). "
               f"Grey: about {MAP_CONTEXT_S:.0f} s before and after for context. Red: the incident.")
        if map_info.get("attribution"):
            cap += f" Map data {map_info['attribution']}."
        else:
            cap += " Map tiles were not available offline, so the route is drawn on a coordinate grid."
        story.append(Paragraph(esc(cap), small))
    else:
        story.append(Paragraph("No GPS fix in this window, so there is no map.", body))
    story.append(Spacer(1, 8))
    story.append(speed_chart(inc, W, 62 * mm, font))
    story.append(Paragraph(
        "Speed from the camera's GPS, about one reading per second. Gaps in the line are "
        "seconds without a fix. Shaded bands mark hard braking worked out from the GPS speed "
        "(the camera stores no raw G-sensor data). Single readings of 0 km/h while moving are "
        "a known GPS glitch on this camera.", small))

    # ---------------------------------------------------------------- stills
    if stills:
        story.append(PageBreak())
        story.append(Paragraph("Stills before, during and after", h2))
        cw = (W - 6) / 2
        cells = []
        for s in stills:
            ih = cw * s["h"] / s["w"]
            cells.append([Image(str(s["path"]), width=cw - 4, height=ih - 4 * s["h"] / s["w"]),
                          Paragraph(_still_caption(s, inc), small)])
        grid = []
        for i in range(0, len(cells), 2):
            pair = cells[i:i + 2]
            grid.append([Table([[c[0]], [c[1]]], colWidths=[cw]) for c in pair] +
                        ([""] if len(pair) == 1 else []))
        t = Table(grid, colWidths=[cw + 3, cw + 3], hAlign="LEFT")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0),
                               ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
        story.append(t)
        story.append(Paragraph("Full-size frames are saved next to this PDF in the stills "
                               "folder; their SHA-256 hashes are in SHA256SUMS.txt.", small))

    # ---------------------------------------------------------------- transcript
    story.append(PageBreak())
    story.append(Paragraph("What was said", h2))
    if inc.transcript:
        rows = [["Time", "From incident", "Text"]]
        for ln in inc.transcript:
            rows.append([f"{inc.wall_at(ln.rel):%H:%M:%S}", fmt_rel(ln.rel),
                         Paragraph(esc(ln.text), cell)])
        story.append(table(rows, [20 * mm, 24 * mm, W - 44 * mm], header=True))
        story.append(Paragraph("Automatic speech-to-text (Whisper) of the camera's microphone; "
                               "it can mishear words. Check against the exported clip.", small))
    else:
        story.append(Paragraph("No transcript for these clips." +
                               (" Run Transcribe on them to include what was said."
                                if not inc.transcripts_dir else
                                f" Looked in {esc(str(inc.transcripts_dir))}."), body))

    # ---------------------------------------------------------------- files & integrity
    story.append(Paragraph("Original files and integrity", h2))
    rows = [["Original clip", "Recorded", "Size", "Used", "SHA-256"]]
    for s in inc.sources:
        rows.append([Paragraph(esc(s.name) + (" <font color='#d71e1e'>locked</font>" if s.locked
                                               else ""), cell),
                     f"{s.start:%Y-%m-%d %H:%M:%S}\n{s.duration:.1f} s",
                     human_size(s.size), f"{s.in_s:.1f}-{s.out_s:.1f} s",
                     Paragraph(s.sha256, cellmono)])
    story.append(table(rows, [44 * mm, 33 * mm, 17 * mm, 20 * mm, W - 114 * mm], header=True))
    extra = []
    if any(s.import_hash for s in inc.sources):
        extra.append("Each clip was copied off the SD card by bdc import, which recorded a "
                     "BLAKE2b-256 hash of the card's bytes at the time: "
                     + "; ".join(f"{esc(s.name)}: <font name='{mono}' size='6.5'>{s.import_hash}</font>"
                                 for s in inc.sources if s.import_hash) + ".")
    extra.append("SHA-256 hashes were computed from the files above when this report was made. "
                 "Anyone can recompute them (Windows: <font name='%s'>certutil -hashfile FILE "
                 "SHA256</font>; macOS/Linux: <font name='%s'>shasum -a 256 FILE</font>) to "
                 "confirm the footage has not been changed." % (mono, mono))
    if clip_file:
        extra.append(f"The exported clip {esc(clip_file.name)} is cut from these originals by "
                     "stream copy (no re-encoding, so picture and sound are unchanged); cut "
                     "points snap to the nearest keyframe, about 0.5 s on this camera.")
    for e in extra:
        story.append(Paragraph(e, small))
        story.append(Spacer(1, 2))
    if extra_files:
        rows = [["File in this report folder", "Size", "SHA-256"]]
        for name, size, sha in extra_files:
            rows.append([Paragraph(esc(name), cell), human_size(size), Paragraph(sha, cellmono)])
        story.append(Spacer(1, 4))
        story.append(table(rows, [60 * mm, 18 * mm, W - 78 * mm], header=True))

    # ---------------------------------------------------------------- notes
    story.append(Paragraph("How these figures were made", h2))
    notes = [
        "Times come from the camera's clock (file names). The UTC time comes from the GPS "
        "receiver when it had a fix; the camera's offset from UTC is worked out from the same "
        "GPS times.",
        "Position, speed and heading come from the GPS data the camera embeds in each clip, "
        "one reading per second. Consumer GPS is usually accurate to a few metres.",
        *inc.notes,
    ]
    for n in notes:
        story.append(Paragraph("• " + esc(n), body))

    # ---------------------------------------------------------------- GPS appendix
    if inc.samples:
        story.append(PageBreak())
        story.append(Paragraph("Appendix: GPS readings in the window", h2))
        rows = [["From incident", "Camera clock", "UTC", "Latitude", "Longitude", "km/h", "Heading"]]
        for s in inc.samples:
            rows.append([fmt_rel(s.rel), f"{s.wall:%H:%M:%S}",
                         f"{s.utc:%H:%M:%S}" if s.utc else "",
                         f"{s.lat:.6f}", f"{s.lon:.6f}",
                         "" if s.speed_kmh is None else f"{s.speed_kmh:.1f}",
                         "" if s.bearing is None else f"{s.bearing:.0f}° {compass(s.bearing)}"])
        zero = [i for i, s in enumerate(inc.samples, 1) if abs(s.rel) < 0.5]
        style = [("BACKGROUND", (0, i), (-1, i), colors.HexColor("#fde2e2")) for i in zero]
        story.append(table(rows, [24 * mm, 24 * mm, 20 * mm, 28 * mm, 28 * mm, 18 * mm,
                                  W - 142 * mm], style=style, header=True))
        story.append(Paragraph("The same readings are in gps.csv next to this PDF.", small))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return dest


def _still_caption(s: dict, inc: Incident) -> str:
    when = inc.wall_at(s["rel"])
    parts = [f"<b>{fmt_rel(s['rel'])}</b>" if s["rel"] else "<b>Incident</b>",
             f"{when:%H:%M:%S}.{int(when.microsecond / 1e5)}"]
    smp = inc.sample_at(s["rel"], 1.0)
    if smp and smp.speed_kmh is not None:
        parts.append(f"{smp.speed_kmh:.0f} km/h")
    parts.append(f"{esc(s['clip'])} @ {s['at']:.1f} s")
    return " · ".join(parts)


__all__ = ["write_pdf", "speed_chart", "fmt_offset"]
