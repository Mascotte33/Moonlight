from __future__ import annotations

import math

import pytest

from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.hardware.input import FakeInput


def rules(world: WorldState, hp_critical_below: float | None = 30.0) -> SafetyRules:
    return SafetyRules(FakeInput(), world=lambda: world, hp_critical_below=hp_critical_below)


def test_a_player_on_screen_trips_player_nearby() -> None:
    assert rules(WorldState(screen_ok=True, players_on_screen=1)).tripped() == ["player_nearby"]


def test_a_named_player_trips_player_nearby() -> None:
    assert rules(WorldState(screen_ok=True, players=("Bubble",))).tripped() == ["player_nearby"]


def test_low_hp_trips_hp_critical() -> None:
    assert rules(WorldState(screen_ok=True, hp_percent=12.0)).tripped() == ["hp_critical"]


@pytest.mark.parametrize("hp", [0.0, 30.0, 80.0])
def test_unread_or_healthy_hp_does_not_trip(hp: float) -> None:
    assert rules(WorldState(screen_ok=True, hp_percent=hp)).tripped() == []


def test_hp_critical_is_off_without_a_threshold() -> None:
    assert rules(WorldState(screen_ok=True, hp_percent=5.0), None).tripped() == []


def test_an_unreadable_screen_trips_neither_rule() -> None:
    world = WorldState(screen_ok=False, hp_percent=5.0, players_on_screen=2)
    assert rules(world).tripped() == []


def test_without_a_world_only_the_old_rules_run() -> None:
    assert SafetyRules(FakeInput(), hp_critical_below=30.0).tripped() == []


@pytest.mark.parametrize("below", [0.0, -5.0, 100.5, math.nan, math.inf])
def test_the_hp_threshold_is_a_percent(below: float) -> None:
    with pytest.raises(ValueError, match="hp_critical_below"):
        rules(WorldState(), below)
