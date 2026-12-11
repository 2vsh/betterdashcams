"""Copy new clips and photos from a card into a library folder, verified.

The library itself (layout, SQLite store, stable clip IDs) is
``betterdashcams.library``.

Rules:
* The card is only ever read. Nothing here deletes, renames or writes on it.
* A file counts as imported only after its copy was read back and its hash
  matched the hash of the bytes read from the card.
* Files are matched by name (the camera's names are unique: time + running
  number). A name already in the library with the same size and hash is
  skipped. If the camera later locked a clip (moved it from Movie to RO),
  the library copy is moved to RO too, after checking the content matches.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Callable

from ..cameras.profiles import SIDECAR_EXTS, sidecars
from ..clips import Clip, find_dcim, parse_name, scan_card
from ..library import CONFLICTS, Library, clip_id, read_index

HASH_NAME = "blake2b"
CHUNK = 4 * 1024 * 1024
DEFAULT_RESERVE_GB = 5.0



class ImportError_(RuntimeError):
    """Import stopped before copying (e.g. not enough disk space)."""


# ------------------------------------------------------------------ hashing
def hash_file(path: Path, progress: Callable[[int], None] | None = None) -> str:
    h = hashlib.blake2b(digest_size=32)
    with open(path, "rb") as f:
        _drop_cache(f)
        while chunk := f.read(CHUNK):
            h.update(chunk)
            if progress:
                progress(len(chunk))
    return h.hexdigest()


def _drop_cache(f) -> None:
    """Ask the OS to read from the disk, not from memory, so verifying a copy
    really re-reads what was written. Best effort: Linux and macOS only."""
    try:
        if hasattr(os, "posix_fadvise"):
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        elif hasattr(os, "F_NOCACHE"):  # pragma: no cover - macOS
            import fcntl
            fcntl.fcntl(f.fileno(), os.F_NOCACHE, 1)
    except OSError:
        pass


def copy_verified(src: Path, dst: Path, progress: Callable[[int], None] | None = None) -> str:
    """Copy ``src`` to ``dst`` through a ``.part`` file, hashing the bytes read
    from ``src``. Then read ``dst`` back and compare. Returns the hash.
    Raises OSError / ValueError and leaves no partial file on failure."""
    tmp, digest = copy_part(src, dst, progress)
    finish_copy(src, dst, tmp, digest)
    return digest


def _part(dst: Path) -> Path:
    return dst.with_name(dst.name + ".part")


def copy_part(src: Path, dst: Path, progress: Callable[[int], None] | None = None
              ) -> tuple[Path, str]:
    """First half of ``copy_verified``: copy to ``<dst>.part`` (flushed to disk)
    and return it with the hash of the bytes read from ``src``.

    The card is read (and hashed) on a helper thread while this thread writes
    the previous chunk, so reading the card and writing the library drive
    overlap instead of taking turns. Reads stay strictly sequential: one
    reader, one file, so the card sees the same access pattern as before."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = _part(dst)
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            digest = _pipe(fi, fo, progress)
            fo.flush()
            os.fsync(fo.fileno())
        if tmp.stat().st_size != src.stat().st_size:
            raise ValueError(f"size changed while copying {src.name}")
        return tmp, digest
    except BaseException:
        _unlink(tmp)
        raise


def finish_copy(src: Path, dst: Path, tmp: Path, digest: str) -> None:
    """Second half: read the ``.part`` back, compare, and move it into place.
    Touches only the library drive (plus a stat of ``src``), so it can run
    while the next file is being read off the card."""
    try:
        back = hash_file(tmp)
        if back != digest:
            raise ValueError(f"copy of {src.name} does not match the card (read-back hash differs)")
        shutil.copystat(src, tmp)  # keep the camera's file times
        os.replace(tmp, dst)
    except BaseException:
        _unlink(tmp)
        raise


def _unlink(p: Path) -> None:
    try:
        p.unlink()
    except OSError:
        pass


PIPE_DEPTH = 4  # chunks read ahead of the writer (4 x 4 MB)


