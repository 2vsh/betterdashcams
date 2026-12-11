"""The footage library: one shared home for imported clips and everything
computed from them. Every feature (import, map, event search, highlights)
reads and writes here instead of keeping its own index on the SD card.

Layout (``DCIM/`` mirrors the card, so every ``bdc`` command can read a
library exactly like a card)::

    <library>/DCIM/Movie/...        clips, same subfolders as the card (RO, Parking)
    <library>/DCIM/Photo/...        photos
    <library>/Combined/             `bdc combine` output
    <library>/Transcripts/          `bdc transcribe` output
    <library>/Highlights/           `bdc highlights` output
    <library>/Conflicts/<import>/   same file name, different content (never overwritten)
    <library>/.bdc/library.db       SQLite: clips, GPS, per-clip results, history

Stable clip IDs
    ``clip_id(name)`` is the camera's file stem in upper case, e.g.
    ``2026_1204_125413_034200F``. It stays the same when the camera moves a
    clip into RO, on the card and in the library, and across drive letters.
    Key every per-clip result by it, never by a path.

Using it from a feature::

    from betterdashcams.library import Library, default_library, clip_id
    lib = Library(default_library())          # or Library(path)
    for c in lib.clips(kind="drive", since=datetime(2026, 12, 4)):
        c.id, c.path, c.start, c.duration, c.locked, c.has_gps
    lib.gps(c.id)                              # [GpsPoint(t, utc, lat, lon, speed_kmh, bearing)]
    lib.track(since, until)                    # GPS of every clip in a time range, in order
    lib.put_result(c.id, "events", {...})      # any JSON, one value per (clip, kind)
    lib.results("events")                      # {clip_id: value}

SQLite (WAL mode) lets the GUI read while an import or another job writes.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .clips import Clip, parse_name

COMBINED, TRANSCRIPTS, HIGHLIGHTS, CONFLICTS = "Combined", "Transcripts", "Highlights", "Conflicts"
SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY,        -- clip_id(): camera file stem, upper case
    name TEXT NOT NULL,         -- file name as on the card
    rel TEXT NOT NULL,          -- path under the library, '/' separated
    size INTEGER NOT NULL,
    hash TEXT NOT NULL,         -- blake2b-256 of the card's bytes
    start TEXT NOT NULL,        -- clip start, camera clock, ISO
    seq INTEGER NOT NULL,
    camera TEXT NOT NULL,       -- F / R / I
    kind TEXT NOT NULL,         -- drive / parking / photo
    locked INTEGER NOT NULL,
    duration REAL,              -- seconds (ffprobe), NULL until indexed
    utc_offset_hours REAL,      -- camera clock minus UTC from GPS, NULL if no fix
    gps_points INTEGER,         -- fixes stored in gps; NULL = not indexed yet
    imported TEXT NOT NULL,
    card TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS clips_start ON clips(start);
CREATE TABLE IF NOT EXISTS gps (
    clip_id TEXT NOT NULL,
    t REAL NOT NULL,            -- seconds from clip start
    utc TEXT,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    speed_kmh REAL,
    bearing REAL,
    PRIMARY KEY (clip_id, t)
);
CREATE TABLE IF NOT EXISTS results (
    clip_id TEXT NOT NULL,
    kind TEXT NOT NULL,         -- feature name, e.g. 'events', 'transcript'
    data TEXT NOT NULL,         -- JSON
    updated TEXT NOT NULL,
    PRIMARY KEY (clip_id, kind)
);
CREATE TABLE IF NOT EXISTS history (
    n INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,         -- import / check
    at TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE INDEX IF NOT EXISTS results_kind ON results(kind);
"""


def is_library(root: str | os.PathLike) -> bool:
    """True if ``root`` is a footage library (not a camera card). A library is
    on the computer, so commands may write their output inside it
    (Combined/, Highlights/...); a card is never written to."""
    return (Path(root) / ".bdc" / "library.db").exists()


def clip_id(name: str | os.PathLike) -> str:
    """Stable ID of a camera file: its stem in upper case."""
    return Path(name).stem.upper()


