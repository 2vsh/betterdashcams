#!/usr/bin/env bash
# betterdashcams installer for macOS and Linux (Windows: double-click install.bat).
#
#   bash install.sh            install or update
#   bash install.sh --yes      don't ask anything (also BDC_INSTALL_YES=1); for
#                              scripts and AI agents
#   BDC_INSTALL_SEARCH=1 or 0  answer the Event Search question up front
#
# Detects the OS, installs Python 3.10+ and FFmpeg if missing (Homebrew on
# macOS; apt, dnf, pacman or zypper on Linux), creates .venv, installs bdc with
# transcription and the desktop app (plus CUDA libraries on Linux with an
# NVIDIA GPU), puts bdc on your PATH and adds a "Betterdashcams" app launcher.
# Safe to run again after updating the code.
# Works with the bash 3.2 that ships with macOS.

set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
BIN_DIR="$HOME/.local/bin"
ASSUME_YES=0
[ "${1:-}" = "--yes" ] || [ "${1:-}" = "-y" ] && ASSUME_YES=1
[ "${BDC_INSTALL_YES:-}" = 1 ] && ASSUME_YES=1
[ "$ASSUME_YES" = 1 ] && export BDC_INSTALL_YES=1  # passed on to install.bat

say()  { printf '%s\n' "$*"; }
step() { printf '\n\033[1m[%s] %s\033[0m\n' "$1" "$2"; }
warn() { printf '\033[33m  ! %s\033[0m\n' "$*"; }
fail() {
    printf '\n\033[31m  Install FAILED: %s\033[0m\n' "$*"
    say "  Scroll up to read the error, or copy this window's text and send it over."
    exit 1
}

confirm() {  # confirm "question"  -> 0 for yes
    [ "$ASSUME_YES" = 1 ] && return 0
    [ -t 0 ] || return 0
    printf '  %s [Y/n] ' "$1"
    read -r ans || ans=""
    case "$ans" in [nN]*) return 1 ;; *) return 0 ;; esac
}

SUDO=""
if [ "$(id -u)" != 0 ]; then
    if command -v sudo >/dev/null 2>&1; then SUDO="sudo"; fi
fi

# --------------------------------------------------------------- detect OS
case "$(uname -s)" in
    Darwin) OS=mac ;;
    Linux)  OS=linux ;;
    MINGW*|MSYS*|CYGWIN*)
        say "This is Windows. Running install.bat instead..."
        exec cmd.exe //c "$(cygpath -w "$ROOT/install.bat" 2>/dev/null || echo install.bat)"
        ;;
    *) fail "unsupported system: $(uname -s). Use macOS, Linux or Windows." ;;
esac

PKG=""
if [ "$OS" = mac ]; then
    OS_NAME="macOS $(sw_vers -productVersion 2>/dev/null) ($(uname -m))"
else
    OS_NAME="Linux"
    [ -r /etc/os-release ] && OS_NAME="$(. /etc/os-release; echo "${PRETTY_NAME:-Linux}")"
    for p in apt-get dnf pacman zypper; do
        if command -v "$p" >/dev/null 2>&1; then PKG="$p"; break; fi
    done
fi

say ""
say "  ===  betterdashcams installer  ==="
say ""
say "  System:  $OS_NAME"
say "  Folder:  $ROOT"
say ""
say "  This will:"
say "    1. Install Python 3.10+ and FFmpeg if they are missing"
say "    2. Create a private Python environment in .venv"
say "    3. Install bdc with transcription and the desktop app"
say "    4. Put bdc on your PATH and add a \"Betterdashcams\" app launcher"
say ""

# --------------------------------------------------------------- system packages
brew_bin() {
    command -v brew 2>/dev/null && return 0
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        [ -x "$b" ] && { echo "$b"; return 0; }
    done
    return 1
}

ensure_brew() {
    BREW="$(brew_bin)" && return 0
    say "  Homebrew (the macOS package manager) is needed to install Python/FFmpeg."
    confirm "Install Homebrew now? It will ask for your Mac password." \
        || fail "Homebrew is required. See https://brew.sh"
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" \
        || fail "Homebrew install did not finish"
    BREW="$(brew_bin)" || fail "Homebrew installed but 'brew' was not found. Open a new terminal and run this again."
}

pkg_install() {  # pkg_install <packages...>   (Linux)
    case "$PKG" in
        apt-get) $SUDO apt-get update -qq && $SUDO apt-get install -y "$@" ;;
        dnf)     $SUDO dnf install -y "$@" ;;
        pacman)  $SUDO pacman -S --needed --noconfirm "$@" ;;
        zypper)  $SUDO zypper --non-interactive install "$@" ;;
        *) return 1 ;;
    esac
}

