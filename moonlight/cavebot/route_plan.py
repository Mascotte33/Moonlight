"""Plan routes on paper: floor changes and paths across floors, for ``tools/``.

A floor change is a yellow sqm on the colour map (stairs, ladder, hole, rope
spot). Where it leads is not on the map, so it is paired with a yellow sqm
within ``PAIR_SQM`` on the floor above or below; you arrive on the walkable
sqm next to that one. The kind the bot needs (walk onto it = ``stairs``,
use it = ``ladder``, ``rope``) is taken from the routes that already use that
sqm, else guessed: down = ``stairs``, up = ``ladder``.

# doc: docs/prs/route-tools.md#floor-changes
# doc: docs/prs/route-tools.md#path

A link is a trip a saved route already makes with hand actions: a door script
that moves you down a floor, a boat captain's ``say hi / venore / yes``.
``find_path`` takes links like floor changes.
"""

from __future__ import annotations

import heapq
import json
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from moonlight.cavebot.floor_changes import FLOOR_KIND_ACTIONS, load_confirmed
from moonlight.cavebot.pathing import WALK_STEPS, CostMap
from moonlight.cavebot.route import Route, RouteError, RouteFileLoader, Waypoint, has_tile
from moonlight.cavebot.world_map import WorldKinds, load_world_kinds, mismatches

__all__ = [
    "CITY_DEPOTS", "FLOOR_KINDS", "PICTURES_DIR", "SPAWNS_FILE", "SPAWNS_URL", "FloorChange",
    "FloorMap", "Link", "nearest_city", "nearest_island",
    "MonsterSpot", "download_pictures", "download_spawns", "find_path", "known_floor_kinds",
    "picture_files", "spawn_points",
    "load_floor_map", "loop_sqm", "monster_spots", "parse_spot", "read_markers", "route_links",
    "route_places", "route_warnings",
]  # fmt: skip

Spot = tuple[int, int, int]
#: Waypoint kinds that change the floor.
FLOOR_KINDS = ("stairs", "ladder", "rope", "shovel")
#: How far (sqm) the matching yellow sqm on the next floor may be.
PAIR_SQM = 2
#: Extra path cost of taking a floor change (a rope or ladder takes a moment).
CHANGE_COST = 2
#: The floor a used (not walked) floor change leads to; stairs go both ways.
_FLOOR_DELTA = {"rope": -1, "ladder": -1, "shovel": 1}


@dataclass(frozen=True)
class FloorChange:
    """Stepping on or using sqm *at* puts you on *to* (another floor)."""

    at: Spot
    to: Spot
    kind: str
    known: bool  # True: a route already uses *at* with *kind*


#: Hand actions that can take you elsewhere: a door script, a boat captain's ``say``,
#: a ``boat`` waypoint.
LINK_ACTIONS = ("script", "say", "key", "wait", "boat")
#: A hand action followed by a waypoint farther than this (or on another floor) is a link.
LINK_SQM = 30


@dataclass(frozen=True)
class Link:
    """Doing *actions* (``route.py new`` lines) on *at* puts you on *to*."""

    at: Spot
    to: Spot
    actions: tuple[str, ...]


def _sqm(a: Spot, b: Spot) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