@dataclass
class LibClip:
    id: str
    name: str
    rel: str
    path: Path
    size: int
    hash: str
    start: datetime
    seq: int
    camera: str
    kind: str
    locked: bool
    duration: float | None
    utc_offset_hours: float | None
    gps_points: int | None
    imported: str
    card: str

    @property
    def is_photo(self) -> bool:
        return self.kind == "photo"

    @property
    def has_gps(self) -> bool:
        return bool(self.gps_points)

    def as_clip(self) -> Clip:
        """The same file as a ``clips.Clip``, for code written for cards."""
        c = parse_name(self.path)
        c.locked = self.locked
        c.duration = self.duration
        c.start = self.start  # stored at import (later pieces of a split X5 recording)
        return c


@dataclass
class GpsPoint:
    clip_id: str
    t: float
    utc: str | None
    lat: float
    lon: float
    speed_kmh: float | None
    bearing: float | None


def _clean(points: list[GpsPoint]) -> list[GpsPoint]:
    """One clip's points without GPS glitches (see ``gps.drop_glitches``)."""
    from .highlights.gps import drop_glitches
    return drop_glitches(points, lambda p: (p.t, p.lat, p.lon))[0]


# ------------------------------------------------------------------ default location
def _config_file() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home())
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "betterdashcams" / "settings.json"


def default_library() -> Path | None:
    """The library the user picked (env ``BDC_LIBRARY`` wins), or None."""
    env = os.environ.get("BDC_LIBRARY")
    if env:
        return Path(env)
    try:
        v = json.loads(_config_file().read_text(encoding="utf-8")).get("library")
        return Path(v) if v else None
    except (OSError, ValueError, AttributeError):
        return None


def set_default_library(path: str | os.PathLike | None) -> None:
    f = _config_file()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data["library"] = str(path) if path else None
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")


