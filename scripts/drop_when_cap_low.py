"""Throw away the Cavebot tab's drop items when free capacity is under CAP_BELOW oz.

Tick it on the Scripts tab. It needs "Drop the items" ticked and the items
picked on the Cavebot tab (Settings).
"""

import random
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

#: Free capacity (the "Cap:" number, oz) under which the items are dropped.
CAP_BELOW = 100
#: Seconds between two checks.
CHECK_EVERY = 30
#: Under this free capacity (oz) the items are dropped far more often ...
CAP_VERY_LOW = 20
#: ... every this many seconds (random in between); owner 2026-12-04.
VERY_LOW_EVERY = (5.0, 10.0)
#: Under this free capacity (oz) the items are dropped at once, checked every
#: ALMOST_FULL_EVERY seconds (owner 2026-12-04).
CAP_ALMOST_FULL = 5
ALMOST_FULL_EVERY = 1.0


def run(bot: Bot) -> Iterator[object]:
    cap = bot.free_cap
    if cap is not None and cap < CAP_BELOW:
        yield bot.drop_items()
    if cap is not None and cap < CAP_ALMOST_FULL:
        bot.run_again_in(ALMOST_FULL_EVERY)
    elif cap is not None and cap < CAP_VERY_LOW:
        bot.run_again_in(random.uniform(*VERY_LOW_EVERY))
    else:
        bot.run_again_in(CHECK_EVERY)
