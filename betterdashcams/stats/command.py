"""`bdc stats`: driving stats per trip, day, week or month, from the library."""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime, timedelta

from . import core


def _when(text: str | None, end: bool = False) -> datetime | None:
    if not text:
        return None
    t = text.strip()
    if t.endswith("d") and t[:-1].isdigit():  # "30d" = the last 30 days
        return datetime.combine(datetime.now().date() - timedelta(days=int(t[:-1]) - 1),
                                datetime.min.time())
    w = datetime.fromisoformat(t)
    return w + timedelta(days=1) if end and len(t) == 10 else w


def add_parser(sub) -> None:
    p = sub.add_parser(
        "stats", help="distance, driving time, speeds, hard brakes and locked clips per trip/day/week/month",
        description="Driving stats from the footage library (run `bdc import` first). GPS "
                    "glitches are filtered out; parking-mode clips don't count.")
    p.add_argument("-l", "--library", default=None,
                   help="library folder (default: the one picked in the app, or $BDC_LIBRARY)")
    p.add_argument("--by", choices=core.PERIODS, default="day", help="group per (default day)")
    p.add_argument("--since", help="date/time, or e.g. 30d for the last 30 days")
    p.add_argument("--until", help="date/time (a bare date includes that day)")
    p.add_argument("--mph", action="store_true", help="miles and mph instead of km and km/h")
    p.add_argument("--brake-g", type=float, default=core.HARD_BRAKE_G,
                   help=f"hard-brake threshold in g (default {core.HARD_BRAKE_G})")
    p.add_argument("--gap", type=float, default=core.DEFAULT_GAP_SECONDS,
                   help="seconds without recording that end a trip (default 120)")
    p.add_argument("--all-periods", action="store_true", help="also list days/weeks with no driving")
    p.add_argument("--chart", default="distance", metavar="METRIC",
                   help="bar chart column: distance, time, avg, top, brakes, locked or none")
    out = p.add_mutually_exclusive_group()
    out.add_argument("--json", action="store_true", help="print JSON (totals, periods, trips)")
    out.add_argument("--csv", action="store_true", help="print CSV, one row per period")
    p.set_defaults(func=run)


def run(args) -> int:
    from ..library import Library, default_library
    root = args.library or default_library()
    if not root:
        print("No library folder: pass -l FOLDER (or pick one on the Import page).", file=sys.stderr)
        return 2
    lib = Library(root)
    if not lib.exists:
        print(f"No library at {root} (run `bdc import` first).", file=sys.stderr)
        return 2
    u = core.Units(args.mph)
    trips = core.compute_trips(lib, since=_when(args.since), until=_when(args.until, end=True),
                               gap=args.gap, brake_g=args.brake_g)
    periods = core.group(trips, args.by, fill=args.all_periods or args.json or args.csv)
    tot = core.total(trips)

    if args.json:
        json.dump({"units": {"distance": u.dist, "speed": u.speed}, "by": args.by,
                   "total": core.period_row(tot, u),
                   "periods": [core.period_row(p, u) for p in periods],
                   "trips": [core.period_row(p, u) for p in core.group(trips, "trip")]},
                  sys.stdout, indent=1)
        print()
        return 0
    if args.csv:
        rows = [core.period_row(p, u) for p in periods]
        for r in rows:
            r.pop("brakes", None)
        w = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]) if rows else ["period"])
        w.writeheader()
        w.writerows(rows)
        return 0

    if not trips:
        print("No drive trips in the library for that range.")
        return 0
    print_table(periods, u, args.by, args.chart)
    print()
    print_summary(tot, u)
    unidx = tot.unindexed
    if unidx:
        print(f"\n{unidx} clip(s) have no GPS read yet: run `bdc library-index` for full stats.")
    return 0


