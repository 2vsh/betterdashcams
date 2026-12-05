"""Local, offline speech-to-text for dashcam clips (faster-whisper).

Writes one sidecar per clip (``<stem>.json`` + ``<stem>.srt``) and a
card-wide ``index.jsonl`` with absolute wall-clock times for searching.
"""

from .cli import add_parser, run
from .store import iter_segments, load_transcript, search

__all__ = ["add_parser", "run", "load_transcript", "iter_segments", "search"]
