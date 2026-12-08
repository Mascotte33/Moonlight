"""Targuna Quest: save Morla's tortoise eggs. Tick it in Cavebot > Scripts.

Every few seconds: when a tortoise egg (``tortoise_egg.png``, cut from the game
view) shows on screen, right-click it; the character walks there and picks it up.
An egg gone a moment later counts as saved in ``data/tortoise_eggs.txt``, which
``eggs_done`` reads to leave the Aragonia hunt.
"""

import logging
from collections.abc import Iterator
from pathlib import Path

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)

EGG = "tortoise_egg.png"
SAVED = Path("data") / "tortoise_eggs.txt"
CHECK_EVERY = 3.0


def saved() -> int:
    try:
        return int(SAVED.read_text())
    except (OSError, ValueError):
        return 0


def run(bot: Bot) -> Iterator[object]:
    bot.run_again_in(CHECK_EVERY)
    spot = bot.find(EGG)
    if spot is None:
        return
    log.info("tortoise_eggs: egg at %s, using it", spot)
    yield bot.click(*spot, right=True)
    yield 3  # walk there and pick it up
    if bot.find(EGG) != spot:
        SAVED.write_text(str(saved() + 1))
        log.info("tortoise_eggs: %d saved", saved())
