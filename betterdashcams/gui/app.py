"""Main window: card bar on top, page list on the left, jobs panel at the bottom."""

from __future__ import annotations

import os
import shutil
import sys

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication, QDockWidget, QStyle, QStyledItemDelegate, QFrame, QHBoxLayout, QLabel, QListWidget, QMainWindow,
    QMessageBox, QProgressBar, QPushButton, QScrollArea, QSplitter, QStackedWidget, QToolBar,
    QToolButton, QVBoxLayout, QWidget,
)

from .. import __version__
from .context import AppContext
from .jobs import CANCELLED, DONE, FAILED, JobsPanel, fmt_secs
from .pages import PAGES
from .widgets import PathPicker


def _scrolling(page: QWidget) -> QScrollArea:
    """``page`` in a frameless scroll area: it fills the area, and scrolls only
    when the window is smaller than the page needs (a 13" MacBook)."""
    area = QScrollArea()
    area.setWidget(page)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setFocusPolicy(Qt.NoFocus)  # Tab and the page's own keys go to the page
    return area


NAV_STATUS = Qt.UserRole + 1  # the short status line under a sidebar entry


class NavDelegate(QStyledItemDelegate):
    """Sidebar entry: the page name, and under it in small grey text what the
    page has to say (clips on the card, how much is transcribed/indexed ...)."""

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        if index.data(NAV_STATUS):
            size.setHeight(size.height() + option.fontMetrics.height() - 2)
        return size

    def paint(self, painter, option, index):
        status = index.data(NAV_STATUS)
        if not status:
            super().paint(painter, option, index)
            return
        self.initStyleOption(option, index)
        text = option.text
        option.text = ""
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, option, painter, option.widget)
        selected = bool(option.state & QStyle.State_Selected)
        pal = option.palette
        r = option.rect.adjusted(4, 1, -4, -1)
        fm = option.fontMetrics
        painter.save()
        painter.setFont(option.font)
        painter.setPen(pal.color(QPalette.HighlightedText if selected else QPalette.Text))
        painter.drawText(r.adjusted(0, 0, 0, -fm.height() + 2), Qt.AlignLeft | Qt.AlignTop,
                         fm.elidedText(text, Qt.ElideRight, r.width()))
        small = option.font
        small.setPointSizeF(max(7.0, small.pointSizeF() * 0.85))
        painter.setFont(small)
        color = pal.color(QPalette.HighlightedText if selected else QPalette.PlaceholderText)
        painter.setPen(color)
        sm = painter.fontMetrics()
        painter.drawText(r.adjusted(6, 0, 0, 0), Qt.AlignLeft | Qt.AlignBottom,
                         sm.elidedText(status, Qt.ElideRight, r.width() - 6))
        painter.restore()


