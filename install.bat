@echo off
setlocal EnableExtensions
title betterdashcams installer

rem install.bat --yes (or BDC_INSTALL_YES=1): no pauses or questions, for scripts
rem and AI agents. BDC_INSTALL_SEARCH=1 or 0 answers the Event Search question.
if /i "%~1"=="--yes" set "BDC_INSTALL_YES=1"
if /i "%~1"=="-y" set "BDC_INSTALL_YES=1"

rem Run the real installer in a child cmd so this window always stays open
rem afterwards, even if something inside crashes or exits unexpectedly.
if "%~1"=="--inner" goto :main
cmd /d /c ""%~f0" --inner"
set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" goto :outer_ok
echo  ============================================================
echo   Install FAILED ^(exit code %RC%^). Scroll up to read the error,
echo   or copy this window's text and send it over.
echo  ============================================================
goto :outer_end
:outer_ok
echo  Install finished.
:outer_end
echo.
if "%BDC_INSTALL_YES%"=="1" exit /b %RC%
echo  Press any key to close this window.
pause >nul
exit /b %RC%

:main
cd /d "%~dp0"
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"
set "VENV=%ROOT%\.venv"

echo.
echo  ===  betterdashcams installer  ===
echo.
echo  This will:
echo    1. Install Python 3.12 and FFmpeg with winget if they are missing
echo    2. Create a private Python environment in "%VENV%"
echo    3. Install bdc with transcription and the desktop app, plus GPU support
echo       if an NVIDIA card is found
echo    4. Add bdc to your PATH and put a "Betterdashcams" shortcut on the desktop
echo.
if not "%BDC_INSTALL_YES%"=="1" pause

where winget >nul 2>nul
set "HAVE_WINGET=1"
if errorlevel 1 set "HAVE_WINGET="

rem ---------------------------------------------------------------- Python
call :find_python
if defined PY goto :have_python
if not defined HAVE_WINGET goto :no_winget_python
echo [1/4] Python 3.10+ not found. Installing Python 3.12 with winget...
winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
call :refresh_path
call :find_python
if defined PY goto :have_python
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe""
if defined PY goto :have_python
echo.
echo  Python was installed but could not be found yet. Close this window and
echo  run install.bat again.
goto :fail

:no_winget_python
echo  Python 3.10 or newer is required and winget is not available.
echo  Install Python 3.12 from https://www.python.org/downloads/windows/
echo  ^(tick "Add python.exe to PATH"^), then run install.bat again.
goto :fail

:have_python
rem Rule for this file: never put a python -c "..." or a path inside a
rem for/if ( ... ) block. cmd.exe can end the block at a ")" in the code or path.
echo [1/4] Using Python:
%PY% -c "import sys; print('       ' + sys.version.split()[0] + '  ' + sys.executable)"

rem ---------------------------------------------------------------- FFmpeg
where ffmpeg >nul 2>nul
if not errorlevel 1 goto :have_ffmpeg
if not defined HAVE_WINGET goto :no_winget_ffmpeg
echo [2/4] FFmpeg not found. Installing FFmpeg with winget...
winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
call :refresh_path
where ffmpeg >nul 2>nul
if not errorlevel 1 goto :have_ffmpeg
echo  FFmpeg was installed but is not on PATH yet. It will work after you open
echo  a new terminal. Continuing...
goto :ffmpeg_done

:no_winget_ffmpeg
echo  FFmpeg was not found and winget is not available.
echo  Download it from https://www.gyan.dev/ffmpeg/builds/ and add its bin folder
echo  to PATH. Continuing with the Python part...
goto :ffmpeg_done

:have_ffmpeg
echo [2/4] FFmpeg found.
:ffmpeg_done

rem ---------------------------------------------------------------- venv + package
rem (no parenthesised blocks around paths: the folder name may contain parentheses)
rem Free space check: about 4 GB, 6 GB with the CUDA libraries (packages plus
rem the download cache).
set "NEED_GB=4"
where nvidia-smi >nul 2>nul
if not errorlevel 1 set "NEED_GB=6"
set "FREE_GB="
for /f %%G in ('powershell -NoProfile -Command "[math]::Floor((Get-Item -LiteralPath $env:ROOT).PSDrive.Free / 1GB)"') do set "FREE_GB=%%G"
if not defined FREE_GB goto :space_ok
if %FREE_GB% GEQ %NEED_GB% goto :space_ok
echo.
echo  WARNING: only %FREE_GB% GB free on this drive; the install needs about %NEED_GB% GB.
echo  Running out of space part-way leaves a broken install. Free up space first,
echo  or press any key to try anyway.
if not "%BDC_INSTALL_YES%"=="1" pause >nul
:space_ok

