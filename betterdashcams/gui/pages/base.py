"""Base class for a GUI page. One feature = one Page subclass."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from ..context import AppContext, CardScan


class Page(QWidget):
    """Subclass, set ``title`` and ``description``, build widgets in ``__init__``.

    Hooks (all optional):
      * ``on_card_scanned(scan)``: the card was (re)scanned. Use ``scan.clips``.
      * ``on_card_changed(path)``: the user picked another card.
      * ``on_shown()``: the page became visible (refresh cheap things here).

    ``set_nav_status(text)`` puts a short line under the page's name in the
    sidebar (e.g. "4/18 clips done"), so what is left to do on every page
    shows from any page. Keep it to ~22 characters; "" clears it.

    Run long work with ``self.ctx.jobs.submit(title, ["subcommand", ...])`` so
    it shows up in the Jobs panel with progress, and quick in-process reads
    with ``tasks.run_bg``.
    """

    title = "Page"
    description = ""
    help_button = True  # "?" in the header opens this page's Help topic (help_topics.py)
    # The window puts the page in a scroll area, so a page taller than a laptop
    # screen scrolls instead of pushing the window (and its bottom row of
    # buttons) off the screen. Pages with live video opt out and keep their
    # own minimum size small instead.
    scrolls = True
    nav_status_changed = Signal(str)

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(8, 8, 8, 8)
        if self.description:
            head = QLabel(f"<b style='font-size:14pt'>{self.title}</b>&nbsp;&nbsp; "
                          f"<span style='color:gray'>{self.description}</span>")
            head.setWordWrap(True)
            row = QHBoxLayout()
            row.addWidget(head, 1)
            if self.help_button:
                q = QToolButton(text="?")
                q.setToolTip(f"Help for {self.title} (F1)")
                q.clicked.connect(lambda: ctx.show_help(self.title))
                row.addWidget(q, 0, Qt.AlignTop)
            self.layout_.addLayout(row)
        ctx.card_scanned.connect(self.on_card_scanned)
        ctx.card_changed.connect(self.on_card_changed)

    nav_status = ""

    def set_nav_status(self, text: str) -> None:
        text = text or ""
        if text != self.nav_status:
            self.nav_status = text
            self.nav_status_changed.emit(text)

    def on_card_scanned(self, scan: CardScan) -> None:
        pass

    def on_card_changed(self, path: str) -> None:
        pass

    def on_shown(self) -> None:
        pass
