"""The depot's potion check: the potions of his level, the old kind into the stash.

The only place the potion kind changes (owner 2026-12-31: never in a hunt). It runs
at the start of the depot break, before the shop, and does nothing away from a locker.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Iterator

from moonlight.cavebot.town import STASH, find_picture
from moonlight.scripts.scripts import Bot

__all__ = ["potions_check"]

log = logging.getLogger(__name__)

#: Right-clicks on the locker before the check gives up.
OPEN_TRIES = 3
#: Seconds for the locker's windows to open.
OPEN_WAIT = 2.0
#: Seconds (random in between) between two drags.
DRAG_WAIT = (1.2, 1.8)
#: Drags of one item that moved nothing before it is left in the backpack.
SAME_TRIES = 3
#: The most stacks one check moves.
MAX_DRAGS = 40


def potions_check(bot: Bot) -> Iterator[object]:
    """Change to the potions of his level and drag the other kind onto the stash."""
    if bot.locker() is None and find_picture(bot.grab(), STASH) is None:
        log.info("potions check: not at a locker, nothing changes")
        return
    old = [name for name in bot.pick_potions() if bot.find_in_backpacks(name)]
    if not old:
        log.info("potions check: no old potions in the backpacks")
        return
    for _ in range(OPEN_TRIES):
        if find_picture(bot.grab(), STASH) is not None:
            break
        locker = bot.locker()
        if locker is None:
            break
        yield bot.click(*locker, right=True)
        yield OPEN_WAIT
    drags = 0
    for name in old:
        before, same = len(bot.find_in_backpacks(name)), 0
        while before and same < SAME_TRIES and drags < MAX_DRAGS:
            stash, spots = find_picture(bot.grab(), STASH), bot.find_in_backpacks(name)
            if stash is None:
                log.warning("potions check: no stash on screen, %s stays", name)
                bot.notice("old potions not deposited: no stash on screen")
                return
            if spots:
                yield bot.drag(spots[-1], stash)  # the last slot first: no other stack moves
                yield random.uniform(*DRAG_WAIT)
                drags += 1
            left = len(bot.find_in_backpacks(name))
            same = same + 1 if left >= before else 0
            before = left
        if before:
            log.warning("potions check: %d stacks of %s stay in the backpack", before, name)
            bot.notice(f"{name} not deposited")
        else:
            log.info("potions check: %s deposited", name)