rem Recovery from failed or interrupted runs: MARKER is created before installing
rem into .venv and deleted only after the install checks out. If a run dies for
rem any reason (error, full disk, Ctrl+C, closed window, power loss), the next run
rem finds it and rebuilds .venv from scratch. Downloads are cached, so it is quick.
set "MARKER=%VENV%\.install-incomplete"
if not exist "%VENV%\" goto :make_venv
if exist "%MARKER%" goto :broken_venv
if not exist "%VENV%\Scripts\python.exe" goto :broken_venv
"%VENV%\Scripts\python.exe" -m pip --version >nul 2>nul
if errorlevel 1 goto :broken_venv
echo [3/4] Reusing existing environment in .venv
goto :venv_done
:broken_venv
echo [3/4] The last install did not finish ^(or .venv is broken^). Cleaning up and starting fresh.
rmdir /s /q "%VENV%"
if exist "%VENV%" echo  Could not delete the old .venv folder. Delete it by hand and run install.bat again.
if exist "%VENV%" goto :fail
:make_venv
echo [3/4] Creating environment in .venv
%PY% -m venv "%VENV%"
if errorlevel 1 goto :fail
"%VENV%\Scripts\python.exe" -m pip --version >nul 2>nul
if errorlevel 1 echo  The new .venv has no working pip. Is the disk full?
if errorlevel 1 goto :fail
:venv_done
set "VPY=%VENV%\Scripts\python.exe"
type nul > "%MARKER%"
if errorlevel 1 echo  Could not write to .venv. Is the disk full?
if errorlevel 1 goto :fail
"%VPY%" -m pip install --upgrade pip
if errorlevel 1 goto :fail
rem uv installs packages several times faster than pip (parallel downloads and
rem installs). It comes from PyPI like everything else. If it can't be had, or
rem it fails later, the install carries on with plain pip.
set "HAVE_UV="
"%VPY%" -m pip install --upgrade uv --quiet --disable-pip-version-check
if not errorlevel 1 set "HAVE_UV=1"
if not defined HAVE_UV echo        Could not get uv; installing with pip instead ^(slower^).

set "EXTRAS=transcribe,gui"
where nvidia-smi >nul 2>nul
if errorlevel 1 goto :no_gpu
echo        NVIDIA GPU detected:
nvidia-smi --query-gpu=name,driver_version --format=csv,noheader
echo        Installing CUDA 12 / cuDNN 9 libraries for GPU transcription ^(about 1 GB^).
set "EXTRAS=transcribe,gui,gpu"
goto :pip_install
:no_gpu
echo        No NVIDIA GPU found. Transcription will run on the CPU.
:pip_install
if not defined HAVE_UV goto :plain_pip
echo        Installing with uv ^(parallel downloads^)...
"%VPY%" -m uv pip install --python "%VPY%" -e "%ROOT%[%EXTRAS%]"
if not errorlevel 1 goto :installed
echo.
echo  uv could not finish the install. Trying again with pip ^(slower^)...
:plain_pip
"%VPY%" -m pip install -e "%ROOT%[%EXTRAS%]"
if errorlevel 1 goto :fail
:installed

rem ---------------------------------------------------------------- PATH
echo [4/4] Adding bdc to your user PATH
rem Puts this copy's .venv\Scripts first on the user PATH and removes entries
rem left by older copies of betterdashcams (another folder with a bdc.exe in
rem its .venv\Scripts, or one that has since been deleted), so "bdc" always
rem runs the copy installed last. Reads/writes the raw registry value so
rem %%VARIABLE%% entries in your PATH are kept as they are.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$new = Join-Path $env:VENV 'Scripts'; $key = Get-Item 'HKCU:\Environment';" ^
  "$raw = [string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames');" ^
  "$keep = @(); $removed = @();" ^
  "foreach ($e in ($raw -split ';')) { if (-not $e) { continue };" ^
  "  $x = [Environment]::ExpandEnvironmentVariables($e).TrimEnd('\');" ^
  "  $old = $x -like '*\.venv\Scripts' -and ((Test-Path (Join-Path $x 'bdc.exe')) -or ((-not (Test-Path $x)) -and $x -like '*betterdashcams*'));" ^
  "  if ($x -ieq $new) { continue } elseif ($old) { $removed += $x } else { $keep += $e } };" ^
  "Set-ItemProperty -Path 'HKCU:\Environment' -Name Path -Type ExpandString -Value ((@($new) + $keep) -join ';');" ^
  "[Environment]::SetEnvironmentVariable('BDC_PATH_REFRESH', '1', 'User'); [Environment]::SetEnvironmentVariable('BDC_PATH_REFRESH', $null, 'User');" ^
  "foreach ($r in $removed) { '       Removed old copy from PATH: ' + $r }; '       bdc now runs from ' + $new"

