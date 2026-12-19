"""Quest level gate: below level 10 jump to label ``BelowLevel10``, else go on.

Put ``script below_level_10`` where the route checks; the route's
``BelowLevel10`` label starts the hunt that loops back to the check.
An unread level counts as below (the hunt goes on; Skills window closed?).
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)


def run(bot: Bot) -> Iterator[object]:
    level = bot.level()
    if level is None or level < 10:
        log.info("below_level_10: level %s, hunting on", level)
        yield bot.goto("BelowLevel10")
    else:
        log.info("below_level_10: level %s, going on", level)
