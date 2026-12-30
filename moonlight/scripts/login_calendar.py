"""The reward calendar the client opens after a login: take the reward, close it.

The calendar covers the game and takes every key: after an account switch the
bot walked against it for 5 minutes and paused, twice in one night (2026-12-29
23:02 and 2026-12-30 03:35). After every login the bot makes itself it is
waited for (:data:`OPEN_WAIT`), every open reward is claimed ("Yes" when the
client asks to replace a running bonus, as the reward run answers) and it is
closed. A calendar that does not open is no failure: no reward was open.

A button that does not answer never keeps the calendar open: the claiming is
given up and it is closed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Generator, Iterable
from typing import TYPE_CHECKING

from moonlight.perception import reward_calendar

if TYPE_CHECKING:
    import numpy as np

__all__ = ["OPEN_WAIT", "run_now", "take_rewards"]

log = logging.getLogger(__name__)

#: Seconds after a login the calendar may take to open.
OPEN_WAIT = 10.0
#: Seconds a click may take to show its answer.
ANSWER_WAIT = 8.0
#: More claims than this in one calendar is a click that does not take.
MAX_CLAIMS = 12
#: Times Close is clicked, then Esc pressed, before giving up.
CLOSE_TRIES = 3
_STEP = 0.5
#: The client's answer to Claim starts to show (the question closes the calendar).
_AFTER_CLAIM = 1.0

Commands = Iterable[Callable[[], object]]
Steps = Generator[Commands | float, None, int]


def take_rewards(
    grab: Callable[[], np.ndarray],
    click: Callable[[int, int], Commands],
    press: Callable[[str], Commands],
    *,
    open_wait: float = OPEN_WAIT,
    clock: Callable[[], float] = time.monotonic,
) -> Steps:
    """Claim every open reward and close the calendar; returns the number claimed.

    Yields commands to send and seconds to wait. *grab* returns the client as
    RGB; *click* takes a pixel of that frame.
    """

    def is_open() -> bool:
        return reward_calendar.calendar_at(grab()) is not None

    def wait(done: Callable[[], bool], seconds: float) -> Generator[float, None, bool]:
        end = clock() + seconds
        while not done():
            if clock() >= end:
                return False
            yield _STEP
        return True

    if not (yield from wait(is_open, open_wait)):
        return 0
    claimed = 0
    buttons = reward_calendar.claim_buttons(grab())
    while buttons and claimed < MAX_CLAIMS:
        before = len(buttons)
        yield click(*buttons[0])
        yield _AFTER_CLAIM
        if not is_open():  # "Replace Active Bonus?"
            yes: list[tuple[int, int]] = []

            def asked(found: list[tuple[int, int]] = yes) -> bool:
                spot = reward_calendar.yes_button(grab())
                if spot is not None:
                    found.append(spot)
                return spot is not None or is_open()

            yield from wait(asked, ANSWER_WAIT)
            if yes:
                log.info("rewards: replacing the running bonus (Yes)")
                yield click(*yes[0])
            if not (yield from wait(is_open, ANSWER_WAIT)):
                log.warning("rewards: the calendar did not come back after Claim")
                claimed += bool(yes)
                break
        # The claimed reward's button goes dark.
        if not (
            yield from wait(
                lambda n=before: len(reward_calendar.claim_buttons(grab())) < n,  # type: ignore[misc]
                ANSWER_WAIT,
            )
        ):
            log.warning("rewards: a Claim click did not take, closing the calendar")
            break
        claimed += 1
        log.info("rewards: claimed a reward after the login")
        buttons = reward_calendar.claim_buttons(grab())
    for _ in range(CLOSE_TRIES):
        close = reward_calendar.close_button(grab())
        if close is None:
            break
        yield click(*close)
        if (yield from wait(lambda: not is_open(), ANSWER_WAIT)):
            break
    if is_open():
        yield press("esc")
        yield _STEP
    if is_open():
        log.warning("rewards: the calendar does not close")
    else:
        log.info("rewards: calendar closed, %d reward(s) claimed", claimed)
    return claimed


def run_now(steps: Steps, sleep: Callable[[float], None] = time.sleep) -> int:
    """Run *steps* to its end here (the login at Start, before the loop runs)."""
    while True:
        try:
            step = next(steps)
        except StopIteration as end:
            return int(end.value)
        if isinstance(step, (int, float)):
            sleep(step)
        else:
            for command in step:
                command()
