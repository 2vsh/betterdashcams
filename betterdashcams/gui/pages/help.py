"""Help page: one topic per feature, searchable. F1 opens the current page's topic."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QListWidget, QTextBrowser, QVBoxLayout

from ..help_topics import GUIDE_URL, TOPICS, Topic
from .base import Page


class HelpPage(Page):
    title = "Help"
    description = "How each page works. Press F1 on any page to jump to its topic."
    help_button = False

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.topics: list[Topic] = list(TOPICS)

        left = QVBoxLayout()
        self.search = QLineEdit(placeholderText="Search help…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        left.addWidget(self.search)
        self.list = QListWidget()
        self.list.setFixedWidth(200)
        for t in self.topics:
            self.list.addItem(t.title)
        self.list.currentRowChanged.connect(self._show)
        left.addWidget(self.list, 1)
        guide = QLabel(f"<a href='{GUIDE_URL}'>Full guide with screenshots</a>")
        guide.setOpenExternalLinks(True)
        left.addWidget(guide)

        self.text = QTextBrowser()
        self.text.setOpenExternalLinks(True)
        self.text.setStyleSheet("QTextBrowser { padding: 6px; }")

        row = QHBoxLayout()
        row.addLayout(left)
        row.addWidget(self.text, 1)
        self.layout_.addLayout(row, 1)

        ctx.help_requested.connect(self.show_topic)
        self.list.setCurrentRow(0)

    def show_topic(self, page_title: str) -> None:
        """Select the topic for a page title (or a topic title); first topic if none."""
        self.search.clear()
        for i, t in enumerate(self.topics):
            if page_title and page_title in (t.page, t.title):
                self.list.setCurrentRow(i)
                return
        self.list.setCurrentRow(0)

    def current_topic(self) -> Topic | None:
        i = self.list.currentRow()
        return self.topics[i] if 0 <= i < len(self.topics) else None

    def _show(self, i: int) -> None:
        if 0 <= i < len(self.topics):
            self.text.setMarkdown(self.topics[i].markdown.strip())
            self._highlight()

    def _filter(self, text: str) -> None:
        q = text.strip().lower()
        first = -1
        for i, t in enumerate(self.topics):
            hit = not q or q in t.title.lower() or q in t.markdown.lower()
            self.list.item(i).setHidden(not hit)
            if hit and first < 0:
                first = i
        cur = self.list.currentRow()
        if first >= 0 and (cur < 0 or self.list.item(cur).isHidden()):
            self.list.setCurrentRow(first)
        else:
            self._highlight()

    def _highlight(self) -> None:
        q = self.search.text().strip()
        if q:
            self.text.moveCursor(self.text.textCursor().MoveOperation.Start)
            self.text.find(q)
