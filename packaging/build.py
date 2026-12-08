"""Build the standalone app and zip it for a release.

    pip install -e ".[gui]" numpy pyinstaller
    python packaging/build.py            # fetch FFmpeg, build, smoke test, zip
    python packaging/build.py --no-zip   # leave it in dist/ only

Writes dist/Betterdashcams-<version>-<os>-<arch>.zip. CI runs exactly this
(.github/workflows/build-app.yml).
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DIST = ROOT / "dist"
APP = "Betterdashcams"


def version() -> str:
    text = (ROOT / "betterdashcams" / "__init__.py").read_text()
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def write_buildinfo() -> str:
    """Record the commit being built, so the app's updater knows what it is."""
    commit = os.environ.get("GITHUB_SHA", "")
    if not commit:
        r = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True)
        commit = r.stdout.strip() if r.returncode == 0 else ""
    (ROOT / "betterdashcams" / "_buildinfo.py").write_text(
        f'"""Written by packaging/build.py; not in git."""\nCOMMIT = "{commit}"\n')
    return commit


def step(msg: str) -> None:
    print(f"\n== {msg}", flush=True)


def run(cmd, **kw) -> subprocess.CompletedProcess:
    print("  $ " + " ".join(map(str, cmd)), flush=True)
    return subprocess.run(list(map(str, cmd)), **kw)


def app_paths() -> tuple[Path, Path, Path]:
    """(thing to zip, GUI executable, CLI executable)."""
    if sys.platform == "darwin":
        app = DIST / f"{APP}.app"
        return app, app / "Contents" / "MacOS" / APP, app / "Contents" / "MacOS" / "bdc"
    folder = DIST / APP
    ext = ".exe" if sys.platform == "win32" else ""
    return folder, folder / f"{APP}{ext}", folder / f"bdc{ext}"


def smoke_test(gui: Path, cli: Path, expect_ffmpeg: bool) -> None:
    env = dict(os.environ, PATH=os.defpath if sys.platform != "win32" else
               os.environ.get("SystemRoot", r"C:\Windows") + r"\System32")
    env["BDC_DATA_DIR"] = str(DIST / "smoke-data")

    def check(cmd, want=None, extra_env=None):
        r = run(cmd, capture_output=True, text=True, env={**env, **(extra_env or {})},
                timeout=300)
        out = (r.stdout or "") + (r.stderr or "")
        print("    " + out.strip().replace("\n", "\n    "), flush=True)
        if r.returncode != 0:
            raise SystemExit(f"smoke test failed (exit {r.returncode}): {cmd}")
        if want and want not in out:
            raise SystemExit(f"smoke test: {want!r} not in output of {cmd}")
        return out

    check([cli, "--version"], version())
    out = check([cli, "extras"])
    if expect_ffmpeg and "MISSING" in out.split("ffmpeg:", 1)[1].splitlines()[0]:
        raise SystemExit("smoke test: bundled ffmpeg not found by the app")
    check([cli, "_pip", "--version"], "pip ")
    # Opens the main window with every page, then quits on its own.
    check([gui], extra_env={"BDC_SMOKE_TEST": "1",
                            **({"QT_QPA_PLATFORM": "offscreen"}
                               if sys.platform.startswith("linux") else {})})


def zip_app(target: Path) -> Path:
    arch = {"x86_64": "x64", "amd64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine().lower(), platform.machine().lower())
    osname = {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux")
    out = DIST / f"{APP}-{version()}-{osname}-{arch}.zip"
    out.unlink(missing_ok=True)
    if sys.platform == "darwin":
        # ditto keeps the symlinks and code signature a .app needs.
        run(["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", target, out], check=True)
    else:
        shutil.make_archive(str(out.with_suffix("")), "zip", target.parent, target.name)
    print(f"  {out} ({out.stat().st_size / 1e6:.0f} MB)")
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-ffmpeg", action="store_true", help="build without bundled FFmpeg")
    ap.add_argument("--ffmpeg-from", help="copy ffmpeg/ffprobe from this folder")
    ap.add_argument("--no-zip", action="store_true")
    ap.add_argument("--no-test", action="store_true")
    args = ap.parse_args()

    if not args.no_ffmpeg and (args.ffmpeg_from or not (HERE / "ffmpeg").is_dir()):
        step("FFmpeg")
        cmd = [sys.executable, HERE / "fetch_ffmpeg.py"]
        if args.ffmpeg_from:
            cmd += ["--from", args.ffmpeg_from]
        run(cmd, check=True)
    elif args.no_ffmpeg:
        shutil.rmtree(HERE / "ffmpeg", ignore_errors=True)

    commit = write_buildinfo()
    step(f"PyInstaller ({APP} {version()} {commit[:7]}, {sys.platform} {platform.machine()})")
    run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean",
         "--distpath", DIST, "--workpath", ROOT / "build" / "pyinstaller",
         HERE / "betterdashcams.spec"], check=True)

    target, gui, cli = app_paths()
    if not args.no_test:
        step("Smoke test")
        smoke_test(gui, cli, expect_ffmpeg=not args.no_ffmpeg)
    if not args.no_zip:
        step("Zip")
        zip_app(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
