"""Floor changes, multi-floor paths, client markers and route warnings."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.pathing import CostMap
from moonlight.cavebot.route import Route, Waypoint
from moonlight.cavebot.route_plan import (
    CITY_DEPOTS,
    FloorChange,
    FloorMap,
    Link,
    find_path,
    nearest_city,
    picture_files,
    read_markers,
    route_links,
    route_warnings,
    spawn_points,
)
from moonlight.cavebot.world_map import (
    Mismatch,
    WorldKinds,
    item_kind,
    load_world_kinds,
    mismatches,
    pack,
)

YELLOW = (0, 255, 255)


def _map(tmp_path: Path, yellow: dict[int, list[tuple[int, int]]]) -> CostMap:
    """Floors 7 and 8 of tile (0, 0): all walkable grey, *yellow* sqm per floor."""
    (tmp_path / "cost").mkdir()
    for z in (7, 8):
        colour = np.full((256, 256, 3), 120, np.uint8)
        for x, y in yellow.get(z, []):
            colour[y, x] = YELLOW
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), colour)
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), np.full((256, 256, 3), 50, np.uint8))
    return CostMap(tmp_path / "cost")


def test_path_takes_the_stairs_down(tmp_path: Path) -> None:
    floors = FloorMap(_map(tmp_path, {7: [(10, 10)], 8: [(11, 10)]}), {})
    steps = find_path((5, 5, 7), (15, 15, 8), floors)
    assert steps is not None and steps[-1] == (15, 15, 8)
    changes = [s for s in steps if isinstance(s, FloorChange)]
    assert len(changes) == 1
    change = changes[0]
    assert change.at == (10, 10, 7) and change.kind == "stairs" and not change.known
    assert change.to[2] == 8 and max(abs(change.to[0] - 11), abs(change.to[1] - 10)) == 1


def test_known_rope_only_goes_up(tmp_path: Path) -> None:
    floors = FloorMap(_map(tmp_path, {7: [(10, 10)], 8: [(10, 10)]}), {(10, 10, 8): "rope"})
    (change,) = floors.changes_at(10, 10, 8)
    assert change.kind == "rope" and change.known and change.to[2] == 7


def test_no_path_without_a_floor_change(tmp_path: Path) -> None:
    assert find_path((5, 5, 7), (15, 15, 8), FloorMap(_map(tmp_path, {}), {}), margin=5) is None


def test_a_boat_that_jumps_to_the_harbour_walk_is_a_trip() -> None:
    """Each city's boat in a route jumps to one harbour walk (YalaharElves, 2026-11-28)."""
    route = [
        Waypoint(0, 0, 0, "label", "FromThais"),
        Waypoint(10, 10, 6, "boat", "yalahar"),
        Waypoint(0, 0, 0, "goto", "Harbour"),
        Waypoint(0, 0, 0, "label", "Harbour"),
        Waypoint(900, 900, 6, "walk"),
    ]
    assert route_links(route) == [Link((10, 10, 6), (900, 900, 6), ("boat yalahar",))]


def test_route_links_are_door_scripts_and_boat_talks() -> None:
    route = [
        Waypoint(10, 10, 7, "stand"),
        Waypoint(10, 10, 7, "script", "door_down"),
        Waypoint(70, 10, 9, "label", "Inside"),  # a label's sqm is not walked
        Waypoint(70, 11, 9),
        Waypoint(0, 0, 0, "say", "hi"),
        Waypoint(75, 11, 9),  # a talk then a short walk: not a trip
        Waypoint(0, 0, 0, "say", "hi"),
        Waypoint(0, 0, 0, "say", "venore"),
        Waypoint(0, 0, 0, "goto", "Inside"),  # a jump: not a trip
        Waypoint(200, 11, 9),
        Waypoint(0, 0, 0, "say", "yes"),
        Waypoint(200, 200, 9),
    ]
    assert route_links(route) == [
        Link((10, 10, 7), (70, 11, 9), ("script door_down",)),
        Link((200, 11, 9), (200, 200, 9), ("say yes",)),
    ]


