"""Time-left estimates for progress bars.

The old estimate was ``elapsed / done * left``. That goes wrong in three ways:

* Items differ in cost. On the Map, a clip already in the library or GPS cache
  takes a millisecond, one that must be read off the card takes a lot longer.
  An average over both says "1:20 left" while 300 slow clips remain.
* It never forgets. A slow start (card waking up, the library loading) or a
  stall keeps skewing the rate for the rest of the run.
* Setup counts as work: time spent before the first item made every item look
  slower.

``Eta`` fixes those: it learns a cost per *kind* of item (e.g. ``"read"`` vs
``"cached"``) from the recent items of that kind only, starts its clock when
the items start, and smooths what it shows so the number counts down steadily
instead of jumping on every item. It is thread-safe: a worker thread calls
``done()``, the UI calls ``seconds_left()``.

Items can also be weighted (``plan(read=mb)`` / ``done("read", mb)``), e.g. by
file size when clips run from 20 s to 26 min: the cost is then per unit.

Parallel readers need nothing special: the cost of an item is the wall time
since the previous item finished, so N readers in flight show up as a lower
cost per item.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from typing import Callable

WINDOW = 40  # recent items per kind that set its cost
MIN_SAMPLES = 3  # items of a kind seen before its cost is trusted (fewer if fewer remain)
MIN_SECONDS = 2.0  # no estimate before this much work time
SMOOTH_TAU = 4.0  # seconds: how fast the shown value follows a new estimate


def file_units(path) -> float:
    """Weight of a clip for ``Eta``: its size in MB (decode/read time grows with
    it), at least 1, and 1 if the file can't be read."""
    import os
    try:
        return max(1.0, os.path.getsize(path) / 1e6)
    except (OSError, TypeError, ValueError):
        return 1.0


class Eta:
    def __init__(self, *, window: int = WINDOW, min_samples: int = MIN_SAMPLES,
                 min_seconds: float = MIN_SECONDS, tau: float = SMOOTH_TAU,
                 clock: Callable[[], float] = time.monotonic):
        self.window, self.min_samples, self.min_seconds, self.tau = window, min_samples, min_seconds, tau
        self.clock = clock
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._left: dict[str, float] = {}
            self._costs: dict[str, deque] = {}
            self._t0: float | None = None
            self._last: float | None = None
            self._shown: float | None = None
            self._shown_at: float | None = None
            self._seen: int | None = None

    # ------------------------------------------------------------ worker side
    def plan(self, **left: float) -> None:
        """Items (or units) still to do, per kind (replaces earlier counts of those kinds).
        The clock starts at the first plan, so setup before it doesn't count."""
        with self._lock:
            for k, n in left.items():
                self._left[k] = max(0.0, float(n))
            if self._t0 is None:
                self._t0 = self._last = self.clock()

    def done(self, kind: str = "item", n: float = 1) -> None:
        """``n`` items (or units) of ``kind`` just finished."""
        if n <= 0:
            return
        with self._lock:
            now = self.clock()
            if self._t0 is None:
                self._t0 = self._last = now
            spent = max(0.0, now - self._last)
            self._last = now
            self._costs.setdefault(kind, deque(maxlen=self.window)).append((spent, float(n)))
            if kind in self._left:
                self._left[kind] = max(0.0, self._left[kind] - n)

    def observe(self, done: int, total: int) -> None:
        """Plain count progress (``[i/n]`` lines): one kind of item. A count that
        goes back down is a new phase, so the estimate starts over."""
        with self._lock:
            prev = self._seen
        if prev is not None and done < prev:
            self.reset()
            prev = None
        if prev is None:
            self.plan(item=total - done)
        elif done > prev:
            self.done("item", done - prev)
        self.plan(item=total - done)
        with self._lock:
            self._seen = done

    # ---------------------------------------------------------------- UI side
    def raw(self) -> float | None:
        """Unsmoothed seconds left, or None while there's too little to go on."""
        with self._lock:
            return self._raw(self.clock())

    def _raw(self, now: float) -> float | None:
        if self._t0 is None or now - self._t0 < self.min_seconds:
            return None
        total = longest = 0.0
        for kind, left in self._left.items():
            if not left:
                continue
            costs = self._costs.get(kind)
            if not costs or len(costs) < min(self.min_samples, math.ceil(left)):
                return None  # no idea yet what this kind costs
            units = sum(n for _, n in costs)
            cost = sum(t for t, _ in costs) / units  # seconds per unit
            total += left * cost
            longest = max(longest, cost * units / len(costs))  # one typical item
        # The item in progress has already used part of its cost (at most one
        # item's worth: a stall must not run the estimate down to zero).
        return max(0.0, total - min(now - self._last, longest))

    def seconds_left(self) -> float | None:
        """Smoothed seconds left: counts down between items and eases toward
        each new estimate instead of jumping to it."""
        with self._lock:
            now = self.clock()
            raw = self._raw(now)
            if raw is None:
                self._shown = self._shown_at = None
                return None
            if self._shown is None:
                self._shown = raw
            else:
                dt = max(0.0, now - self._shown_at)
                predicted = max(0.0, self._shown - dt)
                a = 1.0 - math.exp(-dt / self.tau) if self.tau > 0 else 1.0
                self._shown = predicted + a * (raw - predicted)
            self._shown_at = now
            return self._shown

    @property
    def left(self) -> dict[str, float]:
        with self._lock:
            return dict(self._left)
