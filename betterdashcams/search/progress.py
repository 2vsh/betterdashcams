"""Follow a running `bdc index` job from its output lines (no Qt here, so it is
testable): which phase it is in, model download, clips done / total, failures,
speed and time left. The Event Search page shows this while indexing."""

from __future__ import annotations

import re
from dataclasses import dataclass

_FINDING = re.compile(r"^Finding clips in (.+?)\s*\.*$")
_DOWNLOAD = re.compile(r"^Downloading (\S+): ([\d.,]+) / ([\d.,]+|\?) MB")
_LOADING = re.compile(r"^Loading (\S+) on (.+?)(?: \(the first run.*)?\.*$")
_SELECTED = re.compile(r"^(\d+) videos selected, (\d+) already indexed, (\d+) to do")
_STARTING = re.compile(r"^Indexing \d+ videos?, starting with (\S+)")
_FAILED = re.compile(r"^\[(\d+)/(\d+)\] (\S+): FAILED (.*)")
_CLIP = re.compile(r"^\[(\d+)/(\d+)\] (\S+)\s+(\d+) frames.*?(?:(\d+)x realtime)?\s+eta (\d+) min")
_DONE = re.compile(r"^Indexed (\d+) videos \((\d+) frames\), (\d+) already done, (\d+) failed")
_NO_VIDEOS = re.compile(r"^No videos found")


@dataclass
class IndexProgress:
    phase: str = "Starting…"
    total: int = 0            # clips to index this run
    done: int = 0             # clips handled (indexed or failed)
    failed: int = 0
    already: int = 0          # clips skipped because they were already indexed
    current: str = ""         # clip being worked on (best guess: the next one)
    last: str = ""            # last clip finished
    last_error: str = ""
    realtime: float | None = None  # footage seconds per wall-clock second
    eta_min: float | None = None
    model: str = ""
    device: str = ""
    dl_mb: float | None = None
    dl_total_mb: float | None = None
    finished: bool = False

    @property
    def downloading(self) -> bool:
        return self.phase.startswith("Downloading")

    def feed(self, line: str) -> bool:
        """Read one output line. True if it changed anything."""
        line = line.strip()
        if not line:
            return False
        if m := _FINDING.match(line):
            self.phase = "Finding clips on the card…"
        elif m := _DOWNLOAD.match(line):
            self.phase = "Downloading the search model (first run only)…"
            self.model = m[1]
            self.dl_mb = float(m[2].replace(",", ""))
            self.dl_total_mb = None if m[3] == "?" else float(m[3].replace(",", ""))
        elif m := _LOADING.match(line):
            self.phase = "Loading the search model…"
            self.model, self.device = m[1], m[2]
        elif m := _SELECTED.match(line):
            self.already, self.total = int(m[2]), int(m[3])
            self.phase = "Indexing clips…" if self.total else "Nothing new to index"
        elif m := _STARTING.match(line):
            self.phase = "Indexing clips…"
            self.current = m[1]
        elif m := _FAILED.match(line):
            self.done, self.total = int(m[1]), int(m[2])
            self.failed += 1
            self.last, self.last_error = m[3], m[4]
            self.current = ""
        elif m := _CLIP.match(line):
            self.done, self.total = int(m[1]), int(m[2])
            self.last, self.current = m[3], ""
            if m[5]:
                self.realtime = float(m[5])
            self.eta_min = float(m[6])
            self.phase = "Indexing clips…"
        elif m := _DONE.match(line):
            self.finished = True
            self.phase = f"Finished: {m[1]} indexed, {m[4]} failed"
        elif _NO_VIDEOS.match(line):
            self.finished = True
            self.phase = "No videos found on the card"
        else:
            return False
        if self.done >= self.total > 0:
            self.current = ""
        return True

    def fraction(self) -> float | None:
        """0-1 for the progress bar, None when unknown (busy indicator)."""
        if self.downloading:
            return (self.dl_mb / self.dl_total_mb) if self.dl_total_mb else None
        if self.total:
            return self.done / self.total
        return None
