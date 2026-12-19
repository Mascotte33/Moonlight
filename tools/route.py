#!/usr/bin/env python3
"""Show, move or delete waypoints of a route file by their GUI numbers.

Usage:
    python tools/route.py show "MountSternumUndeads 30-60" 150-160
    python tools/route.py delete "MountSternumUndeads 30-60" 156-238
    python tools/route.py move "MountSternumUndeads 30-60" 199-335 --after 154
    python tools/route.py insert "MountSternumUndeads 30-60" 0 < waypoints.txt
    python tools/route.py new MyHunt < waypoints.txt
    python tools/route.py buy MyHunt < buy.txt         # one "item, percent" per line
    python tools/route.py path 32369,32220,7 32400,32190,8 > waypoints.txt

``new`` writes a new route from stdin, one waypoint per line:
``x y z [action [label]]`` or, for a waypoint with no sqm, ``action label``.
It refuses a name that already exists. ``insert NAME N`` puts lines in the
same format before waypoint N of an existing route.

``path A B`` prints the walk from A to B in ``new``'s format: a walk every
``--every`` sqm and each floor change. A floor change's kind comes from a
route that already uses that sqm, else it is a guess, marked ``# guess``
(down = stairs, up = ladder; a rope spot shows as ladder: fix it by hand).

``block refill CHECK_SQM --depot D [--bank B] [--shop S]`` prints the refill
part of a hunt: ``check GoToRefill``, ``goto StartHunt``, ``label
GoToRefill``, the walk to the depot (``finddepo``, ``deposit``), the bank
(``bank``), the shop (``trade``) and back to CHECK_SQM, then ``goto
StartHunt``. Paste it at the end of the hunt loop; the hunt must start with
``label StartHunt`` (``--hunt-label``) and the route needs its ``buy`` list.

``block travel --depot D`` prints point 0, the start of a route: ``script
go_to_city`` (jumps to ``From<City>`` of the depot you stand in), then for
each city in ``CITY_DEPOTS`` the walk from its depot to D and ``goto Depot``.
D's own city just goes to ``Depot``. A city with no path (an island no saved
route sails to yet) is left out and named on stderr. A path uses the door
scripts and boat talks the saved routes already make (``route_links``) and
``data/extra_links.csv``;
between free cities (``FREE_CITIES``) a path uses only doors and the free
boats (Thais, Carlin, Ab'Dendriel, Venore, Yalahar), so one route serves free
and premium accounts; a premium city's route takes any boat.

Numbers are the GUI's (0-based) and ranges include both ends. An edit keeps
the old file as ``<route>.json.bak``, checks the new route with the bot's own
loader and then the bot's config (a start waypoint past the end shows there).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

from moonlight.cavebot.route import RouteFileLoader, Waypoint
from moonlight.cavebot.recorder import route_path, save_route, waypoint_json
from moonlight.cavebot.route_plan import (
    CITY_DEPOTS,
    FloorChange,
    FloorMap,
    Link,
    Step,
    find_path,
    load_floor_map,
    nearest_city,
    parse_spot,
)
from moonlight.cavebot.pathing import CostMap
from moonlight.cavebot.route_map import bad_legs, leg_path
from moonlight.core.wiring import MAP_DIR, walk_map_walkable
from moonlight.gui.loop_factory import load_real_config


#: Cities a free account can be in; the rest are premium islands.
FREE_CITIES = ("Venore", "Thais", "Carlin", "AbDendriel", "Kazordoon", "Yalahar")
#: What a free account may say on a link: boats run only between these five
#: (Yalahar is free on the owner's server, 2026-11-28).
FREE_TALK = ("hi", "yes", "thais", "carlin", "ab'dendriel", "venore", "yalahar")


def parse_buy(text: str) -> list[tuple[str, int]]:
    """A buy list: one ``item, percent`` per line, blank lines skipped; exits on a bad line."""
    rows = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        item, _, percent = line.rpartition(",")
        if not item.strip() or not percent.strip().isdigit() or int(percent) > 100:
            sys.exit(f"buy line {line_number}: write item, percent (0..100)")
        rows.append((item.strip(), int(percent)))
    return rows


def _free_action(action: str) -> bool:
    """True for a link action a free account can do: a door, a wait, a free boat talk."""
    kind, _, word = action.partition(" ")
    free_word = word.lower() in FREE_TALK
    return kind in ("script", "wait") or (kind in ("say", "boat") and free_word)


#: Ways the walk map lacks, from the owner's answers (``find_gaps.py`` pictures):
#: ``at_x,at_y,at_z,to_x,to_y,to_z,action`` per line; action is what the bot does
#: on the at sqm (rope, ladder, stairs, shovel, "step w", "boat yalahar", "script
#: door_up"; several joined by ";", e.g. "say hi;say pass;say arena") or "walk"
#: when it just walks over to the to sqm.
EXTRA_LINKS = Path(__file__).resolve().parent.parent / "data" / "extra_links.csv"


def add_extra_links(floors: FloorMap, path: Path = EXTRA_LINKS) -> int:
    """Add *path*'s links to *floors*; how many."""
    if not path.exists():
        return 0
    count = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(",", 6)  # the action may hold commas: "npc Tarak: passage, yes"
        at = (int(parts[0]), int(parts[1]), int(parts[2]))
        to = (int(parts[3]), int(parts[4]), int(parts[5]))
        action = parts[6].strip()
        actions = () if action == "walk" else tuple(a.strip() for a in action.split(";"))
        link = Link(at, to, actions)
        floors.links.setdefault(at, []).append(link)
        count += 1
    return count



