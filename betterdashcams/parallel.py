"""Run per-clip work on a few threads, results in the original order.

Most per-clip work here waits on the disk (many small reads of an SD card or
USB drive) or on an ffmpeg/ffprobe process, so threads overlap that waiting
even under the GIL. Results always come back in input order, so output files,
logs and progress look exactly as they did when clips were done one by one.

Rules for callers:
* The function run on the pool must not write to the library database: hand
  its result back and write in the calling thread (one SQLite writer).
* Only ``workers`` items are in flight beyond the one being consumed, so a
  cancel (an exception from the consumer, or closing the generator) leaves at
  most that many reads to finish in the background; nothing new starts.
"""

from __future__ import annotations

import os
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable, Iterable, Iterator, TypeVar

T = TypeVar("T")
R = TypeVar("R")


def workers(env: str, default: int, cap: int = 8) -> int:
    """Thread count: ``$env`` if set to a positive number (1 = old serial
    behaviour), else ``default`` limited to ``cap`` and to 2x the cores."""
    try:
        n = int(os.environ.get(env, "0"))
    except ValueError:
        n = 0
    if n > 0:
        return n
    cores = os.cpu_count() or 2
    return max(1, min(default, cap, cores * 2))


def ordered(fn: Callable[[T], R], items: Iterable[T], n: int,
            name: str = "bdc-worker") -> Iterator[tuple[T, R | None, BaseException | None]]:
    """Yield ``(item, result, error)`` for each item, in input order, running
    ``fn`` on up to ``n`` threads with at most ``n`` items read ahead.

    ``error`` is the exception ``fn`` raised (``result`` is then None), so one
    bad clip doesn't stop the rest. With ``n <= 1`` it runs in the caller's
    thread, exactly like a plain loop."""
    if n <= 1:
        for it in items:
            try:
                yield it, fn(it), None
            except Exception as e:  # noqa: BLE001 - handed to the caller
                yield it, None, e
        return
    src = iter(items)
    pool = ThreadPoolExecutor(max_workers=n, thread_name_prefix=name)
    queue: deque[tuple[T, Future]] = deque()
    try:
        for it in src:
            queue.append((it, pool.submit(fn, it)))
            if len(queue) > n:
                break
        while queue:
            it, fut = queue.popleft()
            nxt = next(src, _END)
            if nxt is not _END:
                queue.append((nxt, pool.submit(fn, nxt)))
            try:
                yield it, fut.result(), None
            except Exception as e:  # noqa: BLE001
                yield it, None, e
    finally:
        # A cancelled or failed caller: drop what hasn't started, don't wait
        # for reads already running (a read stuck on a dead card must not
        # hang the job; it ends on its own or with the process).
        pool.shutdown(wait=False, cancel_futures=True)


_END = object()
