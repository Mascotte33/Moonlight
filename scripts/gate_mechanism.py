"""Use a Yalahar quarter gate's mechanism: add a 'script' waypoint with label
'gate_mechanism' on the tile in front of the gate, then the next waypoint on the
other side. The mechanism (a golden lever on the wall beside the gate) teleports
you past the gate once the In Service of Yalahar Quest gave access; without it
the client says "The gate mechanism won't move".

Right-clicks the tiles round the player, sides first, then corners, and stops
when the player moved more than one sqm (teleported). Using a wall or floor
tile does nothing, so the clicks that miss are harmless.
"""

from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

ORDER = ("left", "right", "up", "down", "up_left", "up_right", "down_left", "down_right")


def _moved(start: tuple[int, int, int], now: tuple[int, int, int]) -> bool:
    if now == (0, 0, 0):
        return False
    return now[2] != start[2] or max(abs(now[0] - start[0]), abs(now[1] - start[1])) > 1


def run(bot: Bot) -> Iterator[object]:
    start = bot.position
    for direction in ORDER:
        yield bot.use_tile_next_to_player(direction)
        yield 1.0  # the teleport shows on the next minimap reads
        if _moved(start, bot.position):
            return
    raise RuntimeError(f"gate mechanism: not teleported from {start} (no quest access?)")
