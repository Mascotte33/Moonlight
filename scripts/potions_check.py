"""Potion check: change to the potions of his level, put the old kind in the depot.

``Depo_Break`` runs it first, so every route's depot pause has it. On its own: a
'script' waypoint with label 'potions_check' next to an open or picked locker.
"""

from collections.abc import Iterator

from moonlight.scripts.potions import potions_check
from moonlight.scripts.scripts import Bot


def run(bot: Bot) -> Iterator[object]:
    yield from potions_check(bot)
