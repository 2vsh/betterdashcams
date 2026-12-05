"""Find highlight moments in dashcam footage and cut short clips around them.

Signals: hard braking (from the GPS speed embedded in each clip), loud audio
spikes, keywords in `bdc transcribe` transcripts, and clips the camera locked.
"""
from .command import add_parser, run
from .detect import Settings, find_moments

__all__ = ["add_parser", "run", "Settings", "find_moments"]
