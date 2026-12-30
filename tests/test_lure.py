"""Luring: 1-2 monsters are walked past, 3 are fought until all are dead (owner 2026-12-30)."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from moonlight.cavebot.route import Waypoint
from moonlight.core.loop import BotState, DecisionModules, GameLoop, LoopConfig
from moonlight.core.state import Monster, Position, WorldState
from moonlight.hardware.clicker import ClickController
from moonlight.scripts.scripts import ScriptRunner
from moonlight.targeting.lure import CLEAR_SECONDS, Lure
from moonlight.targeting.targeting import MonsterRow, TargetingConfig, TargetingDecision
from tests.test_cavebot import Sim, walk
from tests.test_loop import FakeClicker

CONFIG = TargetingConfig(
    monsters=(MonsterRow(name="Bug", ignore=True),), chase_steps=5, lure_monsters=3
)


def _targeting(config: TargetingConfig = CONFIG) -> TargetingDecision:
    return TargetingDecision(config, (0, 0, 170, 300), wall=lambda x, y, z: False)


def _snap(*hps: float, hp: float = 100.0, slots: int | None = None) -> WorldState:
    """Monsters with *hps* on the battle list, *slots* of them standing next to the player."""
    n = len(hps) if slots is None else slots
    around = ((6, 4), (7, 4), (8, 4), (6, 5), (8, 5), (6, 6), (7, 6), (8, 6))[:n]
    far = ((0, 0), (14, 10), (0, 10))[: len(hps) - n]
    return WorldState(
        client_focused=True,
        screen_ok=True,
        hp_percent=hp,
        monsters=[Monster(name="Rat", hp_percent=h) for h in hps],
        creature_slots=around + far,
        creature_hp_percents=tuple(hps),
        position=Position(100, 100, 7),
    )


def _holds(lure: Lure, snap: WorldState, now: float = 0.0, blocked: bool = False) -> bool:
    return lure.holds(_targeting(), snap, now, blocked=blocked)


def test_one_or_two_are_walked_past_and_three_are_fought() -> None:
    lure = Lure()
    assert _holds(lure, _snap(100))
    assert _holds(lure, _snap(100, 100))
    assert not _holds(lure, _snap(100, 100, 100))


def test_a_started_fight_kills_them_all_before_walking_on() -> None:
    lure = Lure()
    assert not _holds(lure, _snap(100, 100, 100), 0)
    assert not _holds(lure, _snap(50, 50), 10)  # one dead, two half dead: no walking off
    assert not _holds(lure, _snap(20), 20)
    assert not _holds(lure, _snap(), 30)  # the list may flicker at a kill
    assert _holds(lure, _snap(), 30 + CLEAR_SECONDS)
    assert _holds(lure, _snap(100, 100), 40)  # and two new ones are lured again


def test_a_list_empty_for_a_moment_does_not_end_the_fight() -> None:
    lure = Lure()
    _holds(lure, _snap(100, 100, 100), 0)
    assert not _holds(lure, _snap(), 1)
    assert not _holds(lure, _snap(40), 2)
    assert not _holds(lure, _snap(), 3)
    assert not _holds(lure, _snap(), 3 + CLEAR_SECONDS / 2)


def test_a_wounded_one_that_ran_off_keeps_the_fight_and_an_unhurt_far_one_does_not() -> None:
    lure = Lure()
    _holds(lure, _snap(100, 100, 100), 0)
    assert not _holds(lure, _snap(30, slots=0), 5)
    assert not _holds(lure, _snap(30, slots=0), 50)
    assert not _holds(lure, _snap(100, slots=0), 60)
    assert _holds(lure, _snap(100, slots=0), 60 + CLEAR_SECONDS)


def test_far_and_ignored_monsters_do_not_count() -> None:
    assert _holds(Lure(), _snap(100, 100, 100, slots=2))
    snap = _snap(100, 100, 100)
    snap.monsters[0] = Monster(name="Bug")
    assert _holds(Lure(), snap)


@pytest.mark.parametrize(("hp", "blocked"), [(70.0, False), (100.0, True)])
def test_low_hp_or_a_blocked_way_fights_with_fewer(hp: float, blocked: bool) -> None:
    lure = Lure()
    assert not _holds(lure, _snap(100, hp=hp), 0, blocked)
    assert not _holds(lure, _snap(60), 5)  # HP back up, way free: still to the end


def test_low_hp_with_none_near_starts_no_fight() -> None:
    assert _holds(Lure(), _snap(hp=40.0))


@pytest.mark.parametrize("bad", [{"lure_monsters": 9}, {"lure_monsters": -1},
                                 {"lure_until_hp_percent": 0}])  # fmt: skip
def test_bad_values_are_refused(bad: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="lure"):
        TargetingConfig(**bad).validate()  # type: ignore[arg-type]


def _loop(targeting: TargetingDecision) -> tuple[Sim, ScriptRunner, Callable[[int], BotState]]:
    sim = Sim([walk(110, 100), Waypoint(120, 100, 7)], Position(100, 100, 7))
    scripts, clicker = ScriptRunner(), FakeClicker()
    loop = GameLoop(
        sim.state,
        sim.fake,
        LoopConfig(enable_f12_monitor=False),
        modules=DecisionModules(
            cavebot=sim.bot, scripts=scripts, targeting=targeting,
            clicker=cast(ClickController, clicker),
        ),
    )  # fmt: skip
    clicker.wire = loop.input
    sim.state.hp_percent = 100.0
    sim.bot.start()

    def tick(n: int) -> BotState:
        snap = _snap(*[100.0] * n)
        sim.state.monsters, sim.state.creature_slots = snap.monsters, snap.creature_slots
        sim.state.creature_hp_percents = snap.creature_hp_percents
        loop.tick()
        return loop.current_state

    return sim, scripts, tick


def test_off_attacks_at_once() -> None:
    _, _, tick = _loop(_targeting(TargetingConfig()))
    assert tick(1) is BotState.ATTACK


def test_the_loop_walks_on_with_two_and_attacks_three() -> None:
    sim, scripts, tick = _loop(_targeting())
    assert tick(2) is BotState.MOVE
    assert sim.bot.holds_attacks()
    assert tick(3) is BotState.ATTACK
    assert tick(1) is BotState.ATTACK
    scripts.targeting_turned_off = True  # to town: walks past, the next hunt lures anew
    assert tick(3) is BotState.MOVE
    scripts.targeting_turned_off = False
    assert tick(2) is BotState.MOVE
