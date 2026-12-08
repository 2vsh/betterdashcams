"""`bdc update`: keep this install in step with the GitHub ``main`` branch.

How it updates depends on how the program was installed (``install_kind()``):

* **git** (``git clone`` + install.bat / install.sh): ``git fetch`` then a
  fast-forward ``git merge`` of ``origin/main``. Refused while tracked files have
  local changes, the checkout is on another branch, or it has commits main
  doesn't, so nothing of yours is ever overwritten.
* **source** (GitHub's *Code → Download ZIP*, unzipped, then the installer):
  downloads the ZIP of the newest main commit and copies it over the folder.
  The commit that is installed is remembered in ``.bdc-install.json``.
* **app** (the packaged Betterdashcams.app / .exe): follows the ``nightly``
  release, which CI builds from main each night main moved. The new build is
  downloaded and unpacked next to the app; it replaces the app when the app
  closes (``launch_swap``), because a running app can't overwrite itself.

For git and source installs the Python dependencies are reinstalled
(``pip install -e .[extras you have]``) whenever ``pyproject.toml`` changed.
The new code is used from the next start of the program.

    bdc update            # check, then install what's new
    bdc update --check    # only say what's new (exit 0 = up to date, 10 = update available)
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from importlib import metadata
from pathlib import Path

from . import runtime

REPO = os.environ.get("BDC_UPDATE_REPO", "2vsh/betterdashcams")
BRANCH = "main"
API = "https://api.github.com"
RELEASE_TAG = "nightly"
INSTALL_FILE = ".bdc-install.json"  # source installs: which commit is unpacked here
EXIT_AVAILABLE = 10

# Folders in a source install that hold only our files: a file the new version
# no longer has is deleted there (elsewhere files are only added or replaced).
OWNED_DIRS = ("betterdashcams", "tests")


# --------------------------------------------------------------------- model
@dataclass
class Commit:
    sha: str
    date: str = ""  # ISO 8601
    author: str = ""
    message: str = ""  # first line
    built: bool | None = None  # app installs: is it in the downloadable build yet?

    @property
    def short(self) -> str:
        return self.sha[:7]


@dataclass
class Status:
    kind: str  # git | source | app | pip
    root: str = ""  # the folder that gets updated
    branch: str = ""
    current: str = ""  # installed commit ("" = not known)
    current_date: str = ""
    current_message: str = ""
    latest: str = ""  # newest commit on main
    latest_date: str = ""
    target: str = ""  # commit an update would install (main, or the nightly build's commit)
    behind: int = 0  # commits on main this install doesn't have (-1 = not known)
    ahead: int = 0  # local commits main doesn't have (git)
    commits: list[Commit] = field(default_factory=list)  # new commits, newest first
    files: list[str] = field(default_factory=list)  # files the update changes
    deps_changed: bool = False  # pyproject.toml changes: dependencies get reinstalled
    dirty: list[str] = field(default_factory=list)  # git: tracked files with local edits
    blockers: list[str] = field(default_factory=list)  # why it can't update by itself
    build: dict = field(default_factory=dict)  # app: the nightly asset for this computer
    staged: str = ""  # app: commit of a downloaded build waiting to replace the app
    checked_at: float = 0.0
    error: str = ""

    @property
    def available(self) -> bool:
        if self.error or not self.target:
            return False
        if self.kind == "app" and self.staged and self.staged == self.target:
            return False
        return self.target != self.current and self.behind != 0

    @property
    def can_update(self) -> bool:
        return self.available and not self.blockers

    def summary(self) -> str:
        if self.error:
            return f"Could not check for updates: {self.error}"
        if self.kind == "app" and self.staged and self.staged == self.target:
            return f"Update {self.staged[:7]} downloaded: it installs when the app closes"
        if not self.available:
            if self.kind == "app" and self.behind > 0:
                return (f"Up to date with the newest build; {self.behind} newer commit(s) on main "
                        f"are not built yet (builds run nightly)")
            return "Up to date with main"
        n = "?" if self.behind < 0 else str(self.behind)
        text = f"Update available: {n} new commit(s) on main"
        if self.blockers:
            text += " (can't install by itself: " + "; ".join(self.blockers) + ")"
        return text

    def to_json(self) -> dict:
        d = asdict(self)
        d["available"] = self.available
        d["can_update"] = self.can_update
        return d


class UpdateError(RuntimeError):
    pass


# --------------------------------------------------------------------- where we run
def source_root() -> Path:
    """The folder holding pyproject.toml when running from a source checkout."""
    return Path(__file__).resolve().parent.parent


def install_kind(root: Path | None = None) -> str:
    if runtime.FROZEN:
        return "app"
    root = root or source_root()
    pp = root / "pyproject.toml"
    if not pp.is_file() or 'name = "betterdashcams"' not in pp.read_text(errors="replace"):
        return "pip"  # installed into site-packages: nothing here to update in place
    return "git" if (root / ".git").exists() else "source"


def app_bundle() -> Path:
    """The thing to replace in the packaged app: the .app (macOS) or its folder."""
    exe = Path(sys.executable).resolve()
    if sys.platform == "darwin" and exe.parent.name == "MacOS":
        return exe.parents[2]
    return exe.parent


def build_commit() -> str:
    """Commit the packaged app was built from (written by packaging/build.py)."""
    try:
        from . import _buildinfo  # type: ignore[attr-defined]
        return getattr(_buildinfo, "COMMIT", "") or ""
    except ImportError:
        return ""


def update_dir() -> Path:
    return runtime.data_dir() / "update"


# --------------------------------------------------------------------- GitHub
def _api(path: str, timeout: float = 20):
    url = path if path.startswith("http") else f"{API}/{path.lstrip('/')}"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "betterdashcams-updater",
        "X-GitHub-Api-Version": "2022-11-28"})
    token = os.environ.get("BDC_GITHUB_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 403 and e.headers.get("X-RateLimit-Remaining") == "0":
            reset = e.headers.get("X-RateLimit-Reset")
            when = time.strftime("%H:%M", time.localtime(int(reset))) if reset else "later"
            raise UpdateError(f"GitHub's hourly limit for update checks was reached; try again after {when}")
        if e.code == 404:
            raise UpdateError(f"not found on GitHub: {url}")
        raise UpdateError(f"GitHub answered {e.code} for {url}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise UpdateError(f"can't reach GitHub ({reason}). Are you online?")


def _api_commit(c: dict) -> Commit:
    info = c.get("commit", {})
    who = info.get("author") or {}
    return Commit(c["sha"], who.get("date", ""), who.get("name", "") or (c.get("author") or {}).get("login", ""),
                  (info.get("message") or "").splitlines()[0] if info.get("message") else "")


def _compare(base: str, head: str) -> tuple[int, list[Commit], list[str]]:
    """(commits head has that base doesn't, those commits newest first, changed files)."""
    d = _api(f"repos/{REPO}/compare/{base}...{head}")
    commits = [_api_commit(c) for c in d.get("commits", [])][::-1]
    files = [f["filename"] for f in d.get("files", [])]
    return int(d.get("ahead_by", len(commits))), commits, files


def _remote_head() -> Commit:
    return _api_commit(_api(f"repos/{REPO}/commits/{BRANCH}"))


# --------------------------------------------------------------------- git
def _git(root: Path, *args: str, check: bool = True, timeout: float = 120, strip: bool = True) -> str:
    try:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                           timeout=timeout, env=_git_env(), **_no_window())
    except FileNotFoundError:
        raise UpdateError("git is not installed, but this folder is a git checkout")
    except subprocess.TimeoutExpired:
        raise UpdateError(f"git {args[0]} took too long (network?)")
    if check and r.returncode != 0:
        raise UpdateError(f"git {' '.join(args)} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip() if strip else r.stdout


def _git_env() -> dict:
    """Never let git wait for a person: a background update check has no one to
    type a password or click a credential dialog, so it would sit until the
    timeout (or forever, for a dialog on another screen)."""
    env = dict(os.environ)
    try:
        if sys.stdin is not None and sys.stdin.isatty():  # `bdc update` in a terminal
            return env
    except (OSError, ValueError):
        pass
    env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_ASKPASS="",
               SSH_ASKPASS="", GIT_SSH_COMMAND=env.get("GIT_SSH_COMMAND") or "ssh -o BatchMode=yes")
    return env


