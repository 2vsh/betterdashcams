"""Download a self-contained FFmpeg (ffmpeg + ffprobe) for the packaged app.

    python packaging/fetch_ffmpeg.py              # into packaging/ffmpeg/
    python packaging/fetch_ffmpeg.py --from /opt/homebrew/bin   # copy local ones instead

Sources (static builds, no extra libraries needed):
  Windows x64        gyan.dev "release essentials" (the same build `winget install Gyan.FFmpeg`
                     gives), falling back to BtbN's GitHub builds.
  macOS Apple Silicon  Martin Riedl's static arm64 builds (ffmpeg.martin-riedl.de).
  Linux x64          BtbN's GitHub builds (only used for test builds).
All of these are GPL builds; the licence text is copied next to the binaries.
"""

from __future__ import annotations

import argparse
import io
import platform
import shutil
import stat
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = {"User-Agent": "betterdashcams-build"}

SOURCES = {
    "win32": [
        ("zip", "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"),
        ("zip", "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
                "ffmpeg-master-latest-win64-gpl.zip"),
    ],
    "darwin": [
        ("pair", "https://ffmpeg.martin-riedl.de/redirect/latest/macos/arm64/release/{tool}.zip"),
    ],
    "linux": [
        ("tarxz", "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
                  "ffmpeg-master-latest-linux64-gpl.tar.xz"),
    ],
}

LICENSE_NOTE = """\
The ffmpeg and ffprobe programs in this folder are from the FFmpeg project
(https://ffmpeg.org), built by a third party as static GPL builds. FFmpeg is
licensed under the GNU General Public License version 3 (or later);
see https://www.gnu.org/licenses/gpl-3.0.html and https://ffmpeg.org/legal.html.
Source: {source}
"""


def _get(url: str) -> bytes:
    print(f"  downloading {url}", flush=True)
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def _exe(tool: str) -> str:
    return tool + (".exe" if sys.platform == "win32" else "")


def _pick(names, tool):
    want = _exe(tool)
    hits = [n for n in names if n.replace("\\", "/").rsplit("/", 1)[-1] == want]
    if not hits:
        raise RuntimeError(f"{want} not in archive")
    return min(hits, key=len)


def _fetch(kind: str, url: str, out: Path) -> None:
    if kind == "zip":
        z = zipfile.ZipFile(io.BytesIO(_get(url)))
        for tool in ("ffmpeg", "ffprobe"):
            (out / _exe(tool)).write_bytes(z.read(_pick(z.namelist(), tool)))
    elif kind == "pair":
        for tool in ("ffmpeg", "ffprobe"):
            z = zipfile.ZipFile(io.BytesIO(_get(url.format(tool=tool))))
            (out / tool).write_bytes(z.read(_pick(z.namelist(), tool)))
    elif kind == "tarxz":
        import tarfile
        t = tarfile.open(fileobj=io.BytesIO(_get(url)), mode="r:xz")
        names = t.getnames()
        for tool in ("ffmpeg", "ffprobe"):
            (out / tool).write_bytes(t.extractfile(_pick(names, tool)).read())
    else:
        raise ValueError(kind)


def verify(out: Path) -> str:
    first = ""
    for tool in ("ffmpeg", "ffprobe"):
        p = out / _exe(tool)
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        r = subprocess.run([str(p), "-hide_banner", "-version"], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"{p} does not run: {r.stderr.strip()[:300]}")
        first = first or r.stdout.splitlines()[0]
    return first


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--out", default=str(HERE / "ffmpeg"))
    ap.add_argument("--from", dest="src", help="copy ffmpeg/ffprobe from this folder instead")
    args = ap.parse_args()
    out = Path(args.out)
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)

    if args.src:
        for tool in ("ffmpeg", "ffprobe"):
            shutil.copy2(Path(args.src) / _exe(tool), out / _exe(tool))
        source = f"copied from {args.src}"
    else:
        plat = "linux" if sys.platform.startswith("linux") else sys.platform
        if plat == "darwin" and platform.machine() != "arm64":
            print("warning: the macOS build source is arm64-only", file=sys.stderr)
        errors = []
        for kind, url in SOURCES.get(plat, []):
            try:
                _fetch(kind, url, out)
                source = url
                break
            except Exception as e:  # try the next source
                errors.append(f"{url}: {e}")
                print(f"  failed: {e}", flush=True)
        else:
            print("Could not download FFmpeg:\n  " + "\n  ".join(errors), file=sys.stderr)
            return 1
    version = verify(out)
    (out / "FFMPEG-LICENSE.txt").write_text(LICENSE_NOTE.format(source=source))
    print(f"FFmpeg ready in {out}: {version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
