"""Background jobs: each one is a ``bdc ...`` subprocess, or an in-app task
(``run_task``: card scan, GPS reading, library stats) shown the same way.

Running the CLI in its own process keeps the window responsive, lets the user
cancel cleanly, and means every GUI action is also reproducible from the
terminal (the exact command is shown in the job log).

Progress protocol: any output line starting with ``[i/n]`` moves the job's
progress bar to i of n. New CLI features get a progress bar for free by
printing lines in that shape.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import (
    QObject, QProcess, QProcessEnvironment, Qt, QTimer, Signal,
)
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit, QPushButton,
    QSplitter, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from .. import runtime
from ..eta import Eta
from .tasks import TaskCancelled, TaskHandle, _live, _Task
from .widgets import install_copy

PROGRESS_RE = re.compile(r"^\s*\[(\d+)/(\d+)\]")

QUEUED, RUNNING, DONE, FAILED, CANCELLED = "queued", "running", "done", "failed", "cancelled"

# Memory bounds: a long ffmpeg or Whisper job can print a line every fraction of
# a second for hours, and the app may stay open for days (auto-import, update
# checks), so neither a job's log nor the list of finished jobs may grow forever.
LOG_MAX_LINES = 20000  # same as the log view's block limit
KEEP_FINISHED = 100  # older finished jobs are dropped from the Jobs panel


def fmt_secs(sec: float | None) -> str:
    if sec is None:
        return ""
    sec = int(sec)
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def kill_tree(pid: int) -> bool:
    """Kill process ``pid`` and everything it started (ffmpeg, ffprobe).

    QProcess.kill() only ends ``bdc`` itself; its ffmpeg would keep running
    and writing. Returns False if the tree could not be killed, so the caller
    can fall back to killing just the one process.
    """
    if not pid:
        return False
    if sys.platform == "win32":
        try:  # runs on the UI thread: never wait long for taskkill
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            return False
        return r.returncode == 0
    import os
    import signal
    try:
        # bdc makes itself a process group leader when BDC_OWN_PROCESS_GROUP is set.
        if os.getpgid(pid) != pid:
            return False
        os.killpg(pid, signal.SIGKILL)
        return True
    except OSError:
        return False




@dataclass
class Job:
    id: int
    title: str
    args: list[str]
    state: str = QUEUED
    done: int = 0
    total: int = 0
    exit_code: int | None = None
    started: float | None = None
    finished: float | None = None
    last_line: str = ""
    log: list[str] = field(default_factory=list)
    on_finish: object = None  # callable(job) run on the UI thread when it ends
    process: QProcess | None = None
    handle: TaskHandle | None = None  # set for in-app tasks (run_task)
    key: str | None = None
    abandon: object = None  # in-app tasks: end it now (Cancel), ignore what the worker returns
    on_progress: object = None  # in-app tasks: callable(done, total, msg) on the UI thread
    on_partial: object = None  # in-app tasks: callable(value) on the UI thread
    # Time left: ``estimator`` if the work prices its own items (the Map's GPS
    # read: cached vs to-read clips), else a recent-rate estimate of done/total.
    estimator: Eta | None = None
    counter: Eta = field(default_factory=Eta, repr=False)

    @property
    def in_app(self) -> bool:
        return self.handle is not None

    @property
    def command(self) -> str:
        if self.in_app:
            return f"(in-app task) {self.title}"
        # Quote for the shell the user would paste it into (cmd.exe on Windows).
        if sys.platform == "win32":
            return "bdc " + subprocess.list2cmdline(self.args)
        return "bdc " + " ".join(shlex.quote(a) for a in self.args)

    @property
    def elapsed(self) -> float | None:
        if self.started is None:
            return None
        return (self.finished or time.monotonic()) - self.started

    @property
    def eta(self) -> float | None:
        if self.state != RUNNING or not self.total or not self.done:
            return None
        return (self.estimator or self.counter).seconds_left()

    def set_progress(self, done: int, total: int) -> None:
        self.done, self.total = done, total
        self.counter.observe(done, total)


def _append_log(job: Job, line: str) -> None:
    job.log.append(line)
    if len(job.log) > LOG_MAX_LINES:
        # Keep the command line, drop the oldest output in one go (not per line).
        cut = len(job.log) - LOG_MAX_LINES + LOG_MAX_LINES // 10
        job.log[1:cut + 1] = [f"… {cut:,} older lines dropped …"]


class JobManager(QObject):
    """Queue of ``bdc`` subprocesses. Runs ``max_parallel`` at a time (default 1,
    since ffmpeg and Whisper already use every core)."""

    changed = Signal(object)  # Job
    output = Signal(object, str)  # Job, line
    finished = Signal(object)  # Job
    pruned = Signal()  # old finished jobs were dropped from ``jobs``
    _task_progress = Signal(object, int, int, str)  # from worker threads to the UI thread
    _task_partial = Signal(object, object)  # Job, partial result

    def __init__(self, parent=None, max_parallel: int = 1, program: list[str] | None = None):
        super().__init__(parent)
        self.jobs: list[Job] = []
        self.max_parallel = max_parallel
        # How to launch the CLI. Same interpreter as the GUI, so the same install.
        self.program = program or runtime.cli_command()
        self._next_id = 1
        self._tasks: list[Job] = []  # in-app tasks still running (shown or not yet)
        self._task_progress.connect(self._on_task_progress)
        self._task_partial.connect(self._on_task_partial)

    # ------------------------------------------------------------------ API
    def submit(self, title: str, args: list[str], on_finish=None) -> Job:
        job = Job(self._next_id, title, list(args), on_finish=on_finish)
        self._next_id += 1
        job.log.append(f"$ {job.command}")
        self.jobs.append(job)
        self.changed.emit(job)
        self._pump()
        return job

    def run_task(self, title: str, fn, on_done=None, on_error=None, *, key: str | None = None,
                 on_progress=None, on_cancel=None, on_partial=None,
                 quiet_for: float = 1.5) -> Job:
        """Run ``fn(handle)`` on a worker thread as an in-app job.

        It joins the Jobs dock (progress, time left, Cancel) only if it is still
        running after ``quiet_for`` seconds, so quick reads stay quiet. ``key``:
        at most one task per key; a new one cancels the old (no duplicate reads).
        Callbacks run on the UI thread: ``on_done(result)``, ``on_error(msg)``,
        ``on_progress(done, total, msg)``, ``on_cancel()``, ``on_partial(value)``
        for each ``handle.partial(value)`` (draw results as they come in).
        """
        if key is not None:
            for old in [t for t in self._tasks if t.key == key]:
                self.cancel(old)
        job = Job(0, title, [], key=key)
        job.handle = TaskHandle(lambda d, t, m: self._task_progress.emit(job, d, t, m),
                                lambda v: self._task_partial.emit(job, v))
        job.on_partial = on_partial
        job.state = RUNNING
        job.started = time.monotonic()
        job.on_progress = on_progress
        self._tasks.append(job)

        def work():
            try:
                return ("ok", fn(job.handle))
            except TaskCancelled:
                return ("cancelled", None)

        def finish(kind, value):
            _live.discard(task)
            if job.state != RUNNING:
                return  # cancelled earlier: an abandoned read that came back late
            if job in self._tasks:
                self._tasks.remove(job)
            job.finished = time.monotonic()
            if kind == "ok" and job.handle.cancelled:
                kind = "cancelled"  # finished anyway, but the user said stop
            job.state = {"ok": DONE, "cancelled": CANCELLED}.get(kind, FAILED)
            if job.state == DONE and job.total:
                job.done = job.total
            if kind == "error":
                job.last_line = str(value).splitlines()[0] if value else "failed"
                job.log.append(str(value))
            job.log.append(f"{job.state} after {fmt_secs(job.elapsed)}")
            # Drop the page closures so a finished job keeps nothing alive.
            job.on_progress = job.on_partial = job.abandon = None
            if job.id:  # shown in the dock
                self.changed.emit(job)
                self.finished.emit(job)
                self._prune()
            cb = {DONE: on_done, FAILED: on_error}.get(job.state)
            if job.state == CANCELLED:
                if on_cancel:
                    on_cancel()
            elif cb:
                cb(value)

        task = _Task(work)
        task.setAutoDelete(False)
        _live.add(task)
        task.signals.done.connect(lambda r: finish(*r))
        task.signals.failed.connect(lambda msg: finish("error", msg))
        job.abandon = lambda: finish("cancelled", None)
        if quiet_for <= 0:
            self._show_task(job)
        else:
            QTimer.singleShot(int(quiet_for * 1000), lambda: self._show_task(job))
        # Its own daemon thread, not a pool slot: a read stuck on a dead card
        # (a stat that never returns) can be abandoned by Cancel without
        # starving other work, and doesn't keep the app alive at quit.
        threading.Thread(target=task.run, name=f"task:{title[:40]}", daemon=True).start()
        return job

    def _show_task(self, job: Job) -> None:
        if job.state != RUNNING or job.id:
            return
        job.id = self._next_id
        self._next_id += 1
        job.log.insert(0, f"{job.title} (runs inside the app)")
        self.jobs.append(job)
        self.changed.emit(job)

    def _on_task_progress(self, job: Job, done: int, total: int, msg: str) -> None:
        if job.state != RUNNING:
            return
        job.set_progress(done, total)
        if msg and msg != job.last_line:
            job.last_line = msg
            _append_log(job, msg)
            if job.id:
                self.output.emit(job, msg)
        if callable(job.on_progress):
            job.on_progress(done, total, msg)
        if job.id:
            self.changed.emit(job)

    def _on_task_partial(self, job: Job, value) -> None:
        if job.state == RUNNING and callable(job.on_partial):
            job.on_partial(value)

    def tasks(self, key: str | None = None) -> list[Job]:
        """In-app tasks still running (shown in the dock or not yet)."""
        return [t for t in self._tasks if key is None or t.key == key]

    def cancel(self, job: Job) -> None:
        if job.in_app:
            if job.state == RUNNING:
                # Ends now, even if the worker is stuck in a read that never
                # returns: the worker stops at its next progress() call, and
                # whatever it returns later is ignored.
                job.handle.cancel()
                job.abandon()
            return
        if job.state == QUEUED:
            job.state = CANCELLED
            self.changed.emit(job)
        elif job.state == RUNNING and job.process is not None:
            job.state = CANCELLED
            if not kill_tree(int(job.process.processId())):
                job.process.kill()

    def running(self) -> list[Job]:
        return [j for j in self.jobs if j.state == RUNNING]

    def active(self) -> list[Job]:
        return [j for j in self.jobs if j.state in (QUEUED, RUNNING)]

    # ------------------------------------------------------------ internals
    def _pump(self) -> None:
        # In-app tasks don't take a slot: a GPS read shouldn't wait for Whisper.
        while sum(1 for j in self.running() if not j.in_app) < self.max_parallel:
            nxt = next((j for j in self.jobs if j.state == QUEUED), None)
            if nxt is None:
                return
            self._start(nxt)

    def _start(self, job: Job) -> None:
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("BDC_OWN_PROCESS_GROUP", "1")
        env.insert("BDC_PARENT_PID", str(os.getpid()))
        proc.setProcessEnvironment(env)
        buf = bytearray()

        def read():
            buf.extend(bytes(proc.readAllStandardOutput()))
            # Treat \r as a line end too, so tools that redraw a line still show progress.
            while True:
                idx = min((i for i in (buf.find(b"\n"), buf.find(b"\r")) if i >= 0), default=-1)
                if idx < 0:
                    break
                line = buf[:idx].decode("utf-8", "replace")
                del buf[: idx + 1]
                if line.strip():
                    self._line(job, line)

        def done(code, _status=None):
            read()
            if buf.strip():
                self._line(job, buf.decode("utf-8", "replace"))
            job.exit_code = code
            job.finished = time.monotonic()
            if job.state != CANCELLED:
                job.state = DONE if code == 0 else FAILED
                if job.state == DONE and job.total:
                    job.done = job.total
            job.log.append(f"[exit {code}] {job.state} after {fmt_secs(job.elapsed)}")
            job.process = None
            proc.deleteLater()
            self.changed.emit(job)
            self.finished.emit(job)
            on_finish, job.on_finish = job.on_finish, None  # don't keep its page alive
            if callable(on_finish):
                on_finish(job)
            self._prune()
            self._pump()

        def error(err):
            if err == QProcess.FailedToStart:
                self._line(job, f"could not start: {proc.errorString()}")
                done(-1)

        proc.readyReadStandardOutput.connect(read)
        proc.finished.connect(done)
        proc.errorOccurred.connect(error)
        job.process = proc
        job.state = RUNNING
        job.started = time.monotonic()
        self.changed.emit(job)
        proc.start(self.program[0], self.program[1:] + job.args)

    def _prune(self) -> None:
        finished = [j for j in self.jobs if j.state not in (QUEUED, RUNNING)]
        if len(finished) <= KEEP_FINISHED:
            return
        drop = {id(j) for j in finished[:len(finished) - KEEP_FINISHED]}
        self.jobs = [j for j in self.jobs if id(j) not in drop]
        self.pruned.emit()

    def _line(self, job: Job, line: str) -> None:
        _append_log(job, line)
        job.last_line = line.strip()
        m = PROGRESS_RE.match(line)
        if m:
            job.set_progress(int(m[1]), int(m[2]))
        self.output.emit(job, line)
        self.changed.emit(job)


STATE_COLORS = {FAILED: "#c33", DONE: "#2a8a3a", RUNNING: "#1f6fd1"}


class JobsPanel(QWidget):
    """Table of every job plus the full log of the selected one."""

    COLS = ["#", "Job", "State", "Progress", "Elapsed", "ETA", "Latest output"]

    def __init__(self, manager: JobManager, parent=None):
        super().__init__(parent)
        self.manager = manager
        self.rows: dict[int, int] = {}

        self.table = QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.table.horizontalHeader()
        for i in range(len(self.COLS) - 1):
            hh.setSectionResizeMode(i, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(len(self.COLS) - 1, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self._show_selected)
        install_copy(self.table)

        self.log = QPlainTextEdit(readOnly=True)
        self.log.setFont(QFont("Menlo" if sys.platform == "darwin" else "Consolas", 9))
        self.log.setMaximumBlockCount(20000)

        self.cancel_btn = QPushButton("Cancel job")
        self.cancel_btn.clicked.connect(self._cancel)
        self.clear_btn = QPushButton("Clear finished")
        self.clear_btn.clicked.connect(self._clear)
        self.summary = QLabel()

        bar = QHBoxLayout()
        bar.addWidget(self.summary, 1)
        bar.addWidget(self.clear_btn)
        bar.addWidget(self.cancel_btn)

        split = QSplitter(Qt.Horizontal)
        split.addWidget(self.table)
        split.addWidget(self.log)
        split.setSizes([600, 500])
        # Two rows are enough when the window is short: the dock must not push
        # the window taller than a laptop screen (drag it taller when needed).
        for w in (self.table, self.log):
            w.setMinimumHeight(48)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addLayout(bar)
        lay.addWidget(split)

        manager.changed.connect(self._update)
        manager.output.connect(self._append)
        manager.pruned.connect(self._rebuild)
        self._update_summary()

    def selected(self) -> Job | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        if item is None:  # row is being filled in
            return None
        jid = int(item.text())
        return next((j for j in self.manager.jobs if j.id == jid), None)

    def _update(self, job: Job) -> None:
        row = self.rows.get(job.id)
        if row is None:
            row = self.table.rowCount()
            self.table.insertRow(row)
            self.rows[job.id] = row
            if self.selected() is None or job.state in (QUEUED, RUNNING):
                self.table.selectRow(row)
        prog = f"{job.done}/{job.total}  {job.done / job.total:.0%}" if job.total else ""
        vals = [str(job.id), job.title, job.state, prog, fmt_secs(job.elapsed),
                fmt_secs(job.eta), job.last_line]
        for c, v in enumerate(vals):
            item = self.table.item(row, c)
            if item is None:
                item = QTableWidgetItem()
                self.table.setItem(row, c, item)
            item.setText(v)
            if c == 6:
                item.setToolTip(job.command)
        state = self.table.item(row, 2)
        color = STATE_COLORS.get(job.state)
        state.setForeground(QColor(color) if color else self.palette().text())
        self._update_summary()

    def select(self, job: Job) -> None:
        """Select a job's row (shows its log)."""
        row = self.rows.get(job.id)
        if row is not None:
            self.table.selectRow(row)

    def _update_summary(self) -> None:
        jobs = self.manager.jobs
        n = {s: sum(1 for j in jobs if j.state == s) for s in (QUEUED, RUNNING, DONE, FAILED)}
        self.summary.setText(f"{n[RUNNING]} running, {n[QUEUED]} queued, {n[DONE]} done, "
                             f"{n[FAILED]} failed")
        sel = self.selected()
        self.cancel_btn.setEnabled(bool(sel and sel.state in (QUEUED, RUNNING)))

    def _show_selected(self) -> None:
        job = self.selected()
        self.log.setPlainText("\n".join(job.log) if job else "")
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
        self._update_summary()

    def _append(self, job: Job, line: str) -> None:
        if self.selected() is job:
            self.log.appendPlainText(line)

    def _cancel(self) -> None:
        job = self.selected()
        if job:
            self.manager.cancel(job)

    def _clear(self) -> None:
        self.manager.jobs = [j for j in self.manager.jobs if j.state in (QUEUED, RUNNING)]
        self._rebuild()

    def _rebuild(self) -> None:
        """Refill the table from ``manager.jobs`` (after jobs were removed)."""
        keep = self.selected()
        self.table.setRowCount(0)
        self.rows.clear()
        for j in self.manager.jobs:
            self._update(j)
        if keep is not None and keep.id in self.rows:
            self.select(keep)
        else:
            self.log.clear()
        self._update_summary()