def _no_window() -> dict:
    # The GUI runs under pythonw on Windows: don't flash a console per git call.
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


def _git_remote(root: Path) -> str:
    """The remote that points at the GitHub repo (usually origin)."""
    out = _git(root, "remote", "-v", check=False)
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and REPO.lower() in parts[1].lower().replace(":", "/"):
            return parts[0]
    return "origin"


def _git_commit(root: Path, rev: str) -> Commit:
    out = _git(root, "log", "-1", "--format=%H%x1f%aI%x1f%an%x1f%s", rev)
    sha, date, author, msg = (out.split("\x1f") + ["", "", "", ""])[:4]
    return Commit(sha, date, author, msg)


def _check_git(st: Status, root: Path, fetch: bool = True) -> None:
    remote = _git_remote(root)
    if fetch:
        _git(root, "fetch", "--quiet", remote, BRANCH)
    ref = f"{remote}/{BRANCH}"
    if not _git(root, "rev-parse", "--verify", "--quiet", ref, check=False):
        ref = "FETCH_HEAD"
    head, latest = _git_commit(root, "HEAD"), _git_commit(root, ref)
    st.current, st.current_date, st.current_message = head.sha, head.date, head.message
    st.latest = st.target = latest.sha
    st.latest_date = latest.date
    st.branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD", check=False)
    st.behind = int(_git(root, "rev-list", "--count", f"HEAD..{ref}") or 0)
    st.ahead = int(_git(root, "rev-list", "--count", f"{ref}..HEAD") or 0)
    log = _git(root, "log", "--format=%H%x1f%aI%x1f%an%x1f%s", f"HEAD..{ref}")
    st.commits = [Commit(*(line.split("\x1f") + ["", "", "", ""])[:4]) for line in log.splitlines() if line]
    if st.behind:
        st.files = [f for f in _git(root, "diff", "--name-only", f"HEAD...{ref}").splitlines() if f]
    st.deps_changed = "pyproject.toml" in st.files
    st.dirty = [line[3:] for line in _git(root, "status", "--porcelain", "--untracked-files=no",
                                         check=False, strip=False).splitlines() if line.strip()]
    if st.branch != BRANCH:
        st.blockers.append(f"the checkout is on branch '{st.branch}', not {BRANCH}")
    if st.ahead:
        st.blockers.append(f"it has {st.ahead} local commit(s) that {BRANCH} doesn't")
    if st.dirty:
        st.blockers.append(f"{len(st.dirty)} file(s) have local changes: " + ", ".join(st.dirty[:3])
                           + ("…" if len(st.dirty) > 3 else ""))