# ------------------------------------------------------------------ library
class Library:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        self.meta = self.root / ".bdc"
        self.db_path = self.meta / "library.db"
        self._ready = False  # schema created by this process (see db())

    # folders other features write to
    @property
    def dcim(self) -> Path:
        return self.root / "DCIM"

    @property
    def combined(self) -> Path:
        return self.root / COMBINED

    @property
    def transcripts(self) -> Path:
        return self.root / TRANSCRIPTS

    @property
    def highlights(self) -> Path:
        return self.root / HIGHLIGHTS

    @property
    def exists(self) -> bool:
        return self.db_path.exists()

    def path(self, rel: str) -> Path:
        return self.root.joinpath(*rel.split("/"))

    def free_bytes(self) -> int:
        p = self.root
        while not p.exists() and p.parent != p:
            p = p.parent
        return shutil.disk_usage(p).free

    # ---------------------------------------------------------------- db
    @contextmanager
    def db(self) -> Iterator[sqlite3.Connection]:
        """A short-lived connection; commits on success. Safe from any thread."""
        setup = not self._ready or not self.db_path.exists()
        if setup:
            self.meta.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        try:
            # WAL mode is stored in the file, so only the first connection of
            # a process sets it up; doing it (and the schema) on every one cost
            # about 2 ms per call, and imports call this several times a clip.
            # NORMAL is the usual pairing with WAL: a power cut can lose the
            # last commits but never corrupts the database, and a lost record
            # shows up as "already in the library, will hash-check" next time.
            con.execute("PRAGMA synchronous=NORMAL")
            if setup:
                con.execute("PRAGMA journal_mode=WAL")
                con.executescript(_SCHEMA)
                con.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)",
                            (str(SCHEMA_VERSION),))
                con.commit()
                self._ready = True
            yield con
            con.commit()
        finally:
            con.close()

    def _row(self, r: sqlite3.Row) -> LibClip:
        return LibClip(
            id=r["id"], name=r["name"], rel=r["rel"], path=self.path(r["rel"]), size=r["size"],
            hash=r["hash"], start=datetime.fromisoformat(r["start"]), seq=r["seq"],
            camera=r["camera"], kind=r["kind"], locked=bool(r["locked"]), duration=r["duration"],
            utc_offset_hours=r["utc_offset_hours"], gps_points=r["gps_points"],
            imported=r["imported"], card=r["card"])

    # ---------------------------------------------------------------- clips
    def get(self, cid_or_name: str) -> LibClip | None:
        if not self.exists:
            return None
        with self.db() as con:
            r = con.execute("SELECT * FROM clips WHERE id=?", (clip_id(cid_or_name),)).fetchone()
        return self._row(r) if r else None

    def by_id(self, photos: bool = True) -> dict[str, LibClip]:
        """Every imported file keyed by clip ID, in one query (use instead of
        ``get`` in a loop over a card)."""
        return {c.id: c for c in self.clips(photos=photos)}

    def clips(self, *, kind: str | None = None, since: datetime | None = None,
              until: datetime | None = None, photos: bool = False) -> list[LibClip]:
        """Imported files in recording order. ``kind``: drive / parking / photo."""
        if not self.exists:
            return []
        q, args = "SELECT * FROM clips WHERE 1=1", []
        if kind:
            q += " AND kind=?"
            args.append(kind)
        elif not photos:
            q += " AND kind!='photo'"
        if since:
            q += " AND start>=?"
            args.append(since.isoformat())
        if until:
            q += " AND start<?"
            args.append(until.isoformat())
        with self.db() as con:
            rows = con.execute(q + " ORDER BY start, seq", args).fetchall()
        out = [self._row(r) for r in rows]
        # Split Insta360 recordings imported before their real starts were
        # known all carry the first piece's start.
        from .clips import chain_split_recordings
        if chain_split_recordings(out):
            out.sort(key=lambda c: (c.start, c.seq))
        return out

    def record(self, clip: Clip, rel: str, size: int, digest: str, card: str = "") -> str:
        """Add or update one imported file (keeps index data already stored)."""
        cid = clip_id(clip.path.name)
        with self.db() as con:
            con.execute(
                "INSERT INTO clips (id,name,rel,size,hash,start,seq,camera,kind,locked,imported,card)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
                " name=excluded.name, rel=excluded.rel, size=excluded.size, hash=excluded.hash,"
                " locked=excluded.locked",
                (cid, clip.path.name, rel, size, digest, clip.start.isoformat(), clip.seq,
                 clip.camera, clip.kind, int(clip.locked), _now(), card))
        return cid

    # ---------------------------------------------------------------- GPS & duration
    def index_clip(self, cid: str) -> LibClip | None:
        """Read duration and the GPS track from the library copy and store
        them. Safe to call again; a clip without GPS stores 0 points."""
        c = self.get(cid)
        if c is None or c.is_photo:
            return c
        return self.store_index(c, read_index(c))

    def index_many(self, clips: list[LibClip], workers: int | None = None
                   ) -> Iterator[LibClip]:
        """``index_clip`` for many clips: the files are read on a few threads
        (``index_workers()``), the results written here, in order, by this
        thread only (one SQLite writer). Yields each clip as it's stored."""
        from .parallel import ordered
        todo = [c for c in clips if not c.is_photo]
        run = ordered(read_index, todo, index_workers() if workers is None else workers,
                      "bdc-index")
        try:
            for c, data, err in run:
                if err is not None:
                    raise err
                yield self.store_index(c, data)
        finally:
            run.close()

    def store_index(self, c: LibClip, data: tuple) -> LibClip:
        """Write what ``read_index`` read (the only part that touches the db)."""
        duration, offset, points = data
        cid = c.id
        rows = [(cid, *p) for p in points]
        with self.db() as con:
            con.execute("DELETE FROM gps WHERE clip_id=?", (cid,))
            con.executemany("INSERT OR REPLACE INTO gps VALUES (?,?,?,?,?,?,?)", rows)
            con.execute("UPDATE clips SET duration=?, utc_offset_hours=?, gps_points=? WHERE id=?",
                        (duration, offset, len(rows), cid))
        c.duration, c.utc_offset_hours, c.gps_points = duration, offset, len(rows)
        return c

    def unindexed(self) -> list[LibClip]:
        return [c for c in self.clips() if c.gps_points is None]

    def gps(self, cid: str) -> list[GpsPoint]:
        if not self.exists:
            return []
        with self.db() as con:
            rows = con.execute("SELECT * FROM gps WHERE clip_id=? ORDER BY t",
                               (clip_id(cid),)).fetchall()
        return _clean([GpsPoint(**dict(r)) for r in rows])

    def gps_many(self, ids: list[str] | None = None) -> dict[str, list[GpsPoint]]:
        """GPS of many clips in one connection: ``{clip_id: points by t}``.
        ``None`` reads every clip. Clips without points are left out."""
        out: dict[str, list[GpsPoint]] = {}
        if not self.exists:
            return out
        with self.db() as con:
            if ids is None:
                parts = [None]
            else:
                ids = [clip_id(i) for i in ids]
                parts = [ids[k:k + 500] for k in range(0, len(ids), 500)]
            for part in parts:
                q = "SELECT * FROM gps"
                if part is not None:
                    q += f" WHERE clip_id IN ({','.join('?' * len(part))})"
                for r in con.execute(q + " ORDER BY clip_id, t", part or ()):
                    out.setdefault(r["clip_id"], []).append(GpsPoint(*r))
        # Rows imported before the glitch filter existed may hold bad fixes.
        out = {k: v for k, v in ((k, _clean(v)) for k, v in out.items()) if v}
        return out

    def track(self, since: datetime | None = None, until: datetime | None = None,
              kind: str | None = None) -> list[GpsPoint]:
        """GPS points of every clip starting in [since, until), in recording order."""
        q, args = ("SELECT g.* FROM gps g JOIN clips c ON c.id = g.clip_id"
                   " WHERE c.gps_points > 0"), []
        if kind:
            q += " AND c.kind=?"
            args.append(kind)
        else:
            q += " AND c.kind!='photo'"
        if since:
            q += " AND c.start>=?"
            args.append(since.isoformat())
        if until:
            q += " AND c.start<?"
            args.append(until.isoformat())
        if not self.exists:
            return []
        with self.db() as con:
            rows = con.execute(q + " ORDER BY c.start, c.seq, g.t", args).fetchall()
        out: list[GpsPoint] = []
        run: list[GpsPoint] = []
        for p in (GpsPoint(*r) for r in rows):
            if run and p.clip_id != run[-1].clip_id:
                out += _clean(run)
                run = []
            run.append(p)
        return out + _clean(run)

    # ---------------------------------------------------------------- results
    def put_result(self, cid: str, kind: str, data: Any) -> None:
        with self.db() as con:
            con.execute("INSERT OR REPLACE INTO results VALUES (?,?,?,?)",
                        (clip_id(cid), kind, json.dumps(data), _now()))

    def result(self, cid: str, kind: str) -> Any:
        if not self.exists:
            return None
        with self.db() as con:
            r = con.execute("SELECT data FROM results WHERE clip_id=? AND kind=?",
                            (clip_id(cid), kind)).fetchone()
        return json.loads(r["data"]) if r else None

    def results(self, kind: str) -> dict[str, Any]:
        if not self.exists:
            return {}
        with self.db() as con:
            rows = con.execute("SELECT clip_id, data FROM results WHERE kind=?", (kind,)).fetchall()
        return {r["clip_id"]: json.loads(r["data"]) for r in rows}

    # ---------------------------------------------------------------- history
    def add_history(self, rec: dict) -> None:
        with self.db() as con:
            con.execute("INSERT INTO history (type, at, data) VALUES (?,?,?)",
                        (rec.get("type", ""), _now(), json.dumps(rec)))

    def history(self) -> list[dict]:
        if not self.exists:
            return []
        with self.db() as con:
            rows = con.execute("SELECT data FROM history ORDER BY n").fetchall()
        return [json.loads(r["data"]) for r in rows]


