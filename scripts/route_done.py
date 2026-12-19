"""Hold here: a one-way route (a blessing tour) has reached its end.

Logs every 60 s and never ends; targeting and healing go on. Stop the bot
or load another profile to go on.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)


def run(bot: Bot) -> Iterator[object]:
    while True:
        log.info("route done: holding at %s", bot.position)
        yield 60