#: A sqm in each city's depot (from the routes and the client's map markers).
CITY_DEPOTS: dict[str, Spot] = {
    "Venore": (32922, 32073, 7),
    "Thais": (32346, 32220, 7),
    "Carlin": (32335, 31781, 8),
    "AbDendriel": (32682, 31685, 7),
    "Kazordoon": (32661, 31908, 8),
    "Yalahar": (32788, 31247, 7),
    "Edron": (33169, 31812, 7),
    "Darashia": (33214, 32455, 7),
    "Ankrahmun": (33127, 32843, 7),
    "PortHope": (32623, 32746, 7),
    "LibertyBay": (32327, 32835, 7),
    "Svargrond": (32263, 31140, 7),
    "Issavi": (33920, 31480, 7),
    "Farmine": (33019, 31460, 10),
    "GrayBeach": (33447, 31313, 8),
}
#: How far (sqm) from its depot sqm you still count as in that city's depot.
CITY_DEPOT_SQM = 50
# doc: docs/prs/death-recovery.md#temples
#: Each city's temple sqm (the Canary map's towns), where a dead character
#: comes back; ``go_to_city`` walks from it with the route's ``Temple<City>``.
CITY_TEMPLES: dict[str, Spot] = {
    "Venore": (32957, 32076, 7),
    "Thais": (32369, 32241, 7),
    "Carlin": (32360, 31782, 7),
    "AbDendriel": (32732, 31634, 7),
    "Kazordoon": (32649, 31925, 11),
    "Yalahar": (32787, 31276, 7),
    "Edron": (33217, 31814, 8),
    "Darashia": (33213, 32454, 1),
    "Ankrahmun": (33194, 32853, 8),
    "PortHope": (32594, 32745, 7),
    "LibertyBay": (32317, 32826, 7),
    "Svargrond": (32212, 31132, 7),
    "Issavi": (33921, 31477, 5),
    "Farmine": (33023, 31521, 11),
    "GrayBeach": (33447, 31323, 9),
}
#: How far (sqm, same floor) from its temple sqm you still count as in that temple.
CITY_TEMPLE_SQM = 8


#: Depots of islands new characters start on: hunts refill there, and a route can
#: hold a ``From<Island>`` block that leaves it, but no saved route travels to one.
ISLAND_DEPOTS: dict[str, Spot] = {"Targuna": (31946, 31902, 7)}


def nearest_island(x: int, y: int, z: int) -> str | None:
    """The island of ``ISLAND_DEPOTS`` whose depot is within ``CITY_DEPOT_SQM`` of (x, y, z)."""
    for name, depot in ISLAND_DEPOTS.items():
        if abs(depot[2] - z) <= 2 and _sqm(depot, (x, y, z)) <= CITY_DEPOT_SQM:
            return name
    return None


# doc: docs/prs/city-travel.md#point-0
def nearest_city(x: int, y: int, z: int) -> str | None:
    """The city whose depot is within ``CITY_DEPOT_SQM`` of (x, y, z), nearest first."""
    near = [
        (_sqm(depot, (x, y, z)), city)
        for city, depot in CITY_DEPOTS.items()
        if abs(depot[2] - z) <= 2 and _sqm(depot, (x, y, z)) <= CITY_DEPOT_SQM
    ]
    return min(near)[1] if near else None


def temple_city(x: int, y: int, z: int) -> str | None:
    """The city whose temple (same floor) is within ``CITY_TEMPLE_SQM`` of (x, y, z)."""
    for city, temple in CITY_TEMPLES.items():
        if temple[2] == z and _sqm(temple, (x, y, z)) <= CITY_TEMPLE_SQM:
            return city
    return None


def _ring(x: int, y: int, radius: int) -> list[tuple[int, int, int]]:
    """(distance, x, y) of every sqm within *radius* of (x, y), nearest first."""
    span = range(-radius, radius + 1)
    return sorted((max(abs(dx), abs(dy)), x + dx, y + dy) for dx in span for dy in span)


#: Waypoint kinds done at a town spot; the sqm is the last walked one before them.
TOWN_ACTIONS = ("finddepo", "deposit", "bank", "trade")


