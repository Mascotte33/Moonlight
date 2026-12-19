"""Map view maths, leg checks and tile stitching (no window)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.map_tab import UndoStack, matching_spawns, tooltip
from moonlight.cavebot.route import Waypoint
from moonlight.cavebot.route_map import (
    MapTiles,
    MapView,
    bad_legs,
    draw_route,
    leg_path,
    legs,
    waypoint_at,
)


def _route() -> list[Waypoint]:
    return [
        Waypoint(100, 100, 7),
        Waypoint(0, 0, 0, "label", "start"),
        Waypoint(105, 100, 7),
        Waypoint(110, 100, 7, "rope"),
        Waypoint(110, 100, 6),
    ]


def test_legs_skip_tileless_and_loop_back() -> None:
    assert legs(_route()) == [(0, 2), (2, 3), (3, 4), (4, 0)]
    assert legs(_route()[:3]) == [(0, 2)]  # two spots: no loop pair


def test_legs_skip_a_step_through_a_teleport() -> None:
    route = [
        Waypoint(100, 100, 8),
        Waypoint(101, 100, 8, "step", "d"),  # onto the Gray Beach teleport
        Waypoint(400, 700, 8),
        Waypoint(402, 700, 8, "step", "d"),  # an ordinary step: still a leg
        Waypoint(404, 700, 8),
    ]
    assert (1, 2) not in legs(route)
    assert (3, 4) in legs(route)


def test_legs_skip_a_door_gate_or_npc_crossing() -> None:
    route = [
        Waypoint(100, 100, 7),
        Waypoint(0, 0, 0, "script", "door_up"),
        Waypoint(100, 98, 7),  # through the door: no leg
        Waypoint(0, 0, 0, "script", "ring_on"),
        Waypoint(100, 96, 7),  # not a crossing: a leg
        Waypoint(0, 0, 0, "say", "pass"),
        Waypoint(100, 92, 7),  # an NPC pass: no leg
    ]
    assert legs(route) == [(2, 4), (6, 0)]


def test_legs_skip_an_npc_passage() -> None:
    route = [
        Waypoint(100, 100, 7),
        Waypoint(100, 100, 7, "npc", "Iskan: passage, yes"),
        Waypoint(128, 62, 7),  # 38 sqm off: the NPC took the player there
        Waypoint(130, 62, 7),
    ]
    assert (1, 2) not in legs(route)
    assert (2, 3) in legs(route)


def test_bad_legs_only_same_floor_without_path() -> None:
    wall_x = 108

    def walkable(x: int, y: int, z: int) -> bool:
        return x != wall_x

    path = leg_path(walkable)
    bad = bad_legs(_route(), path)
    assert bad == [(2, 3)]  # 105 -> 110 crosses the wall; floor changes are not checked
    assert path((100, 100, 7), (103, 100, 7)) == [(101, 100), (102, 100), (103, 100)]


def test_bad_legs_onto_a_ramp_may_cross_its_yellow_tiles() -> None:
    ramp = (100, 98)  # yellow on the map, walked on before the floor change

    def walkable(x: int, y: int, z: int) -> bool:  # a corridor, x = 100
        return x == 100 and (x, y) != ramp

    def with_ramp(x: int, y: int, z: int) -> bool:
        return x == 100

    route = [Waypoint(100, 99, 7), Waypoint(100, 97, 7, "stairs"), Waypoint(100, 96, 6)]
    path = leg_path(walkable)
    assert bad_legs(route, path) == [(0, 1)]
    assert bad_legs(route, path, leg_path(with_ramp)) == []
    walk = [Waypoint(100, 99, 7), Waypoint(100, 97, 7)]  # a walk leg: no ramp excuse
    assert bad_legs(walk, path, leg_path(with_ramp)) == [(0, 1)]


def test_waypoint_at_finds_last_positional() -> None:
    route = [*_route(), Waypoint(100, 100, 7, "stand")]
    assert waypoint_at(route, 100, 100, 7) == 5
    assert waypoint_at(route, 0, 0, 0) is None  # the label has no sqm
    assert waypoint_at(route, 100, 100, 6) is None


def test_view_sqm_pan_zoom() -> None:
    view = MapView(1000, 2000, 7, scale=4, width=400, height=200)
    assert view.origin == (950, 1975)
    assert view.sqm_at(200, 100) == (1000, 2000)
    view.pan(40, -8)  # drag right 10 sqm, up 2 sqm
    assert (view.x, view.y) == (990, 2002)
    before = view.sqm_at(30, 170)
    view.zoom(2, 30, 170)
    assert view.scale == 8
    assert view.sqm_at(30, 170) == before
    view.zoom(99, 0, 0)
    assert view.scale == 16


def test_tiles_stitch_across_tile_edges(tmp_path: Path) -> None:
    left = np.full((256, 256, 3), (0, 0, 255), np.uint8)  # BGR red
    cv2.imwrite(str(tmp_path / "0_0_7.png"), left)
    area = MapTiles(tmp_path).area(250, 10, 7, 12, 3)
    assert area.shape == (3, 12, 3)
    assert tuple(area[0, 0]) == (255, 0, 0)  # RGB red
    assert not area[:, 6:].any()  # tile 256_0_7 missing: black


def test_render_size_and_tooltip() -> None:
    view = MapView(105, 100, 7, scale=6, width=301, height=199)
    image = view.render(MapTiles(Path("nowhere")), _route(), [(2, 3)], selected=0, me=(104, 100, 7))
    assert image.shape == (199, 301, 3)
    assert image.any()  # the route was drawn on the black map
    assert draw_route(np.zeros((5, 5, 3), np.uint8), (0, 0), 7, 2, [], []).shape == (10, 10, 3)
    assert tooltip(3, _route()[3]) == "4  rope  (110, 100, 7)"
    monsters = {(104, 99, 7): ["Troll"], (104, 99, 8): ["Rat"]}
    with_monsters = view.render(MapTiles(Path("nowhere")), [], [], monsters=monsters)
    assert with_monsters.any()  # the floor-7 spawn was drawn


def test_spawns_are_pictures_when_zoomed_in_dots_farther_out() -> None:
    picture = np.zeros((4, 4, 4), np.uint8)
    picture[:, :2] = (255, 0, 0, 255)  # left half solid red, right half see-through
    monsters = {(100, 100, 7): ["Troll"], (100, 100, 8): ["Troll"]}
    tiles = MapTiles(Path("nowhere"))
    view = MapView(102, 102, 7, scale=4, width=20, height=20)  # origin (100, 100)
    image = view.render(tiles, [], [], monsters=monsters, pictures={"Troll": picture})
    assert tuple(image[2, 0]) == (255, 0, 0)  # centred on sqm (100, 100): px (2, 2), cut at 0
    assert not image[2, 2:].any()  # see-through half, no dot under it
    view.zoom(-1, 0, 0)  # scale 3: too far out, a dot
    image = view.render(tiles, [], [], monsters=monsters, pictures={"Troll": picture})
    assert image.any() and not (image == (255, 0, 0)).all(axis=2).any()


def test_undo_restores_the_route_before_a_map_edit() -> None:
    route = _route()
    undo = UndoStack()
    before = list(route)
    del route[0]
    undo.push(before, route)
    assert undo.undo(route) and route == before
    assert not undo.undo(route)  # nothing left
    undo.push(list(route), route[:1])  # the after list no longer matches: an outside edit
    assert not undo.undo(route) and route == before


def test_matching_spawns_by_part_of_the_name() -> None:
    spawns = {(1, 1, 7): ["Troll", "Swamp Troll"], (2, 2, 7): ["Rat"]}
    assert matching_spawns(spawns, " troll") == {(1, 1, 7): ["Troll", "Swamp Troll"]}
    assert matching_spawns(spawns, "") is spawns


def test_deleting_waypoints_must_keep_the_route_joined() -> None:
    from moonlight.cavebot.route import Waypoint
    from moonlight.cavebot.route_map import deleting_breaks

    wps = [
        Waypoint(1, 1, 7),
        Waypoint(5, 1, 7),
        Waypoint(9, 1, 7, "stairs"),
        Waypoint(9, 2, 6),
        Waypoint(0, 0, 0, "label", "hunt"),
        Waypoint(12, 2, 6),
        Waypoint(0, 0, 0, "goto", "hunt"),
    ]
    assert deleting_breaks(wps, {1}, None) is None  # a walk in the middle
    assert "floors" in (deleting_breaks(wps, {2}, None) or "")  # the stairs
    assert "label" in (deleting_breaks(wps, {4}, None) or "")
    wall = lambda a, b: None  # noqa: E731 - no way anywhere
    assert "walk map" in (deleting_breaks(wps, {1}, wall) or "")