METRICS = {
    "distance": ("Distance", lambda p, u: u.d(p.distance_km) or 0.0),
    "time": ("Driving time (h)", lambda p, u: p.duration_s / 3600),
    "avg": ("Avg speed", lambda p, u: u.v(p.avg_kmh) or 0.0),
    "top": ("Top speed", lambda p, u: u.v(p.top_kmh) or 0.0),
    "brakes": ("Hard brakes", lambda p, u: p.hard_brakes),
    "locked": ("Locked clips", lambda p, u: p.locked_clips),
}


def print_table(periods: list[core.PeriodStats], u: core.Units, by: str, chart: str = "distance") -> None:
    first = {"trip": "Trip", "day": "Day", "week": "Week", "month": "Month"}[by]
    head = [first, "Trips", f"Dist {u.dist}", "Driving", "Moving", f"Avg {u.speed}",
            f"Top {u.speed}", "Brakes", "Locked", "GPS"]
    rows = []
    for p in periods:
        name = f"#{p.trips[0].index} {p.trips[0].start:%Y-%m-%d %H:%M}" if by == "trip" else (
            f"{p.key} {p.start:%a}" if by == "day" else p.key if by == "month"
            else f"{p.key} ({p.start:%b} {p.start.day})")
        rows.append([name, str(len(p.trips)), f"{u.d(p.distance_km):,.1f}",
                     core.fmt_duration(p.duration_s), core.fmt_duration(p.moving_s),
                     "–" if p.avg_kmh is None else f"{u.v(p.avg_kmh):.0f}",
                     "–" if p.top_kmh is None else f"{u.v(p.top_kmh):.0f}",
                     str(p.hard_brakes), str(p.locked_clips),
                     f"{p.gps_coverage:.0%}" if p.trips else ""])
    metric = METRICS.get(chart)
    if metric:
        head.append(metric[0])
        vals = [metric[1](p, u) for p in periods]
        top = max(vals, default=0) or 1
        for r, v in zip(rows, vals):
            r.append("█" * int(round(v / top * 30)) + ("▏" if 0 < v and v / top * 30 < 0.5 else ""))
    widths = [max(len(h), *(len(r[i]) for r in rows)) for i, h in enumerate(head)]
    left = {0, len(head) - 1} if metric else {0}

    def line(cells):
        return "  ".join(c.ljust(w) if i in left else c.rjust(w)
                         for i, (c, w) in enumerate(zip(cells, widths))).rstrip()
    print(line(head))
    print(line(["-" * w for w in widths]))
    for r in rows:
        print(line(r))


def print_summary(t: core.PeriodStats, u: core.Units) -> None:
    top = t.top_trip
    longest = t.longest_trip
    bp = t.brakes_per_100km
    lines = [
        ("Trips", f"{len(t.trips)} on {t.days} day(s), {t.trips[0].start:%Y-%m-%d} to {t.trips[-1].start:%Y-%m-%d}"),
        ("Distance", u.fd(t.distance_km)),
        ("Driving time", f"{core.fmt_duration(t.duration_s)} recorded, {core.fmt_duration(t.moving_s)} moving"),
        ("Average speed", f"{u.fv(t.avg_kmh)} while moving"),
        ("Top speed", u.fv(t.top_kmh) + (f" (trip #{top.index}, {top.start:%Y-%m-%d %H:%M})" if top else "")),
        ("Longest trip", f"{u.fd(longest.distance_km)} (#{longest.index}, {longest.start:%Y-%m-%d %H:%M})"
         if longest else "–"),
        ("Hard brakes", f"{t.hard_brakes}" + (f" ({bp * (core.KM_PER_MI if u.miles else 1):.1f} per 100 {u.dist})"
                                            if bp is not None else "")),
        ("Locked clips", str(t.locked_clips)),
        ("GPS", f"{t.gps_coverage:.0%} of driving time has a fix; {t.dropped} glitch fix(es) filtered"),
    ]
    w = max(len(k) for k, _ in lines)
    for k, v in lines:
        print(f"{k.rjust(w)}: {v}")
