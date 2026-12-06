# PyInstaller spec for the standalone app. Build with packaging/build.py (which
# also fetches FFmpeg), or directly:  pyinstaller packaging/betterdashcams.spec
#
# Output (dist/):
#   macOS    Betterdashcams.app   (Contents/MacOS/Betterdashcams = window, .../bdc = CLI)
#   Windows  Betterdashcams/      (Betterdashcams.exe = window, bdc.exe = CLI)
#   Linux    Betterdashcams/      (test builds only)
#
# Two executables share one folder of libraries: the GUI runs every long job
# as a `bdc ...` subprocess (gui/jobs.py), and in the app that is the bundled
# bdc, found via betterdashcams.runtime.cli_command().
import importlib.util
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

HERE = Path(SPECPATH)
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
VERSION = re.search(r'__version__ = "([^"]+)"',
                    (ROOT / "betterdashcams" / "__init__.py").read_text()).group(1)
APP = "Betterdashcams"

# The optional extras (Whisper, PyTorch, ...) are installed later by pip into a
# per-user folder. They may import any part of the standard library, which
# PyInstaller would otherwise trim to what our own code uses, so ship all of it
# (about 15 MB) apart from GUI toolkits and test suites nobody needs.
STDLIB_SKIP = {"tkinter", "turtle", "turtledemo", "idlelib", "test", "lib2to3", "ensurepip",
               "pydoc_data", "msilib", "this", "antigravity", "__phello__", "_tkinter",
               "_testcapi", "_testinternalcapi", "_testbuffer", "_testimportmultiple",
               "_testmultiphase", "_testsinglephase", "_xxtestfuzz", "xxsubtype"}
hidden = []
for name in sorted(sys.stdlib_module_names - STDLIB_SKIP):
    try:
        if importlib.util.find_spec(name) is None:
            continue
    except Exception:
        continue
    hidden.append(name)
    hidden += collect_submodules(name, filter=lambda m: ".test" not in m and "idle" not in m)

hidden += collect_submodules("betterdashcams")
# pip itself, run by `bdc extras install ...` (hidden `bdc _pip` command).
pip_datas, pip_bins, pip_hidden = collect_all("pip")
hidden += pip_hidden

# Never bundle the big optional extras even if the build machine has them.
EXCLUDES = ["torch", "torchvision", "transformers", "faster_whisper", "ctranslate2",
            "huggingface_hub", "onnxruntime", "av", "tokenizers", "safetensors", "nvidia",
            "cryptography", "tkinter", "_tkinter", "IPython", "matplotlib", "pytest", "setuptools"]

ffmpeg_dir = HERE / "ffmpeg"
ffmpeg_bins = []
if ffmpeg_dir.is_dir():
    for f in ffmpeg_dir.iterdir():
        if f.name.startswith(("ffmpeg", "ffprobe")) and not f.suffix == ".txt":
            ffmpeg_bins.append((str(f), "ffmpeg"))
    ffmpeg_datas = [(str(ffmpeg_dir / "FFMPEG-LICENSE.txt"), "ffmpeg")] \
        if (ffmpeg_dir / "FFMPEG-LICENSE.txt").exists() else []
else:
    print("WARNING: packaging/ffmpeg missing; the app will need FFmpeg on PATH. "
          "Run packaging/fetch_ffmpeg.py first.")
    ffmpeg_datas = []

# Our licence and the third-party notices ship at the top of the bundle.
notice_datas = [(str(ROOT / n), ".") for n in ("LICENSE", "THIRD_PARTY_NOTICES.md")
                if (ROOT / n).exists()]

a = Analysis(
    [str(HERE / "entry_gui.py"), str(HERE / "entry_cli.py")],
    pathex=[str(ROOT)],
    binaries=ffmpeg_bins + pip_bins,
    datas=ffmpeg_datas + pip_datas + notice_datas,
    hiddenimports=hidden,
    excludes=EXCLUDES,
    noarchive=False,
    # pip as plain .py files on disk, not inside the PYZ archive: its vendored
    # distlib looks up its Windows launcher .exe files through the module
    # loader and fails under PyInstaller's archive loader.
    module_collection_mode={"pip": "py"},
)
pyz = PYZ(a.pure)


def scripts(entry):
    """Bootstrap scripts plus one entry point (the Analysis has both)."""
    other = {"entry_gui", "entry_cli"} - {entry}
    return [s for s in a.scripts if s[0] not in other]


icon = None
for cand in (HERE / "icon.icns", HERE / "icon.ico"):
    if cand.exists() and (cand.suffix == ".icns") == (sys.platform == "darwin"):
        icon = str(cand)

gui_exe = EXE(
    pyz, scripts("entry_gui"), [],
    exclude_binaries=True, name=APP, console=False, icon=icon,
    # argv emulation off: we take no file arguments from Finder.
    argv_emulation=False, target_arch=None, upx=False,
)
cli_exe = EXE(
    pyz, scripts("entry_cli"), [],
    exclude_binaries=True, name="bdc", console=True, icon=icon, upx=False,
)
coll = COLLECT(gui_exe, cli_exe, a.binaries, a.datas, name=APP, upx=False)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name=f"{APP}.app",
        icon=icon,
        bundle_identifier="io.github.2vsh.betterdashcams",
        version=VERSION,
        info_plist={
            "CFBundleDisplayName": APP,
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "12.0",
            "NSRemovableVolumesUsageDescription":
                "Betterdashcams reads dashcam footage from the SD card.",
            "NSDesktopFolderUsageDescription": "To open and save footage you keep on the Desktop.",
            "NSDocumentsFolderUsageDescription": "To open and save footage in Documents.",
            "NSDownloadsFolderUsageDescription": "To open and save footage in Downloads.",
        },
    )
