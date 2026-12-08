"""Climb up the rope spot right of the player: add a 'script' waypoint with label
'rope_right' on the tile next to the rope spot.
Needs the rope on F9 set to "use with crosshair" (Targuna Quest, Morla's cave).
"""

from collections.abc import Iterator

from moonlight.scripts.scripts import Bot


def run(bot: Bot) -> Iterator[object]:
    yield bot.press("f9")
    yield 0.3  # the crosshair shows
    yield bot.use_tile_next_to_player("right", right=False)
    yield 1
