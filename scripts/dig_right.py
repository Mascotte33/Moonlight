"""Dig open the hole right of the player with the shovel: add a 'script' waypoint with
label 'dig_right' on the tile next to the hole, then a 'step' waypoint onto the hole.
Needs the shovel on F8 set to "use with crosshair" (Targuna Quest, Morla's cave).
"""

from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

SHOVEL = "f8"


def run(bot: Bot) -> Iterator[object]:
    yield bot.press(SHOVEL)
    yield 0.3  # the crosshair shows
    yield bot.use_tile_next_to_player("right", right=False)
    yield 1
