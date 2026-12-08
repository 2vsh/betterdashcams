"""bdc update / Updates page: git, source-ZIP and packaged-app updates, offline."""

import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from betterdashcams import runtime, updater

HAS_GIT = shutil.which("git") is not None
PYPROJECT = '[project]\nname = "betterdashcams"\ndependencies = []\n'


# ------------------------------------------------------------------ git installs
def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    """An 'origin' repo on main and an install cloned from it."""
    for k, v in {"GIT_AUTHOR_NAME": "Tester", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "Tester", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(k, v)
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "pyproject.toml").write_text(PYPROJECT)
    (origin / "betterdashcams").mkdir()
    (origin / "betterdashcams" / "__init__.py").write_text("")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "first")
    install = tmp_path / "install"
    subprocess.run(["git", "clone", "-q", str(origin), str(install)], check=True)
    return origin, install


def commit(repo, name, text, msg):
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.mark.skipif(not HAS_GIT, reason="needs git")
def test_git_install_sees_and_installs_new_commits(repos, monkeypatch):
    origin, install = repos
    assert updater.install_kind(install) == "git"
    assert not updater.check(install).available

    commit(origin, "a.txt", "1", "Add a")
    sha = commit(origin, "b.txt", "2", "Add b")
    st = updater.check(install)
    assert st.error == ""
    assert st.available and st.can_update
    assert st.behind == 2 and st.target == sha
    assert [c.message for c in st.commits] == ["Add b", "Add a"]  # newest first
    assert st.commits[0].author == "Tester"
    assert sorted(st.files) == ["a.txt", "b.txt"] and not st.deps_changed

    reinstalled = []
    monkeypatch.setattr(updater, "reinstall_deps", lambda root: reinstalled.append(root) or 0)
    updater.apply(st)
    assert git(install, "rev-parse", "HEAD") == sha
    assert reinstalled == []  # pyproject.toml unchanged: no pip run
    assert not updater.check(install).available


@pytest.mark.skipif(not HAS_GIT, reason="needs git")
def test_git_update_reinstalls_deps_when_pyproject_changes(repos, monkeypatch):
    origin, install = repos
    commit(origin, "pyproject.toml", PYPROJECT + "# new dep\n", "New dependency")
    st = updater.check(install)
    assert st.deps_changed
    reinstalled = []
    monkeypatch.setattr(updater, "reinstall_deps", lambda root: reinstalled.append(root) or 0)
    updater.apply(st)
    assert reinstalled == [install]


@pytest.mark.skipif(not HAS_GIT, reason="needs git")
def test_git_local_changes_and_other_branches_block_the_update(repos):
    origin, install = repos
    commit(origin, "a.txt", "1", "Add a")
    (install / "pyproject.toml").write_text(PYPROJECT + "# my edit\n")
    st = updater.check(install)
    assert st.available and not st.can_update
    assert st.dirty == ["pyproject.toml"]
    assert any("local changes" in b for b in st.blockers)
    with pytest.raises(updater.UpdateError):
        updater.apply(st)
    assert (install / "pyproject.toml").read_text().endswith("# my edit\n")  # untouched

    git(install, "checkout", "-q", "--", "pyproject.toml")
    git(install, "checkout", "-q", "-b", "experiment")
    st = updater.check(install)
    assert any("branch 'experiment'" in b for b in st.blockers)

    git(install, "checkout", "-q", "main")
    commit(install, "mine.txt", "x", "Local work")
    st = updater.check(install)
    assert st.ahead == 1 and any("local commit" in b for b in st.blockers)


@pytest.mark.skipif(not HAS_GIT, reason="needs git")
def test_git_offline_is_an_error_not_a_crash(repos):
    _origin, install = repos
    git(install, "remote", "set-url", "origin", str(install.parent / "gone"))
    st = updater.check(install)
    assert st.error and not st.available
    assert "Could not check" in st.summary()


# ------------------------------------------------------------------ source ZIP installs
def source_zip(files: dict[str, str], top="betterdashcams-abc") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(f"{top}/{name}", text)
    return buf.getvalue()


def fake_github(monkeypatch, routes: dict):
    def api(path, timeout=20):
        for key, value in routes.items():
            if key in path:
                return value() if callable(value) else value
        raise updater.UpdateError(f"not found on GitHub: {path}")
    monkeypatch.setattr(updater, "_api", api)


def api_commit(sha, msg, date="2026-12-07T10:00:00Z"):
    return {"sha": sha, "commit": {"message": msg + "\n\nbody", "author": {"name": "Jace", "date": date}}}