# --------------------------------------------------------------------- source ZIP
def read_install_record(root: Path) -> dict:
    try:
        return json.loads((root / INSTALL_FILE).read_text())
    except (OSError, ValueError):
        return {}


def _check_source(st: Status, root: Path) -> None:
    rec = read_install_record(root)
    head = _remote_head()
    st.latest = st.target = head.sha
    st.latest_date = head.date
    st.current = rec.get("commit", "")
    st.current_date = rec.get("date", "")
    st.current_message = rec.get("message", "")
    if not st.current:
        # Downloaded as a ZIP before updates existed: we can't tell which commit
        # it is, so one update brings it to a known state.
        st.behind = -1
        st.commits = [_api_commit(c) for c in _api(f"repos/{REPO}/commits?sha={BRANCH}&per_page=15")]
        st.deps_changed = True
        return
    if st.current == st.latest:
        return
    st.behind, st.commits, st.files = _compare(st.current, st.latest)
    st.deps_changed = "pyproject.toml" in st.files


# --------------------------------------------------------------------- packaged app
def asset_for_platform(assets: list[dict], plat: str | None = None, machine: str | None = None) -> dict | None:
    import platform as _platform
    plat = plat or sys.platform
    machine = (machine or _platform.machine()).lower()
    osname = {"darwin": "macOS", "win32": "Windows"}.get(plat, "Linux")
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine, machine)
    for a in assets:
        name = a.get("name", "")
        if name.endswith(".zip") and f"-{osname}-{arch}" in name:
            return a
    return None


