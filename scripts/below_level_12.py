"""Quest level gate: below level 12 jump to label ``BelowLevel12``, else go on.

Put ``script below_level_12`` where the route checks; the route's
``BelowLevel12`` label starts the hunt that loops back to the check.
An unread level counts as below (the hunt goes on; Skills window closed?).
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)


def run(bot: Bot) -> Iterator[object]:
    level = bot.level()
    if level is None or level < 12:
        log.info("below_level_12: level %s, hunting on", level)
        yield bot.goto("BelowLevel12")
    else:
        log.info("below_level_12: level %s, going on", level)