NEW, OLD = "b" * 40, "a" * 40


def test_source_install_downloads_zip_over_the_folder(tmp_path, monkeypatch):
    root = tmp_path / "bdc"
    (root / "betterdashcams" / "old_module").mkdir(parents=True)
    # CRLF, as git autocrlf / write_text leave it on Windows: still "unchanged".
    (root / "pyproject.toml").write_bytes(PYPROJECT.replace("\n", "\r\n").encode())
    (root / "betterdashcams" / "__init__.py").write_text("old")
    (root / "betterdashcams" / "gone.py").write_text("removed upstream")
    (root / "betterdashcams" / "old_module" / "x.py").write_text("")
    (root / "betterdashcams" / "__pycache__").mkdir()
    (root / "betterdashcams" / "__pycache__" / "keep.pyc").write_bytes(b"")
    (root / ".venv").mkdir()
    (root / ".venv" / "marker").write_text("mine")
    (root / "notes.txt").write_text("user file")
    (root / updater.INSTALL_FILE).write_text(json.dumps({"commit": OLD}))
    assert updater.install_kind(root) == "source"

    fake_github(monkeypatch, {
        f"compare/{OLD}...{NEW}": {"ahead_by": 1, "commits": [api_commit(NEW, "New stuff")],
                                   "files": [{"filename": "betterdashcams/__init__.py"}]},
        "commits/main": api_commit(NEW, "New stuff"),
    })
    st = updater.check(root)
    assert st.error == "" and st.can_update and st.behind == 1
    assert st.commits[0].message == "New stuff" and st.commits[0].author == "Jace"

    data = source_zip({"pyproject.toml": PYPROJECT, "betterdashcams/__init__.py": "new",
                       "betterdashcams/new.py": "", "install.bat": "@echo off\r\n"})
    seen = {}

    def download(url, dest, step, steps):
        seen["url"] = url
        Path(dest).write_bytes(data)
    monkeypatch.setattr(updater, "_download", download)
    monkeypatch.setattr(updater, "reinstall_deps", lambda r: pytest.fail("deps unchanged"))
    updater.apply(st)

    assert seen["url"].endswith(f"/zip/{NEW}")
    b = root / "betterdashcams"
    assert (b / "__init__.py").read_text() == "new" and (b / "new.py").exists()
    assert not (b / "gone.py").exists() and not (b / "old_module").exists()
    assert (b / "__pycache__" / "keep.pyc").exists()
    assert (root / ".venv" / "marker").read_text() == "mine"
    assert (root / "notes.txt").read_text() == "user file"
    assert (root / "install.bat").read_bytes() == b"@echo off\r\n"  # CRLF kept
    assert updater.read_install_record(root)["commit"] == NEW


def test_source_install_without_record_updates_once_and_reinstalls(tmp_path, monkeypatch):
    root = tmp_path / "bdc"
    (root / "betterdashcams").mkdir(parents=True)
    (root / "pyproject.toml").write_text(PYPROJECT)
    fake_github(monkeypatch, {"commits?sha=main": [api_commit(NEW, "Newest")],
                              "commits/main": api_commit(NEW, "Newest")})
    st = updater.check(root)
    assert st.behind == -1 and st.available and st.deps_changed
    assert st.current == "" and len(st.commits) == 1
    monkeypatch.setattr(updater, "_download", lambda u, d, *a: Path(d).write_bytes(
        source_zip({"pyproject.toml": PYPROJECT, "betterdashcams/__init__.py": ""})))
    reinstalled = []
    monkeypatch.setattr(updater, "reinstall_deps", lambda r: reinstalled.append(r) or 0)
    updater.apply(st)
    assert reinstalled == [root]
    assert updater.read_install_record(root)["commit"] == NEW


def test_unpack_refuses_a_zip_that_is_not_ours(tmp_path):
    zp = tmp_path / "x.zip"
    zp.write_bytes(source_zip({"README.md": "hi"}))
    (tmp_path / "root").mkdir()
    with pytest.raises(updater.UpdateError):
        updater.unpack_source(zp, tmp_path / "root")


def test_rate_limit_and_offline_are_errors(tmp_path, monkeypatch):
    root = tmp_path / "bdc"
    root.mkdir()
    (root / "pyproject.toml").write_text(PYPROJECT)
    fake_github(monkeypatch, {})
    st = updater.check(root)
    assert st.error and not st.available


