"""Use a pick on the crack right of the player and drop through it: add a 'script'
waypoint with label 'pick_right' on the tile left of the crack (Fenrock, floor 9:
stand on 32565,31338, the crack is 32566,31338; you land on 32566,31338,10).
Needs a pick (or a multitool that works as one) on F11 set to "use with crosshair".

Tries twice; fails the route when the player is still on the same floor.
"""

from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

PICK_HOTKEY = "f11"
TRIES = 2


def run(bot: Bot) -> Iterator[object]:
    start = bot.position
    for _ in range(TRIES):
        yield bot.press(PICK_HOTKEY)
        yield 0.3  # the crosshair shows
        yield bot.use_tile_next_to_player("right", right=False)
        yield 1.5
        if bot.position[2] != start[2]:
            return
    raise RuntimeError(f"pick_right: still on floor {start[2]} at {start} (pick on {PICK_HOTKEY}?)")