class MainWindow(QMainWindow):
    def __init__(self, ctx: AppContext | None = None):
        super().__init__()
        self.ctx = ctx or AppContext(parent=self)
        self.setWindowTitle(f"betterdashcams {__version__}")
        self.resize(1280, 860)

        # ------------------------------------------------------ card toolbar
        bar = QToolBar("Card")
        bar.setMovable(False)
        bar.setIconSize(QSize(16, 16))
        self.card = PathPicker(None, "SD card root, e.g. /Volumes/Untitled or E:\\")
        self.card.edit.setText(self.ctx.card)
        self.card.changed.connect(self.ctx.set_card)
        self.ctx.card_changed.connect(
            lambda p: self.card.path() != p and self.card.edit.setText(p))
        rescan = QPushButton("Rescan")
        rescan.clicked.connect(self.ctx.rescan)
        detect = QPushButton("Detect")
        detect.setToolTip("Look for a plugged-in dashcam card (Viofo, BlackVue, Tesla, Nextbase, "
                          "70mai, Thinkware, Garmin, Insta360, GoPro ...) and show it. "
                          "This also happens on its own when a card is plugged in.")
        detect.clicked.connect(lambda: self.ctx.poll_cards(force=True))
        self.detect_btn = detect
        holder = QWidget()
        outer = QVBoxLayout(holder)
        outer.setContentsMargins(6, 2, 6, 2)
        outer.setSpacing(2)
        hl = QHBoxLayout()
        hl.addWidget(QLabel("<b>Card</b>"))
        hl.addWidget(self.card, 1)
        hl.addWidget(detect)
        hl.addWidget(rescan)
        outer.addLayout(hl)
        # Scan progress, shown only while a scan runs (every page can see it).
        self.scan_bar = QProgressBar()
        self.scan_bar.setTextVisible(True)
        self.scan_bar.setMaximumHeight(18)
        self.scan_bar.hide()
        outer.addWidget(self.scan_bar)
        self.ctx.scan_progress.connect(self._scan_progress)
        self.ctx.card_scanned.connect(lambda _scan: self.scan_bar.hide())
        self.ctx.scan_failed.connect(lambda _msg: self.scan_bar.hide())
        bar.addWidget(holder)
        self.addToolBar(Qt.TopToolBarArea, bar)

        # ------------------------------------------------------ pages
        self.nav = QListWidget()
        self.nav.setFixedWidth(170)
        self.nav.setItemDelegate(NavDelegate(self.nav))
        self.stack = QStackedWidget()
        self.pages = []
        for i, cls in enumerate(PAGES):
            page = cls(self.ctx)
            self.pages.append(page)
            self.stack.addWidget(_scrolling(page) if page.scrolls else page)
            self.nav.addItem(cls.title)
            keys = f"Ctrl+{i + 1}" if i < 9 else ""
            if cls.title == "Help":
                keys = "F1 for the page you are on"
            tip = f"<b>{cls.title}</b>" + (f"  ({keys})" if keys else "")
            if cls.description:
                tip += f"<br>{cls.description}"
            self.nav.item(i).setToolTip(tip)
            self.nav.item(i).setData(Qt.UserRole, tip)
            page.nav_status_changed.connect(lambda text, i=i: self.set_nav_status(i, text))
            if page.nav_status:
                self.set_nav_status(i, page.nav_status)
        self.nav.currentRowChanged.connect(self._show_page)
        self.ctx.page_requested.connect(self.show_page)
        central = QWidget()
        cl = QHBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.nav)
        cl.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        # ------------------------------------------------------ jobs dock
        self.jobs_panel = JobsPanel(self.ctx.jobs)
        dock = QDockWidget("Jobs", self)
        dock.setObjectName("jobs")
        dock.setWidget(self.jobs_panel)
        dock.setFeatures(QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable
                         | QDockWidget.DockWidgetClosable)
        self.addDockWidget(Qt.BottomDockWidgetArea, dock)
        self.resizeDocks([dock], [170], Qt.Vertical)
        self.jobs_dock = dock
        # Ctrl+J or the status-bar button hides/shows the panel (it stays out of the way
        # when nothing runs, and the button still shows progress while it is hidden).
        toggle = dock.toggleViewAction()
        toggle.setShortcut(QKeySequence("Ctrl+J"))
        self.addAction(toggle)
        self.jobs_btn = QToolButton()
        self.jobs_btn.setAutoRaise(True)
        self.jobs_btn.setToolTip("Show or hide the Jobs panel (Ctrl+J)")
        self.jobs_btn.clicked.connect(lambda: dock.setVisible(not dock.isVisible()))
        dock.visibilityChanged.connect(lambda _v: self._update_jobs_btn())

        # ------------------------------------------------------ status bar
        self.env_label = QLabel(self._env_text())
        # "Update available / installed" notice from the Updates page; click to open it.
        self.update_btn = QToolButton()
        self.update_btn.setAutoRaise(True)
        self.update_btn.setStyleSheet("color: #d08a00; font-weight: bold;")
        self.update_btn.setToolTip("Open the Updates page")
        self.update_btn.clicked.connect(lambda: self.show_page("Updates"))
        self.update_btn.hide()
        self.ctx.update_notice.connect(self._update_notice)
        self.statusBar().addPermanentWidget(self.update_btn)
        self.statusBar().addPermanentWidget(self.jobs_btn)
        self.statusBar().addPermanentWidget(self.env_label)
        self.ctx.status.connect(lambda msg: self.statusBar().showMessage(msg))
        self.ctx.jobs.changed.connect(self._update_title)
        self.ctx.jobs.finished.connect(self._job_finished)
        self._update_jobs_btn()
        # Elapsed/ETA columns tick even when a job prints nothing for a while.
        self._ticker = QTimer(self, interval=1000)
        self._ticker.timeout.connect(self._tick)
        self._ticker.start()

        for i, page in enumerate(self.pages):
            act = QAction(page.title, self, shortcut=QKeySequence(f"Ctrl+{i + 1}"))
            act.triggered.connect(lambda _=False, i=i: self.nav.setCurrentRow(i))
            self.addAction(act)

        help_act = QAction("Help for this page", self, shortcut=QKeySequence(Qt.Key_F1))
        help_act.triggered.connect(self.show_help)
        self.addAction(help_act)

        self._restore_layout()
        self.nav.setCurrentRow(int(self.ctx.settings.value("ui/page", 0)) % len(self.pages))
        if self.ctx.card:
            QTimer.singleShot(0, self.ctx.rescan)
        # Every page reads the card picked here, so detection lives here (and
        # the Import page shows the same result).
        self.ctx.start_card_watch()

    def set_nav_status(self, i: int, text: str) -> None:
        item = self.nav.item(i)
        item.setData(NAV_STATUS, text)
        tip = item.data(Qt.UserRole)
        item.setToolTip(tip + (f"<br><i>{text}</i>" if text else ""))

    def _scan_progress(self, done: int, total: int, message: str) -> None:
        if total:
            self.scan_bar.setRange(0, total)
            self.scan_bar.setValue(done)
            self.scan_bar.setFormat(f"{message}  (%p%)")
        else:  # total not known yet: busy animation plus a running count
            self.scan_bar.setRange(0, 0)
            self.scan_bar.setFormat(message)
        # macOS styles don't draw text on a busy bar, so the status bar carries it too.
        self.statusBar().showMessage(message)
        self.scan_bar.show()

    def show_page(self, title: str) -> None:
        for i, page in enumerate(self.pages):
            if page.title == title:
                self.nav.setCurrentRow(i)
                return

    def show_help(self) -> None:
        """F1: the Help topic for the page on screen (Help itself: stay)."""
        page = self.current_page()
        if getattr(page, "title", "") != "Help":
            self.ctx.show_help(getattr(page, "title", ""))

    def current_page(self):
        """The page on screen (the stack holds scroll areas around most pages)."""
        i = self.stack.currentIndex()
        return self.pages[i] if 0 <= i < len(self.pages) else None

    def _show_page(self, i: int) -> None:
        if i < 0:
            return
        self.stack.setCurrentIndex(i)
        self.ctx.settings.setValue("ui/page", i)
        self.pages[i].on_shown()

    def _env_text(self) -> str:
        from .. import runtime
        ffp = shutil.which("ffmpeg")
        bundled = bool(ffp) and any(str(d) in ffp for d in runtime.ffmpeg_dirs())
        ff = (f"ffmpeg ✓{' (bundled)' if bundled else ''}" if ffp
              else "<span style='color:#c33'>ffmpeg missing</span>")
        fp = "ffprobe ✓" if shutil.which("ffprobe") else "<span style='color:#c33'>ffprobe missing</span>"
        py = f"Python {sys.version_info.major}.{sys.version_info.minor}"
        return f"{ff} · {fp} · {py}"

    def _update_notice(self, text: str) -> None:
        self.update_btn.setText(f"⬆ {text}" if text else "")
        self.update_btn.setVisible(bool(text))
        for i, page in enumerate(self.pages):
            if page.title == "Updates":
                short = ("restart to use update" if "restart" in text.lower() else
                         text.replace("Update available: ", "⬆ ").replace(" on main", ""))
                self.set_nav_status(i, short)

    def _tick(self) -> None:
        running = self.ctx.jobs.running()
        for job in running:
            self.jobs_panel._update(job)
        if running:
            self._update_jobs_btn()  # elapsed / time left move every second

    def _update_title(self, _job=None) -> None:
        running = self.ctx.jobs.running()
        extra = ""
        if running:
            j = running[0]
            pct = f" {j.done / j.total:.0%}" if j.total else ""
            extra = f" — {j.title}{pct}"
        self.setWindowTitle(f"betterdashcams {__version__}{extra}")
        self._update_jobs_btn()

    def _update_jobs_btn(self) -> None:
        jobs = self.ctx.jobs
        running, active = jobs.running(), jobs.active()
        failed = sum(1 for j in jobs.jobs if j.state == FAILED)
        if running:
            # Visible from every page: what's running, how far, how long left.
            j = running[0]
            text = f"Jobs: {j.title}"
            if j.total:
                text += f" {j.done:,}/{j.total:,} ({j.done / j.total:.0%})"
            if j.eta is not None and j.elapsed and j.elapsed > 3:
                text += f" · {fmt_secs(j.eta)} left"
            more = len(running) - 1
            queued = len(active) - len(running)
            if more:
                text += f" (+{more} running)"
            if queued:
                text += f" (+{queued} queued)"
        elif failed:
            text = f"Jobs: {failed} failed"
        else:
            text = "Jobs"
        shown = self.jobs_dock.isVisible()
        self.jobs_btn.setText(("▾ " if shown else "▸ ") + text)
        self.jobs_btn.setStyleSheet("color: #c33;" if failed and not running else "")

    def _job_finished(self, job) -> None:
        """Say how a job ended, in the status bar, even when its page isn't on screen."""
        took = fmt_secs(job.elapsed)
        if job.state == DONE:
            msg = f"✓ {job.title}: done in {took}"
        elif job.state == CANCELLED:
            msg = f"{job.title}: cancelled after {took}"
        else:
            msg = f"✗ {job.title}: failed (exit {job.exit_code}) after {took}"
            if job.last_line:
                msg += f": {job.last_line[:160]}"
            msg += " (Ctrl+J for its log)"
            self.jobs_panel.select(job)
        self.statusBar().showMessage(msg)
        self._update_jobs_btn()

    # ------------------------------------------------------------ layout memory
    def _splitters(self):
        """(settings key, splitter) for every splitter on every page, in a stable order."""
        for page in self.pages:
            for i, sp in enumerate(page.findChildren(QSplitter)):
                yield f"ui/split/{page.title}/{i}/{sp.count()}", sp
        for i, sp in enumerate(self.jobs_panel.findChildren(QSplitter)):
            yield f"ui/split/jobs/{i}/{sp.count()}", sp

    def _restore_layout(self) -> None:
        s = self.ctx.settings
        geo, state = s.value("ui/geometry"), s.value("ui/state")
        if geo is not None:
            self.restoreGeometry(geo)
        if state is not None:
            self.restoreState(state)
        for key, sp in self._splitters():
            v = s.value(key)
            if v is not None:
                sp.restoreState(v)
        self.fit_screen()

    def fit_screen(self) -> None:
        """Shrink and move the window onto its screen's free area (a size saved
        on a bigger monitor, or the 1280x860 default on a 13" laptop)."""
        scr = self.screen() or QApplication.primaryScreen()
        if scr is None or self.windowState() & (Qt.WindowMaximized | Qt.WindowFullScreen):
            return
        avail = scr.availableGeometry()
        title = 30  # the frame is not known before show(); leave room for the title bar
        w = max(min(self.width(), avail.width()), self.minimumSizeHint().width())
        h = max(min(self.height(), avail.height() - title), self.minimumSizeHint().height())
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
        x = min(max(self.x(), avail.left()), max(avail.left(), avail.right() + 1 - w))
        y = min(max(self.y(), avail.top()), max(avail.top(), avail.bottom() + 1 - h - title))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def save_layout(self) -> None:
        s = self.ctx.settings
        s.setValue("ui/geometry", self.saveGeometry())
        s.setValue("ui/state", self.saveState())
        for key, sp in self._splitters():
            s.setValue(key, sp.saveState())

    @staticmethod
    def quit_message(active) -> str:
        """What quitting now does to each running or queued job."""
        lines = []
        for j in active:
            state = (f"{j.done}/{j.total}" if j.total else j.state)
            lines.append(f"• {j.title} ({state})")
        text = ("These jobs stop if you quit now:\n" + "\n".join(lines[:8])
                + ("\n…" if len(lines) > 8 else ""))
        if any(j.title.startswith("Index") for j in active):
            text += ("\n\nIndexing: clips finished so far are kept. Press Index card next "
                     "time and it carries on with the rest.")
        if any(not j.title.startswith("Index") for j in active):
            text += ("\n\nOther jobs: files they finished are kept; the one in progress "
                     "is left unfinished and redone next time.")
        return text

    def confirm_quit(self, active) -> bool:
        box = QMessageBox(QMessageBox.Warning, "Jobs still running", self.quit_message(active),
                          parent=self)
        stop = box.addButton("Stop jobs and quit", QMessageBox.DestructiveRole)
        keep = box.addButton("Keep working", QMessageBox.RejectRole)
        box.setDefaultButton(keep)
        box.exec()
        return box.clickedButton() is stop

    def closeEvent(self, event) -> None:
        active = [j for j in self.ctx.jobs.active() if not j.in_app]
        if active:
            if not self.confirm_quit(active):
                event.ignore()
                return
            for job in active:
                self.ctx.jobs.cancel(job)  # kills the job's ffmpeg too
        for task in self.ctx.jobs.tasks():
            task.handle.cancel()  # in-app reads stop and keep what they read; no need to ask
        self.ctx.stop_card_watch()
        self.save_layout()
        for page in self.pages:
            if hasattr(page, "install_on_quit"):
                page.install_on_quit()
        event.accept()


def run(argv: list[str] | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv if argv is None else ["bdc-gui", *argv])
    app.setOrganizationName("betterdashcams")
    app.setApplicationName("betterdashcams")
    win = MainWindow()
    win.show()
    if os.environ.get("BDC_SMOKE_TEST"):  # packaging/build.py: open every page, then quit
        def visit_all():
            for i in range(win.nav.count()):
                win.nav.setCurrentRow(i)
            QTimer.singleShot(500, app.quit)
        QTimer.singleShot(500, visit_all)
    code = app.exec()
    from PySide6.QtCore import QThreadPool
    from .tasks import wait_for_workers
    if not wait_for_workers(pools=win.findChildren(QThreadPool)):
        # A background read is stuck (dead mount, failing card): settings are
        # already saved, so leave now instead of hanging on the stuck thread.
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)
    return code
