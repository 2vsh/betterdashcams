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


def test_pip_install_in_app_stages_then_merges(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(runtime, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Betterdashcams"))
    monkeypatch.setenv("BDC_DATA_DIR", str(tmp_path / "data"))
    target = runtime.extras_dir()
    (target / "faster_whisper").mkdir(parents=True)
    (target / "faster_whisper" / "old.py").write_text("")

    def fake_pip(cmd):
        seen["cmd"] = cmd
        staging = Path(cmd[cmd.index("--target") + 1])
        (staging / "faster_whisper").mkdir(parents=True)
        (staging / "faster_whisper" / "new.py").write_text("")
        (staging / "ctranslate2").mkdir()
        return 0

    monkeypatch.setattr(extras.subprocess, "call", fake_pip)
    assert extras.pip_install("faster-whisper>=1.0") == 0
    cmd = seen["cmd"]
    assert Path(cmd[0]).stem == "bdc" and cmd[1:3] == ["_pip", "install"]
    assert "--only-binary=:all:" in cmd and cmd[-1] == "faster-whisper>=1.0"
    assert sorted(p.name for p in target.iterdir()) == ["ctranslate2", "faster_whisper"]
    assert [p.name for p in (target / "faster_whisper").iterdir()] == ["new.py"]
    assert not list(target.parent.glob("_staging-*"))


def test_merge_keeps_entries_it_cannot_move(monkeypatch, tmp_path):
    staging, target = tmp_path / "s", tmp_path / "t"
    for d in (staging / "numpy", staging / "torch", target / "numpy"):
        d.mkdir(parents=True)
    (target / "numpy" / "loaded.pyd").write_text("old")
    real = os.replace

    def locked(src, dst):  # Windows: a loaded DLL makes the folder unmovable
        if Path(src) == target / "numpy":
            raise PermissionError("in use")
        return real(src, dst)

    monkeypatch.setattr(extras.os, "replace", locked)
    assert extras.merge(staging, target) == ["numpy"]
    assert (target / "numpy" / "loaded.pyd").read_text() == "old"
    assert (target / "torch").is_dir()


def test_extras_list_runs(capsys):
    from betterdashcams.cli import main
    assert main(["extras"]) == 0
    out = capsys.readouterr().out
    assert "transcribe" in out and "search" in out and "ffmpeg:" in out


def test_pip_install_uses_uv_then_falls_back_to_pip(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "FROZEN", False)
    monkeypatch.setattr(extras, "_has_uv", lambda: True)
    rcs = iter([1, 0])  # uv fails, pip succeeds
    monkeypatch.setattr(extras.subprocess, "call", lambda cmd: (calls.append(cmd), next(rcs))[1])
    assert extras.pip_install("faster-whisper>=1.0") == 0
    assert calls[0][1:5] == ["-m", "uv", "pip", "install"]
    assert calls[0][5:7] == ["--python", sys.executable]
    assert calls[1][1:4] == ["-m", "pip", "install"]
    assert calls[0][-1] == calls[1][-1] == "faster-whisper>=1.0"


def test_pip_install_without_uv_uses_pip(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "FROZEN", False)
    monkeypatch.setenv("BDC_NO_UV", "1")
    monkeypatch.setattr(extras.subprocess, "call", lambda cmd: calls.append(cmd) or 0)
    assert extras.pip_install("x") == 0
    assert len(calls) == 1 and calls[0][1:3] == ["-m", "pip"]


def test_installers_use_uv_with_pip_fallback():
    root = Path(__file__).resolve().parent.parent
    bat = (root / "install.bat").read_bytes().decode()
    assert "\n" not in bat.replace("\r\n", "")  # still CRLF throughout
    sh = (root / "install.sh").read_text(encoding="utf-8")
    for text in (bat, sh):
        assert "-m pip install --upgrade uv" in text
        assert "-m uv pip install --python" in text
        assert '-m pip install -e "' in text  # pip fallback kept


def test_installers_can_run_unattended():
    """The README's agent prompt runs the installers with --yes and BDC_INSTALL_SEARCH."""
    root = Path(__file__).resolve().parent.parent
    bat = (root / "install.bat").read_bytes().decode()
    sh = (root / "install.sh").read_text(encoding="utf-8")
    assert 'if /i "%~1"=="--yes" set "BDC_INSTALL_YES=1"' in bat
    # every pause and the one question are skipped when unattended
    lines = bat.split("\r\n")
    for i, line in enumerate(lines):
        if line.strip().startswith(("pause", "choice")):
            before = "\r\n".join(lines[max(0, i - 3):i])
            assert "BDC_INSTALL_YES" in before, f"line {i + 1} waits for input: {line}"
        elif "pause" in line and not line.strip().startswith(("rem", "echo")):
            assert "BDC_INSTALL_YES" in line, f"line {i + 1} waits for input: {line}"
    assert "BDC_INSTALL_SEARCH" in bat and "BDC_INSTALL_SEARCH" in sh
    assert 'BDC_INSTALL_YES:-}" = 1 ] && ASSUME_YES=1' in sh
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "install.bat --yes" in readme and "install.sh --yes" in readme
