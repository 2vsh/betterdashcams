"""Desktop GUI for betterdashcams (Qt for Python / PySide6).

Start it with ``bdc gui`` or ``bdc-gui``. Install the toolkit with
``pip install -e '.[gui]'``.

Layout: ``app.py`` builds the window, ``jobs.py`` runs long work as ``bdc``
subprocesses (so the window never freezes and jobs can be cancelled), and each
feature is one module in ``pages/`` registered in ``pages/__init__.py``.
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from .. import runtime
    runtime.setup()
    try:
        from PySide6 import QtWidgets  # noqa: F401
    except ImportError:
        print("The GUI needs PySide6. Install it with:  pip install -e '.[gui]'", file=sys.stderr)
        return 1
    from .app import run
    return run(argv)