find_python() {
    PY=""
    for c in python3.12 python3.13 python3.11 python3.10 python3 python; do
        if command -v "$c" >/dev/null 2>&1 &&
           "$c" -c 'import sys, venv, ensurepip; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
            PY="$(command -v "$c")"
            return 0
        fi
    done
    # Homebrew's python may not be on PATH yet in this shell.
    if [ "$OS" = mac ]; then
        for c in /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12; do
            [ -x "$c" ] && { PY="$c"; return 0; }
        done
    fi
    return 1
}

step 1/4 "Python and FFmpeg"
need_py=0; need_ff=0
find_python || need_py=1
command -v ffmpeg >/dev/null 2>&1 || need_ff=1

if [ $need_py = 1 ] || [ $need_ff = 1 ]; then
    if [ "$OS" = mac ]; then
        ensure_brew
        pkgs=""
        [ $need_py = 1 ] && pkgs="$pkgs python@3.12"
        [ $need_ff = 1 ] && pkgs="$pkgs ffmpeg"
        say "  Installing with Homebrew:$pkgs"
        # shellcheck disable=SC2086
        "$BREW" install $pkgs || fail "brew could not install:$pkgs"
        eval "$("$BREW" shellenv)"
    else
        [ -n "$PKG" ] || fail "no supported package manager found. Install Python 3.10+ (with venv) and FFmpeg yourself, then run this again."
        pkgs=""
        case "$PKG" in
            apt-get) [ $need_py = 1 ] && pkgs="$pkgs python3 python3-venv python3-pip"
                     [ $need_ff = 1 ] && pkgs="$pkgs ffmpeg" ;;
            dnf)     [ $need_py = 1 ] && pkgs="$pkgs python3 python3-pip"
                     [ $need_ff = 1 ] && pkgs="$pkgs ffmpeg-free" ;;
            pacman)  [ $need_py = 1 ] && pkgs="$pkgs python python-pip"
                     [ $need_ff = 1 ] && pkgs="$pkgs ffmpeg" ;;
            zypper)  [ $need_py = 1 ] && pkgs="$pkgs python3 python3-pip"
                     [ $need_ff = 1 ] && pkgs="$pkgs ffmpeg" ;;
        esac
        say "  Installing with $PKG:$pkgs"
        confirm "OK to install these (needs sudo)?" || fail "Python 3.10+ and FFmpeg are required."
        # shellcheck disable=SC2086
        pkg_install $pkgs || fail "$PKG could not install:$pkgs"
        # Debian/Ubuntu split venv per Python version (python3.12-venv etc).
        if [ "$PKG" = apt-get ] && ! find_python && command -v python3 >/dev/null 2>&1; then
            v="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
            pkg_install "python$v-venv" || true
        fi
    fi
    hash -r
    find_python || fail "Python 3.10 or newer (with the venv module) was not found. Your system's Python may be too old; install Python 3.12 and run this again."
    command -v ffmpeg >/dev/null 2>&1 || warn "FFmpeg still not on PATH. bdc needs it; install it and open a new terminal."
fi
say "  Python: $("$PY" -c 'import sys; print(sys.version.split()[0])')  ($PY)"
command -v ffmpeg >/dev/null 2>&1 && say "  FFmpeg: $(command -v ffmpeg)"

# Qt (desktop app) needs a few X11/OpenGL libraries that minimal Linux installs lack.
if [ "$OS" = linux ]; then
    qt=""
    case "$PKG" in
        apt-get) for p in libxcb-cursor0 libgl1 libegl1 libxkbcommon-x11-0; do
                     dpkg -s "$p" >/dev/null 2>&1 || qt="$qt $p"; done ;;
        dnf)     rpm -q xcb-util-cursor >/dev/null 2>&1 || qt=" xcb-util-cursor" ;;
        pacman)  pacman -Q xcb-util-cursor >/dev/null 2>&1 || qt=" xcb-util-cursor" ;;
    esac
    if [ -n "$qt" ]; then
        say "  The desktop app needs:$qt"
        # shellcheck disable=SC2086
        if confirm "Install them (needs sudo)?"; then
            pkg_install $qt || warn "could not install$qt; 'bdc gui' may not start, the command line still works."
        fi
    fi
fi

