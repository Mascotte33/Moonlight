"""The end of a one-way route (a blessing tour).

After a death (``death_recovery``) the route the character died on runs again
from point 0. Otherwise it holds here: logs every 60 s and never ends;
targeting and healing go on. Stop the bot or load another profile to go on.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)


def run(bot: Bot) -> Iterator[object]:
    if bot.back_to_hunt():
        return
    while True:
        log.info("route done: holding at %s", bot.position)
        yield 60
