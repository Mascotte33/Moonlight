"""Targuna Quest: hunt on Aragonia (label ``BelowLevel12``) until the ticked
``tortoise_eggs`` script has saved 10 eggs (``data/tortoise_eggs.txt``), then go on."""

import logging
from collections.abc import Iterator
from pathlib import Path

from moonlight.scripts.scripts import Bot

log = logging.getLogger("moonlight.scripts.eggs_done")

SAVED = Path("data") / "tortoise_eggs.txt"
EGGS = 10


def run(bot: Bot) -> Iterator[object]:
    try:
        n = int(SAVED.read_text())
    except (OSError, ValueError):
        n = 0
    log.info("eggs_done: %d of %d eggs saved", n, EGGS)
    if n < EGGS:
        yield bot.goto("BelowLevel12")
