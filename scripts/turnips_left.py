"""Targuna Quest: give the bunch of turnips to the lonely ram left of the player
(the Reliable Ram mount). Right-clicks the turnips in the backpack ("use with"
crosshair), then left-clicks the ram's tile. Logs and ends when no turnips show.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger("moonlight.scripts.turnips_left")


def run(bot: Bot) -> Iterator[object]:
    spot = bot.find("bunch of turnips")
    if spot is None:
        log.warning("turnips_left: no bunch of turnips on screen (backpack closed?)")
        return
    yield bot.click(*spot, right=True)
    yield 0.3  # the crosshair shows
    yield bot.use_tile_next_to_player("left", right=False)
    yield 1
