"""Targuna Quest: save Morla's tortoise eggs. Tick it in Cavebot > Scripts.

Every few seconds: when a tortoise egg (``tortoise_egg.png``, cut from the game
view) shows on screen, switch targeting off (a fight would walk the character
away), right-click the egg (the character walks there and picks it up) and wait
for it to vanish, then switch targeting back on. A vanished egg counts as saved
in ``data/tortoise_eggs.txt``, which ``eggs_done`` reads to leave the hunt.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

from moonlight.scripts.scripts import Bot

log = logging.getLogger("moonlight.scripts.tortoise_eggs")

EGG = "tortoise_egg.png"
SAVED = Path("data") / "tortoise_eggs.txt"
CHECK_EVERY = 3.0
#: Morla wants 10; past that the script stops looking (and stops holding the route).
ENOUGH = 10
#: Seconds to wait for the egg to vanish: the walk there, at most half a screen.
PICK_UP_WITHIN = 8.0
POLL = 0.5


def saved() -> int:
    try:
        return int(SAVED.read_text())
    except (OSError, ValueError):
        return 0


def run(bot: Bot) -> Iterator[object]:
    bot.run_again_in(CHECK_EVERY)
    if saved() >= ENOUGH:
        return
    spot = bot.find(EGG)
    if spot is None:
        return
    log.info("tortoise_eggs: egg at %s, using it", spot)
    yield bot.targeting(False)
    yield bot.click(*spot, right=True)
    waited = 0.0
    while waited < PICK_UP_WITHIN:
        yield POLL
        waited += POLL
        if bot.find(EGG) is None:
            SAVED.write_text(str(saved() + 1))
            log.info("tortoise_eggs: egg saved, %d so far", saved())
            break
    else:
        log.info("tortoise_eggs: the egg is still there after %.0f s", PICK_UP_WITHIN)
    yield bot.targeting(True)
