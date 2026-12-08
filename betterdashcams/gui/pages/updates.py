"""Updates: keep the program in step with the GitHub main branch (see updater.py)."""

from __future__ import annotations

import html
import os
import time
from datetime import datetime

from PySide6.QtCore import QProcess, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QHBoxLayout, QLabel, QPushButton

from ... import runtime, updater
from ..tasks import run_bg
from ..widgets import DataTable, human_size
from .base import Page

MODES = [
    ("auto", "Install updates automatically"),
    ("notify", "Tell me, I'll click Update"),
    ("off", "Don't check"),
]
CHECK_EVERY_MS = 6 * 3600 * 1000
FIRST_CHECK_MS = 4000


def _when(iso: str) -> str:
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso[:16]


def _ago(ts: float) -> str:
    s = max(0, int(time.time() - ts))
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min ago"
    return f"{s // 3600} h {s % 3600 // 60} min ago"


def checks_disabled() -> bool:
    """Tests, the packaging smoke test and BDC_NO_UPDATE_CHECK=1 never touch the network."""
    return bool(os.environ.get("BDC_NO_UPDATE_CHECK") or os.environ.get("BDC_SMOKE_TEST")
                or os.environ.get("PYTEST_CURRENT_TEST"))


class UpdatesPage(Page):
    title = "Updates"
    description = ("Keeps betterdashcams in step with the GitHub main branch: what you run, "
                   "what's new, and installing it.")

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.status: updater.Status | None = None
        self.checking = False
        self.job = None
        self.installed = ""  # commit installed this session (restart to use it)
        self.last_error = ""

        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setStyleSheet("padding: 6px; border-radius: 4px;")
        self.layout_.addWidget(self.banner)

        # Label: value rows as one rich-text table, so long values (folders,
        # commit messages) use the page's full width and wrap instead of widening it.
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setFrameShape(QFrame.StyledPanel)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.info.setMinimumWidth(1)
        self.layout_.addWidget(self.info)

        row = QHBoxLayout()
        row.addWidget(QLabel("When there's an update:"))
        self.mode = QComboBox()
        for key, label in MODES:
            self.mode.addItem(label, key)
        i = self.mode.findData(str(ctx.settings.value("update/mode", "auto")))
        self.mode.setCurrentIndex(max(0, i))
        self.mode.setToolTip("Automatically: checks at start and every 6 hours, installs in the "
                             "background (never while a job runs), and the new version starts "
                             "the next time you open the app.")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        row.addWidget(self.mode)
        self.check_btn = QPushButton("Check now")
        self.check_btn.clicked.connect(lambda: self.check(auto=False))
        self.update_btn = QPushButton("Update now")
        self.update_btn.clicked.connect(self.update_now)
        self.restart_btn = QPushButton("Restart now")
        self.restart_btn.setToolTip("Close and reopen the app to use the installed update")
        self.restart_btn.clicked.connect(self.restart)
        self.github_btn = QPushButton("Changes on GitHub")
        self.github_btn.clicked.connect(self._open_github)
        for b in (self.check_btn, self.update_btn, self.restart_btn, self.github_btn):
            row.addWidget(b)
        row.addStretch(1)
        self.layout_.addLayout(row)

        self.count = QLabel()
        self.layout_.addWidget(self.count)
        self.commits = DataTable(["Date", "Commit", "Author", "In build", "Change"])
        self.commits.doubleClicked.connect(lambda idx: self._open_commit(idx.row()))
        self.commits.setToolTip("Double-click a commit to open it on GitHub")
        self.layout_.addWidget(self.commits, 1)

        self._timer = QTimer(self, interval=CHECK_EVERY_MS)
        self._timer.timeout.connect(lambda: self.check(auto=True))
        self._render()
        if not checks_disabled() and self._mode() != "off":
            QTimer.singleShot(FIRST_CHECK_MS, lambda: self.check(auto=True))
            self._timer.start()

    # ------------------------------------------------------------ actions
    def _mode(self) -> str:
        return self.mode.currentData() or "auto"

    def _mode_changed(self) -> None:
        self.ctx.settings.setValue("update/mode", self._mode())
        if self._mode() == "off":
            self._timer.stop()
        elif not checks_disabled():
            self._timer.start()
        self._render()

    def check(self, auto: bool = False) -> None:
        if self.checking or (auto and self._mode() == "off"):
            return
        self.checking = True
        self._render()
        run_bg(updater.check, lambda st: self._checked(st, auto), self._check_failed)

    def _check_failed(self, msg: str) -> None:
        self.checking = False
        self.last_error = msg.splitlines()[0]
        self._render()

    def _checked(self, st: updater.Status, auto: bool) -> None:
        self.checking = False
        self.status = st
        self.last_error = ""
        self._render()
        if not st.available and not self.installed:
            self.ctx.update_notice.emit("")
        if not st.available or self.job is not None:
            return
        if auto and self._mode() == "auto" and st.can_update and not self.ctx.jobs.active():
            self.update_now()
        elif st.available:
            self.ctx.update_notice.emit(f"Update available: {self._count_text(st)}")

    def update_now(self) -> None:
        st = self.status
        if st is None or not st.can_update or self.job is not None:
            return
        target = st.target

        def finished(job):
            self.job = None
            if job.state == "done":
                self.installed = target
                if st.kind == "app":
                    msg = f"Update {target[:7]} downloaded: it installs when you close the app"
                else:
                    msg = f"Updated to {target[:7]}: restart betterdashcams to use it"
                self.ctx.update_notice.emit(msg)
                self.ctx.status.emit(msg)
            self._render()
            # Re-read the install, so the page shows the new state.
            self.check(auto=False)

        self.job = self.ctx.jobs.submit(f"Update to {target[:7]}", ["update"], on_finish=finished)
        self._render()

    def restart(self) -> None:
        """Close the window; ``install_on_quit`` then starts the new version."""
        self._restart = True
        win = self.window()
        if win is not None and win is not self and not win.close():
            self._restart = False  # the user kept the window open (jobs running)
            return
        if win is None or win is self:
            self.install_on_quit()
        QApplication.quit()

    def install_on_quit(self) -> None:
        """The main window is closing: install a downloaded app build (packaged
        app) and/or start the app again when Restart now was clicked."""
        restart = getattr(self, "_restart", False)
        swapped = runtime.FROZEN and updater.launch_swap(relaunch=restart)
        if restart and not swapped:
            cmd = updater.relaunch_command()
            QProcess.startDetached(cmd[0], cmd[1:])

    def _open_github(self) -> None:
        st = self.status
        if st and st.current and st.latest and st.current != st.latest:
            url = f"https://github.com/{updater.REPO}/compare/{st.current}...{st.latest}"
        else:
            url = f"https://github.com/{updater.REPO}/commits/{updater.BRANCH}"
        QDesktopServices.openUrl(QUrl(url))

    def _open_commit(self, row: int) -> None:
        sha = self.commits.payload(row)
        if sha:
            QDesktopServices.openUrl(QUrl(f"https://github.com/{updater.REPO}/commit/{sha}"))

    # ------------------------------------------------------------ display
    @staticmethod
    def _count_text(st: updater.Status) -> str:
        return "new version on main" if st.behind < 0 else f"{st.behind} new commit(s) on main"

    def _banner(self, text: str, color: str) -> None:
        self.banner.setText(text)
        self.banner.setStyleSheet(f"padding: 6px; border-radius: 4px; border: 1px solid {color};")

    def _render(self) -> None:
        st = self.status
        kinds = {"git": "git checkout (updates with git pull)",
                 "source": "downloaded source folder (updates from GitHub's ZIP)",
                 "app": "packaged app (updates from the nightly build of main)",
                 "pip": "pip package"}
        kind = st.kind if st else updater.install_kind()
        items = [("Install", kinds.get(kind, kind)),
                 ("Folder", html.escape(st.root if st else str(updater.app_bundle() if kind == "app"
                                                                else updater.source_root())))]
        if st and st.branch:
            items.append(("Branch", html.escape(st.branch)))
        if st:
            cur = (f"{st.current[:7]} · {_when(st.current_date)} · {html.escape(st.current_message)}"
                   if st.current else "not known yet (the first update records it)")
            items.append(("This version", cur))
            if st.latest:
                items.append(("Latest on main", f"{st.latest[:7]} · {_when(st.latest_date)}"))
            if st.build:
                b = st.build
                size = f" · {human_size(b['size'])}" if b.get("size") else ""
                items.append(("Newest build", f"{b.get('commit', '')[:7]} · {_when(b.get('published', ''))} · "
                                              f"{html.escape(b.get('asset', 'no download for this computer'))}{size}"))
            if st.files or st.deps_changed:
                deps = "yes, reinstalled automatically" if st.deps_changed else "no"
                items.append(("Changes", f"{len(st.files)} file(s); dependencies change: {deps}"))
            if st.dirty:
                items.append(("Local edits", html.escape(", ".join(st.dirty[:6]))
                              + ("…" if len(st.dirty) > 6 else "")))
            items.append(("Last check", _ago(st.checked_at)))
        mode_text = dict(MODES)[self._mode()]
        items.append(("Mode", mode_text))
        self.info.setText("<table cellspacing=0 cellpadding=2>" + "".join(
            f"<tr><td align=right style='color:gray; padding-right:8px'>{k}:</td><td><b>{v}</b></td></tr>"
            for k, v in items) + "</table>")

        if self.checking:
            self._banner("Checking GitHub for updates…", "#1f6fd1")
        elif self.job is not None:
            self._banner(f"Installing the update… progress and log are in the Jobs panel (Ctrl+J).", "#1f6fd1")
        elif self.installed and (st is None or not st.available or st.staged):
            how = ("It installs when you close the app, or click Restart now."
                   if kind == "app" else "Restart betterdashcams to use it.")
            self._banner(f"✓ Update {self.installed[:7]} installed. {how}", "#2a8a3a")
        elif self.last_error:
            self._banner(f"Check failed: {html.escape(self.last_error)}", "#c33")
        elif st is None:
            off = self._mode() == "off" or checks_disabled()
            self._banner("Automatic checks are off. Click Check now." if off
                         else "Checking for updates shortly…", "gray")
        elif st.error:
            self._banner(f"Could not check: {html.escape(st.error)}", "#c33")
        elif st.available and st.blockers:
            self._banner(f"<b>Update available</b> ({self._count_text(st)}), but it can't install by "
                         f"itself: {html.escape('; '.join(st.blockers))}.", "#d08a00")
        elif st.available:
            auto = " It installs automatically when no job is running." if self._mode() == "auto" else ""
            self._banner(f"<b>Update available:</b> {self._count_text(st)}.{auto}", "#d08a00")
        else:
            self._banner(f"✓ {html.escape(st.summary())}", "#2a8a3a")

        busy = self.checking or self.job is not None
        self.check_btn.setEnabled(not busy)
        self.update_btn.setEnabled(bool(st and st.can_update) and not busy)
        self.restart_btn.setEnabled(bool(self.installed) or bool(runtime.FROZEN and updater.staged_info()))

        commits = st.commits if st else []
        app = bool(st and st.kind == "app")
        self.commits.setColumnHidden(3, not app)
        rows = []
        for c in commits:
            built = "" if c.built is None else ("yes" if c.built else "not yet")
            rows.append([(_when(c.date), c.date), c.short, c.author, built, c.message])
        self.commits.set_rows(rows, [c.sha for c in commits])
        self.commits.sortItems(0, Qt.DescendingOrder)  # newest first
        if st and st.current and not commits:
            self.count.setText("No new commits on main.")
        elif st and not st.current and commits:
            self.count.setText(f"Latest {len(commits)} commits on main (this version is not known):")
        else:
            self.count.setText(f"{len(commits)} new commit(s) on main, newest first:" if commits else "")

    def on_shown(self) -> None:
        self._render()
