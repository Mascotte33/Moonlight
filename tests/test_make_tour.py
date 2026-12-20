"""tools/make_tour.py: a one-way NPC tour (blessings) and scripts/route_done.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from moonlight.cavebot.route import RouteFileLoader

_ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


make_tour = _load("make_tour", _ROOT / "tools" / "make_tour.py")
route_done = _load("route_done", _ROOT / "scripts" / "route_done.py")

_SPEC = {
    "name": "Tour",
    "start": "Carlin",
    "end": "Thais",
    "stops": [[100, 100, 7, "Humphrey: embrace, yes"], [200, 200, 6, "Norf: spiritual, yes"]],
}


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, Any]]:
    """Every walk asked for; a walk is one ``walk`` line onto its end."""
    asked: list[tuple[Any, Any]] = []

    def find_path(a: Any, b: Any, floors: Any, margin: int) -> list[Any] | None:
        asked.append((a, b))
        return None if floors == "cut" else [b]

    monkeypatch.setattr(make_tour, "find_path", find_path)
    monkeypatch.setattr(
        make_tour.make_hunt,
        "steps_lines",
        lambda steps, every: [f"{steps[-1][0]} {steps[-1][1]} {steps[-1][2]}"],
    )
    monkeypatch.setattr(
        make_tour.route_tool, "_travel_block", lambda args: print("script go_to_city")
    )
    return asked


def test_a_tour_walks_to_each_npc_talks_and_holds_at_the_end_depot(walks: list[Any]) -> None:
    lines = make_tour.tour_lines(_SPEC, "map", 8)
    carlin, thais = make_tour.make_hunt.TOWNS["Carlin"][0], make_tour.make_hunt.TOWNS["Thais"][0]
    assert lines[:3] == ["script targeting_on", "script go_to_city", "label Depot"]
    assert lines.index("npc Humphrey: embrace, yes") < lines.index("npc Norf: spiritual, yes")
    assert lines[lines.index("npc Humphrey: embrace, yes") - 1] == "100 100 7 stand"
    assert lines[-2:] == ["label Done", "script route_done"]
    assert walks == [
        (carlin, (100, 100, 7)),
        ((100, 100, 7), (200, 200, 6)),
        ((200, 200, 6), thais),
    ]
    RouteFileLoader.parse({"name": "Tour", "waypoints": make_tour.make_hunt.waypoints_of(lines)})


def test_a_stop_the_map_does_not_reach_is_named(walks: list[Any]) -> None:
    with pytest.raises(ValueError, match="Humphrey"):
        make_tour.tour_lines(_SPEC, "cut", 8)


def test_route_done_holds_for_ever() -> None:
    class _Bot:
        position = (1, 2, 7)

        def back_to_hunt(self) -> bool:
            return False

    hold = route_done.run(_Bot())
    assert [next(hold) for _ in range(3)] == [60, 60, 60]


# doc: docs/prs/death-recovery.md#death-recovery
def test_route_done_after_a_death_goes_back_to_the_hunt() -> None:
    class _Bot:
        position = (1, 2, 7)

        def back_to_hunt(self) -> bool:
            return True

    assert list(route_done.run(_Bot())) == []


def test_fixes_move_a_guessed_floor_change_and_give_a_step_its_key() -> None:
    waypoints = [
        {"x": 1, "y": 1, "z": 7, "action": "ladder"},
        {"x": 5, "y": 5, "z": 7, "action": "stairs"},
        {"x": 9, "y": 9, "z": 7, "action": "walk"},
    ]
    fixes = [[1, 1, 7, "ladder", 2, 1, 7, "stairs"], [5, 5, 7, "stairs", 5, 5, 7, "step", "w"]]
    assert make_tour.apply_fixes(waypoints, fixes) == 2
    assert waypoints == [
        {"x": 2, "y": 1, "z": 7, "action": "stairs"},
        {"x": 5, "y": 5, "z": 7, "action": "step", "label": "w"},
        {"x": 9, "y": 9, "z": 7, "action": "walk"},
    ]