def _pipe(fi, fo, progress) -> str:
    """Copy fi -> fo with reading+hashing on a thread; returns the hash."""
    import queue
    import threading
    h = hashlib.blake2b(digest_size=32)
    q: queue.Queue = queue.Queue(maxsize=PIPE_DEPTH)
    stop = threading.Event()
    err: list[BaseException] = []

    def reader():
        try:
            while not stop.is_set():
                chunk = fi.read(CHUNK)
                if not chunk:
                    break
                h.update(chunk)  # hashlib drops the GIL for big buffers
                while not stop.is_set():
                    try:
                        q.put(chunk, timeout=0.2)
                        break
                    except queue.Full:
                        pass
        except BaseException as e:  # noqa: BLE001 - re-raised by the writer
            err.append(e)
        finally:
            while not stop.is_set():
                try:
                    q.put(None, timeout=0.2)
                    break
                except queue.Full:
                    pass

    t = threading.Thread(target=reader, name="bdc-card-read", daemon=True)
    t.start()
    try:
        while True:
            chunk = q.get()
            if chunk is None:
                break
            fo.write(chunk)
            if progress:
                progress(len(chunk))
    finally:
        stop.set()
        t.join(timeout=5)
    if err:
        raise err[0]
    return h.hexdigest()


def pipeline_on() -> bool:
    return os.environ.get("BDC_IMPORT_PIPELINE", "1").strip() not in ("0", "no", "off", "false")


def _finish_new(src: Path, dst: Path, tmp: Path, digest: str, clip: Clip,
                names: list[str] | None = None):
    """Check stage of a new file (helper thread): verify + rename, copy its
    sidecar files, then read duration and GPS from the library copy. Returns ``read_index`` data, or
    None for a photo. Never touches the database."""
    finish_copy(src, dst, tmp, digest)
    copy_sidecars(src, dst, names)  # small; some cameras keep the GPS in them
    if clip.is_photo:
        return None
    return read_index(SimpleNamespace(duration=None, utc_offset_hours=None, path=dst,
                                      start=clip.start))


def card_rel(clip: Clip, card_root: Path) -> str:
    """Path of a card file relative to the card, starting at DCIM."""
    dcim = find_dcim(card_root)
    rel = clip.path.relative_to(dcim)
    return "/".join(("DCIM", *rel.parts))


def copy_sidecars(src_clip: Path, dst_clip: Path, names: list[str] | None = None) -> int:
    """Copy (verified) the GPS / sensor files some cameras write next to a
    clip (BlackVue .gps/.3gf, .nmea, .gpx) so the library copy keeps its GPS.
    ``names``: listing of the clip's card folder, if already read.
    Returns how many were copied."""
    n = 0
    for sc in sidecars(src_clip, names):
        dst = dst_clip.with_name(dst_clip.stem + sc.suffix)
        if dst.exists() and dst.stat().st_size == sc.stat().st_size:
            continue
        copy_verified(sc, dst)
        n += 1
    return n


class SidecarNames:
    """GPS/sensor file names per card folder, listed once. ``sidecars()``
    lists the clip's whole folder each call, which on a 1,000-clip card made
    re-imports and checks spend seconds re-reading the same listing."""

    def __init__(self):
        self._names: dict[Path, list[str]] = {}

    def __call__(self, clip: Path) -> list[str]:
        folder = Path(clip).parent
        names = self._names.get(folder)
        if names is None:
            try:
                # Only GPS/sensor files: most cards have none, so this stays tiny.
                names = [n for n in os.listdir(folder)
                         if os.path.splitext(n)[1].lower() in SIDECAR_EXTS]
            except OSError:
                names = []
            self._names[folder] = names
        return names


def _move_sidecars(src_clip: Path, dst_clip: Path) -> None:
    for sc in sidecars(src_clip):
        os.replace(sc, dst_clip.with_name(dst_clip.stem + sc.suffix))


# ------------------------------------------------------------------ planning
NEW, HAVE, MOVE, ADOPT, CONFLICT = "new", "have", "move", "adopt", "conflict"


@dataclass
class Item:
    clip: Clip
    rel: str  # where it goes in the library
    size: int
    action: str
    note: str = ""
    digest: str = ""  # hash of the bytes read from the card, once copied


