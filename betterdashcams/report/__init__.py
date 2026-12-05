"""One-click incident report: a PDF for insurance around one moment.

``bdc report CLIP --at SECONDS`` (or ``--time``) writes a folder with
the PDF, the exported clip, full-size stills, the GPS samples as CSV and a
SHA256SUMS.txt for every file. See ``incident.py`` for what goes in it.
"""
from .incident import Incident, build_incident, find_moment

__all__ = ["Incident", "build_incident", "find_moment"]