def staged_info() -> dict:
    try:
        info = json.loads((update_dir() / "staged.json").read_text())
    except (OSError, ValueError):
        return {}
    return info if Path(info.get("path", "")).exists() else {}


def _check_app(st: Status) -> None:
    st.current = build_commit()
    st.staged = staged_info().get("commit", "")
    head = _remote_head()
    st.latest, st.latest_date = head.sha, head.date
    rel = _api(f"repos/{REPO}/releases/tags/{RELEASE_TAG}")
    built = rel.get("target_commitish", "")
    if len(built) != 40:  # a branch name: resolve it
        built = _api(f"repos/{REPO}/commits/{built or BRANCH}")["sha"]
    asset = asset_for_platform(rel.get("assets", []))
    st.build = {"commit": built, "name": rel.get("name", ""), "published": rel.get("published_at", ""),
                "url": rel.get("html_url", "")}
    if asset:
        st.build.update(asset=asset["name"], size=asset.get("size", 0),
                        download=asset["browser_download_url"])
    else:
        st.blockers.append("the newest build has no download for this computer")
    if not st.current:  # a local build without a recorded commit
        st.behind, st.target = -1, built
        st.commits = [_api_commit(c) for c in _api(f"repos/{REPO}/commits?sha={BRANCH}&per_page=15")]
    else:
        try:
            mine = _api_commit(_api(f"repos/{REPO}/commits/{st.current}"))
            st.current, st.current_date, st.current_message = mine.sha, mine.date, mine.message
        except UpdateError:
            pass  # a local build of a commit GitHub doesn't have
        if st.current != st.latest:
            st.behind, st.commits, st.files = _compare(st.current, st.latest)
    shas = [c.sha for c in st.commits]
    # Newest first: the build's commit and everything below it are in the build.
    cut = shas.index(built) if built in shas else len(shas)
    for i, c in enumerate(st.commits):
        c.built = i >= cut
    if st.current:
        # Only a build newer than this app is something to download.
        st.target = built if built in shas else st.current


# --------------------------------------------------------------------- check
def check(root: Path | None = None, fetch: bool = True) -> Status:
    """What an update would bring. Never raises: problems land in ``.error``."""
    kind = install_kind(root)
    root = root or (app_bundle() if kind == "app" else source_root())
    st = Status(kind=kind, root=str(root), checked_at=time.time())
    try:
        if kind == "git":
            _check_git(st, root, fetch=fetch)
        elif kind == "source":
            _check_source(st, root)
        elif kind == "app":
            _check_app(st)
        else:
            st.error = ("installed with pip into Python itself; update with "
                        f"pip install --upgrade \"git+https://github.com/{REPO}@{BRANCH}\"")
    except UpdateError as e:
        st.error = str(e)
    except Exception as e:  # noqa: BLE001 - a check must never crash the app
        st.error = f"{type(e).__name__}: {e}"
    return st


# --------------------------------------------------------------------- apply
def _say(msg: str) -> None:
    print(msg, flush=True)


def installed_extras() -> list[str]:
    """Extras of pyproject.toml whose packages are installed, to install them again."""
    probes = {"gui": ["PySide6-Essentials", "PySide6"], "transcribe": ["faster-whisper"],
              "gpu": ["nvidia-cublas-cu12"], "report": ["reportlab"], "dev": ["pytest"]}
    out = []
    for extra, dists in probes.items():
        for d in dists:
            try:
                metadata.distribution(d)
            except metadata.PackageNotFoundError:
                continue
            out.append(extra)
            break
    # `search` is left out on purpose: `bdc search-setup` picks the CUDA build of
    # torch, which a plain reinstall from PyPI could replace with the CPU one.
    return out