@dataclass
class Plan:
    card: Path
    library: Library
    items: list[Item]
    free: int
    reserve: int

    def by(self, *actions: str) -> list[Item]:
        return [i for i in self.items if i.action in actions]

    @property
    def copy_bytes(self) -> int:
        return sum(i.size for i in self.by(NEW, CONFLICT))

    @property
    def fits(self) -> bool:
        return self.free - self.copy_bytes >= self.reserve


def plan_import(card: str | os.PathLike, library: Library, *, photos: bool = True,
                parking: bool = True, reserve_gb: float = DEFAULT_RESERVE_GB) -> Plan:
    card = Path(card)
    clips = scan_card(card, photos=photos)
    if not parking:
        clips = [c for c in clips if not c.parking]
    # scan_card keeps one copy per (seq, camera); a clip in both Movie and RO
    # is reported once, in RO.
    items = []
    known = library.by_id()  # one query, not one per clip
    for c in clips:
        rel = card_rel(c, card)
        size = c.path.stat().st_size
        e = known.get(clip_id(c.path.name))
        dest = library.path(rel)
        if e is not None and e.is_photo != c.is_photo:
            e = None  # can't happen with real names; be safe
        if e is not None:
            if e.size != size:
                items.append(Item(c, rel, size, CONFLICT,
                                  f"library has a {e.size:,} byte file of the same name"))
            elif e.rel != rel:
                items.append(Item(c, rel, size, MOVE, f"{e.rel} -> {rel}"))
            elif not library.path(e.rel).exists():
                items.append(Item(c, rel, size, NEW, "was imported but the library copy is gone"))
            else:
                items.append(Item(c, rel, size, HAVE))
        elif dest.exists():
            # In the library folder but not in the manifest (copied by hand).
            if dest.stat().st_size == size:
                items.append(Item(c, rel, size, ADOPT, "already in the library, will hash-check"))
            else:
                items.append(Item(c, rel, size, CONFLICT, "different file of the same name in the library"))
        else:
            items.append(Item(c, rel, size, NEW))
    reserve = int(reserve_gb * 1024 ** 3)
    return Plan(card, library, items, library.free_bytes(), reserve)


