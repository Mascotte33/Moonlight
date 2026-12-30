"""Before a blessing tour: at least 80 health and 80 mana potions, else go shopping.

Stands at the start of the tour. With enough of both the route goes on; with
too few it jumps to label ``BuyPotions`` (walk to the shop, ``trade``, back
to this script). Still too few after ``MAX_TRIPS`` trips: the character holds
in town. A count that does not read counts as too few before the first trip
and as enough after it.
"""

import logging
from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

log = logging.getLogger(__name__)

NEEDED = {"health": 80, "mana": 80}
MAX_TRIPS = 2
SHOP = "BuyPotions"
READS = 3


def run(bot: Bot) -> Iterator[object]:
    trips = bot.memory.get("blessing_potions", 0)
    for _ in range(READS):
        got = {kind: bot.count(kind) for kind in NEEDED}
        if None not in got.values():
            break
        yield 1
    short = [k for k, n in got.items() if (trips == 0 if n is None else n < NEEDED[k])]
    text = ", ".join(f"{kind} {'?' if n is None else n}" for kind, n in got.items())
    if not short:
        bot.memory.pop("blessing_potions", None)
        log.info("blessing potions: %s: enough, going", text)
        return
    if trips < MAX_TRIPS and bot.has_label(SHOP):
        bot.memory["blessing_potions"] = trips + 1
        log.info("blessing potions: %s, need %s: shopping", text, NEEDED)
        yield bot.goto(SHOP)
        return
    bot.memory.pop("blessing_potions", None)
    while True:
        log.warning("blessing potions: %s, need %s: not leaving town", text, NEEDED)
        yield 60
