#!/usr/bin/env python3
"""Make a hunt route and its profile from the spawn data, for testing in the game.

Usage:
    python tools/make_hunt.py SPEC.json            # every hunt in the spec
    python tools/make_hunt.py SPEC.json --only BogRaiders

The spec is a list of hunts::

    [{"name": "BogRaiders", "min_level": 50, "max_level": 110,
      "spots": [["*", "Bog Raiders - Route"]], "template": "Yalahar Elves"}]

``spots`` are [monster, place] pairs looked up in ``data/spawns.json``: the
monster ``*`` takes every monster of that place; a place starting with ``=``
must match whole, else it is a part of the place's name; ``near`` ([x, y,
radius]) keeps only spawns that close. The hunt keeps the densest spawns on
one floor (``--radius`` sqm around the busiest spawn), walks them in a loop
from the one nearest the depot, and picks the nearest city depot the walk
map reaches. The route gets the travel block, the hunt loop, the refill
(depot, bank, shop) and the buy list; the profile is the template's with
the hunt's monsters to attack, the route, the levels, Cavebot Rotate off and
the route status "unknown". Floor changes no saved route uses are guesses:
they are listed per hunt, watch them on the first run. Nothing that exists
is overwritten.

"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import math
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from moonlight.cavebot.route import NO_TILE, RouteError, RouteFileLoader  # noqa: E402
from moonlight.cavebot.route_plan import (  # noqa: E402
    CITY_DEPOTS,
    SPAWNS_FILE,
    FloorMap,
    Link,
    find_path,
    known_floor_kinds,
    load_floor_map,
)
from moonlight.core.wiring import MAP_DIR  # noqa: E402

_spec = importlib.util.spec_from_file_location("route_tool", ROOT / "tools" / "route.py")
assert _spec is not None and _spec.loader is not None
route_tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(route_tool)

Spot = tuple[int, int, int]

#: Per city: the sqm to look for a free depot from, the bank sqm, the shop sqm.
#: Free cities come from the saved routes; the others from the client's map
#: markers (the building, not the NPC: watch them on the first run).
TOWNS: dict[str, tuple[Spot, Spot | None, Spot | None]] = {
    "Venore": ((32922, 32072, 7), (33019, 32053, 6), (32971, 32085, 6)),
    "Thais": ((32347, 32227, 8), (32344, 32226, 7), (32399, 32220, 7)),
    "Carlin": ((32335, 31781, 8), (32326, 31782, 7), (32346, 31828, 7)),
    "Kazordoon": ((32661, 31908, 8), (32650, 31905, 8), (32631, 31917, 5)),
    "Yalahar": ((32788, 31247, 7), (32824, 31249, 7), (32789, 31238, 5)),
    "Edron": ((33169, 31812, 7), (33172, 31807, 7), (33247, 31841, 7)),
    "Darashia": ((33214, 32455, 7), (33220, 32391, 7), (33221, 32403, 7)),
    "Ankrahmun": ((33127, 32843, 7), (33128, 32828, 7), (33128, 32828, 7)),
    "PortHope": ((32623, 32746, 7), (32629, 32749, 7), (32629, 32749, 7)),
    "LibertyBay": ((32327, 32835, 7), (32337, 32838, 7), (32346, 32810, 7)),
    "Svargrond": ((32263, 31140, 7), (32303, 31133, 7), (32303, 31133, 7)),
    "Issavi": ((33920, 31480, 7), (33947, 31508, 7), (33911, 31512, 7)),
    "Farmine": ((33019, 31460, 10), (33012, 31492, 10), (33010, 31534, 10)),
    # depot underground, bank = the machine Eighty there, trader Rock In A Hard Place up (TibiaWiki)
    "GrayBeach": ((33447, 31313, 8), (33452, 31309, 8), (33458, 31303, 6)),
}
#: Cities whose shop and bank sqm are the saved routes' (the rest: markers).
KNOWN_TOWNS = ("Venore", "Thais", "Carlin", "Kazordoon", "Yalahar")
#: A saved route per depot city whose travel block (point 0 up to ``label
#: StartHunt``) replaces the generated one: it uses the doors, boats and floor
#: changes a hunt already walks, where the generated one guesses.
TRAVEL_FROM = {
    "Venore": "DarkCathedral 30-60",
    "Yalahar": "YalaharElves 35-60",
    "Thais": "MountSternumCyclops 30-60",
    "Carlin": "ForestFuryCarlin 40-80",
}  # Kazordoon: Mount Sternum Undeads' block jumps into its own refill walk
#: Floor change actions; one a saved route does not use the same way is a guess.
FLOOR_ACTIONS = ("stairs", "ladder", "rope", "step")


#: Ways the walk map lacks, from the owner's answers (``find_gaps.py`` pictures):
#: ``at_x,at_y,at_z,to_x,to_y,to_z,action`` per line; action is what the bot does
#: on the at sqm (rope, ladder, stairs, shovel, "step w", "boat yalahar", "script
#: door_up"; several joined by ";", e.g. "say hi;say pass;say arena") or "walk"
#: when it just walks over to the to sqm.
EXTRA_LINKS = ROOT / "data" / "extra_links.csv"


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


@dataclass
class Hunt:
    name: str
    min_level: int
    max_level: int
    spots: list[list[Any]]
    template: str = "Yalahar Elves"
    buy: list[list[Any]] = field(default_factory=list)
    town: str = ""  # the depot city; empty: the nearest one the walk map reaches


def spawns_of(data: list[dict[str, Any]], spots: list[list[Any]]) -> tuple[list[Spot], set[str]]:
    """The spawn sqm and monster names the spec's [monster, place(, near)] pairs pick."""
    points: list[Spot] = []
    names: set[str] = set()
    for pair in spots:
        monster, place = pair[0], pair[1]
        near = pair[2] if len(pair) > 2 else None
        for entry in data:
            name = entry["monster"]["name"]
            if monster != "*" and name.lower() != monster.lower():
                continue
            for spot in entry["spots"]:
                where = spot["locationName"].strip()
                if place.startswith("="):
                    if where.lower() != place[1:].lower():
                        continue
                elif place.lower() not in where.lower():
                    continue
                picked = [
                    (s["x"], s["y"], s["z"])
                    for s in spot["spawns"]
                    if near is None or math.dist((s["x"], s["y"]), near[:2]) <= near[2]
                ]
                if picked:
                    names.add(name)
                    points += picked
    return points, names


