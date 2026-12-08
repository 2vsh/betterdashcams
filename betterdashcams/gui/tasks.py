"""Run short in-process work (card scans, reading transcripts) off the UI thread.

Long or heavy work (ffmpeg, Whisper) goes through ``jobs.JobManager`` instead,
which runs it in a separate process.
"""

from __future__ import annotations

import traceback
from typing import Any, Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class _Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _Task(QRunnable):
    def __init__(self, fn: Callable[[], Any]):
        super().__init__()
        self.fn = fn
        self.signals = _Signals()

    def run(self) -> None:
        try:
            result = self.fn()
        except Exception as e:  # report to the UI instead of dying silently
            self.signals.failed.emit(f"{e}\n{traceback.format_exc()}")
        else:
            self.signals.done.emit(result)


_live: set[_Task] = set()


def run_bg(fn: Callable[[], Any], on_done: Callable[[Any], None],
           on_error: Callable[[str], None] | None = None,
           pool: QThreadPool | None = None) -> None:
    """Call ``fn()`` on a worker thread, then ``on_done(result)`` on the UI thread.
    ``pool``: a pool of the caller's own, so its quick work isn't stuck behind
    long tasks in the shared one."""
    task = _Task(fn)
    task.setAutoDelete(False)
    _live.add(task)

    def finish(cb, value):
        _live.discard(task)
        if cb:
            cb(value)

    task.signals.done.connect(lambda r: finish(on_done, r))
    task.signals.failed.connect(lambda msg: finish(on_error, msg))
    (pool or QThreadPool.globalInstance()).start(task)


def wait_for_workers(timeout_ms: int = 3000, pools=()) -> bool:
    """At quit: drop queued tasks and give running ones ``timeout_ms`` to end.

    Qt joins every pool thread when the app object goes away, so a worker stuck
    on a dead network share or an unplugged card (a stat or read that never
    returns) would otherwise keep the closed app alive in the background.
    ``pools``: pages' own pools, checked too. Returns False if some task is
    still running; the caller then exits hard.
    """
    import time
    deadline = time.monotonic() + timeout_ms / 1000
    ok = True
    for pool in (QThreadPool.globalInstance(), *pools):
        pool.clear()
        left = max(0, int((deadline - time.monotonic()) * 1000))
        ok = pool.waitForDone(left) and ok
    return ok