def index_workers() -> int:
    """Library clips whose GPS is read at once: BDC_GPS_READERS, else up to 6."""
    from .parallel import workers
    return workers("BDC_GPS_READERS", 6, cap=8)


def read_index(c: LibClip) -> tuple[float | None, float | None, list[tuple]]:
    """(duration, UTC offset hours, GPS rows without clip id) from the file.
    Only reads the file, never the database, so it can run on any thread."""
    duration, offset = c.duration, c.utc_offset_hours
    if duration is None:
        duration = clip_duration(c.path)
    points = []
    try:
        from .highlights.gps import camera_utc_offset, read_track
        track = read_track(c.path)
        for fx in track:
            if fx.valid and fx.lat is not None and fx.lon is not None:
                points.append((float(fx.index), fx.utc.isoformat() if fx.utc else None,
                               fx.lat, fx.lon, fx.speed_kmh, fx.bearing))
        off = camera_utc_offset(track, c.start) if track else None
        offset = off.total_seconds() / 3600 if off is not None else offset
    except Exception:
        pass
    return duration, offset, points


def clip_duration(path: str | os.PathLike) -> float | None:
    """Seconds, from the MP4 header (a few KB read) or ffprobe when that fails.
    ffprobe costs about 50 ms a clip, which added minutes to big imports."""
    from .viewer.timeline import mp4_duration
    d = mp4_duration(path)
    if d:
        return d
    try:
        from .ffmpeg import probe
        return probe(path).duration
    except Exception:
        return None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")