rem Double-clickable terminal with bdc ready to go.
set "TERM_BAT=%ROOT%\bdc-terminal.bat"
> "%TERM_BAT%" echo @echo off
>>"%TERM_BAT%" echo set "PATH=%VENV%\Scripts;%%LOCALAPPDATA%%\Microsoft\WinGet\Links;%%PATH%%"
>>"%TERM_BAT%" echo cd /d "%%USERPROFILE%%"
>>"%TERM_BAT%" echo bdc --help
>>"%TERM_BAT%" echo cmd /k

rem Desktop + Start menu shortcuts to the GUI (bdc-gui.exe opens without a console).
echo        Creating "Betterdashcams" shortcuts on the desktop and in the Start menu
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$t = $env:VENV + '\Scripts\bdc-gui.exe'; $ws = New-Object -ComObject WScript.Shell;" ^
  "foreach ($d in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {" ^
  "  $s = $ws.CreateShortcut((Join-Path $d 'Betterdashcams.lnk')); $s.TargetPath = $t;" ^
  "  $s.WorkingDirectory = $env:USERPROFILE; $s.Description = 'Dashcam footage tools'; $s.Save() }"

echo.
echo  Checking the install...
"%VENV%\Scripts\bdc.exe" --version
if errorlevel 1 goto :fail
del "%MARKER%" >nul 2>nul
if not "%EXTRAS%"=="transcribe,gui,gpu" goto :checked

rem ---------------------------------------------------------------- event search (optional)
rem Natural-language event search needs PyTorch + transformers (several GB), so ask.
rem search-setup picks the CUDA build of PyTorch when an NVIDIA card is found.
echo.
echo  Optional: natural-language Event Search ^("a cyclist at night", "red light"^).
echo  Needs about 3-4 GB more for PyTorch with CUDA now, plus about 6 GB of models
echo  that download the first time you use it. You can also install it later from
echo  the Event Search page in the app.
if "%BDC_INSTALL_SEARCH%"=="0" goto :search_done
if "%BDC_INSTALL_SEARCH%"=="1" goto :search_install
if "%BDC_INSTALL_YES%"=="1" goto :search_install
choice /c YN /n /m "  Install Event Search now? [Y/N] "
if errorlevel 2 goto :search_done
:search_install
"%VPY%" -m betterdashcams search-setup
if errorlevel 1 echo  Event Search did not install. The rest of bdc works; try again from the app.
:search_done
echo  Testing GPU transcription ^(downloads the 75 MB "tiny" model once^)...
"%VPY%" -c "import sys, betterdashcams.transcribe.engine as e; sys.exit(e.gpu_selftest())"
:checked

echo.
echo  ===  Done  ===
echo.
echo  Double-click "Betterdashcams" on your desktop to open the app.
echo.
echo  Or open a NEW terminal ^(or double-click bdc-terminal.bat^) and try:
echo.
echo     bdc gui
echo     bdc trips E:\
echo     bdc combine E:\ -o "%%USERPROFILE%%\Videos\dashcam"
echo     bdc transcribe E:\ -o "%%USERPROFILE%%\Videos\dashcam\transcripts"
echo     bdc index E:\        then   bdc search "a cyclist at night"
echo.
echo  ^(E:\ is your SD card's drive letter.^) The first transcription downloads
echo  the Whisper model ^(a few hundred MB^). With an RTX card, try --model large-v3.
echo  Updates: the app checks GitHub main by itself - see its Updates page, or run: bdc update
exit /b 0

:fail
echo.
echo  Install did not finish. Scroll up for the error.
exit /b 1

rem ---------------------------------------------------------------- helpers
:find_python
set "PY="
call :try_python py -3.12
call :try_python py -3.11
call :try_python py -3.13
call :try_python py -3
call :try_python python
exit /b 0

:try_python
if defined PY exit /b 0
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 exit /b 0
set "PY=%*"
exit /b 0

:refresh_path
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('Path','Machine') + ';' + [Environment]::GetEnvironmentVariable('Path','User')"`) do set "PATH=%%P;%LOCALAPPDATA%\Microsoft\WinGet\Links"
exit /b 0