def test_switching_scripts_are_no_way_anywhere() -> None:
    # 2026-12-30: "stand on the Yalahar ship, ring_on, targeting_on, a forest near
    # Carlin" was learned as a way, and Middle Spike's trip had no boat in it.
    route = [
        Waypoint(32815, 31278, 5, "stand"),
        Waypoint(0, 0, 0, "script", "ring_on"),
        Waypoint(0, 0, 0, "script", "targeting_on"),
        Waypoint(32463, 31710, 7),
    ]
    assert route_links(route) == []
    door = Waypoint(0, 0, 0, "script", "door_down")
    assert route_links([route[0], route[1], door, route[3]]) == [
        Link((32815, 31278, 5), (32463, 31710, 7), ("script door_down",))
    ]


def test_path_takes_a_link(tmp_path: Path) -> None:
    link = Link((5, 5, 7), (100, 100, 8), ("script door_down",))
    floors = FloorMap(_map(tmp_path, {}), {}, {link.at: [link]})
    assert find_path((5, 5, 7), (101, 100, 8), floors, margin=5) == [link, (101, 100, 8)]


def test_nearest_city_within_its_depot() -> None:
    x, y, z = CITY_DEPOTS["Venore"]
    assert nearest_city(x + 10, y - 10, z - 1) == "Venore"
    assert nearest_city(x + 10, y, z - 3) is None  # too many floors away
    assert nearest_city(x + 100, y, z) is None


def _varint(value: int) -> bytes:
    out = b""
    while value >= 0x80:
        out += bytes([value & 0x7F | 0x80])
        value >>= 7
    return out + bytes([value])


def test_read_markers(tmp_path: Path) -> None:
    where = b"\x08" + _varint(32369) + b"\x10" + _varint(32220) + b"\x18" + _varint(7)
    text = b"Depot"
    marker = b"\x0a" + _varint(len(where)) + where + b"\x10\x05\x1a" + _varint(len(text)) + text
    marker += b"\x20\x00"
    path = tmp_path / "minimapmarkers.bin"
    path.write_bytes(b"\x0a" + _varint(len(marker)) + marker)
    assert read_markers(path) == [((32369, 32220, 7), "Depot")]


def test_spawn_points(tmp_path: Path) -> None:
    def entry(name: str, spawns: list[dict[str, int]]) -> dict[str, object]:
        return {"monster": {"name": name}, "spots": [{"spawns": spawns}]}

    path = tmp_path / "spawns.json"
    sqm = {"x": 1, "y": 2, "z": 7}
    path.write_text(json.dumps([entry("Troll", [sqm, sqm]), entry("Rat", [sqm])]))
    assert spawn_points(path) == {(1, 2, 7): ["Troll", "Rat"]}


def test_picture_files_by_monster_name(tmp_path: Path) -> None:
    spot = {"centerX": 5, "centerY": 6, "floorBreakdown": {"7": 2, "8": 9}, "spawns": []}
    monster = {"name": "Troll", "image": "{{URL}}/monsters/Troll.gif"}
    path = tmp_path / "spawns.json"
    path.write_text(json.dumps([{"monster": monster, "spots": [spot]}]))
    assert picture_files(path, tmp_path) == {"Troll": tmp_path / "Troll.gif"}


def test_route_warnings(tmp_path: Path) -> None:
    route = Route(
        "hunt",
        waypoints=[Waypoint(5, 5, 7, "ladder"), Waypoint(6, 6, 7, "trade")],
    )
    warnings = route_warnings(route, _map(tmp_path, {}))
    assert any("waypoint 1: ladder" in w for w in warnings)
    assert any("no check" in w for w in warnings)
    assert any("empty buy list" in w for w in warnings)


def test_a_walk_on_a_wall_is_named(tmp_path: Path) -> None:
    _map(tmp_path, {})
    wall = cv2.imread(str(tmp_path / "cost" / "0_0_7.png"))
    assert wall is not None
    wall[20, 20] = YELLOW  # yellow on the cost map: nobody walks there
    cv2.imwrite(str(tmp_path / "cost" / "0_0_7.png"), wall)
    route = Route("hunt", waypoints=[Waypoint(19, 20, 7, "walk"), Waypoint(20, 20, 7, "stand")])
    warnings = route_warnings(route, CostMap(tmp_path / "cost"))
    assert warnings == ["waypoint 2: stand on (20, 20, 7), a wall or water on the map"]


