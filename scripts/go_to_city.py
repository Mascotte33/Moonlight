"""Point 0: jump the route to label ``From<City>`` of the city depot you stand in.

The route's first waypoint is ``script go_to_city``; ``python tools/route.py
block travel --depot x,y,z`` prints it with one ``From<City>`` block per city
that walks to the route's depot. Standing in no known depot fails the script
(bot.log names the position) and the route goes on to its own city's block.
On another floor of the depot (Thais depot -1 is floor 8) it jumps to
``From<City>Floor<z>`` when the route has it: the way to the depot's own
floor, ending in ``goto From<City>``.

On a starter island (Targuna) it jumps to ``From<Island>`` when the route
has it: the way to the ship to the main continent (2026-12-29: a level 46
character stood in Targuna's depot and tried to walk to Edron).

In a city's temple (where a dead character comes back) it jumps to
``Temple<City>`` when the route has it: the walk from the temple to the
city's depot, ending in ``goto From<City>`` (or ``goto Depot``).
# doc: docs/prs/death-recovery.md#temples
"""

from collections.abc import Iterator

from moonlight.cavebot.route_plan import CITY_DEPOTS, nearest_city, nearest_island, temple_city
from moonlight.scripts.scripts import Bot


def run(bot: Bot) -> Iterator[object]:
    temple = temple_city(*bot.position)
    if temple is not None and bot.has_label(f"Temple{temple}"):
        yield bot.goto(f"Temple{temple}")
        return
    city = nearest_city(*bot.position)
    if city is None:
        island = nearest_island(*bot.position)
        if island is not None and bot.has_label(f"From{island}"):
            yield bot.goto(f"From{island}")  # a new character's first trip off its island
            return
        raise RuntimeError(f"not in a known city depot or temple at {bot.position}")
    z = bot.position[2]
    floor_block = f"From{city}Floor{z}"
    if z != CITY_DEPOTS[city][2] and bot.has_label(floor_block):
        yield bot.goto(floor_block)  # another depot floor: its own way to the city block
    else:
        yield bot.goto(f"From{city}")
