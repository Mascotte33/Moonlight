"""Targuna Quest: a new character starts saving Morla's eggs from 0.

Put ``script eggs_reset`` once on the way to Aragonia, before the hunt loop:
``data/tortoise_eggs.txt`` is shared by every character, so the last one's 10
would let this one skip the eggs (``eggs_done`` reads it).
"""

import logging
from collections.abc import Iterator
from pathlib import Path

from moonlight.scripts.scripts import Bot

log = logging.getLogger("moonlight.scripts.eggs_reset")

SAVED = Path("data") / "tortoise_eggs.txt"


def run(bot: Bot) -> Iterator[object]:  # noqa: ARG001 - the script shape
    try:
        before = SAVED.read_text().strip()
    except OSError:
        before = "0"
    SAVED.write_text("0")
    log.info("eggs_reset: egg count %s -> 0", before)
    yield from ()