# ------------------------------------------------------------------ packaged app
ASSETS = [{"name": "Betterdashcams-0.1.0-macOS-arm64.zip", "size": 125_000_000,
           "browser_download_url": "https://example.invalid/mac.zip"},
          {"name": "Betterdashcams-0.1.0-Windows-x64.zip", "size": 170_000_000,
           "browser_download_url": "https://example.invalid/win.zip"}]


def test_asset_for_platform():
    assert updater.asset_for_platform(ASSETS, "darwin", "arm64")["name"].endswith("macOS-arm64.zip")
    assert updater.asset_for_platform(ASSETS, "win32", "AMD64")["name"].endswith("Windows-x64.zip")
    assert updater.asset_for_platform(ASSETS, "linux", "x86_64") is None


def app_routes(built):
    newest, mid = "c" * 40, "b" * 40
    return {
        f"compare/{OLD}...{newest}": {"ahead_by": 2, "commits": [api_commit(mid, "Mid"),
                                                                 api_commit(newest, "Newest")],
                                      "files": []},
        f"commits/{OLD}": api_commit(OLD, "What I run"),
        "commits/main": api_commit(newest, "Newest"),
        "releases/tags/nightly": {"target_commitish": built, "name": "Nightly",
                                  "published_at": "2026-12-07T09:30:00Z", "assets": ASSETS,
                                  "html_url": "https://example.invalid/rel"},
    }


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(updater, "build_commit", lambda: OLD)
    monkeypatch.setenv("BDC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(updater, "asset_for_platform", lambda assets: assets[1])


def test_app_follows_the_nightly_build(frozen, monkeypatch):
    fake_github(monkeypatch, app_routes(built="b" * 40))
    st = updater.check()
    assert st.kind == "app" and st.error == ""
    assert st.current_message == "What I run"
    assert [(c.message, c.built) for c in st.commits] == [("Newest", False), ("Mid", True)]
    assert st.target == "b" * 40 and st.can_update
    assert st.build["asset"].endswith("Windows-x64.zip") and st.build["size"] == 170_000_000


def test_app_up_to_date_when_newer_commits_are_not_built_yet(frozen, monkeypatch):
    fake_github(monkeypatch, app_routes(built=OLD))
    st = updater.check()
    assert not st.available and st.behind == 2
    assert all(c.built is False for c in st.commits)
    assert "not built yet" in st.summary()


def test_app_download_is_staged_until_the_app_closes(frozen, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "win32")
    app = tmp_path / "apps" / "Betterdashcams"
    app.mkdir(parents=True)
    monkeypatch.setattr(updater, "app_bundle", lambda: app)
    fake_github(monkeypatch, app_routes(built="b" * 40))
    st = updater.check()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Betterdashcams/Betterdashcams.exe", "new")
    monkeypatch.setattr(updater, "_download", lambda u, d, *a: Path(d).write_bytes(buf.getvalue()))
    updater.apply(st)
    info = updater.staged_info()
    assert info["commit"] == "b" * 40
    # Unpacked next to the app (Windows can't move folders between drives).
    assert Path(info["path"]).parent.parent == app.parent
    assert (Path(info["path"]) / "Betterdashcams.exe").read_text() == "new"
    st2 = updater.check()
    assert not st2.available and "installs when the app closes" in st2.summary()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell script")
def test_swap_script_replaces_the_app_after_it_exits(tmp_path):
    app = tmp_path / "Betterdashcams"
    app.mkdir()
    (app / "v").write_text("old")
    stage = tmp_path / "stage"
    new = stage / "Betterdashcams"
    new.mkdir(parents=True)
    (new / "v").write_text("new")
    marker = tmp_path / "relaunched"
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.6)"])
    text = updater.swap_script(app, new, stage, proc.pid, ["touch", str(marker)], windows=False)
    script = tmp_path / "swap.sh"
    script.write_text(text)
    helper = subprocess.Popen(["/bin/sh", str(script)])
    time.sleep(0.2)
    assert (app / "v").read_text() == "old"  # still waiting for the app to quit
    proc.wait()
    helper.wait(timeout=10)
    assert (app / "v").read_text() == "new"
    assert not stage.exists() and not (tmp_path / "Betterdashcams.old").exists()
    for _ in range(50):
        if marker.exists():
            break
        time.sleep(0.05)
    assert marker.exists()
    assert not script.exists()  # cleans up after itself


