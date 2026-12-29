"""The stuck stop counts the time stood in one place."""

from __future__ import annotations

from moonlight.core.stuck_watch import MAX_TICK_SECONDS, STUCK_SECONDS, StuckWatch

GATE = (32695, 31259, 7)


def _stand(watch: StuckWatch, start: float, seconds: int, *, waiting: bool = False) -> bool:
    return any([watch.stuck(start + s, GATE, waiting=waiting) for s in range(seconds)])


def test_five_minutes_around_one_place_is_stuck() -> None:
    watch = StuckWatch()
    for s in range(int(STUCK_SECONDS)):
        # Fights at the gate move the character a few tiles: still one place.
        assert not watch.stuck(float(s), (32695 + s % 4, 31259, 7), waiting=False)
    assert watch.stuck(STUCK_SECONDS, GATE, waiting=False)


def test_walking_on_starts_the_count_again() -> None:
    watch = StuckWatch()
    _stand(watch, 0.0, 299)
    assert not watch.stuck(299.0, (32695, 31253, 7), waiting=False)  # past the guard
    assert not watch.stuck(302.0, (32695, 31253, 7), waiting=False)


def test_another_floor_is_another_place() -> None:
    watch = StuckWatch()
    _stand(watch, 0.0, 299)
    assert not watch.stuck(301.0, (32695, 31259, 8), waiting=False)


def test_a_meant_wait_is_not_counted_but_keeps_the_count() -> None:
    watch = StuckWatch()
    assert not _stand(watch, 0.0, 200)
    assert not _stand(watch, 200.0, 900, waiting=True)  # a 15 min break
    assert not _stand(watch, 1100.0, 95)
    assert _stand(watch, 1195.0, 10)


def test_a_gap_between_loops_is_not_standing_still() -> None:
    watch = StuckWatch()
    watch.stuck(0.0, GATE, waiting=False)
    assert not watch.stuck(4000.0, GATE, waiting=False)
    assert MAX_TICK_SECONDS < STUCK_SECONDS


def test_an_unknown_position_does_not_count() -> None:
    watch = StuckWatch()
    assert not any([watch.stuck(float(s), (0, 0, 0), waiting=False) for s in range(600)])