def bad_leg_lines(raw: dict[str, Any]) -> list[str]:
    """``map.py check``'s bad legs of route *raw*, one line each: a leg on one
    floor the walk map has no path for. Empty without a walk map."""
    walkable = walk_map_walkable(MAP_DIR)
    if walkable is None:
        return []
    waypoints = RouteFileLoader.parse(raw).waypoints
    ramp = leg_path(CostMap(MAP_DIR / "cost").walkable)
    lines = []
    for i, j in bad_legs(waypoints, leg_path(walkable), ramp):
        a, b = waypoints[i], waypoints[j]
        lines.append(f"leg {i} -> {j}: ({a.x}, {a.y}, {a.z}) -> ({b.x}, {b.y}, {b.z}) no path")
    return lines


def print_bad_legs(name: str, raw: dict[str, Any]) -> int:
    """Print *raw*'s bad legs under *name*, loud; how many. A route is done at 0."""
    lines = bad_leg_lines(raw)
    if lines:
        print(f"{name}: {len(lines)} BAD LEGS (fix before using it; map.py check shows them):")
        for line in lines:
            print(f"  {line}")
    return len(lines)


def _range(text: str) -> tuple[int, int]:
    first, _, last = text.partition("-")
    return int(first), int(last or first)


def _new(name: str) -> None:
    routes_dir = load_real_config().routes_dir
    if route_path(routes_dir, name).exists():
        sys.exit(f"route {name!r} already exists; pick another name")
    waypoints = _read_waypoints()
    path = save_route(routes_dir, name, waypoints)  # raises on a route the bot refuses
    print(f"{path}: {len(waypoints)} waypoints")


def _read_waypoints() -> list[Waypoint]:
    """``new``'s lines from stdin."""
    waypoints = []
    for line in sys.stdin.read().splitlines():
        text = line.partition("#")[0].strip()
        words = text.split(maxsplit=4)
        if not words:
            continue
        if words[0].lstrip("-").isdigit():
            x, y, z = (int(w) for w in words[:3])
            waypoints.append(Waypoint(x, y, z, *words[3:5]))
        else:
            action, _, label = text.partition(" ")
            waypoints.append(Waypoint(0, 0, 0, action, label.strip()))
    return waypoints


def _path(args: argparse.Namespace) -> None:
    floors = load_floor_map(MAP_DIR, load_real_config().routes_dir)
    _print_path(floors, args.route, args.waypoints, args.every)


# doc: docs/prs/route-tools.md#refill-block
def _refill_block(args: argparse.Namespace) -> None:
    """The refill part of a hunt, in ``new``'s format, from the hunt's check sqm."""
    if args.depot is None:
        sys.exit("block refill needs --depot x,y,z (the sqm to look for a free depot from)")
    floors = load_floor_map(MAP_DIR, load_real_config().routes_dir)
    print("check GoToRefill")
    print(f"goto {args.hunt_label}")
    print("label GoToRefill")
    here = args.waypoints
    for stop, actions in (
        (args.depot, ("finddepo", "deposit")),
        (args.bank, ("bank",)),
        (args.shop, ("trade",)),
    ):
        if stop is None:
            continue
        _print_path(floors, here, stop, args.every)
        x, y, z = parse_spot(stop)
        for action in actions:
            # deposit has no tile: it opens the locker finddepo left the bot at
            print("deposit" if action == "deposit" else f"{x} {y} {z} {action}")
        here = stop
    _print_path(floors, here, args.waypoints, args.every)
    print(f"goto {args.hunt_label}")


# doc: docs/prs/city-travel.md#travel-block
def _travel_block(args: argparse.Namespace) -> None:
    """Point 0 in ``new``'s format: one ``From<City>`` block per city depot."""
    if args.depot is None:
        sys.exit("block travel needs --depot x,y,z (the route's depot sqm)")
    goal = parse_spot(args.depot)
    home = nearest_city(*goal)
    if home is None:
        sys.exit(f"{args.depot} is in no city of CITY_DEPOTS")
    floors = load_floor_map(MAP_DIR, load_real_config().routes_dir)
    add_extra_links(floors)  # the boats and crossings the saved routes do not use yet
    free_links = {
        at: [link for link in links if all(map(_free_action, link.actions))]
        for at, links in floors.links.items()
    }
    free_floors = FloorMap(floors.cost, floors.known, free_links)
    print("script go_to_city")
    print(f"label From{home}")
    print("goto Depot")
    for city, depot in CITY_DEPOTS.items():
        if city == home:
            continue
        # A town exit (Kazordoon's doors) can be 100+ sqm off the line between depots.
        free = city in FREE_CITIES and home in FREE_CITIES  # a premium hunt needs premium boats
        walk_map = free_floors if free else floors
        # Two boats can go far outside the box around both depots: then search wider.
        steps = find_path(depot, goal, walk_map, margin=150) or find_path(
            depot, goal, walk_map, margin=700
        )
        if steps is None:
            print(f"no path from {city}: left out", file=sys.stderr)
            continue
        print(f"label From{city}")
        _print_steps(steps, args.every)
        print("goto Depot")


