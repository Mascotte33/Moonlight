"""Hold the route here and ask the owner: a spot of the route is not known yet.

The ``label`` waypoint just before names what is missing (``HELP_eggs``).
Logs "need help" every 30 s and never ends; targeting and healing go on.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)


def run(bot: Bot) -> Iterator[object]:
    while True:
        log.warning("need help: route spot unknown, standing at %s", bot.position)
        yield 30
