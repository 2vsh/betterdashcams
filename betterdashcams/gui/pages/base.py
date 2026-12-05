"""Base class for a GUI page. One feature = one Page subclass."""

from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from ..context import AppContext, CardScan


class Page(QWidget):
    """Subclass, set ``title`` and ``description``, build widgets in ``__init__``.

    Hooks (all optional):
      * ``on_card_scanned(scan)``: the card was (re)scanned. Use ``scan.clips``.
      * ``on_card_changed(path)``: the user picked another card.
      * ``on_shown()``: the page became visible (refresh cheap things here).

    Run long work with ``self.ctx.jobs.submit(title, ["subcommand", ...])`` so
    it shows up in the Jobs panel with progress, and quick in-process reads
    with ``tasks.run_bg``.
    """

    title = "Page"
    description = ""

    def __init__(self, ctx: AppContext, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.layout_ = QVBoxLayout(self)
        self.layout_.setContentsMargins(8, 8, 8, 8)
        if self.description:
            head = QLabel(f"<b style='font-size:14pt'>{self.title}</b>&nbsp;&nbsp; "
                          f"<span style='color:gray'>{self.description}</span>")
            head.setWordWrap(True)
            self.layout_.addWidget(head)
        ctx.card_scanned.connect(self.on_card_scanned)
        ctx.card_changed.connect(self.on_card_changed)

    def on_card_scanned(self, scan: CardScan) -> None:
        pass

    def on_card_changed(self, path: str) -> None:
        pass

    def on_shown(self) -> None:
        pass