def areas(points: list[Spot], radius: int) -> list[list[Spot]]:
    """Per floor, the spawns within *radius* sqm of that floor's busiest spawn; busiest first."""

    def around(p: Spot) -> int:
        return sum(1 for q in points if q[2] == p[2] and math.dist(p[:2], q[:2]) <= radius)

    out = []
    for z in {p[2] for p in points}:
        best = max((p for p in points if p[2] == z), key=around)
        out.append([q for q in points if q[2] == z and math.dist(best[:2], q[:2]) <= radius])
    return sorted(out, key=len, reverse=True)


def stops(points: list[Spot], grid: int) -> list[Spot]:
    """One stop per *grid* x *grid* sqm cell that has spawns: the cell's middle spawn."""
    cells: dict[tuple[int, int], list[Spot]] = {}
    for p in points:
        cells.setdefault((p[0] // grid, p[1] // grid), []).append(p)
    out = []
    for cell in cells.values():
        mx = sum(p[0] for p in cell) / len(cell)
        my = sum(p[1] for p in cell) / len(cell)
        out.append(min(cell, key=lambda p: math.dist(p[:2], (mx, my))))
    return out


def tour(points: list[Spot], start: Spot) -> list[Spot]:
    """The stops in nearest-next order from the one nearest *start*."""
    left = list(points)
    here = min(left, key=lambda p: math.dist(p[:2], start[:2]))
    order = [here]
    left.remove(here)
    while left:
        here = min(left, key=lambda p: math.dist(p[:2], here[:2]))
        order.append(here)
        left.remove(here)
    return order


def steps_lines(steps: list[Any], every: int) -> list[str]:
    """``route.py``'s text for a found path (guesses keep their ``# guess`` note)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        route_tool._print_steps(steps, every)
    return out.getvalue().splitlines()


def waypoints_of(lines: list[str]) -> list[dict[str, Any]]:
    """``route.py new``'s lines as route file waypoints."""
    out: list[dict[str, Any]] = []
    for line in lines:
        text = line.partition("#")[0].strip()
        words = text.split(maxsplit=4)
        if not words:
            continue
        if words[0].lstrip("-").isdigit():
            wp: dict[str, Any] = {"x": int(words[0]), "y": int(words[1]), "z": int(words[2])}
            wp["action"] = words[3] if len(words) > 3 else "walk"
            if len(words) > 4:
                wp["label"] = words[4]
            out.append(wp)
        else:
            action, _, label = text.partition(" ")
            wp = {"action": action, "label": label.strip()}
            if action not in NO_TILE:  # a boat or npc talk: done on the sqm before it
                last = next(w for w in reversed(out) if "x" in w)
                wp = {"x": last["x"], "y": last["y"], "z": last["z"], **wp}
            out.append(wp)
    return out


def pick_town(floors: FloorMap, start: Spot, town: str = "") -> tuple[str, list[Any]] | None:
    """The nearest city (by walk) whose depot the walk map reaches from *start*, or *town*."""
    by_line = sorted(TOWNS, key=lambda c: math.dist(TOWNS[c][0][:2], start[:2]))
    found = []
    for city in [town] if town else by_line[:3]:
        steps = find_path(start, TOWNS[city][0], floors, margin=400 if town else 200)
        if steps is not None:
            found.append((len(steps), city, steps))
    if not found:
        return None
    _, city, steps = min(found, key=lambda t: t[0])
    return city, steps


def reachable_stops(first: Spot, all_stops: list[Spot], walks: Any) -> list[Spot]:
    """*first*, then the other stops *walks* (first, stop) says the walk map reaches."""
    return [first] + [p for p in all_stops if p != first and walks(first, p)]


def build(
    hunt: Hunt, data: list[dict[str, Any]], floors: FloorMap, radius: int, every: int
) -> dict[str, Any]:
    """The route file for *hunt*, plus a report: {"route", "monsters", "city", "guesses", ...}."""
    points, monsters = spawns_of(data, hunt.spots)
    if not points:
        raise ValueError("no spawns found for its spots")
    town = None
    for area in areas(points, radius)[:2]:  # the busiest floor first; a floor of a few spawns: no
        if len(area) < 5:
            break
        hunt_stops = stops(area, 8)
        centre = (sum(p[0] for p in area) / len(area), sum(p[1] for p in area) / len(area))
        for near_centre in sorted(hunt_stops, key=lambda p: math.dist(p[:2], centre))[:6]:
            town = pick_town(floors, near_centre, hunt.town)
            if town is not None:
                # spawns in a closed cage or pocket: left out, not walked to
                hunt_stops = reachable_stops(
                    near_centre, hunt_stops, lambda a, b: find_path(a, b, floors) is not None
                )
                break
        if town is not None:
            break
    if town is None:
        raise ValueError("no city depot reachable on the walk map")
    city, _ = town
    depot, bank, shop = TOWNS[city]
    order = tour(hunt_stops, depot)
    loop: list[str] = []
    kept = [order[0]]
    for nxt in order[1:] + [order[0]]:
        steps = find_path(kept[-1], nxt, floors)
        if steps is None:
            continue  # a stop the walk map cannot reach from the last one: left out
        loop += steps_lines(steps, every)
        kept.append(nxt)
    start = order[0]
    text: list[str] = []
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        route_tool._travel_block(
            argparse.Namespace(depot=",".join(map(str, CITY_DEPOTS[city])), every=every)
        )
    travel = out.getvalue().splitlines()
    text += ["script targeting_off", "script ring_off"] + travel
    text += [
        "label StartHunt",
        f"{start[0]} {start[1]} {start[2]} stand",
        "script ring_on",
        "script targeting_on",
    ]
    text += loop
    text += [f"{start[0]} {start[1]} {start[2]} stand", "check GoToRefill", "goto StartHunt"]
    text += ["label GoToRefill", "script ring_off", "script targeting_off"]
    here = start
    for stop, actions in ((depot, ("finddepo",)), (bank, ("bank",)), (shop, ("trade",))):
        if stop is None:
            continue
        steps = find_path(here, stop, floors, margin=400 if hunt.town else 200)
        if steps is None:
            raise ValueError(f"no walk from {here} to the {actions[0]} at {stop}")
        text += steps_lines(steps, every)
        if actions[0] == "finddepo":
            text += [
                "label Depot",
                f"{stop[0]} {stop[1]} {stop[2]} finddepo",
                "deposit",
                "script account_rotate",
                "script cavebot_rotate",
                "script Depo_Break",
            ]
        else:
            text.append(f"{stop[0]} {stop[1]} {stop[2]} {actions[0]}")
        here = stop
    steps = find_path(here, start, floors, margin=400 if hunt.town else 200)
    if steps is None:
        raise ValueError(f"no walk back from {here} to the hunt")
    text += steps_lines(steps, every)
    text.append("goto StartHunt")
    return {
        "waypoints": waypoints_of(text),
        "monsters": sorted(monsters),
        "city": city,
        "stops": len(kept),
        "spawns": len(area),
        "known_town": city in KNOWN_TOWNS,
        "no_travel": [ln for ln in travel if ln.startswith("label From")],
    }


def hunt_start(waypoints: list[dict[str, Any]]) -> int:
    """The index of ``label StartHunt``."""
    return next(
        i
        for i, wp in enumerate(waypoints)
        if wp.get("action") == "label" and wp.get("label") == "StartHunt"
    )


def proven_travel(waypoints: list[dict[str, Any]], city: str, routes_dir: Path) -> bool:
    """Swap the travel block for ``TRAVEL_FROM[city]``'s; False when there is none."""
    source = routes_dir / f"{TRAVEL_FROM.get(city, '')}.json"
    if city not in TRAVEL_FROM or not source.exists():
        return False
    theirs = json.loads(source.read_text(encoding="utf-8"))["waypoints"]
    waypoints[: hunt_start(waypoints)] = theirs[: hunt_start(theirs)]
    return True


def guesses(waypoints: list[dict[str, Any]], known: dict[Spot, str]) -> list[str]:
    """``x y z kind`` of each floor change no saved route uses that way."""
    return [
        f"{wp['x']} {wp['y']} {wp['z']} {wp['action']}"
        for wp in waypoints
        if wp.get("action") in FLOOR_ACTIONS
        and known.get((wp["x"], wp["y"], wp["z"])) != wp["action"]
    ]


def profile_for(hunt: Hunt, route_name: str, monsters: list[str], configs: Path) -> dict[str, Any]:
    """The template profile with this hunt's monsters, route and levels."""
    cfg = json.loads((configs / f"{hunt.template}.json").read_text(encoding="utf-8"))
    cfg["min_level"], cfg["max_level"] = hunt.min_level, hunt.max_level
    cfg["rotate"] = False
    cfg["route_status"] = "unknown"
    targeting = cfg["modules"]["targeting"]
    attack = dict(targeting["default_monster"], ignore=False, cooldown_ms=0)
    targeting["monsters"] = [dict(attack, name=m) for m in monsters]
    cavebot = cfg["modules"]["cavebot"]
    cavebot["route"] = route_name
    cavebot["start_index"] = 0
    return cfg


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("spec", type=Path)
    parser.add_argument("--only", action="append", help="make only these hunts (by name)")
    parser.add_argument("--radius", type=int, default=35, help="sqm around the busiest spawn")
    parser.add_argument("--every", type=int, default=8, help="sqm between walks")
    parser.add_argument("--report", type=Path, help="write the results as JSON here")
    args = parser.parse_args()
    hunts = [Hunt(**h) for h in json.loads(args.spec.read_text(encoding="utf-8"))]
    if args.only:
        hunts = [h for h in hunts if h.name in args.only]
    data = json.loads(SPAWNS_FILE.read_text(encoding="utf-8"))
    config = route_tool.load_real_config()
    routes_dir, configs = Path(config.routes_dir), ROOT / "profiles"
    floors = load_floor_map(MAP_DIR, routes_dir)
    add_extra_links(floors)
    known = known_floor_kinds(routes_dir)
    results = []
    for hunt in hunts:
        route_name = f"{hunt.name} {hunt.min_level}-{hunt.max_level}"
        route_file = routes_dir / f"{route_name}.json"
        profile_file = configs / f"{re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', hunt.name)}.json"
        if route_file.exists() or profile_file.exists():
            print(f"{route_name}: already there, left alone")
            results.append({"name": route_name, "error": "already there"})
            continue
        try:
            made = build(hunt, data, floors, args.radius, args.every)
        except ValueError as exc:
            print(f"{route_name}: NOT MADE: {exc}", flush=True)
            results.append({"name": route_name, "error": str(exc)})
            continue
        made["proven_travel"] = proven_travel(made["waypoints"], made["city"], routes_dir)
        made["guesses"] = guesses(made["waypoints"], known)
        buy = hunt.buy or (
            [["strong mana potion", 80], ["strong health potion", 80]]
            if hunt.min_level >= 70
            else [["mana potion", 80], ["health potion", 30]]
        )
        route = {
            "name": route_name,
            "waypoints": made["waypoints"],
            "buy": [{"item": item, "percent": pct} for item, pct in buy],
        }
        try:
            RouteFileLoader.parse(route)
        except RouteError as exc:
            print(f"{route_name}: NOT MADE: the bot would refuse it: {exc}")
            results.append({"name": route_name, "error": f"refused: {exc}"})
            continue
        route_file.write_text(json.dumps(route, indent=2), encoding="utf-8")
        profile = profile_for(hunt, route_name, made["monsters"], configs)
        profile_file.write_text(json.dumps(profile, indent=2), encoding="utf-8")
        print(
            f"{route_name}: {len(made['waypoints'])} waypoints, depot {made['city']},"
            f" {made['stops']} stops over {made['spawns']} spawns,"
            f" {len(made['guesses'])} floor changes not confirmed in the game",
            flush=True,
        )
        results.append({"name": route_name, **{k: v for k, v in made.items() if k != "waypoints"}})
    if args.report:
        args.report.write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
