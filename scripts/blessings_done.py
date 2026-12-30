"""The end of a blessing tour: with every blessing bought, back to the hunt.

Reads the Blessings window. All there: the route the character died on runs
again (``death_recovery``), or else the whole profile it died on (noted at
every death). One missing, or the window does not read: an alert, and the
character holds here. With no death noted it holds too.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.blessings import missing_blessings
from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)

#: s the GUI gets to load the profile before the script ends (its poll takes under 1 s).
SWITCH_SECONDS = 5


def run(bot: Bot) -> Iterator[object]:
    missing = yield from missing_blessings(bot)
    if missing == []:
        if bot.back_to_hunt():
            return
        if bot.back_to_died_profile() is not None:
            yield SWITCH_SECONDS  # the tour must not start over before the switch
            return
        text = "all blessings bought, no profile to go back to: waiting here"
    elif missing is None:
        text = "blessing tour done, but the Blessings window did not read: waiting here"
    else:
        text = f"blessing tour done, still missing {', '.join(missing)}: waiting here"
    bot.notice(text)
    while True:
        log.info("%s (at %s)", text, bot.position)
        yield 60
