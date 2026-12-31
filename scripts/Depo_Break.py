"""Depot break: the potion check, then the cavebot stands still 5-14 min.

Add a 'script' waypoint with label 'Depo_Break' (in the depot, say).
Healing, targeting and looting go on; only walking waits. bot.log shows
``script Depo_Break started`` / ``ended``.

Skip one break (the one running, else the next): ``tools/skip_depo_break.sh``,
which creates ``scripts/skip_depo_break``; the break ends and removes it.
"""

import random
import time
from collections.abc import Iterator

from moonlight.scripts.potions import potions_check
from moonlight.scripts.scripts import DEFAULT_SCRIPTS_DIR, Bot

SKIP = DEFAULT_SCRIPTS_DIR / "skip_depo_break"


def run(bot: Bot) -> Iterator[object]:
    end = time.monotonic() + random.uniform(5 * 60, 14 * 60)
    yield from potions_check(bot)
    while time.monotonic() < end:
        if SKIP.exists():
            SKIP.unlink(missing_ok=True)
            return
        yield 1.0
