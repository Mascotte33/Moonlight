#!/usr/bin/env python3
"""Make a one-way route that talks to NPCs in turn (a blessing tour), for testing in the game.

Usage:
    python tools/make_tour.py SPEC.json                 # every tour in the spec
    python tools/make_tour.py SPEC.json --only BlessingsFree

The spec is a list of tours::

    [{"name": "BlessingsFree", "start": "Carlin", "end": "Thais",
      "stops": [[32358, 31682, 6, "Humphrey: embrace, yes"], ...]}]

Each stop is the sqm the bot talks from (next to the NPC's home sqm) and an
``npc`` label: the NPC's name, a colon and the words after ``hi``. The route
gets the travel block (point 0: from any city to the ``start`` city's depot),
then walks the walk map, with ``data/extra_links.csv`` (boats, teleports,
levitate), from stop to stop and on to the ``end`` city's depot, where it
holds with ``script route_done``. ``fixes`` (optional) correct the walk
map's floor-change guesses: ``[x, y, z, guessed action, x2, y2, z2, action]``
(a ninth item is a ``step`` key). Floor changes no saved route uses are still
guesses: they are printed, watch them on the first run. A route file that
exists is left alone.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_hunt  # noqa: E402

from moonlight.cavebot.route import RouteError, RouteFileLoader  # noqa: E402
from moonlight.cavebot.route_plan import (  # noqa: E402
    CITY_DEPOTS,
    find_path,
    known_floor_kinds,
    load_floor_map,
)
from moonlight.core.wiring import MAP_DIR  # noqa: E402

route_tool = make_hunt.route_tool

#: How far a leg may stray from the line between its ends: boats sail far.
MARGIN = 600


def tour_lines(spec: dict[str, Any], floors: Any, every: int) -> list[str]:
    """``route.py new``'s lines for *spec*: travel block, the stops, the end depot."""
    start, end = make_hunt.TOWNS[spec["start"]][0], make_hunt.TOWNS[spec["end"]][0]
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        route_tool._travel_block(
            argparse.Namespace(depot=",".join(map(str, CITY_DEPOTS[spec["start"]])), every=every)
        )
    text = ["script targeting_on", *out.getvalue().splitlines()]
    text += ["label Depot", f"{start[0]} {start[1]} {start[2]} stand"]
    here = start
    for x, y, z, talk in spec["stops"]:
        stop = (x, y, z)
        steps = find_path(here, stop, floors, margin=MARGIN)
        if steps is None:
            raise ValueError(f"no walk from {here} to {talk.partition(':')[0]} at {stop}")
        text += make_hunt.steps_lines(steps, every)
        text += [f"{x} {y} {z} stand", f"npc {talk}"]
        here = stop
    steps = find_path(here, end, floors, margin=MARGIN)
    if steps is None:
        raise ValueError(f"no walk from {here} to the {spec['end']} depot")
    text += make_hunt.steps_lines(steps, every)
    text += [f"{end[0]} {end[1]} {end[2]} stand", "label Done", "script route_done"]
    return text


def apply_fixes(waypoints: list[dict[str, Any]], fixes: list[list[Any]]) -> int:
    """Put each fix's sqm and action on the waypoints it names; how many changed."""
    table = {tuple(f[:4]): f[4:] for f in fixes}
    changed = 0
    for wp in waypoints:
        fix = table.get((wp.get("x"), wp.get("y"), wp.get("z"), wp.get("action")))
        if fix is None:
            continue
        wp.clear()
        wp.update({"x": fix[0], "y": fix[1], "z": fix[2], "action": fix[3]})
        if len(fix) > 4:
            wp["label"] = fix[4]
        changed += 1
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("spec", type=Path)
    parser.add_argument("--only", action="append", help="make only these tours (by name)")
    parser.add_argument("--every", type=int, default=8, help="sqm between walks")
    args = parser.parse_args()
    tours = json.loads(args.spec.read_text(encoding="utf-8"))
    if args.only:
        tours = [t for t in tours if t["name"] in args.only]
    routes_dir = Path(route_tool.load_real_config().routes_dir)
    floors = load_floor_map(MAP_DIR, routes_dir)
    make_hunt.add_extra_links(floors)
    known = known_floor_kinds(routes_dir)
    for spec in tours:
        route_file = routes_dir / f"{spec['name']}.json"
        if route_file.exists():
            print(f"{spec['name']}: already there, left alone")
            continue
        try:
            waypoints = make_hunt.waypoints_of(tour_lines(spec, floors, args.every))
            apply_fixes(waypoints, spec.get("fixes", []))
            route = {"name": spec["name"], "waypoints": waypoints, "buy": []}
            RouteFileLoader.parse(route)
        except (ValueError, RouteError) as exc:
            print(f"{spec['name']}: NOT MADE: {exc}", flush=True)
            continue
        route_file.write_text(json.dumps(route, indent=2), encoding="utf-8")
        guesses = make_hunt.guesses(waypoints, known)
        print(
            f"{spec['name']}: {len(waypoints)} waypoints, {len(guesses)} floor changes not confirmed"
        )
        for guess in guesses:
            print(f"  {guess}")
        route_tool.print_bad_legs(spec["name"], route)


if __name__ == "__main__":
    main()
