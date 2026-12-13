"""Small building blocks shared by pages."""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Sequence

from PySide6.QtCore import QSettings, Qt, QUrl, Signal
from PySide6.QtGui import (
    QAction, QColor, QDesktopServices, QGuiApplication, QKeySequence, QPalette,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMenu, QPushButton, QTableWidget, QTableWidgetItem, QWidget,
)


def open_path(path: str | Path) -> None:
    """Open a file or folder with the system's default app (Finder / Explorer / player)."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def show_in_folder(path: str | Path) -> None:
    """Open the folder that holds ``path`` (Finder / Explorer)."""
    open_path(Path(path).parent)


def file_actions(paths: Sequence[str | Path]) -> list[tuple[str, object]]:
    """Right-click entries for rows that stand for files: play the first one
    in the system's own player, or show its folder."""
    paths = [p for p in paths if p]
    if not paths:
        return []
    first = paths[0]
    more = f" (first of {len(paths)})" if len(paths) > 1 else ""
    return [(f"Open {Path(first).name} in the system player{more}", lambda: open_path(first)),
            ("Show in folder (Finder / Explorer)", lambda: show_in_folder(first))]


def colored_checkbox(text: str, color: str) -> QCheckBox:
    """A checkbox whose label is drawn in ``color``.

    Colours the label through the palette, not a style sheet: on macOS a style
    sheet swaps the native checkbox for Qt's drawn one, which loses the gap
    between the box and the label before it, so boxes ran into the text."""
    cb = QCheckBox(text)
    pal = cb.palette()
    for role in (QPalette.WindowText, QPalette.ButtonText, QPalette.Text):
        pal.setColor(role, QColor(color))
    cb.setPalette(pal)
    return cb


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