def reinstall_deps(root: Path) -> int:
    from .extras import pip_install
    extras = installed_extras()
    spec = f"{root}[{','.join(extras)}]" if extras else str(root)
    _say(f"Reinstalling dependencies ({', '.join(extras) or 'core only'})")
    return pip_install("-e", spec)


def _apply_git(st: Status, root: Path) -> None:
    remote = _git_remote(root)
    _say(f"[1/3] Fetching {remote}/{BRANCH}")
    _git(root, "fetch", "--quiet", remote, BRANCH)
    _say(f"[2/3] Fast-forwarding {st.current[:7]} -> {st.target[:7]}")
    _say(_git(root, "merge", "--ff-only", st.target) or "  done")


def _download(url: str, dest: Path, step: int, steps: int) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "betterdashcams-updater"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            got, last = 0, 0.0
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if time.monotonic() - last > 1:
                    last = time.monotonic()
                    size = f" of {total / 1e6:.0f} MB" if total else ""
                    _say(f"[{step}/{steps}] Downloading: {got / 1e6:.0f} MB{size}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise UpdateError(f"download failed: {getattr(e, 'reason', e)}")


def _replace_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".bdc-new")
    shutil.copyfile(src, tmp)
    shutil.copymode(src, tmp)
    os.replace(tmp, dst)


def unpack_source(zip_path: Path, root: Path) -> tuple[int, int]:
    """Copy a GitHub source ZIP over ``root``. Returns (files written, files removed)."""
    with tempfile.TemporaryDirectory(prefix="bdc-update-") as tmp:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(tmp)
        tops = [p for p in Path(tmp).iterdir() if p.is_dir()]
        if len(tops) != 1 or not (tops[0] / "pyproject.toml").is_file() \
                or not (tops[0] / "betterdashcams" / "__init__.py").is_file():
            raise UpdateError("the downloaded ZIP doesn't look like betterdashcams")
        new = tops[0]
        files = [p for p in new.rglob("*") if p.is_file()]
        rel = {p.relative_to(new).as_posix() for p in files}
        written = 0
        for p in files:
            _replace_file(p, root / p.relative_to(new))
            written += 1
        removed = 0
        for d in OWNED_DIRS:
            for p in sorted((root / d).rglob("*"), reverse=True) if (root / d).is_dir() else []:
                r = p.relative_to(root).as_posix()
                if "__pycache__" in p.parts or p.suffix == ".pyc":
                    continue
                if p.is_file() and r not in rel:
                    p.unlink()
                    removed += 1
                elif p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
        return written, removed