def _varint(data: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[i]
        value |= (byte & 0x7F) << shift
        i += 1
        if byte < 0x80:
            return value, i
        shift += 7


def _fields(data: bytes) -> list[tuple[int, int | bytes]]:
    """The (field number, value) pairs of a protobuf message (varint or length-delimited)."""
    out: list[tuple[int, int | bytes]] = []
    i = 0
    while i < len(data):
        key, i = _varint(data, i)
        field, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(data, i)
            out.append((field, value))
        elif wire == 2:
            size, i = _varint(data, i)
            out.append((field, data[i : i + size]))
            i += size
        else:
            raise ValueError(f"marker file: wire type {wire} at byte {i}")
    return out


# doc: docs/prs/route-tools.md#find
def read_markers(path: Path) -> list[tuple[Spot, str]]:
    """The client's map markers: ((x, y, z), text), from ``minimapmarkers.bin``.

    The file is protobuf: field 1 per marker = {1: {1: x, 2: y, 3: z}, 2: icon,
    3: text}. Read from the file itself; no spec was found.
    """
    out = []
    for field, marker in _fields(path.read_bytes()):
        if field != 1 or not isinstance(marker, bytes):
            continue
        parts = dict(_fields(marker))
        where, text = parts.get(1), parts.get(3, b"")
        if not isinstance(where, bytes) or not isinstance(text, bytes):
            raise ValueError(f"{path}: a marker with no position")
        xyz = dict(_fields(where))
        out.append(((int(xyz[1]), int(xyz[2]), int(xyz[3])), text.decode("utf-8", "replace")))
    return out


def route_places(routes_dir: Path) -> list[tuple[Spot, str]]:
    """Depot, bank and shop spots the saved routes use: ((x, y, z), "bank (MyHunt)")."""
    out = []
    for path in sorted(routes_dir.glob("*.json")):
        try:
            route = RouteFileLoader.load(path)
        except (RouteError, OSError, ValueError):
            continue
        at: Spot | None = None
        for wp in route.waypoints:
            if has_tile(wp):
                at = (wp.x, wp.y, wp.z)
            if wp.action in TOWN_ACTIONS and at is not None:
                out.append((at, f"{f'{wp.action} {wp.label}'.strip()} ({path.stem})"))
    return out


#: Every monster's hunting spots with each spawn's sqm (tibiaroute.com's task map).
SPAWNS_URL = "https://tibiaroute.com/api/delivery-task-spots"
#: Where ``tools/map.py refresh`` saves it (not in git).
SPAWNS_FILE = Path("data/spawns.json")
#: The monster pictures: ``image`` in the spawns file is ``{{URL}}/monsters/Name.gif``.
PICTURES_URL = "https://cdn.tibiaroute.com"
#: Where ``tools/map.py refresh`` saves them (not in git).
PICTURES_DIR = Path("data/monsters")


@dataclass(frozen=True)
class MonsterSpot:
    place: str
    centre: Spot  # z: the floor with the most spawns
    spawns: int
    premium: bool


def download_spawns(path: Path) -> int:
    """Save SPAWNS_URL to *path*; returns how many monsters it lists."""
    request = urllib.request.Request(SPAWNS_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    monsters = json.loads(data)  # raises on a page that is not the list
    path.write_bytes(data)
    return len(monsters)


# doc: docs/prs/route-tools.md#monsters
def monster_spots(spawns_path: Path, name: str) -> list[MonsterSpot]:
    """Where monster *name* (any case) spawns, most spawns first."""
    entries = json.loads(spawns_path.read_text(encoding="utf-8"))
    out = []
    for entry in entries:
        if entry["monster"]["name"].lower() != name.lower():
            continue
        for spot in entry["spots"]:
            out.append(
                MonsterSpot(
                    spot["locationName"], _centre(spot), spot["totalSpawns"], spot["premiumAccount"]
                )
            )
    return sorted(out, key=lambda s: -s.spawns)


def _centre(spot: dict[str, Any]) -> Spot:
    """A hunting spot's centre, on the floor with the most spawns."""
    floors: dict[str, int] = spot["floorBreakdown"]
    return spot["centerX"], spot["centerY"], int(max(floors, key=lambda floor: floors[floor]))


def _picture_file(entry: dict[str, Any], directory: Path) -> Path:
    return directory / str(entry["monster"]["image"]).rsplit("/", 1)[-1]


# doc: docs/prs/route-tools.md#monster-pictures
def picture_files(spawns_path: Path, directory: Path) -> dict[str, Path]:
    """Each monster's name and its picture file in *directory*."""
    return {
        entry["monster"]["name"]: _picture_file(entry, directory)
        for entry in json.loads(spawns_path.read_text(encoding="utf-8"))
    }


def download_pictures(spawns_path: Path, directory: Path) -> int:
    """Save each monster's picture into *directory* (skips saved ones); returns how many."""
    directory.mkdir(parents=True, exist_ok=True)
    todo = []
    for entry in json.loads(spawns_path.read_text(encoding="utf-8")):
        file = _picture_file(entry, directory)
        if not file.exists():
            todo.append((entry["monster"]["image"].replace("{{URL}}", PICTURES_URL), file))

    def save(url_and_file: tuple[str, Path]) -> None:
        url, file = url_and_file
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            file.write_bytes(response.read())

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(save, todo))  # list() re-raises a failed download
    return len(todo)


def spawn_points(spawns_path: Path) -> dict[Spot, list[str]]:
    """Every spawn sqm in *spawns_path* and the monsters that spawn there."""
    points: dict[Spot, list[str]] = {}
    for entry in json.loads(spawns_path.read_text(encoding="utf-8")):
        name = entry["monster"]["name"]
        for spot in entry["spots"]:
            for spawn in spot["spawns"]:
                names = points.setdefault((spawn["x"], spawn["y"], spawn["z"]), [])
                if name not in names:
                    names.append(name)
    return points


def _saved_routes(routes_dir: Path) -> Iterator[Route]:
    for path in sorted(routes_dir.glob("*.json")):
        try:
            yield RouteFileLoader.load(path)
        except (RouteError, OSError, ValueError):
            continue  # not a route (or a broken one): nothing to learn


# doc: docs/prs/floor-rules.md#confirmed
def known_floor_kinds(routes_dir: Path | None = None) -> dict[Spot, str]:
    """The floor-change kind of every sqm the bot has taken one on in the game
    (``data/floor_changes.csv``). A route's own guess is never known: one took
    a sewer grate for stairs up. *routes_dir* is no longer read."""
    return {spot: kind for (spot, kind) in load_confirmed() if kind in FLOOR_KINDS}


def known_floor_targets() -> dict[Spot, int]:
    """The floor each confirmed floor change leads to."""
    return {spot: to_z for (spot, kind), to_z in load_confirmed().items() if kind in FLOOR_KINDS}


#: Scripts that only switch something in the bot. Learned as a way, "ring_on,
#: targeting_on" led from the Yalahar ship to a forest near Carlin with no boat,
#: and every route built after it got that leg (owner 2026-12-30).
SWITCH_SCRIPTS = frozenset({"ring_on", "ring_off", "targeting_on", "targeting_off"})


# doc: docs/prs/city-travel.md#links
def route_links(waypoints: list[Waypoint]) -> list[Link]:
    """The door scripts and boat talks of a route: hand actions after which
    the next waypoint is on another floor or more than ``LINK_SQM`` away."""
    links: list[Link] = []
    at: Spot | None = None
    actions: list[str] = []
    labels = {wp.label: i for i, wp in enumerate(waypoints) if wp.action == "label"}
    for wp in waypoints:
        if wp.action == "script" and wp.label in SWITCH_SCRIPTS:
            continue  # moves nobody
        if wp.action in LINK_ACTIONS:
            actions.append(f"{wp.action} {wp.label}".strip())
            if has_tile(wp):
                at = (wp.x, wp.y, wp.z)
        elif wp.action == "label":
            continue
        elif wp.action == "goto" and actions and at is not None and wp.label in labels:
            # a boat whose landing sits under a label (each city's boat jumps to
            # the harbour walk): the trip ends on the first sqm after that label
            after = waypoints[labels[wp.label] + 1 :]
            landing = next((w for w in after if has_tile(w) and w.action != "label"), None)
            if landing is not None and landing.action not in LINK_ACTIONS:
                to = (landing.x, landing.y, landing.z)
                if to[2] != at[2] or _sqm(at, to) > LINK_SQM:
                    links.append(Link(at, to, tuple(actions)))
            actions = []
        elif wp.action in ("goto", "check") or not has_tile(wp):
            actions = []  # a jump or a town action: not a trip
        else:
            to = (wp.x, wp.y, wp.z)
            far = at is not None and (to[2] != at[2] or _sqm(at, to) > LINK_SQM)
            if actions and at is not None and far:
                links.append(Link(at, to, tuple(actions)))
            at, actions = to, []
    return links


def load_floor_map(map_dir: Path, routes_dir: Path) -> FloorMap:
    """The floor map of *map_dir*'s walk map, with the kinds and links the saved routes use."""
    cost = CostMap(map_dir / "cost")
    if cost.empty:
        raise FileNotFoundError(f"no walk map in {map_dir / 'cost'}")
    links: dict[Spot, list[Link]] = {}
    for route in _saved_routes(routes_dir):
        for link in route_links(route.waypoints):
            if link not in links.setdefault(link.at, []):
                links[link.at].append(link)
    return FloorMap(cost, known_floor_kinds(), links, known_floor_targets(), load_world_kinds())


def parse_spot(text: str) -> Spot:
    """``32369,32220,7`` -> (32369, 32220, 7)."""
    x, y, z = (int(v) for v in text.split(","))
    return x, y, z


class FloorMap:
    """The walk map with its floor changes paired across floors."""

    def __init__(
        self,
        cost: CostMap,
        known: dict[Spot, str],
        links: dict[Spot, list[Link]] | None = None,
        known_to: dict[Spot, int] | None = None,
        world: WorldKinds | None = None,
    ) -> None:
        self.cost = cost
        self.known = known
        self.links = links or {}
        #: The floor a confirmed floor change leads to (data/floor_changes.csv).
        self.known_to = known_to or {}
        #: What the world map says a floor change is, for one not confirmed yet.
        self.world = world
        self.changes_at = cache(self._changes_at)

    def walkable(self, x: int, y: int, z: int) -> bool:
        return self.cost.walkable(x, y, z) and not self.cost.floor_change(x, y, z)

    def _changes_at(self, x: int, y: int, z: int) -> tuple[FloorChange, ...]:
        if not self.cost.floor_change(x, y, z) and (x, y, z) not in self.known:
            return ()
        kind = self.known.get((x, y, z))
        out = []
        for dz in (-1, 1):
            if kind is not None and kind != "stairs" and _FLOOR_DELTA.get(kind, dz) != dz:
                continue  # a rope or ladder only goes up, a shovel hole down
            if (x, y, z) in self.known_to and self.known_to[x, y, z] != z + dz:
                continue  # confirmed in the game to go the other way
            to = self._arrival(x, y, z + dz, z)
            if to is None and kind is not None:
                to = self._nearest_walkable(x, y, z + dz)  # a hole is yellow only once dug
            if to is None:
                continue
            # A ladder and a rope spot only go up; walked-onto stairs go both ways.
            guess = "stairs" if dz > 0 else (self.world and self.world.get(x, y, z)) or "ladder"
            out.append(FloorChange((x, y, z), to, kind or guess, kind is not None))
        return tuple(out)

    def _nearer_owner(self, fx: int, fy: int, z: int, me: tuple[int, int], dist: int) -> bool:
        """True when a yellow sqm of floor z other than *me* is nearer than *dist* to (fx, fy)."""
        return (
            any(
                (ox, oy) != me and self.cost.floor_change(ox, oy, z)
                for d, ox, oy in _ring(fx, fy, dist - 1)
            )
            if dist > 0
            else False
        )

    def _nearest_walkable(self, x: int, y: int, z: int) -> Spot | None:
        for _, nx, ny in _ring(x, y, PAIR_SQM):
            if self.walkable(nx, ny, z):
                return nx, ny, z
        return None

    def _arrival(self, x: int, y: int, z: int, from_z: int) -> Spot | None:
        """The walkable sqm next to the yellow sqm nearest (x, y) on floor z.

        A yellow sqm on floor z that another yellow sqm of *from_z* is nearer
        to belongs to that one, not to (x, y): a sewer grate 2 sqm from stairs
        was once paired with the stairs' top (docs/prs/floor-rules.md#pairing).
        """
        for dist, fx, fy in _ring(x, y, PAIR_SQM):
            if not self.cost.floor_change(fx, fy, z):
                continue
            if self._nearer_owner(fx, fy, from_z, (x, y), dist):
                continue
            beside = sorted(
                (max(abs(fx + dx - x), abs(fy + dy - y)), fx + dx, fy + dy)
                for (dx, dy), _ in WALK_STEPS
            )
            for _, ax, ay in beside:
                if self.walkable(ax, ay, z):
                    return ax, ay, z
        return None

    def changes_near(self, x: int, y: int, z: int, radius: int) -> list[FloorChange]:
        """One floor change per patch of yellow sqm within *radius*, nearest first."""
        seen: set[tuple[int, int]] = set()
        out: list[FloorChange] = []
        for _, sx, sy in _ring(x, y, radius):
            if (sx, sy) in seen or not self.cost.floor_change(sx, sy, z):
                continue
            patch: list[tuple[int, int]] = []
            todo = [(sx, sy)]
            seen.add((sx, sy))
            while todo:  # the touching yellow sqm are one staircase or hole
                px, py = todo.pop()
                patch.append((px, py))
                for (dx, dy), _ in WALK_STEPS:
                    n = (px + dx, py + dy)
                    if n not in seen and self.cost.floor_change(*n, z):
                        seen.add(n)
                        todo.append(n)
            for px, py in patch:  # the first sqm of the patch that leads somewhere
                changes = self.changes_at(px, py, z)
                if changes:
                    out.extend(changes)
                    break
        return out


# doc: docs/prs/route-tools.md#route-lint
def route_warnings(
    route: Route,
    cost: CostMap,
    confirmed: dict[tuple[Spot, str], int] | None = None,
    world: WorldKinds | None = None,
) -> list[str]:
    """What a hand-built route gets wrong beyond the legs (the loader checks labels).

    With *confirmed* (``data/floor_changes.csv``) every floor change the bot has
    not taken in the game yet is named: watch it on the route's first run. With
    *world* a stairs, ladder or rope that is something else on the map is named.
    """
    out = []
    if world is not None:
        taken = {spot: kind for spot, kind in confirmed or {} if kind in FLOOR_KINDS}
        for miss in mismatches(route.waypoints, world, taken):
            wp = route.waypoints[miss.index]
            hint = (
                "no way down there, find the right sqm"
                if miss.right is None
                else 'run "tools/world_map.py fix"'
            )
            out.append(
                f"waypoint {miss.index + 1}: {wp.action} at ({wp.x}, {wp.y}, {wp.z}) "
                f"is {miss.kind} on the world map: {hint}"
            )
    if confirmed is not None:
        for i, wp in enumerate(route.waypoints):
            if wp.action in FLOOR_KIND_ACTIONS and ((wp.x, wp.y, wp.z), wp.action) not in confirmed:
                out.append(
                    f"waypoint {i + 1}: {wp.action} at ({wp.x}, {wp.y}, {wp.z}) not confirmed "
                    "in the game yet: watch it on the first run"
                )
    for i, wp in enumerate(route.waypoints):
        where = f"({wp.x}, {wp.y}, {wp.z})"
        if wp.action in ("stairs", "ladder", "rope") and not cost.floor_change(wp.x, wp.y, wp.z):
            out.append(f"waypoint {i + 1}: {wp.action} on {where}, not a floor change on the map")
        if (
            wp.action in ("walk", "node", "stand")
            and cost.known_wall(wp.x, wp.y, wp.z)
            and not cost.floor_change(wp.x, wp.y, wp.z)
        ):
            # 2026-11-27: a stand on a blocked sqm walked into it for minutes
            out.append(f"waypoint {i + 1}: {wp.action} on {where}, a wall or water on the map")
    out += _switch_warnings(route)
    actions = {wp.action for wp in route.waypoints}
    town = actions & set(TOWN_ACTIONS)
    if town and "check" not in actions:
        out.append(f"{', '.join(sorted(town))} but no check: the refill never starts")
    if "check" in actions and not town:
        out.append("a check but no finddepo, deposit, bank or trade: the refill does nothing")
    if "trade" in actions and not route.buy:
        out.append("a trade but an empty buy list: nothing is bought")
    if "deposit" in actions and "finddepo" not in actions:
        out.append("a deposit with no finddepo: no depot is opened")
    return out


# doc: docs/prs/route-tools.md#ring-targeting-check
def _switch_warnings(route: Route) -> list[str]:
    """Ring and targeting are on only in the hunt: both off before the first
    sqm, both on together, and off again on the way to town."""
    scripts = [wp.label for wp in route.waypoints if wp.action == "script"]
    on = {name for name in ("targeting", "ring") if f"{name}_on" in scripts}
    if not on:
        return []
    out = []
    if len(on) == 1:
        (name,) = on
        other = "ring" if name == "targeting" else "targeting"
        out.append(f"{name}_on but no {other}_on: both go on together, in the hunt")
    first = next((i for i, wp in enumerate(route.waypoints) if has_tile(wp)), 0)
    early = {wp.label for wp in route.waypoints[:first] if wp.action == "script"}
    later = {wp.label for wp in route.waypoints[first:] if wp.action == "script"}
    for name in sorted(on):
        if f"{name}_off" not in early:
            out.append(f"no {name}_off before the first sqm: a start in town keeps it on")
        if _has_refill(route) and f"{name}_off" not in later:
            out.append(f"{name}_on but no {name}_off on the way to town")
    return out


def _has_refill(route: Route) -> bool:
    """True when the route goes to town (a check or a town action)."""
    return any(wp.action == "check" or wp.action in TOWN_ACTIONS for wp in route.waypoints)


def loop_sqm(route: Route) -> int:
    """How many sqm one round of the route walks, floor changes counted as 1."""
    spots = [(wp.x, wp.y, wp.z) for wp in route.waypoints if has_tile(wp)]
    pairs = zip(spots, spots[1:] + spots[:1], strict=True)
    return sum(1 if a[2] != b[2] else max(abs(a[0] - b[0]), abs(a[1] - b[1])) for a, b in pairs)


#: One step of a path: a sqm walked onto, or a floor change taken.
Step = Spot | FloorChange | Link


def find_path(a: Spot, b: Spot, floors: FloorMap, *, margin: int = 60) -> list[Step] | None:
    """The cheapest walk from *a* to *b*, over floors; None when there is none.

    The search stays in the box around *a* and *b* plus *margin* sqm.
    """
    x0, x1 = min(a[0], b[0]) - margin, max(a[0], b[0]) + margin
    y0, y1 = min(a[1], b[1]) - margin, max(a[1], b[1]) + margin

    # ponytail: a boat link is cheaper than this guess, so A* may miss a shorter trip
    def guess(s: Spot) -> int:
        return _sqm(s, b)

    best = {a: 0}
    came: dict[Spot, tuple[Spot, FloorChange | Link | None]] = {}
    queue = [(guess(a), 0, a)]
    while queue:
        _, cost, here = heapq.heappop(queue)
        if here == b:
            steps: list[Step] = []
            while here != a:
                before, change = came[here]
                steps.append(change if change is not None else here)
                here = before
            return steps[::-1]
        if cost > best[here]:
            continue
        x, y, z = here
        moves: list[tuple[Spot, int, FloorChange | Link | None]] = [
            (link.to, CHANGE_COST, link) for link in floors.links.get(here, ())
        ]
        for (dx, dy), step_cost in WALK_STEPS:
            nx, ny = x + dx, y + dy
            if not (x0 <= nx <= x1 and y0 <= ny <= y1):
                continue
            n = (nx, ny, z)
            if n == b or floors.walkable(*n):
                moves.append((n, step_cost, None))
            else:
                moves += [(c.to, step_cost + CHANGE_COST, c) for c in floors.changes_at(*n)]
        for to, move_cost, change in moves:
            new = cost + move_cost
            if new < best.get(to, new + 1):
                best[to] = new
                came[to] = (here, change)
                heapq.heappush(queue, (new + guess(to), new, to))
    return None