def _scripts(*labels: str, town: bool = True) -> Route:
    """A route: the scripts *labels* (``|`` marks the first sqm), then a refill."""
    waypoints = []
    for label in labels:
        if label == "|":
            waypoints.append(Waypoint(5, 5, 7, "walk"))
        else:
            waypoints.append(Waypoint(0, 0, 0, "script", label))
    if town:
        waypoints += [Waypoint(6, 6, 7, "finddepo"), Waypoint(0, 0, 0, "check", "x"),
                      Waypoint(0, 0, 0, "label", "x")]  # fmt: skip
    return Route("hunt", waypoints=waypoints, buy=[("mana potion", 50)])


def test_ring_and_targeting_switches_follow_the_hunt_rule(tmp_path: Path) -> None:
    cost = _map(tmp_path, {})
    good = _scripts(
        "targeting_off", "ring_off", "|", "ring_on", "targeting_on", "targeting_off", "ring_off"
    )
    assert route_warnings(good, cost) == []
    assert route_warnings(_scripts("|"), cost) == []  # no switches at all: nothing to say
    warnings = route_warnings(_scripts("targeting_off", "|", "targeting_on"), cost)
    assert warnings == [
        "targeting_on but no ring_on: both go on together, in the hunt",
        "targeting_on but no targeting_off on the way to town",
    ]
    late_off = _scripts("|", "ring_off", "targeting_off", "ring_on", "targeting_on")
    late = route_warnings(late_off, cost)
    assert "no ring_off before the first sqm: a start in town keeps it on" in late
    # a hunt that never goes to town needs no off on the way out
    no_town = _scripts("targeting_off", "ring_off", "|", "ring_on", "targeting_on", town=False)
    assert route_warnings(no_town, cost) == []


def test_the_world_map_names_a_way_up_before_it_is_guessed(tmp_path: Path) -> None:
    # Below the Kazordoon depot the stairs were guessed a ladder and clicked for 30 s.
    cost = _map(tmp_path, {7: [(20, 20)], 8: [(20, 20)]})
    world = WorldKinds(pack(np.array([20]), np.array([20]), np.array([8])), np.array([0]))
    up = (20, 20, 8)

    def kinds(floors: FloorMap) -> list[tuple[str, bool]]:
        return [(c.kind, c.known) for c in floors.changes_at(*up) if c.to[2] == 7]

    assert kinds(FloorMap(cost, {})) == [("ladder", False)]
    assert kinds(FloorMap(cost, {}, world=world)) == [("stairs", False)]
    assert kinds(FloorMap(cost, {up: "rope"}, world=world)) == [("rope", True)]


def test_what_is_used_is_a_ladder_and_what_is_walked_onto_is_stairs(tmp_path: Path) -> None:
    assert item_kind(1947, ["avoid", "unmovable"]) == "stairs"
    assert item_kind(1948, ["unmovable", "usable"]) == "ladder"
    assert item_kind(17238, ["unmovable", "usable"]) == "rope"
    assert item_kind(386, ["light", "unmovable", "usable"]) == "rope"
    assert item_kind(429, ["unmovable"]) is None
    assert load_world_kinds(tmp_path / "none.npz") is None


def test_stairs_ladder_and_rope_are_what_the_world_map_says(tmp_path: Path) -> None:
    spots = [(20, 20, 0), (30, 20, 1), (31, 21, 0), (40, 20, 2)]  # x, y, kind on floor 8
    x, y, kinds = (np.array(v) for v in zip(*spots, strict=True))
    world = WorldKinds(pack(x, y, np.full(4, 8)), kinds)
    route = [
        Waypoint(20, 20, 8, "ladder"), Waypoint(20, 21, 7),  # stairs
        Waypoint(30, 20, 8, "stairs"), Waypoint(0, 0, 0, "script", "ring_on"),
        Waypoint(30, 21, 9),  # down on a ladder: the hole beside it
        Waypoint(40, 20, 8, "stairs"), Waypoint(40, 21, 9),  # down on a rope spot, no hole
        Waypoint(50, 20, 8, "ladder"), Waypoint(50, 21, 7),  # the map does not know it
    ]  # fmt: skip
    assert mismatches(route, world, {}) == [
        Mismatch(0, "stairs", ((20, 20, 8), "stairs")),
        Mismatch(2, "ladder", ((31, 21, 8), "stairs")),
        Mismatch(5, "rope", None),
    ]
    assert mismatches(route[:2], world, {(20, 20, 8): "ladder"}) == []  # the game wins
    warnings = route_warnings(Route("r", "", route), _map(tmp_path, {}), None, world)
    assert sum("on the world map" in w for w in warnings) == 3