# --------------------------------------------------------------- disk space
free_gb() {  # free GB on the filesystem holding $1 (walks up to an existing dir)
    d="$1"
    while [ ! -d "$d" ]; do d="$(dirname "$d")"; done
    df -Pk "$d" 2>/dev/null | awk 'NR==2 { printf "%d", $4 / 1048576 }'
}
NEED_GB=4   # packages + download cache + Whisper model
if [ "$OS" = linux ] && command -v nvidia-smi >/dev/null 2>&1; then NEED_GB=6; fi  # + CUDA libs
for where in "$ROOT" "$HOME"; do
    gb="$(free_gb "$where")"
    if [ -n "$gb" ] && [ "$gb" -lt "$NEED_GB" ]; then
        warn "Only ${gb} GB free on the disk with $where; the install needs about ${NEED_GB} GB."
        warn "Running out of space part-way leaves a broken install. Free up space first."
        confirm "Continue anyway?" || fail "not enough free disk space (need about ${NEED_GB} GB)."
        break
    fi
done

# --------------------------------------------------------------- venv + package
step 2/4 "Python environment (.venv)"
# Recovery from failed or interrupted runs: MARKER is created before installing
# into .venv and removed only after the install checks out. If a run dies for
# any reason (error, out of disk, Ctrl+C, closed window, power loss), the next
# run finds the marker and rebuilds .venv from scratch. Downloads are cached,
# so the rebuild is quick.
MARKER="$VENV/.install-incomplete"
venv_ok() {  # the venv runs, is new enough, has a working pip, and the last install finished
    [ ! -e "$MARKER" ] &&
    [ -x "$VENV/bin/python" ] &&
    "$VENV/bin/python" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1 &&
    "$VENV/bin/python" -m pip --version >/dev/null 2>&1
}
if venv_ok; then
    say "  Reusing existing .venv"
else
    [ -e "$VENV" ] && say "  The last install did not finish (or .venv is broken); cleaning it up and starting fresh."
    rm -rf "$VENV" || fail "could not remove the old .venv; delete $VENV by hand and run this again."
    "$PY" -m venv "$VENV" || fail "could not create .venv (out of disk space?)"
    venv_ok || fail "the new .venv has no working pip (out of disk space?)"
fi
VPY="$VENV/bin/python"
: > "$MARKER" || fail "could not write to $VENV (out of disk space?)"
"$VPY" -m pip install --upgrade pip --quiet || fail "could not update pip"
# uv installs packages several times faster than pip (parallel downloads and
# installs). It comes from PyPI like everything else. If it can't be had, or it
# fails later, the install carries on with plain pip.
HAVE_UV=0
if "$VPY" -m pip install --upgrade uv --quiet --disable-pip-version-check; then
    HAVE_UV=1
else
    warn "could not get uv; installing with pip instead (slower)."
fi

step 3/4 "Installing bdc"
EXTRAS="transcribe,gui"
GPU=0
if [ "$OS" = linux ] && command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
    say "  NVIDIA GPU detected: $(nvidia-smi --query-gpu=name --format=csv,noheader | head -1)"
    say "  Also installing CUDA 12 / cuDNN 9 libraries for GPU transcription (about 1 GB)."
    EXTRAS="$EXTRAS,gpu"; GPU=1
elif [ "$OS" = mac ]; then
    say "  Transcription runs on the CPU on Macs (Whisper's CUDA backend is NVIDIA-only)."
else
    say "  No NVIDIA GPU found. Transcription will run on the CPU."
fi
installed=0
if [ $HAVE_UV = 1 ]; then
    say "  Installing with uv (parallel downloads)..."
    if "$VPY" -m uv pip install --python "$VPY" -e "${ROOT}[${EXTRAS}]"; then
        installed=1
    else
        warn "uv could not finish the install. Trying again with pip (slower)..."
    fi
fi
if [ $installed = 0 ]; then
    "$VPY" -m pip install -e "${ROOT}[${EXTRAS}]" || fail "pip could not install bdc (see the error above). If it says 'No space left on device', free up space and run this again."
fi

# --------------------------------------------------------------- PATH + launcher
step 4/4 "Adding bdc to your PATH and creating the app launcher"
mkdir -p "$BIN_DIR" || fail "could not create $BIN_DIR"
ln -sf "$VENV/bin/bdc" "$BIN_DIR/bdc"
ln -sf "$VENV/bin/bdc-gui" "$BIN_DIR/bdc-gui"
say "  Linked bdc and bdc-gui into $BIN_DIR"

