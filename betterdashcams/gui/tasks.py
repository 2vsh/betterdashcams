"""Run in-process work off the UI thread.

* ``run_bg``: quick reads nobody needs to see (a second or two at most).
* ``JobManager.run_task`` (jobs.py): in-process reads that can take a while
  (card scan, GPS, library stats). They show in the Jobs dock with progress,
  time left and Cancel once they run longer than a moment, whatever page is open.
* ``JobManager.submit``: heavy work (ffmpeg, Whisper) as a ``bdc`` subprocess.
"""

from __future__ import annotations

import threading
import time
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


class TaskCancelled(Exception):
    """Raised inside a task's worker when the user cancelled it."""


class TaskHandle:
    """What a ``run_task`` worker gets: report progress, check for Cancel.

    ``progress`` is safe to call from the worker thread and as often as you
    like (it is throttled); it also raises TaskCancelled once the user has
    cancelled, so a loop that reports progress stops by itself."""

    def __init__(self, emit: Callable[[int, int, str], None],
                 publish: Callable[[Any], None] | None = None):
        self._emit = emit
        self._publish = publish
        self._cancel = threading.Event()
        self._last = 0.0
        # Optional: a callable giving seconds left, for tasks that know better
        # than "time so far / done" (the Map's GPS read: cached clips are free).
        self.eta: Callable[[], float | None] | None = None

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def cancel(self) -> None:
        self._cancel.set()

    def check(self) -> None:
        if self._cancel.is_set():
            raise TaskCancelled()

    def partial(self, value: Any) -> None:
        """Hand a partial result to the UI thread (run_task's ``on_partial``)."""
        self.check()
        if self._publish is not None:
            self._publish(value)

    def progress(self, done: int, total: int, message: str = "") -> None:
        self.check()
        now = time.monotonic()
        if now - self._last >= 0.1 or (total and done >= total):
            self._last = now
            self._emit(done, total, message)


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