# ------------------------------------------------------------------ running
@dataclass
class Result:
    id: str
    card: str
    card_label: str
    library: str
    started: str
    finished: str = ""
    found: int = 0
    copied: int = 0
    copied_bytes: int = 0
    skipped: int = 0  # already in the library
    moved: int = 0  # library copy moved to RO after the camera locked it
    adopted: int = 0
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    new_videos: list[str] = field(default_factory=list)  # library paths
    new_photos: int = 0
    first_new: str | None = None  # earliest new clip start (camera clock)
    last_new: str | None = None
    dates: list[str] = field(default_factory=list)  # days with new drive or parking clips
    seconds: float = 0.0
    status: str = "running"  # ok | partial | failed | no space

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def run_import(plan: Plan, *, card_label: str = "", card_id: str = "",
               log: Callable[[str], None] = print) -> Result:
    lib = plan.library
    t0 = time.monotonic()
    now = datetime.now()
    res = Result(id=now.strftime("%Y%m%d-%H%M%S"), card=str(plan.card),
                 card_label=card_label, library=str(lib.root),
                 started=now.isoformat(timespec="seconds"), found=len(plan.items))
    if not plan.fits:
        need, free = plan.copy_bytes + plan.reserve, plan.free
        res.status = "no space"
        res.errors.append(f"needs {_gb(plan.copy_bytes)} plus {_gb(plan.reserve)} kept free, "
                          f"but only {_gb(free)} is free on the library drive")
        res.finished = datetime.now().isoformat(timespec="seconds")
        lib.add_history({"type": "import", **asdict(res)})
        raise ImportError_(res.errors[0] + f" (short by {_gb(need - free)})")

    work = plan.by(NEW, CONFLICT, MOVE, ADOPT)
    res.skipped = len(plan.by(HAVE))
    card_names = SidecarNames()
    for it in plan.by(HAVE):  # clips imported before their GPS files were copied
        try:
            copy_sidecars(it.clip.path, lib.path(it.rel), card_names(it.clip.path))
        except (OSError, ValueError) as e:
            res.errors.append(f"{it.clip.path.name} GPS file: {e}")
    n = len(work)
    total_bytes = plan.copy_bytes
    done_bytes = 0
    new_starts: list[datetime] = []
    dates: set[str] = set()
    # New files go through two stages: copy card -> library (.part), then
    # read the copy back, compare, rename and read its GPS. The second stage
    # of one file runs on a helper thread while the next file is copied, so
    # the card is read without pauses. Only this thread writes the database
    # and the log, always in card order (``settle`` is called before anything
    # else is logged). BDC_IMPORT_PIPELINE=0 turns the overlap off.
    pool = ThreadPoolExecutor(1, thread_name_prefix="bdc-verify") if pipeline_on() else None
    pending: list = []  # at most one: (prefix, item, future, rate text)

    def settle() -> None:
        nonlocal done_bytes
        if not pending:
            return
        prefix, it, fut, rate = pending.pop()
        try:
            index = fut.result()
            cid = lib.record(it.clip, it.rel, it.size, it.digest, card_id)
        except (OSError, ValueError) as e:
            res.errors.append(f"{it.clip.path.name}: {e}")
            log(f"{prefix} FAILED {it.clip.path.name}: {e}")
            return
        done_bytes += it.size
        res.copied += 1
        res.copied_bytes += it.size
        if it.clip.is_photo:
            res.new_photos += 1
        else:
            res.new_videos.append(str(lib.path(it.rel)))
            new_starts.append(it.clip.start)
            lib.store_index(SimpleNamespace(id=cid), index)  # duration + GPS
            dates.add(it.clip.start.date().isoformat())
        pct = f"{done_bytes / total_bytes:.0%}" if total_bytes else ""
        log(f"{prefix} copied {it.rel} ({_mb(it.size)}, {rate}, verified) {pct}")

    for i, it in enumerate(work, 1):
        name = it.clip.path.name
        prefix = f"[{i}/{n}]"
        try:
            if it.action != NEW:
                settle()
            if it.action == MOVE:
                e = lib.get(name)
                src = lib.path(e.rel)
                dst = lib.path(it.rel)
                # Make sure it's the same footage before trusting the old copy.
                card_hash = hash_file(it.clip.path)
                if card_hash != e.hash:
                    raise ValueError("card file differs from the library copy")
                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.exists():
                    os.replace(src, dst)
                    _move_sidecars(src, dst)
                else:
                    copy_verified(it.clip.path, dst)
                copy_sidecars(it.clip.path, dst, card_names(it.clip.path))
                lib.record(it.clip, it.rel, it.size, card_hash, card_id)
                res.moved += 1
                log(f"{prefix} locked by camera, moved in library: {e.rel} -> {it.rel}")
                continue
            if it.action == ADOPT:
                dst = lib.path(it.rel)
                card_hash = hash_file(it.clip.path)
                if hash_file(dst) != card_hash:
                    it.action, it.note = CONFLICT, "different content, same name and size"
                else:
                    lib.record(it.clip, it.rel, it.size, card_hash, card_id)
                    res.adopted += 1
                    log(f"{prefix} already in library (hash matches): {it.rel}")
                    continue
            if it.action == CONFLICT:
                if _kept_conflict(lib.root, it.rel, it.size, it.clip.path):
                    # Kept aside by an earlier import: don't save another copy each time.
                    res.skipped += 1
                    log(f"{prefix} {name}: card copy already kept in {CONFLICTS}/")
                    continue
                rel = "/".join((CONFLICTS, res.id, it.rel))
                if lib.free_bytes() - it.size < plan.reserve:
                    raise ImportError_("library drive is full (reserve reached)")
                t1 = time.monotonic()
                copy_verified(it.clip.path, lib.path(rel))
                done_bytes += it.size
                res.conflicts.append(f"{it.rel}: {it.note}; card copy saved to {rel}")
                res.copied_bytes += it.size
                log(f"{prefix} CONFLICT {name}: {it.note}. Saved card copy to {rel}"
                    f" ({_rate(it.size, t1)})")
                continue
            # NEW
            # The copy waiting for its check still counts as used space.
            waiting = sum(p[1].size for p in pending)
            if lib.free_bytes() - waiting - it.size < plan.reserve:
                raise ImportError_("library drive is full (reserve reached)")
            t1 = time.monotonic()
            src, dst = it.clip.path, lib.path(it.rel)
            tmp, it.digest = copy_part(src, dst)
            rate = _rate(it.size, t1)
            settle()  # the previous file's check ran while this one copied
            job = (_finish_new, src, dst, tmp, it.digest, it.clip, card_names(src))
            if pool is not None:
                fut = pool.submit(*job)
            else:
                fut = Future()
                try:
                    fut.set_result(job[0](*job[1:]))
                except BaseException as e:  # noqa: BLE001 - raised again by settle
                    fut.set_exception(e)
            pending.append((prefix, it, fut, rate))
        except ImportError_ as e:
            settle()
            res.errors.append(str(e))
            log(f"{prefix} STOPPED: {e}")
            break
        except (OSError, ValueError) as e:
            settle()
            res.errors.append(f"{name}: {e}")
            log(f"{prefix} FAILED {name}: {e}")
    try:
        settle()
    finally:
        if pool is not None:
            pool.shutdown(wait=True)
    if new_starts:
        res.first_new = min(new_starts).isoformat(timespec="seconds")
        res.last_new = max(new_starts).isoformat(timespec="seconds")
    res.dates = sorted(dates)
    res.seconds = round(time.monotonic() - t0, 1)
    res.finished = datetime.now().isoformat(timespec="seconds")
    res.status = "ok" if not res.errors else ("partial" if res.copied or res.moved else "failed")
    lib.add_history({"type": "import", **asdict(res)})
    return res


