"""GUI pages, in sidebar order.

To add a feature: write ``pages/<feature>.py`` with a ``Page`` subclass (see
``base.py``; ``combine.py`` is a full example) and add it to ``PAGES`` below.
"""

from .card import CardPage
from .combine import CombinePage
from .export import ExportPage
from .help import HelpPage
from .importer import ImportPage
from .map import MapPage
from .search import SearchPage
from .stats import StatsPage
from .transcribe import TranscribePage
from .updates import UpdatesPage
from .viewer import ViewerPage

PAGES = [
    ImportPage,
    CardPage,
    CombinePage,
    TranscribePage,
    ViewerPage,
    SearchPage,
    MapPage,
    ExportPage,
    StatsPage,
    UpdatesPage,
    HelpPage,  # keep last
]
