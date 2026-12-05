"""The packaged-app plumbing (runtime.py, extras.py), simulated without a real build."""

import os
import sys
from pathlib import Path

from betterdashcams import extras, runtime


def test_cli_command_from_python():
    cmd = runtime.cli_command()
    assert cmd[-2:] == ["-m", "betterdashcams"]


def test_cli_command_in_app(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Betterdashcams"))
    name = "bdc.exe" if sys.platform == "win32" else "bdc"
    assert runtime.cli_command() == [str(tmp_path / name)]


def test_extras_dir_is_per_python(monkeypatch, tmp_path):
    monkeypatch.setenv("BDC_DATA_DIR", str(tmp_path))
    d = runtime.extras_dir()
    assert d.parent == tmp_path / "extras"
    assert d.name == f"py{sys.version_info.major}{sys.version_info.minor}-{sys.platform}"


def test_setup_puts_bundled_ffmpeg_first(monkeypatch, tmp_path):
    (tmp_path / "bundle" / "ffmpeg").mkdir(parents=True)
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(runtime, "_done", False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "bundle"), raising=False)
    monkeypatch.setenv("BDC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("PATH", "/usr/bin")
    zipped = str(tmp_path / "bundle" / "base_library.zip")
    monkeypatch.setattr(sys, "path", [zipped, str(tmp_path / "bundle")])
    runtime.setup()
    assert os.environ["PATH"].split(os.pathsep)[0] == str(tmp_path / "bundle" / "ffmpeg")
    # Pip-installed extras win over partial copies in the bundle, not over the stdlib core.
    assert sys.path == [zipped, str(runtime.extras_dir()), str(tmp_path / "bundle")]
    assert runtime.extras_dir().is_dir()


def test_pip_install_in_app_targets_extras(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Betterdashcams"))
    monkeypatch.setenv("BDC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(extras.subprocess, "call", lambda cmd: seen.setdefault("cmd", cmd) and 0)
    assert extras.pip_install("faster-whisper>=1.0") == 0
    cmd = seen["cmd"]
    assert Path(cmd[0]).stem == "bdc" and cmd[1:3] == ["_pip", "install"]
    assert cmd[cmd.index("--target") + 1] == str(runtime.extras_dir())
    assert "--only-binary=:all:" in cmd and cmd[-1] == "faster-whisper>=1.0"


def test_extras_list_runs(capsys):
    from betterdashcams.cli import main
    assert main(["extras"]) == 0
    out = capsys.readouterr().out
    assert "transcribe" in out and "search" in out and "ffmpeg:" in out