# ------------------------------------------------------------------ safe to wipe
@dataclass
class CheckResult:
    card: str
    library: str
    checked: str
    files: int = 0
    bytes: int = 0
    verified: int = 0
    missing: list[str] = field(default_factory=list)  # on card, not in library
    mismatched: list[str] = field(default_factory=list)  # in library but content differs
    unknown: list[str] = field(default_factory=list)  # files on the card that aren't camera files
    deep: bool = False  # library copies re-hashed too

    @property
    def safe(self) -> bool:
        return bool(self.files) and not self.missing and not self.mismatched


def check_card(card: str | os.PathLike, library: Library, *, deep: bool = False,
               log: Callable[[str], None] = print) -> CheckResult:
    """Re-read every camera file on the card and confirm the library holds the
    same bytes. Read only: it never deletes anything. ``deep`` re-hashes the
    library copies too (slower; catches a library drive that went bad)."""
    card = Path(card)
    res = CheckResult(str(card), str(library.root), datetime.now().isoformat(timespec="seconds"),
                      deep=deep)
    clips = scan_card(card, photos=True)
    known = {c.path for c in clips}
    dcim = find_dcim(card)
    for dirpath, dirnames, filenames in os.walk(dcim):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for fn in filenames:
            p = Path(dirpath) / fn
            if fn.startswith(".") or p in known or p.suffix.lower() in SIDECAR_EXTS:
                continue
            # scan_card drops a clip's second copy (Movie + RO); that's still a camera file.
            if parse_name(p, dcim) is None:
                res.unknown.append(str(p.relative_to(card)))
    n = len(clips)
    known_ids = library.by_id()
    deep_pool = ThreadPoolExecutor(1, thread_name_prefix="bdc-deep") if deep else None
    try:
        _check_clips(clips, card, library, res, known_ids, deep_pool, log)
    finally:
        if deep_pool is not None:
            deep_pool.shutdown(wait=True)
    rec = asdict(res)
    rec["safe"] = res.safe
    library.add_history({"type": "check", **rec})
    return res


