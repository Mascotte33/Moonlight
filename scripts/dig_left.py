"""Dig open the hole left of the player with the shovel: add a 'script' waypoint with
label 'dig_left' on the tile next to the hole, then a 'step' waypoint onto the hole.
Needs the shovel on F10 set to "use with crosshair" (Targuna Quest, Morla's cave).
"""

from collections.abc import Iterator

from moonlight.scripts.scripts import Bot


def run(bot: Bot) -> Iterator[object]:
    yield bot.press("f10")
    yield 0.3  # the crosshair shows
    yield bot.use_tile_next_to_player("left", right=False)
    yield 1