class PathPicker(QWidget):
    """Line edit + Browse + Open. Remembers its value under ``settings_key``."""

    changed = Signal(str)

    def __init__(self, settings_key: str | None = None, placeholder: str = "",
                 default: str = "", parent=None):
        super().__init__(parent)
        self.key = settings_key
        self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        open_btn = QPushButton("Open")
        open_btn.setToolTip("Show this folder in Finder / Explorer")
        open_btn.clicked.connect(lambda: self.path() and open_path(self.path()))
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.edit, 1)
        lay.addWidget(browse)
        lay.addWidget(open_btn)
        if self.key:
            self.edit.setText(str(QSettings().value(self.key, default) or ""))
        else:
            self.edit.setText(default)
        self.edit.editingFinished.connect(self._commit)

    def path(self) -> str:
        return self.edit.text().strip()

    def set_path(self, path: str) -> None:
        self.edit.setText(path)
        self._commit()

    def _browse(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose folder", self.path() or str(Path.home()))
        if d:
            self.set_path(d)

    def _commit(self) -> None:
        if self.key:
            QSettings().setValue(self.key, self.path())
        self.changed.emit(self.path())


class _Value(QLabel):
    """A StatGrid value: as wide as its text when there is room, but a long one
    (a card or library path) is clipped rather than setting the window's
    minimum width. The full text is in the tooltip."""

    MIN_CHARS = 18

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        cap = self.fontMetrics().averageCharWidth() * self.MIN_CHARS
        if not self.wordWrap() and hint.width() > cap:
            hint.setWidth(cap)
        return hint

    def setText(self, text: str) -> None:
        super().setText(text)
        plain = self.fontMetrics().horizontalAdvance(text)
        self.setToolTip(text if plain > self.fontMetrics().averageCharWidth() * 40 else "")


class StatGrid(QFrame):
    """A compact grid of label: value pairs."""

    def __init__(self, columns: int = 4, parent=None, wrap: bool = False):
        super().__init__(parent)
        self.wrap = wrap  # let long values wrap instead of widening the window
        self.setFrameShape(QFrame.StyledPanel)
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(8, 6, 8, 6)
        self.grid.setHorizontalSpacing(16)
        self.grid.setVerticalSpacing(2)
        self.columns = columns

    def set_items(self, items: Sequence[tuple[str, object]]) -> None:
        items = list(items)
        # Same keys as last time: just update the text (cheap, no flicker).
        if [k for k, _ in items] == getattr(self, "_keys", None):
            for (_, v), label in zip(items, self._values):
                label.setText(f"<b>{v}</b>")
            return
        self._keys = [k for k, _ in items]
        self._values = []
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.setParent(None)
                w.deleteLater()
        for i, (k, v) in enumerate(items):
            r, c = divmod(i, self.columns)
            key = QLabel(f"{k}:" if k else "")
            key.setStyleSheet("color: palette(placeholder-text);")
            val = _Value()
            val.setText(f"<b>{v}</b>")
            val.setTextInteractionFlags(Qt.TextSelectableByMouse)
            val.setWordWrap(self.wrap)
            self._values.append(val)
            self.grid.addWidget(key, r, c * 2, Qt.AlignRight)
            self.grid.addWidget(val, r, c * 2 + 1, Qt.AlignLeft)
        self.grid.setColumnStretch(self.columns * 2, 1)


class _Item(QTableWidgetItem):
    """Sorts by the raw value (numbers, dates) instead of the display text."""

    def __init__(self, text: str, key):
        super().__init__(text)
        self.key = key

    def __lt__(self, other):
        try:
            return self.key < other.key
        except TypeError:
            return str(self.key) < str(other.key)


def _cell(table: QTableWidget, row: int, col: int) -> str:
    item = table.item(row, col)
    # Tabs/newlines inside a cell would break the pasted rows apart.
    return " ".join(item.text().split()) if item else ""


def table_text(table: QTableWidget, *, headers: bool = False,
               columns: Sequence[int] | None = None, all_rows: bool = False) -> str:
    """The selected rows (or every visible row) as tab-separated text, in the
    order and column order shown on screen. Pastes cleanly into a spreadsheet,
    and reads fine in a text editor or chat."""
    hh = table.horizontalHeader()
    if columns is None:
        columns = [hh.logicalIndex(v) for v in range(hh.count())
                   if not table.isColumnHidden(hh.logicalIndex(v))]
    if all_rows:
        rows = range(table.rowCount())
    else:
        rows = sorted({i.row() for i in table.selectionModel().selectedIndexes()})
    lines = []
    if headers:
        lines.append("\t".join(table.horizontalHeaderItem(c).text() if table.horizontalHeaderItem(c)
                                else "" for c in columns))
    for r in rows:
        if not table.isRowHidden(r):
            lines.append("\t".join(_cell(table, r, c) for c in columns))
    return "\n".join(lines) + ("\n" if lines else "")


def copy_to_clipboard(text: str) -> None:
    if text:
        QGuiApplication.clipboard().setText(text)


def install_copy(table: QTableWidget) -> None:
    """Cmd/Ctrl+C copies the selected rows; right-click offers more ways to copy."""
    act = QAction("Copy", table)
    act.setShortcut(QKeySequence.Copy)
    act.setShortcutContext(Qt.WidgetShortcut)
    act.triggered.connect(lambda: copy_to_clipboard(table_text(table)))
    table.addAction(act)

    def menu(pos):
        col = table.columnAt(pos.x())
        n = len({i.row() for i in table.selectionModel().selectedIndexes()})
        m = QMenu(table)
        # Page-specific entries first (open in the Trip Viewer, show in folder ...).
        extra = getattr(table, "row_actions", None)
        if extra is not None and n:
            payloads = [table.item(r, 0).data(Qt.UserRole) if table.item(r, 0) else None
                        for r in sorted({i.row() for i in table.selectionModel().selectedIndexes()})]
            entries = extra([p for p in payloads if p is not None])
            for label, fn in entries:
                m.addAction(label, fn)
            if entries:
                m.addSeparator()
        rows = f"{n} row{'s' if n != 1 else ''}"
        a = m.addAction(f"Copy {rows}", lambda: copy_to_clipboard(table_text(table)))
        a.setShortcut(QKeySequence.Copy)
        m.addAction(f"Copy {rows} with headers",
                    lambda: copy_to_clipboard(table_text(table, headers=True)))
        if col >= 0:
            name = table.horizontalHeaderItem(col).text() if table.horizontalHeaderItem(col) else ""
            m.addAction(f"Copy only the \u201c{name}\u201d column",
                        lambda: copy_to_clipboard(table_text(table, columns=[col])))
        for a in m.actions():
            a.setEnabled(n > 0 or a.isSeparator())
        m.addSeparator()
        m.addAction("Copy all shown rows with headers",
                    lambda: copy_to_clipboard(table_text(table, headers=True, all_rows=True)))
        m.addAction("Select all", table.selectAll)
        m.exec(table.viewport().mapToGlobal(pos))

    table.setContextMenuPolicy(Qt.CustomContextMenu)
    table.customContextMenuRequested.connect(menu)


class DataTable(QTableWidget):
    """Read-only, sortable table filled from rows of (display, sort key) cells.

    ``set_rows(rows, payloads)``: each row is a list of cell values; a cell may be
    a plain value or a ``(text, sort_key)`` tuple. ``payloads[i]`` is stored on
    the row and returned by ``payload(row)`` / ``selected_payloads()``.

    ``row_actions``: optional ``fn(selected payloads) -> [(label, callback)]``
    whose entries head the right-click menu.
    """

    row_actions = None

    def __init__(self, headers: Sequence[str], stretch_last: bool = True, parent=None):
        super().__init__(0, len(headers), parent)
        self.headers = list(headers)
        self.setHorizontalHeaderLabels(self.headers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(20)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.setWordWrap(False)
        hh = self.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.Interactive)
        hh.setStretchLastSection(stretch_last)
        hh.setSortIndicator(0, Qt.AscendingOrder)
        install_copy(self)

    def set_rows(self, rows: Iterable[Sequence], payloads: Sequence | None = None) -> None:
        self.setSortingEnabled(False)
        rows = list(rows)
        self.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                text, key = cell if isinstance(cell, tuple) else (cell, cell)
                item = _Item("" if text is None else str(text), key if key is not None else "")
                if isinstance(key, (int, float)) and not isinstance(key, bool):
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if c == 0 and payloads is not None:
                    item.setData(Qt.UserRole, payloads[r])
                self.setItem(r, c, item)
        self.setSortingEnabled(True)
        self.resizeColumnsToContents()
        for c in range(self.columnCount()):
            self.setColumnWidth(c, min(self.columnWidth(c), 420))

    def payload(self, row: int):
        item = self.item(row, 0)
        return item.data(Qt.UserRole) if item else None

    def selected_payloads(self) -> list:
        return [self.payload(i.row()) for i in self.selectionModel().selectedRows()]

    def filter_rows(self, text: str) -> int:
        """Hide rows that don't contain ``text`` in any cell. Returns rows shown."""
        text = text.lower().strip()
        shown = 0
        for r in range(self.rowCount()):
            hit = not text or any(
                text in (self.item(r, c).text().lower() if self.item(r, c) else "")
                for c in range(self.columnCount()))
            self.setRowHidden(r, not hit)
            shown += hit
        return shown