# doc: docs/prs/route-tools.md#path
def _print_path(floors: FloorMap, start: str, goal: str, every_sqm: int) -> None:
    steps = find_path(parse_spot(start), parse_spot(goal), floors)
    if steps is None:
        sys.exit(f"no path from {start} to {goal} on the walk map")
    _print_steps(steps, every_sqm)


def _print_steps(steps: list[Step], every_sqm: int) -> None:
    walked = 0
    for i, step in enumerate(steps):
        if isinstance(step, Link):
            print(*step.at, "stand")
            print(*step.actions, sep="\n")
            print(*step.to, "walk")  # through the door or gate first, not round it
            walked = 0
            continue
        if isinstance(step, FloorChange):
            x, y, z = step.at
            note = "" if step.known else f"  # guess, leads to {step.to}"
            print(f"{x} {y} {z} {step.kind}{note}")
            walked = 0
            continue
        walked += 1
        if walked >= every_sqm or i == len(steps) - 1:
            print(*step)
            walked = 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("show", "delete", "move", "insert", "new", "buy", "path", "block"))
    parser.add_argument(
        "route",
        help="file name in data/waypoints, without .json (path: A as x,y,z; block: refill, travel)",
    )
    parser.add_argument("waypoints", nargs="?", help="N or N-M (path: B; block: the check sqm)")
    parser.add_argument("--after", type=int, help="move: the waypoint the block goes after")
    parser.add_argument("--every", type=int, default=8, help="path, block: sqm between walks")
    parser.add_argument("--depot", help="block: x,y,z to look for a free depot from (travel: the route's depot)")
    parser.add_argument("--bank", help="block: x,y,z next to the banker")
    parser.add_argument("--shop", help="block: x,y,z next to the shop NPC")
    parser.add_argument("--hunt-label", default="StartHunt", help="block: the hunt loop's label")
    args = parser.parse_args()
    if args.command == "new":
        _new(args.route)
        return
    if args.command == "buy":
        _buy(args.route)
        return
    if args.command == "block" and args.route == "travel":
        _travel_block(args)
        return
    if args.waypoints is None:
        parser.error(f"{args.command} needs a second argument")
    if args.command == "path":
        _path(args)
        return
    if args.command == "block":
        if args.route != "refill":
            parser.error("the blocks are refill and travel")
        _refill_block(args)
        return
    path, raw = _route_file(args.route)
    waypoints = raw["waypoints"]
    first, last = _range(args.waypoints)
    block = waypoints[first : last + 1]
    if args.command == "show":
        for index, waypoint in enumerate(block, first):
            print(index, waypoint)
        return
    rest = waypoints[:first] + waypoints[last + 1 :]
    if args.command == "insert":
        new = [waypoint_json(wp) for wp in _read_waypoints()]
        rest = waypoints[:first] + new + waypoints[first:]
    if args.command == "move":
        if args.after is None or first <= args.after <= last:
            parser.error("move needs --after, outside the moved block")
        after = args.after if args.after < first else args.after - len(block)
        rest[after + 1 : after + 1] = block
    raw["waypoints"] = rest
    _save(path, raw)
    print(f"{args.command} {first}-{last}: {len(waypoints)} -> {len(rest)} waypoints")


def _route_file(name: str) -> tuple[Path, dict[str, Any]]:
    path = load_real_config().routes_dir / f"{name}.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, raw: dict[str, Any]) -> None:
    """Write *raw* over *path*, the old file kept as ``.json.bak``."""
    RouteFileLoader.parse(raw)  # raises on a broken route, before the file is touched
    shutil.copy(path, path.with_suffix(".json.bak"))
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    load_real_config()  # raises when the config's start waypoint is now past the end
    print_bad_legs(path.stem, raw)


# doc: docs/prs/make-route.md#buy-command
def _buy(name: str) -> None:
    """The route's buy list from stdin, one ``item, percent`` per line."""
    path, raw = _route_file(name)
    raw["buy"] = [{"item": item, "percent": percent} for item, percent in parse_buy(sys.stdin.read())]
    _save(path, raw)
    print(f"{name}: {len(raw['buy'])} items to buy")


if __name__ == "__main__":
    main()
