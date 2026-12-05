"""Trip viewer model: one seamless timeline over raw clips or a combined video,
plus the events to mark on it. Pure Python; the GUI is gui/pages/viewer.py."""

from .markers import Marker, TripData, load_trip_data
from .timeline import Segment, Timeline, from_clips, from_combined, mp4_duration

__all__ = ["Marker", "Segment", "Timeline", "TripData", "from_clips", "from_combined",
           "load_trip_data", "mp4_duration"]
