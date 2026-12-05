"""Packaged app entry point: the `bdc` command line that ships next to the window app."""
import multiprocessing
import sys

from betterdashcams.cli import main

if __name__ == "__main__":
    # Extras (PyTorch, Hugging Face) may start worker processes; in a frozen app
    # those re-run this executable, and freeze_support() routes them correctly.
    multiprocessing.freeze_support()
    sys.exit(main())