def test_windows_swap_script_is_plain_cmd(tmp_path):
    app = Path(r"D:\Apps (mine)\Betterdashcams")
    text = updater.swap_script(app, Path(r"D:\Apps (mine)\Betterdashcams.update-bbbbbbb\Betterdashcams"),
                               Path(r"D:\Apps (mine)\Betterdashcams.update-bbbbbbb"), 4242,
                               [r"D:\Apps (mine)\Betterdashcams\Betterdashcams.exe"], windows=True)
    lines = text.split("\r\n")
    assert lines[0] == "@echo off" and text.endswith("\r\n")
    # A ")" in a path must never sit inside a ( ... ) block (install.bat lesson).
    for line in lines:
        if line.startswith(("if ", "for ")):
            assert "(" not in line.split('"')[0]
    assert 'PID eq 4242' in text
    assert f'move "{app}" "{app}.old"' in text
    assert any(line.startswith('start "" "D:\\Apps (mine)\\Betterdashcams\\Betterdashcams.exe"') for line in lines)


def test_installed_extras_are_reinstalled_not_search(monkeypatch):
    extras = updater.installed_extras()
    assert "search" not in extras
    assert "dev" in extras  # pytest is running


def test_cli_check_exit_codes(monkeypatch, capsys):
    from betterdashcams.cli import main
    st = updater.Status(kind="git", root="/x", current=OLD, latest=NEW, target=NEW, behind=3,
                        commits=[updater.Commit(NEW, "2026-12-07T10:00:00Z", "Jace", "Newest")])
    monkeypatch.setattr(updater, "check", lambda: st)
    assert main(["update", "--check"]) == updater.EXIT_AVAILABLE
    out = capsys.readouterr().out
    assert "3 new commit(s)" in out and "Newest" in out
    assert main(["update", "--json"]) == updater.EXIT_AVAILABLE
    assert json.loads(capsys.readouterr().out)["can_update"] is True
    monkeypatch.setattr(updater, "check", lambda: updater.Status(kind="git", current=NEW, latest=NEW,
                                                                  target=NEW))
    assert main(["update"]) == 0
    assert "Up to date" in capsys.readouterr().out


# ------------------------------------------------------------------ GUI
def test_updates_page(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import QSettings
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a.setOrganizationName("betterdashcams-tests")
    a.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    from betterdashcams.gui.app import MainWindow
    from betterdashcams.gui.pages.updates import checks_disabled
    assert checks_disabled()  # tests never reach GitHub
    win = MainWindow()
    page = next(p for p in win.pages if p.title == "Updates")
    assert win.pages[-1].title == "Help"
    submitted = []
    monkeypatch.setattr(win.ctx.jobs, "submit", lambda title, args, on_finish=None:
                        submitted.append((title, args, on_finish)) or object())

    st = updater.Status(kind="git", root="/x", branch="main", current=OLD, latest=NEW, target=NEW,
                        behind=2, current_message="Old <b>", checked_at=time.time(),
                        commits=[updater.Commit(NEW, "2026-12-07T10:00:00Z", "Jace", "Newest"),
                                 updater.Commit("d" * 40, "2026-12-06T10:00:00Z", "Jace", "Older")],
                        files=["pyproject.toml"], deps_changed=True)
    page.mode.setCurrentIndex(page.mode.findData("notify"))
    page._checked(st, auto=True)
    assert submitted == []  # notify mode: only tells
    assert win.update_btn.isVisibleTo(win) and "2 new commit" in win.update_btn.text()
    assert page.commits.rowCount() == 2 and page.update_btn.isEnabled()
    assert "Update available" in page.banner.text()
    assert page.commits.isColumnHidden(3)  # "In build" is for the packaged app only

    page.mode.setCurrentIndex(page.mode.findData("auto"))
    assert QSettings().value("update/mode") == "auto"
    page._checked(st, auto=True)
    assert submitted and submitted[0][1] == ["update"]
    # The job ends: page says restart, status bar says so too.
    monkeypatch.setattr(page, "check", lambda auto=False: None)
    job = type("J", (), {"state": "done"})()
    submitted[0][2](job)
    assert page.installed == NEW and page.restart_btn.isEnabled()
    assert "restart" in win.update_btn.text().lower()

    # Blocked updates never auto-install.
    submitted.clear()
    page.installed = ""
    blocked = updater.Status(kind="git", root="/x", current=OLD, latest=NEW, target=NEW, behind=1,
                             blockers=["1 file(s) have local changes: x.py"])
    page._checked(blocked, auto=True)
    assert submitted == [] and not page.update_btn.isEnabled()
    assert "can't install by itself" in page.banner.text()
    win.close()
    QSettings().clear()
