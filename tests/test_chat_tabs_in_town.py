"""Chat tab clicks with a real cavebot and targeting turned off by the route's script.

The YalaharArena route has targeting off from the way to town until the hunt starts
again: no chat tab was clicked there (2026-12-29 15:20:58).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from moonlight.cavebot.route import Waypoint
from moonlight.chat.panel import Tab, Tabs
from moonlight.core.loop import CHAT_TAB_HELD_SECONDS, DecisionModules, GameLoop, LoopConfig
from moonlight.core.state import Monster, Position
from moonlight.extras.extras import Extras, ExtrasConfig
from moonlight.scripts.scripts import IDLE_SECONDS, ScriptRunner
from moonlight.targeting.targeting import TargetingConfig, TargetingDecision
from tests.test_cavebot import Sim, SteppedClicker, _shop, walk
from tests.test_chat_tabs import LOCAL_TAB, NPCS, PM, Chat

OFF = Waypoint(0, 0, 0, "script", "targeting_off")
BREAK = Waypoint(0, 0, 0, "script", "Depo_Break")
#: Waits as scripts/Depo_Break.py does, without its marker file.
BREAK_SCRIPT = "def run(bot):\n    while True:\n        yield 1.0\n"
#: YalaharArena 50-100, waypoints 597-611: the potion shop and the way down from it.
SHOP = Waypoint(32789, 31238, 5, "trade")
FROM_THE_SHOP = [
    Waypoint(32789, 31238, 5, "step", "s"), Waypoint(32790, 31240, 6, "stand"),
    Waypoint(32790, 31240, 6, "step", "w"), Waypoint(32789, 31240, 7, "stand"),
    walk(32787, 31234), walk(32785, 31240), walk(32777, 31240), walk(32774, 31245),
    walk(32768, 31247), Waypoint(32764, 31249, 7, "stand"),
    Waypoint(32764, 31249, 7, "step", "a"), Waypoint(32761, 31250, 6, "stand"),
]  # fmt: skip


class Town:
    """The loop, a real cavebot, scripts and targeting; a chat panel whose tabs open on a click."""

    def __init__(self, sim: Sim, scripts_dir: Path, **config: Any) -> None:
        self.sim = sim
        self.clicker = sim.clicker
        self.scripts = ScriptRunner(scripts_dir, clock=lambda: sim.now)
        self.scripts.targeting_turned_off = True  # script targeting_off ran
        sim.bot._scripts = self.scripts
        self.chat = Chat()
        targeting = TargetingConfig(**config)
        self.loop = GameLoop(
            sim.state,
            sim.fake,
            LoopConfig(enable_f12_monitor=False),
            clock=lambda: sim.now,
            modules=DecisionModules(
                cavebot=sim.bot,
                scripts=self.scripts,
                clicker=self.clicker,
                extras=Extras(ExtrasConfig(), clock=lambda: sim.now, pictures={}),
                chat=self.chat,  # type: ignore[arg-type]
                targeting=TargetingDecision(targeting, (0, 0, 10, 10)),
                stuck_targeting=TargetingDecision(targeting, (0, 0, 10, 10)),
            ),
        )
        sim.now += 100.0
        self._looked = 0.0

    @property
    def clicked(self) -> list[Tab]:
        """The chat tabs clicked so far."""
        tabs = {tab.centre: tab for tab in (LOCAL_TAB, NPCS, PM)}
        return [tabs[target] for target, _side in self.clicker.clicks if target in tabs]

    def run(self, seconds: float, open_tab: Tab, *unread: Tab) -> list[Tab]:
        """The chat tabs clicked after *seconds* more, one look a second."""
        end = self.sim.now + seconds
        while self.sim.now < end:
            self.tick(open_tab, *unread)
        return self.clicked

    def tick(self, open_tab: Tab, *unread: Tab) -> None:
        self.sim.now += 0.05
        open_tab = self.clicked[-1] if self.clicked else open_tab
        unread = tuple(tab for tab in unread if tab not in self.clicked)
        if self.sim.now - self._looked >= 1.0:
            self._looked = self.sim.now
            self.chat.tabs = Tabs(self.sim.now, open_tab, unread, LOCAL_TAB, False, None)
        self.loop.tick()


@pytest.fixture
def scripts_dir(tmp_path: Path) -> Path:
    (tmp_path / "Depo_Break.py").write_text(BREAK_SCRIPT)
    return tmp_path


def depot_break(scripts_dir: Path, **config: Any) -> Town:
    sim = Sim([OFF, BREAK, walk(110, 100)], Position(100, 100, 7), clicker=SteppedClicker(),
              walk_keys=True)  # fmt: skip
    town = Town(sim, scripts_dir, **config)
    sim.bot.start()
    sim.route.current = 1
    return town


def test_local_chat_comes_back_after_a_purchase_with_targeting_off(
    monkeypatch: pytest.MonkeyPatch, scripts_dir: Path
) -> None:
    sim = _shop(monkeypatch, lambda buys: 40 + 100 * buys, potions_needed={"mana": 60})
    town = Town(sim, scripts_dir)
    while sim.route.current == 0 and sim.now < 160:
        town.tick(NPCS)
        assert town.clicked == []
    assert sim.bot.potions_bought_at is not None and sim.bot.holds_attacks()
    assert town.run(5, NPCS) == [LOCAL_TAB]


def test_the_way_from_the_yalahar_shop_has_time_for_the_click(scripts_dir: Path) -> None:
    sim = Sim([SHOP, *FROM_THE_SHOP], Position(32789, 31238, 5), clicker=SteppedClicker(),
              walk_keys=True, frames=lambda: np.zeros((10, 10, 3), np.uint8))  # fmt: skip
    town = Town(sim, scripts_dir)
    sim.bot.start()
    sim.route.current = 1
    sim.bot._bought = sim.now, SHOP
    moved = sim.now
    while sim.route.current < 10 and sim.now < 160 and not town.run(0.05, NPCS):
        if sim.now - moved < 0.25:
            continue
        moved = sim.now
        wp, after = sim.route.waypoints[sim.route.current : sim.route.current + 2]
        pos = sim.state.position
        if wp.action == "step" and (pos.x, pos.y) == (wp.x, wp.y):
            sim.pos = Position(after.x, after.y, after.z)
        else:
            sim.pos = Position(pos.x + int(np.sign(wp.x - pos.x)),
                               pos.y + int(np.sign(wp.y - pos.y)), pos.z)  # fmt: skip
    assert town.run(0.05, NPCS) == [LOCAL_TAB]
    assert sim.state.position.z == 7 and sim.route.current < 10  # before the next stairs


def test_an_unread_private_message_is_opened_in_the_depot_break_with_targeting_off(
    scripts_dir: Path,
) -> None:
    town = depot_break(scripts_dir)
    assert town.run(20, LOCAL_TAB, PM) == [PM, LOCAL_TAB]
    assert town.scripts.running == "Depo_Break"  # it goes on
    assert town.sim.bot.holds_attacks()


def test_players_around_in_the_depot_do_not_count_as_monsters(scripts_dir: Path) -> None:
    town = depot_break(scripts_dir, only_attack_within_range=True)
    town.sim.state.creature_slots = ((8, 5), (6, 4))
    town.sim.state.creature_hp_percents = (100.0, 100.0)
    assert PM in town.run(10, LOCAL_TAB, PM)


@pytest.mark.parametrize("in_break", [True, False])
def test_no_click_with_a_monster_near_while_targeting_is_off(
    scripts_dir: Path, in_break: bool
) -> None:
    town = depot_break(scripts_dir)
    if not in_break:
        town.sim.route.current = 2
    town.sim.state.monsters = [Monster(name="Wolf")]
    assert town.run(20, LOCAL_TAB, PM) == []
    town.sim.state.monsters = []
    assert PM in town.run(5, LOCAL_TAB, PM)


def test_no_click_between_two_commands_of_a_script(scripts_dir: Path) -> None:
    (scripts_dir / "dig.py").write_text(
        "def run(bot):\n    for _ in range(20):\n        yield bot.press('f10')\n"
        f"        yield {IDLE_SECONDS - 1}\n"
    )
    town = depot_break(scripts_dir)
    town.sim.route.current = 2
    assert town.scripts.start("dig")
    assert town.run(20, LOCAL_TAB, PM) == []
    assert town.sim.fake.sent_lines


def held(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "for its click" in r.getMessage()]


def test_a_click_held_back_is_told_once_with_its_reason(
    caplog: pytest.LogCaptureFixture, scripts_dir: Path
) -> None:
    caplog.set_level(logging.INFO)
    town = depot_break(scripts_dir)
    town.sim.state.monsters = [Monster(name="Wolf")]
    town.run(CHAT_TAB_HELD_SECONDS - 1, LOCAL_TAB, PM)
    assert held(caplog) == []
    town.run(60, LOCAL_TAB, PM)
    assert held(caplog) == ["chat log: the unread tab waits 10 s for its click: a monster is near"]


def test_a_click_that_goes_out_soon_is_not_told(
    caplog: pytest.LogCaptureFixture, scripts_dir: Path
) -> None:
    caplog.set_level(logging.INFO)
    town = depot_break(scripts_dir)
    town.run(IDLE_SECONDS + 3, LOCAL_TAB, PM)
    town.run(60, LOCAL_TAB)
    assert town.clicked == [PM, LOCAL_TAB] and held(caplog) == []


def test_a_script_that_holds_the_click_is_named(
    caplog: pytest.LogCaptureFixture, scripts_dir: Path
) -> None:
    caplog.set_level(logging.INFO)
    town = depot_break(scripts_dir)
    town.scripts.start("Depo_Break")
    town.scripts._sent_at = float("inf")  # never idle
    town.run(20, LOCAL_TAB, PM)
    assert [line.rpartition(": ")[2] for line in held(caplog)] == ["Script Depo_Break"]
