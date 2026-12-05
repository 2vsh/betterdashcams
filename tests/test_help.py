"""In-app help: every page has a topic, F1 and the "?" button open it."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtCore import QSettings  # noqa: E402


@pytest.fixture(scope="module")
def app():
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    a.setOrganizationName("betterdashcams-tests")
    a.setApplicationName("betterdashcams-tests")
    QSettings().clear()
    yield a
    QSettings().clear()


def test_every_page_has_a_help_topic():
    from betterdashcams.gui.help_topics import TOPICS, topic_for_page
    from betterdashcams.gui.pages import PAGES
    missing = [p.title for p in PAGES if p.title != "Help" and topic_for_page(p.title) is None]
    assert not missing, f"add a Topic(page=...) in gui/help_topics.py for: {missing}"
    titles = [t.title for t in TOPICS]
    assert len(titles) == len(set(titles))
    assert all(t.markdown.strip().startswith("# ") for t in TOPICS)


def test_f1_and_question_button_open_the_topic(app):
    from PySide6.QtWidgets import QToolButton

    from betterdashcams.gui.app import MainWindow
    win = MainWindow()
    help_page = win.pages[-1]
    assert help_page.title == "Help"

    win.show_page("Map")
    win.show_help()  # what F1 does
    assert win.stack.currentWidget() is help_page
    assert help_page.current_topic().page == "Map"
    assert "OpenStreetMap" in help_page.text.toPlainText()

    viewer = next(p for p in win.pages if p.title == "Trip Viewer")
    win.show_page("Trip Viewer")
    q = next(b for b in viewer.findChildren(QToolButton) if b.text() == "?")
    q.click()
    assert win.stack.currentWidget() is help_page
    assert help_page.current_topic().page == "Trip Viewer"

    help_page.search.setText("ffmpeg")
    visible = [help_page.list.item(i).text() for i in range(help_page.list.count())
               if not help_page.list.item(i).isHidden()]
    assert "Troubleshooting" in visible and "Map" not in visible
    assert help_page.current_topic().title in visible
    win.close()
