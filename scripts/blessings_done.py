"""The end of a blessing tour: back to the profile the character died on.

The bot notes the running profile at every death. This script switches the
whole bot to it (route, healing, targeting) and its route starts from point 0.
With no death noted it holds here: logs every 60 s and never ends. It is only
reached when the tour walked to every NPC; it cannot see whether one refused.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)


#: s the GUI gets to load the profile before the script ends (its poll takes under 1 s).
SWITCH_SECONDS = 5


def run(bot: Bot) -> Iterator[object]:
    if bot.back_to_died_profile() is not None:
        yield SWITCH_SECONDS  # the tour must not start over before the switch
        return
    log.info("blessings done: no profile to go back to")
    while True:
        log.info("blessings done: holding at %s", bot.position)
        yield 60
