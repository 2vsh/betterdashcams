"""Keeps the event-search model and index loaded for the GUI.

Loading torch and the model takes several seconds, searching afterwards well
under one, so both are loaded once (on a worker thread) and shared by the
Event Search page and the Trip Viewer's "Find moments" box.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from .tasks import run_bg

SETTINGS_INDEX = "search/index"


def default_index_dir() -> str:
    from ..search.command import DEFAULT_INDEX
    return DEFAULT_INDEX


def _signature(index_dir: str) -> tuple:
    p = Path(index_dir)
    if not p.is_dir():
        return (index_dir, 0, 0.0)
    metas = list(p.glob("*.json"))
    return (index_dir, len(metas), max((m.stat().st_mtime for m in metas), default=0.0))


class SearchService:
    def __init__(self):
        self._lock = threading.Lock()
        self.index = None
        self._index_sig = None
        self.embedder = None
        self._emb_key = None
        self._tx = None       # (signature, transcripts) of the last transcripts folder read

    def missing(self) -> list[str]:
        from ..search.models import missing_packages
        return missing_packages()

    def load_index(self, index_dir: str):
        """The index, reloaded only when files in the folder changed. Thread-safe."""
        from ..search.index import Index
        with self._lock:
            sig = _signature(index_dir)
            if self.index is None or sig != self._index_sig:
                self.index = Index(index_dir)
                self._index_sig = sig
            return self.index

    def transcripts(self, folders):
        """Transcripts of the first existing folder in ``folders`` (a path or a
        list), re-read only when its .json files change; None if none exists."""
        from ..search.query import load_transcripts
        if isinstance(folders, (str, Path)):
            folders = [folders]
        d = next((str(f) for f in folders or [] if f and Path(f).is_dir()), None)
        if d is None:
            return None
        files = sorted(Path(d).glob("*.json"))
        sig = (d, len(files), max((f.stat().st_mtime_ns for f in files), default=0))
        if self._tx is None or self._tx[0] != sig:
            self._tx = (sig, load_transcripts(d))
        return self._tx[1]

    def _embedder(self, model_id: str, device: str):
        from ..search.models import Embedder
        key = (model_id, device)
        if self.embedder is None or self._emb_key != key:
            self.embedder = None  # free the old one first
            self.embedder = Embedder(model_id, device)
            self._emb_key = key
        return self.embedder

    def search_async(self, index_dir: str, query: str, *, filters=None, top: int = 40,
                     negative: str | None = None, transcripts_dir=None, boost_said: bool = True,
                     device: str = "auto", combined: str | None = None,
                     on_done: Callable, on_error: Callable[[str], None],
                     on_status: Callable[[str], None] | None = None, jobs=None) -> None:
        """Search on a worker thread; ``on_done((index, moments, seconds))`` on the UI thread.
        ``jobs``: the app's JobManager, so a slow search (first model load) shows
        in the Jobs dock like other long reads. ``transcripts_dir``: a folder or
        a list of candidate folders; the first that exists is used."""
        import time

        def work():
            from ..search.query import map_to_combined, search
            t0 = time.monotonic()
            idx = self.load_index(index_dir)
            if not len(idx):
                raise RuntimeError(f"The index in {index_dir} is empty. Index the card first.")
            with self._lock:
                tx = self.transcripts(transcripts_dir)
                emb = self._embedder(idx.model_id, device)
                moments = search(idx, emb, query, top=top, filters=filters, negative=negative,
                                 transcripts=tx, boost_said=boost_said)
            if combined:
                moments = map_to_combined(moments, combined)
            return idx, moments, time.monotonic() - t0

        if on_status and self.embedder is None:
            on_status("Loading the search model (several seconds; the first time it downloads "
                      "about 1.5 GB)…")
        if jobs is not None:
            jobs.run_task(f"Search: {query[:40]}", lambda _t: work(), on_done, on_error,
                          key="search")
        else:
            run_bg(work, on_done, on_error)


_service: SearchService | None = None


def service() -> SearchService:
    global _service
    if _service is None:
        _service = SearchService()
    return _service