def _apply_source(st: Status, root: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="bdc-dl-") as tmp:
        zp = Path(tmp) / "main.zip"
        _say(f"[1/3] Downloading {REPO} at {st.target[:7]}")
        _download(f"https://codeload.github.com/{REPO}/zip/{st.target}", zp, 1, 3)
        _say("[2/3] Unpacking over " + str(root))
        written, removed = unpack_source(zp, root)
        _say(f"  {written} files written, {removed} old files removed")
    msg = next((c.message for c in st.commits if c.sha == st.target), "")
    (root / INSTALL_FILE).write_text(json.dumps(
        {"commit": st.target, "date": st.latest_date, "message": msg,
         "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1))


def _apply_app(st: Status) -> Path:
    url = st.build.get("download")
    if not url:
        raise UpdateError("no build to download for this computer")
    app = app_bundle()
    # Windows can't move a folder to another drive, so the new build is unpacked
    # next to the app. macOS's mv copies across disks, so it can wait in the data dir.
    stage_root = update_dir() if sys.platform == "darwin" else app.parent
    stage = stage_root / f"{app.stem}.update-{st.target[:7]}"
    update_dir().mkdir(parents=True, exist_ok=True)
    zp = update_dir() / st.build.get("asset", "update.zip")
    _say(f"[1/3] Downloading {st.build.get('asset')} ({st.build.get('size', 0) / 1e6:.0f} MB)")
    _download(url, zp, 1, 3)
    _say(f"[2/3] Unpacking to {stage}")
    shutil.rmtree(stage, ignore_errors=True)
    try:
        stage.mkdir(parents=True)
    except OSError as e:
        raise UpdateError(f"can't write next to the app ({e}); download it from {st.build.get('url')}")
    if sys.platform == "darwin":  # ditto keeps the .app's symlinks and permissions
        subprocess.run(["ditto", "-x", "-k", str(zp), str(stage)], check=True)
    else:
        with zipfile.ZipFile(zp) as z:
            z.extractall(stage)
    zp.unlink(missing_ok=True)
    new = stage / app.name
    if not new.exists():
        raise UpdateError(f"the build has no {app.name} inside")
    (update_dir() / "staged.json").write_text(json.dumps(
        {"commit": st.target, "path": str(new), "stage": str(stage), "app": str(app),
         "downloaded_at": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1))
    return new


def apply(st: Status | None = None) -> Status:
    """Install the update ``check()`` found. Prints progress lines for the Jobs panel."""
    st = st or check()
    if st.error:
        raise UpdateError(st.error)
    if not st.available:
        _say("Already up to date.")
        return st
    if st.blockers:
        raise UpdateError("can't update by itself: " + "; ".join(st.blockers))
    root = Path(st.root)
    if st.kind == "app":
        new = _apply_app(st)
        _say(f"[3/3] Ready: {new} replaces {app_bundle()} when the app closes.")
        return st
    def pyproject() -> bytes:  # line endings don't count (git autocrlf on Windows)
        return (root / "pyproject.toml").read_bytes().replace(b"\r\n", b"\n")
    old_pp = pyproject()
    if st.kind == "git":
        _apply_git(st, root)
    else:
        _apply_source(st, root)
    changed = pyproject() != old_pp or (st.kind == "source" and st.behind < 0)
    if changed:
        _say("[3/3] pyproject.toml changed: reinstalling dependencies")
        if reinstall_deps(root) != 0:
            raise UpdateError("the code was updated but installing its dependencies failed; "
                              "run install.bat / install.sh again")
    else:
        _say("[3/3] Dependencies unchanged")
    _say(f"Updated to {st.target[:7]}. Restart betterdashcams to use it.")
    return st


# --------------------------------------------------------------------- app swap
def swap_script(app: Path, new: Path, stage: Path, pid: int, relaunch: list[str] | None,
                windows: bool | None = None) -> str:
    """Script that waits for ``pid`` to exit, puts ``new`` where ``app`` is (the old
    one is kept as <app>.old until the new one is in place), then optionally starts
    ``relaunch``."""
    windows = sys.platform == "win32" if windows is None else windows
    old = app.with_name(app.name + ".old")
    if windows:
        # No ( ) blocks: a ")" in a path breaks them (see install.bat history).
        lines = [
            "@echo off",
            ":wait",
            f'tasklist /FI "PID eq {pid}" /NH 2>NUL | find " {pid} " >NUL',
            "if errorlevel 1 goto gone",
            "ping -n 2 127.0.0.1 >NUL",
            "goto wait",
            ":gone",
            f'if exist "{old}" rmdir /s /q "{old}"',
            "set tries=0",
            ":move",
            f'move "{app}" "{old}" >NUL 2>&1',
            "if not errorlevel 1 goto moved",
            "set /a tries+=1",
            "if %tries% GEQ 30 goto launch",
            "ping -n 2 127.0.0.1 >NUL",
            "goto move",
            ":moved",
            f'move "{new}" "{app}" >NUL 2>&1',
            "if errorlevel 1 goto restore",
            f'rmdir /s /q "{old}"',
            f'rmdir /s /q "{stage}"',
            "goto launch",
            ":restore",
            f'move "{old}" "{app}" >NUL 2>&1',
            ":launch",
        ]
        if relaunch:
            lines.append('start "" ' + " ".join(f'"{a}"' for a in relaunch))
        lines.append('(goto) 2>nul & del "%~f0"')
        return "\r\n".join(lines) + "\r\n"

    def q(p) -> str:
        return "'" + str(p).replace("'", "'\\''") + "'"
    lines = [
        "#!/bin/sh",
        f"while kill -0 {pid} 2>/dev/null; do sleep 0.5; done",
        f"rm -rf {q(old)}",
        f"if mv {q(app)} {q(old)}; then",
        f"  if mv {q(new)} {q(app)}; then rm -rf {q(old)} {q(stage)}; else mv {q(old)} {q(app)}; fi",
        "fi",
    ]
    if sys.platform == "darwin" and not windows:
        lines.append(f"xattr -dr com.apple.quarantine {q(app)} 2>/dev/null")
    if relaunch:
        lines.append(" ".join(q(a) for a in relaunch) + " >/dev/null 2>&1 &")
    lines.append('rm -f "$0"')
    return "\n".join(lines) + "\n"


def relaunch_command() -> list[str]:
    """How to start the GUI again after a restart."""
    if runtime.FROZEN:
        if sys.platform == "darwin":
            return ["open", str(app_bundle())]
        return [str(Path(sys.executable))]
    return [sys.executable, "-m", "betterdashcams", "gui"]


def launch_swap(relaunch: bool) -> bool:
    """Packaged app, about to quit: start the helper that installs the staged build.
    Returns False when nothing is staged."""
    info = staged_info()
    if not info:
        return False
    app, new, stage = Path(info["app"]), Path(info["path"]), Path(info["stage"])
    text = swap_script(app, new, stage, os.getpid(), relaunch_command() if relaunch else None)
    (update_dir() / "staged.json").unlink(missing_ok=True)
    if sys.platform == "win32":
        script = update_dir() / "install-update.bat"
        script.write_bytes(text.encode("mbcs", errors="replace"))
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        subprocess.Popen(["cmd", "/c", str(script)], creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        script = update_dir() / "install-update.sh"
        script.write_text(text)
        subprocess.Popen(["/bin/sh", str(script)], start_new_session=True, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def restart_ready(st: Status | None) -> bool:
    """Something was installed that a restart would start using."""
    return bool(staged_info()) if runtime.FROZEN else bool(st and st.kind in ("git", "source"))


# --------------------------------------------------------------------- CLI
def _print_status(st: Status) -> None:
    _say(f"Install:  {st.kind} at {st.root}" + (f" (branch {st.branch})" if st.branch else ""))
    cur = f"{st.current[:7]} {st.current_date[:10]} {st.current_message}".strip() if st.current else "unknown"
    _say(f"This:     {cur}")
    if st.latest:
        _say(f"main:     {st.latest[:7]} {st.latest_date[:10]}")
    if st.build:
        _say(f"Build:    {st.build.get('commit', '')[:7]} {st.build.get('published', '')[:10]} "
             f"{st.build.get('asset', '')}")
    _say(st.summary())
    for c in st.commits[:30]:
        mark = "" if c.built is None else (" [built]" if c.built else " [not built yet]")
        _say(f"  {c.short} {c.date[:10]} {c.author}: {c.message}{mark}")
    if len(st.commits) > 30:
        _say(f"  … and {len(st.commits) - 30} more")
    if st.deps_changed:
        _say("Dependencies change in this update: they are reinstalled automatically.")


def add_parser(sub) -> None:
    p = sub.add_parser("update", help="update to the newest version on GitHub main",
                       description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true", help="only report what's new")
    p.add_argument("--json", action="store_true", help="print the check result as JSON")
    p.set_defaults(func=run)


def run(args) -> int:
    st = check()
    if args.json:
        print(json.dumps(st.to_json(), indent=1))
        return 1 if st.error else (EXIT_AVAILABLE if st.available else 0)
    _print_status(st)
    if st.error:
        return 1
    if args.check:
        return EXIT_AVAILABLE if st.available else 0
    if not st.available:
        return 0
    try:
        apply(st)
    except UpdateError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0
