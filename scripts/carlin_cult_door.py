"""Pass the Key 3520 door in the crypt under the Carlin graveyard (32398,31804,8),
on the way to and from the Forbidden Temple (Carlin Cults): add a 'script' waypoint
with label 'carlin_cult_door' on the tile beside the door (32399,31804 going in,
32397,31804 going out). Ends on the far side of the door.
Needs Key 3520 on F8 set to "use with crosshair".

The door may be open, closed or locked (it locks again at server save). Steps
into it; when that does not move the player, right-clicks it (opens a closed
door), steps again; then uses the key on it (unlocks and opens a locked door),
steps again. The key also locks a closed door, so the key goes twice.
"""

from collections.abc import Iterator

from moonlight.scripts.scripts import Bot

DOOR_X = 32398
KEY_HOTKEY = "f8"
TRIES = ("walk", "open", "key", "key")


def run(bot: Bot) -> Iterator[object]:
    start = bot.position
    side, key = ("left", "a") if start[0] > DOOR_X else ("right", "d")
    for how in TRIES:
        if how == "open":
            yield bot.use_tile_next_to_player(side)
            yield 0.5
        elif how == "key":
            yield bot.press(KEY_HOTKEY)
            yield 0.3  # the crosshair shows
            yield bot.use_tile_next_to_player(side, right=False)
            yield 0.5
        yield bot.press(key)
        yield 1.0
        if bot.position[:2] != start[:2]:
            break
    else:
        where = f"from {start} (Key 3520 on {KEY_HOTKEY}?)"
        raise RuntimeError(f"carlin cult door: not through {where}")
    yield bot.press(key)  # off the door onto the far side
    yield 1.0
