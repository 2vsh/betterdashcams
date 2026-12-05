"""Packaged app entry point: the desktop window (Betterdashcams.app / BetterDashcams.exe)."""
import multiprocessing
import sys

from betterdashcams.gui import main

if __name__ == "__main__":
    # Extras (PyTorch, Hugging Face) may start worker processes; in a frozen app
    # those re-run this executable, and freeze_support() routes them correctly.
    multiprocessing.freeze_support()
    # Finder used to pass -psn_... to apps; drop anything Qt would not understand.
    sys.exit(main([a for a in sys.argv[1:] if not a.startswith("-psn")]))
