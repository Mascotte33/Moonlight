"""The hunt loop: fewest stops that bring the rooms on screen, shortest round."""

from __future__ import annotations

from typing import Any

from moonlight.cavebot.hunt_sweep import Sweep, Tile, seen_from, spread
from moonlight.cavebot.pathing import next_step
from tools.hunt_loop import hunt_part, rebuild

# Two 12 x 12 rooms joined by a 1-sqm door in a wall; a 15 x 11 screen cannot
# show a whole room, let alone both.
ROOMS = {(x, y) for x in range(12) for y in range(12)} | {
    (x, y) for x in range(14, 26) for y in range(12)
}
ROOMS.add((12, 5))
ROOMS.add((13, 5))


def floor(x: int, y: int) -> bool:
    return (x, y) in ROOMS


def walkable(x: int, y: int, z: int) -> bool:
    return z == 7 and floor(x, y)


def path(a: Tile, b: Tile) -> list[Tile] | None:
    found = next_step((*a, 7), (*b, 7), walkable)
    return None if found is None else found[2]


def test_a_stop_sees_7_sqm_sideways_and_5_up_or_down() -> None:
    seen = seen_from((6, 6), floor)
    assert min(x for x, _ in seen) == 0 and max(x for x, _ in seen) == 13  # the door's sqm
    assert min(y for _, y in seen) == 1 and max(y for _, y in seen) == 11


def test_a_monster_behind_the_wall_is_not_seen() -> None:
    # a wall at x 10 with its gap at y 20: (12, 1) is on screen but some 38 sqm round
    def walled(x: int, y: int) -> bool:
        return 0 <= x <= 20 and 0 <= y <= 20 and (x != 10 or y == 20)

    seen = seen_from((8, 1), walled)
    assert (12, 1) not in seen and (4, 1) in seen


def test_the_round_shows_both_whole_rooms_with_few_stops() -> None:
    sweep = Sweep(set(ROOMS), floor, path)
    order = sweep.plan((1, 5))
    assert sweep.covered(sweep.walked(order)) == ROOMS
    assert len(order) <= 5


def test_spread_stays_within_the_reach() -> None:
    assert spread([(0, 0)], floor, 2) == {(x, y) for x in range(3) for y in range(3)}


def _route(loop: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {"action": "label", "label": "StartHunt"},
        {"x": 1, "y": 5, "z": 7, "action": "stand"},
        {"action": "script", "label": "ring_on"},
        *loop,
        {"x": 1, "y": 5, "z": 7, "action": "stand"},
        {"action": "check", "label": "GoToRefill"},
        {"action": "goto", "label": "StartHunt"},
    ]


SNAKE: list[dict[str, Any]] = [
    {"x": x, "y": y, "z": 7, "action": "walk"}
    for y in range(0, 12, 2)
    for x in ((1, 10) if y % 4 == 0 else (10, 1))
] + [{"x": 20, "y": y, "z": 7, "action": "walk"} for y in (1, 6, 10)]


def test_rebuild_keeps_the_scripts_and_the_ends_and_shortens_the_loop() -> None:
    old = _route(SNAKE)
    done = rebuild(old, walkable)
    assert not isinstance(done, str), done
    new, _ = done
    assert new[:3] == old[:3]  # label, first sqm, ring_on
    assert new[-2:] == old[-2:]  # check, goto
    assert new[-3] == {"x": 1, "y": 5, "z": 7, "action": "stand"}
    assert len(new) < len(old)


def test_a_loop_with_a_door_inside_is_left_alone() -> None:
    door: list[dict[str, Any]] = [
        {"x": 11, "y": 5, "z": 7, "action": "walk"},
        {"action": "script", "label": "door_right"},
    ]
    assert hunt_part(_route(door)) == "inside the hunt: script"


def test_a_loop_on_two_floors_is_left_alone() -> None:
    two: list[dict[str, Any]] = [{"x": 3, "y": 3, "z": 8, "action": "walk"}]
    assert hunt_part(_route(two)) == "more than one floor"
