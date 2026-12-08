"""Stop a `bdc` job when the app that started it is gone.

The desktop app runs slow work as `bdc …` subprocesses. If the app is quit
normally it cancels them (gui/jobs.py kill_tree), but if it crashes or is
force-quit nothing would stop them: an index or combine job, and the ffmpeg
it started, would keep running unseen. The app passes its process id in
BDC_PARENT_PID; a daemon thread checks it every couple of seconds and ends
this process and its children once the app has exited. Work finished so far
is kept (every feature writes its outputs atomically), so the next run
resumes.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time


def parent_alive(pid: int, original_ppid: int | None = None) -> bool:
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.windll.kernel32
        SYNCHRONIZE = 0x00100000
        h = k32.OpenProcess(SYNCHRONIZE, False, pid)
        if not h:
            return False
        try:
            return k32.WaitForSingleObject(h, 0) != 0  # 0 = signalled = exited
        finally:
            k32.CloseHandle(h)
    # POSIX: an orphan is re-parented (to init or a subreaper).
    if original_ppid is not None and os.getppid() != original_ppid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _stop_self() -> None:
    sys.stderr.write("The app that started this job has exited; stopping.\n")
    sys.stderr.flush()
    if sys.platform == "win32":
        try:  # this process and its ffmpeg children
            subprocess.run(["taskkill", "/PID", str(os.getpid()), "/T", "/F"], capture_output=True,
                           timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        import signal
        try:
            if os.getpgrp() == os.getpid():  # we lead our group: take ffmpeg with us
                os.killpg(os.getpgrp(), signal.SIGKILL)
        except OSError:
            pass
    os._exit(143)


def watch_parent(pid: int | None = None, interval: float = 2.0) -> threading.Thread | None:
    """Start watching (default: the pid in BDC_PARENT_PID). Returns the thread or None."""
    if pid is None:
        try:
            pid = int(os.environ.get("BDC_PARENT_PID") or 0)
        except ValueError:
            return None
    if not pid:
        return None
    ppid = os.getppid() if os.getppid() == pid else None

    def loop():
        while True:
            time.sleep(interval)
            if not parent_alive(pid, ppid):
                _stop_self()

    t = threading.Thread(target=loop, name="parent-watch", daemon=True)
    t.start()
    return t
