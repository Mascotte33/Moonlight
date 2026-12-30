"""Point 0 of a blessing tour: buy only what the character lost.

Killed by monsters it loses the regular blessings, killed by players only
Twist of Fate, so the tour depends on what is missing now:

- nothing: back to the hunt at once;
- only Twist of Fate, standing in the Thais temple: jump to label
  ``TwistOfFate`` (the NPC is a few steps away);
- anything else, or the window does not read: the whole tour.
"""

from collections.abc import Iterator

from moonlight.cavebot.route_plan import temple_city
from moonlight.perception.blessings import TWIST
from moonlight.scripts.blessings import missing_blessings
from moonlight.scripts.scripts import Bot

LABEL = "TwistOfFate"


def run(bot: Bot) -> Iterator[object]:
    missing = yield from missing_blessings(bot)
    if missing == [] and bot.has_label("Done"):
        yield bot.goto("Done")
    elif missing == [TWIST] and temple_city(*bot.position) == "Thais" and bot.has_label(LABEL):
        yield bot.goto(LABEL)
