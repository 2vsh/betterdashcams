"""GUI pages, in sidebar order.

To add a feature: write ``pages/<feature>.py`` with a ``Page`` subclass (see
``base.py``; ``combine.py`` is a full example) and add it to ``PAGES`` below.
"""

from .card import CardPage
from .combine import CombinePage
from .transcribe import TranscribePage

PAGES = [
    CardPage,
    CombinePage,
    TranscribePage,
    # HighlightsPage,  <- next feature goes here
]