case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *)
        line='export PATH="$HOME/.local/bin:$PATH"  # added by betterdashcams install.sh'
        if [ "$OS" = mac ]; then
            rcs="$HOME/.zshrc"                                   # default shell on macOS
            [ -f "$HOME/.bash_profile" ] && rcs="$rcs $HOME/.bash_profile"
        else
            rcs="$HOME/.profile"                                 # login shells, desktop sessions
            [ -f "$HOME/.bashrc" ] && rcs="$rcs $HOME/.bashrc"
            [ -f "$HOME/.zshrc" ] && rcs="$rcs $HOME/.zshrc"
        fi
        for rc in $rcs; do
            grep -qs 'betterdashcams install.sh' "$rc" || printf '\n%s\n' "$line" >> "$rc"
        done
        say "  Added ~/.local/bin to your PATH (takes effect in new terminals)."
        ;;
esac

if [ "$OS" = mac ]; then
    APP="$HOME/Applications/Betterdashcams.app"
    mkdir -p "$APP/Contents/MacOS"
    cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Betterdashcams</string>
  <key>CFBundleIdentifier</key><string>com.betterdashcams.launcher</string>
  <key>CFBundleExecutable</key><string>Betterdashcams</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>0.1</string>
</dict></plist>
PLIST
    cat > "$APP/Contents/MacOS/Betterdashcams" <<LAUNCH
#!/bin/bash
# Finder starts apps with a bare PATH; add Homebrew so ffmpeg is found.
export PATH="/opt/homebrew/bin:/usr/local/bin:\$PATH"
exec "$VENV/bin/bdc-gui" "\$@"
LAUNCH
    chmod +x "$APP/Contents/MacOS/Betterdashcams"
    say "  Created $APP (find it in Launchpad / Spotlight as \"Betterdashcams\")"
else
    APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    mkdir -p "$APPS"
    cat > "$APPS/betterdashcams.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Betterdashcams
Comment=Dashcam footage tools
Exec="$VENV/bin/bdc-gui"
Icon=camera-video
Terminal=false
Categories=AudioVideo;Video;
DESKTOP
    say "  Added \"Betterdashcams\" to your applications menu"
    DESK="$(command -v xdg-user-dir >/dev/null 2>&1 && xdg-user-dir DESKTOP || echo "$HOME/Desktop")"
    if [ -d "$DESK" ] && [ "$DESK" != "$HOME" ]; then
        cp "$APPS/betterdashcams.desktop" "$DESK/" && chmod +x "$DESK/betterdashcams.desktop"
        command -v gio >/dev/null 2>&1 && gio set "$DESK/betterdashcams.desktop" metadata::trusted true 2>/dev/null || true
        say "  Put a shortcut on your desktop"
    fi
fi

# --------------------------------------------------------------- check
say ""
say "  Checking the install..."
"$VENV/bin/bdc" --version || fail "bdc did not start"
rm -f "$MARKER"
if [ $GPU = 1 ]; then
    say "  Testing GPU transcription (downloads the 75 MB \"tiny\" model once)..."
    "$VPY" -c "import sys, betterdashcams.transcribe.engine as e; sys.exit(e.gpu_selftest())" || true
fi

# --------------------------------------------------------------- event search (optional)
# Natural-language event search needs PyTorch + transformers (1-4 GB) and about
# 6 GB of models on first use, so ask. search-setup picks the right PyTorch
# build (Apple GPU on Macs, CUDA with NVIDIA, CPU-only otherwise).
say ""
say "  Optional: natural-language Event Search (\"a cyclist at night\", \"red light\")."
say "  Needs 1-4 GB more for PyTorch now, plus about 6 GB of models on first use."
say "  You can also install it later from the Event Search page in the app."
if [ "${BDC_INSTALL_SEARCH:-}" = 0 ]; then
    say "  Skipped (BDC_INSTALL_SEARCH=0)."
elif [ "${BDC_INSTALL_SEARCH:-}" = 1 ] || confirm "Install Event Search now?"; then
    "$VPY" -m betterdashcams search-setup || warn "Event Search did not install; the rest works. Try again from the app."
fi

if [ "$OS" = mac ]; then CARD="/Volumes/Untitled"; else CARD="/media/${USER:-$(id -un)}/SDCARD"; fi
say ""
say "  ===  Done  ==="
say ""
say "  Open \"Betterdashcams\" from your apps to use the desktop app, or in a NEW terminal:"
say ""
say "     bdc gui"
say "     bdc trips $CARD"
say "     bdc combine $CARD -o ~/Videos/dashcam"
say "     bdc transcribe $CARD -o ~/Videos/dashcam/transcripts"
say "     bdc index $CARD    then    bdc search \"a cyclist at night\""
say ""
say "  ($CARD is where your SD card is mounted.) The first transcription downloads"
say "  the Whisper model (a few hundred MB). Updates: the app checks GitHub main by itself (Updates page), or run: bdc update"
