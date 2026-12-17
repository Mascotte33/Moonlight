"""tools/make_hunt.py and tools/floor_pictures.py: picking spawns, the loop order, route lines."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from moonlight.cavebot.route import RouteFileLoader

_TOOLS = Path(__file__).resolve().parents[1] / "tools"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, _TOOLS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


make_hunt = _load("make_hunt")
floor_pictures = _load("floor_pictures")

_DATA = [
    {
        "monster": {"name": "Bog Raider"},
        "spots": [
            {"locationName": "Bog Raiders - Route", "spawns": [{"x": 10, "y": 10, "z": 7}]},
            {"locationName": "Vengoth", "spawns": [{"x": 500, "y": 500, "z": 7}]},
        ],
    },
    {
        "monster": {"name": "Death Blob"},
        "spots": [{"locationName": "Bog Raiders - Route", "spawns": [{"x": 12, "y": 10, "z": 7}]}],
    },
]


def test_a_star_takes_every_monster_of_the_place() -> None:
    points, names = make_hunt.spawns_of(_DATA, [["*", "Bog Raiders"]])
    assert sorted(points) == [(10, 10, 7), (12, 10, 7)]
    assert names == {"Bog Raider", "Death Blob"}


def test_an_equals_place_must_match_whole_and_near_keeps_close_spawns() -> None:
    assert make_hunt.spawns_of(_DATA, [["Bog Raider", "=Bog Raiders"]])[0] == []
    points, _ = make_hunt.spawns_of(_DATA, [["Bog Raider", "", [490, 490, 30]]])
    assert points == [(500, 500, 7)]


def test_areas_keep_the_busiest_floor_first_and_drop_far_spawns() -> None:
    points = [(0, 0, 7), (3, 0, 7), (5, 2, 7), (200, 200, 7), (0, 0, 8)]
    areas = make_hunt.areas(points, 10)
    assert areas[0] == [(0, 0, 7), (3, 0, 7), (5, 2, 7)]
    assert areas[1] == [(0, 0, 8)]


def test_one_stop_per_cell_then_nearest_next_from_the_depot() -> None:
    stops = make_hunt.stops([(1, 1, 7), (2, 2, 7), (20, 1, 7), (40, 1, 7)], 8)
    assert len(stops) == 3
    assert make_hunt.tour(stops, (100, 0, 7)) == [(40, 1, 7), (20, 1, 7), (1, 1, 7)]


def test_a_boat_line_gets_the_sqm_before_it_and_the_route_loads() -> None:
    lines = ["10 10 7 stand", "boat carlin", "goto Depot", "label Depot", "11 10 7 stairs  # guess"]
    waypoints = make_hunt.waypoints_of(lines)
    assert waypoints[1] == {"x": 10, "y": 10, "z": 7, "action": "boat", "label": "carlin"}
    assert waypoints[2] == {"action": "goto", "label": "Depot"}
    assert waypoints[4]["action"] == "stairs"
    RouteFileLoader.parse({"name": "T 1-2", "waypoints": waypoints})


def test_guesses_are_floor_changes_not_taken_that_way_in_the_game() -> None:
    waypoints = [
        {"x": 1, "y": 1, "z": 7, "action": "stairs"},
        {"x": 2, "y": 1, "z": 7, "action": "ladder"},
        {"x": 3, "y": 1, "z": 7, "action": "walk"},
    ]
    known = {(1, 1, 7): "stairs", (2, 1, 7): "stairs"}
    assert make_hunt.guesses(waypoints, known) == ["2 1 7 ladder"]
    assert floor_pictures.unconfirmed(waypoints, known) == [1]


def test_the_landing_is_the_next_sqm_on_another_floor() -> None:
    waypoints = [
        {"x": 1, "y": 1, "z": 7, "action": "ladder"},
        {"action": "script", "label": "door_up"},
        {"x": 1, "y": 2, "z": 6, "action": "walk"},
    ]
    assert floor_pictures.landing(waypoints, 0) == (1, 2, 6)
    assert floor_pictures.landing(waypoints[:2], 0) is None


def test_a_link_walks_onto_its_far_side_and_extra_links_keep_commas(tmp_path: Path) -> None:
    from moonlight.cavebot.route_plan import FloorMap, Link

    door = Link((32862, 31107, 7), (32862, 31109, 7), ("script door_down",))
    assert make_hunt.steps_lines([door], 8) == [
        "32862 31107 7 stand",
        "script door_down",
        "32862 31109 7 walk",  # through the door, not round it
    ]
    extra = tmp_path / "extra_links.csv"
    extra.write_text(
        "# a note\n"
        "32940,31183,7,32915,31199,7,npc Tarak: passage, yes\n"
        "32688,31188,7,32688,31193,7,say hi;say pass;say arena\n"
        "1,2,7,3,4,7,walk\n",
        encoding="utf-8",
    )
    floors = FloorMap(cost=None, known={})  # type: ignore[arg-type]
    assert make_hunt.add_extra_links(floors, extra) == 3
    assert floors.links[32940, 31183, 7][0].actions == ("npc Tarak: passage, yes",)
    assert floors.links[32688, 31188, 7][0].actions == ("say hi", "say pass", "say arena")
    assert floors.links[1, 2, 7][0].actions == ()


def test_stops_the_walk_map_cannot_reach_are_left_out() -> None:
    caged = (3, 3, 8)
    reach = {(1, 1, 8), (2, 2, 8)}
    kept = make_hunt.reachable_stops(
        (1, 1, 8), [(2, 2, 8), caged, (1, 1, 8)], lambda a, b: b in reach
    )
    assert kept == [(1, 1, 8), (2, 2, 8)]
