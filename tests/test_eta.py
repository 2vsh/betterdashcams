"""Time-left estimates (betterdashcams.eta) and where they're used."""

from __future__ import annotations

import pytest

from betterdashcams.eta import Eta, file_units


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def naive(elapsed, done, total):
    return elapsed / done * (total - done)


def test_cached_clips_dont_make_the_estimate_optimistic():
    """Jace's Map: 730 of 1,089 clips came from the library in a blink, the
    359 left must be read off the card at ~0.75 s each (about 4:30 left)."""
    clock = Clock()
    eta = Eta(clock=clock, tau=0)
    eta.plan(read=389, cached=700)
    for i in range(700):
        clock.t += 0.002
        eta.done("cached")
    for i in range(30):
        clock.t += 0.75
        eta.done("read")
    elapsed = clock.t - 100.0
    # The old formula thinks 730 clips took 24 s, so 359 more take ~12 s.
    assert naive(elapsed, 730, 1089) < 15
    assert eta.raw() == pytest.approx(359 * 0.75, rel=0.01)
    assert eta.left == {"read": 359, "cached": 0}


def test_no_estimate_until_a_kind_has_been_seen():
    clock = Clock()
    eta = Eta(clock=clock)
    eta.plan(read=10, cached=10)
    for _ in range(10):
        clock.t += 0.5
        eta.done("cached")
    assert eta.seconds_left() is None  # cached clips say nothing about reads
    for _ in range(3):
        clock.t += 2.0
        eta.done("read")
    assert eta.raw() == pytest.approx(7 * 2.0, rel=0.01)


def test_setup_time_before_the_first_item_is_not_counted():
    clock = Clock()
    clock.t += 30  # loading the library, scanning: no plan yet
    eta = Eta(clock=clock, tau=0)
    eta.plan(item=100)
    for _ in range(10):
        clock.t += 1.0
        eta.done()
    assert eta.raw() == pytest.approx(90.0, rel=0.01)


def test_recent_rate_wins_over_a_slow_start():
    """The first clips (card waking up, model warm-up) were slow; after that
    the estimate follows the recent rate, not the whole-run average."""
    clock = Clock()
    eta = Eta(clock=clock, tau=0, window=20)
    eta.plan(item=200)
    for _ in range(10):
        clock.t += 10.0
        eta.done()
    for _ in range(40):
        clock.t += 1.0
        eta.done()
    assert eta.raw() == pytest.approx(150 * 1.0, rel=0.01)
    assert naive(clock.t - 100, 50, 200) > 400


def test_parallel_readers_show_as_lower_cost():
    """Six readers: one clip waits 6 s, the next five were read meanwhile."""
    clock = Clock()
    eta = Eta(clock=clock, tau=0)
    eta.plan(read=120)
    for i in range(60):
        clock.t += 6.0 if i % 6 == 0 else 0.0
        eta.done("read")
    assert eta.raw() == pytest.approx(60 * 1.0, rel=0.2)


def test_weighted_by_size():
    clock = Clock()
    eta = Eta(clock=clock, tau=0)
    sizes = [100, 100, 100, 2000]  # three short clips, one 26-minute .insv
    eta.plan(clip=sum(sizes))
    for mb in sizes[:3]:
        clock.t += mb * 0.01
        eta.done("clip", mb)
    assert eta.raw() == pytest.approx(2000 * 0.01, rel=0.01)


def test_stall_does_not_run_the_estimate_to_zero():
    clock = Clock()
    eta = Eta(clock=clock, tau=0)
    eta.plan(item=50)
    for _ in range(10):
        clock.t += 1.0
        eta.done()
    clock.t += 60  # stuck on one clip
    assert eta.raw() == pytest.approx(39.0, rel=0.01)


def test_shown_value_counts_down_and_eases():
    clock = Clock()
    eta = Eta(clock=clock, tau=4.0)
    eta.plan(item=100)
    for _ in range(10):
        clock.t += 1.0
        eta.done()
    first = eta.seconds_left()
    assert first == pytest.approx(90, rel=0.01)
    clock.t += 1.0  # nothing finished: still counts down
    assert eta.seconds_left() == pytest.approx(89, abs=0.5)
    # Items suddenly 3x faster: the shown value moves toward it, not in one jump.
    for _ in range(3):
        clock.t += 0.0001
        eta.done()
    for _ in range(40):
        clock.t += 0.33
        eta.done()
    raw = eta.raw()
    shown = eta.seconds_left()
    assert raw < shown < 89


def test_observe_counts_and_restarts_on_a_new_phase():
    clock = Clock()
    eta = Eta(clock=clock, tau=0)
    for i in range(1, 11):
        clock.t += 2.0
        eta.observe(i, 50)
    assert eta.raw() == pytest.approx(40 * 2.0, rel=0.01)
    eta.observe(1, 5)  # count went back down: a new phase
    assert eta.raw() is None


def test_file_units(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"\0" * 3_000_000)
    assert file_units(f) == pytest.approx(3.0)
    assert file_units(tmp_path / "missing.mp4") == 1.0