def _check_clips(clips, card, library, res, known_ids, deep_pool, log) -> None:
    card_names = SidecarNames()
    n = len(clips)
    for i, c in enumerate(clips, 1):
        name = c.path.name
        size = c.path.stat().st_size
        res.files += 1
        res.bytes += size
        e = known_ids.get(clip_id(name))
        if e is None or not library.path(e.rel).exists():
            # A name conflict with a hand-copied file has no library entry,
            # only the card copy kept under Conflicts/<import id>/.
            if _kept_conflict(library.root, card_rel(c, card), size, c.path):
                res.verified += 1
                log(f"[{i}/{n}] ok {name} (kept in {CONFLICTS}/)")
                continue
            res.missing.append(name)
            log(f"[{i}/{n}] MISSING {name}")
            continue
        # Deep: the library copy is hashed on a helper thread while the card
        # copy is hashed here (two different drives, so they overlap).
        lib_hash = deep_pool.submit(hash_file, library.path(e.rel)) if deep_pool else None
        h = hash_file(c.path)
        if h != e.hash or size != e.size:
            # A name conflict's card copy is kept under Conflicts/<import id>/.
            if _kept_conflict(library.root, card_rel(c, card), size, c.path, h):
                res.verified += 1
                log(f"[{i}/{n}] ok {name} (kept in {CONFLICTS}/)")
                continue
            res.mismatched.append(name)
            log(f"[{i}/{n}] DIFFERENT {name}: card and library copy don't match")
            continue
        if lib_hash is not None and lib_hash.result() != e.hash:
            res.mismatched.append(name)
            log(f"[{i}/{n}] LIBRARY COPY DAMAGED {e.rel}")
            continue
        lib_copy = library.path(e.rel)
        lost = [sc.name for sc in sidecars(c.path, card_names(c.path))
                if not lib_copy.with_name(lib_copy.stem + sc.suffix).exists()]
        if lost:
            res.missing += lost
            log(f"[{i}/{n}] MISSING GPS file(s) {', '.join(lost)} (run import again)")
            continue
        res.verified += 1
        log(f"[{i}/{n}] ok {name}")


# ------------------------------------------------------------------ follow-up jobs
def followup_commands(res: Result, *, combine: bool = True, transcribe: bool = True,
                      highlights: bool = True, model: str = "small") -> list[tuple[str, list[str]]]:
    """``bdc`` commands that process what an import just added, as (title, args)."""
    if not res.new_videos:
        return []
    lib = Library(res.library)
    root = str(lib.root)
    cmds: list[tuple[str, list[str]]] = []
    if combine:
        for d in res.dates:
            cmds.append((f"Combine {d}", ["combine", root, "-o", str(lib.combined),
                                          "--date", d, "--update"]))
    if transcribe and res.first_new:
        cmds.append((f"Transcribe new clips", ["transcribe", root, "-o", str(lib.transcripts),
                                               "--since", res.first_new, "--model", model]))
    if highlights and res.dates:
        args = ["highlights", root, "-o", str(lib.highlights),
                "--transcripts", str(lib.transcripts)]
        for d in res.dates:
            args += ["--date", d]
        cmds.append((f"Highlights {', '.join(res.dates)}", args))
    return cmds


# ------------------------------------------------------------------ helpers
def _kept_conflict(root: Path, rel: str, size: int, card_file: Path,
                   card_hash: str | None = None) -> bool:
    """True if an earlier import already kept this exact card file under
    ``Conflicts/<import id>/<rel>``. Hashes the card file only when a
    same-size candidate exists."""
    saved = [p for p in (root / CONFLICTS).glob("*/" + rel) if p.stat().st_size == size]
    if not saved:
        return False
    h = card_hash or hash_file(card_file)
    return any(hash_file(p) == h for p in saved)


def _mb(n: int) -> str:
    return f"{n / 1024 ** 2:.0f} MB"


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def _rate(n: int, t1: float) -> str:
    dt = max(time.monotonic() - t1, 1e-6)
    return f"{n / 1024 ** 2 / dt:.0f} MB/s"


def summarize(res: Result) -> str:
    parts = [f"{res.copied} copied ({_gb(res.copied_bytes)})", f"{res.skipped} already in library"]
    if res.moved:
        parts.append(f"{res.moved} moved to RO (camera locked them)")
    if res.adopted:
        parts.append(f"{res.adopted} matched files already in the folder")
    if res.conflicts:
        parts.append(f"{len(res.conflicts)} name conflicts kept in {CONFLICTS}/")
    if res.errors:
        parts.append(f"{len(res.errors)} errors")
    return ", ".join(parts)

