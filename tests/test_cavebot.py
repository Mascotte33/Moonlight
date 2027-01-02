"""Unit tests for moonlight.cavebot.cavebot (T22).

Offline: a tiny simulated world (``Sim``) renders synthetic frames -- a
radar with the player marker at its center (x/y come from an injected
MapMatcher) and a floor indicator drawn from an injected TemplateSet.
Clicks go to a recording ClickController; hotkeys go to FakeInput.
"""

from __future__ import annotations

import json
import logging
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

import moonlight.cavebot.echo_raids as echo_raids_module
from moonlight.cavebot.cavebot import Cavebot
from moonlight.cavebot.pathing import CostMap, next_step
from moonlight.cavebot.route import Route, RouteError, RouteFileLoader, Waypoint, walked_tiles
from moonlight.core.loop import BotState, DecisionModules, GameLoop, LoopConfig
from moonlight.core.safety import RateLimitedInput, RateLimiter
from moonlight.core.state import Monster, Position, WorldState
from moonlight.hardware.clicker import ClickController
from moonlight.hardware.input import ClickSide, FakeInput
from moonlight.scripts.scripts import ScriptRunner
from tests.script_modules import attach

MINIMAP = (10, 10, 120, 120)
GAME = (200, 0, 480, 352)  # 32 px tiles; player tile center = (440, 176)


class RecordingClicker(ClickController):
    """Records requested clicks; every click completes at once."""

    def __init__(self) -> None:
        self.clicks: list[tuple[tuple[int, int], ClickSide]] = []
        self.cancels = 0
        self._screen: tuple[int, int, int, int] | None = (0, 0, 1000, 1000)
        self._window_origin = None

    @property
    def busy(self) -> bool:
        return False

    def request(
        self,
        target: tuple[int, int],
        *,
        tolerance: int = 2,
        max_iters: int = 5,
        side: ClickSide = ClickSide.LEFT,
    ) -> None:
        self.clicks.append((target, side))

    def step(self) -> bool | None:
        return None

    def cancel(self) -> None:
        self.cancels += 1


class SteppedClicker(RecordingClicker):
    """Like the real one: a click is only sent when :meth:`step` drives it."""

    def __init__(self) -> None:
        super().__init__()
        self.queued: list[tuple[tuple[int, int], ClickSide]] = []

    @property
    def busy(self) -> bool:
        return bool(self.queued)

    def request(
        self,
        target: tuple[int, int],
        *,
        tolerance: int = 2,
        max_iters: int = 5,
        side: ClickSide = ClickSide.LEFT,
    ) -> None:
        self.queued.append((target, side))

    def step(self) -> bool | None:
        if not self.queued:
            return None
        self.clicks.append(self.queued.pop(0))
        return True

    def cancel(self) -> None:
        super().cancel()
        self.queued.clear()


class Sim:
    """Player position + clock + the Cavebot wired to synthetic readers."""

    def __init__(self, waypoints: list[Waypoint], start: Position, **kw: Any) -> None:
        self.now = 0.0
        self.fake = FakeInput()
        self.clicker = kw.pop("clicker", None) or RecordingClicker()
        self.state = WorldState(client_focused=True, screen_ok=True)
        self.reached: list[int] = []
        self._pos: Position | None = start
        self.state.position = start

        self.route = Route("test", "", waypoints, loop=False)
        self.bot = Cavebot(
            self.route,
            MINIMAP,
            self.clicker,
            self.state,
            game_region=GAME,
            input_backend=self.fake,
            clock=lambda: self.now,
            on_waypoint_reached=self.reached.append,
            **kw,
        )

    @property
    def pos(self) -> Position | None:
        return self._pos

    @pos.setter
    def pos(self, value: Position | None) -> None:
        self._pos = value
        with self.state.lock():
            self.state.position = value if value is not None else Position(0, 0, 0)

    def step(self, dt: float = 0.05) -> None:
        self.now += dt
        self.bot.step()


def walk(x: int, y: int, z: int = 7) -> Waypoint:
    return Waypoint(x, y, z, "walk")


# -- route loading -----------------------------------------------------------


VALID = {
    "name": "r",
    "description": "d",
    "waypoints": [
        {"action": "label", "label": "start"},
        {"x": 100, "y": 200, "z": 7, "action": "walk"},
        {"x": 101, "y": 200, "z": 7, "action": "rope"},
        {"action": "goto", "label": "start"},
    ],
}


def test_load_valid_route(tmp_path: Path) -> None:
    path = tmp_path / "r.json"
    path.write_text(json.dumps(VALID), encoding="utf-8")
    route = RouteFileLoader.load(path)
    assert route.name == "r" and route.description == "d" and route.current == 0
    assert route.waypoints[1] == Waypoint(100, 200, 7, "walk")
    assert route.waypoints[2].action == "rope"
    assert route.waypoints[3] == Waypoint(0, 0, 0, "goto", "start")


README = Path(__file__).parents[1] / "data" / "waypoints" / "README.md"


@pytest.mark.skipif(not README.exists(), reason="READMEs are owner-local")
def test_readme_example_is_valid() -> None:
    readme = README
    example = readme.read_text(encoding="utf-8").split("```json")[1].split("```")[0]
    assert RouteFileLoader.parse(json.loads(example)).name == "rotworm_loop"


@pytest.mark.parametrize(
    "raw",
    [
        [],
        {"waypoints": [{"x": 1, "y": 1, "z": 7}]},
        {"name": "r", "waypoints": []},
        {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7, "action": "fly"}]},
        {"name": "r", "waypoints": [{"x": 1, "y": 1}]},
        {"name": "r", "waypoints": [{"x": 1.5, "y": 1, "z": 7}]},
        {"name": "r", "waypoints": [{"x": True, "y": 1, "z": 7}]},
        {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 16}]},
        {"name": "r", "waypoints": [{"action": "label", "label": "a"}]},
        {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7}, {"action": "goto", "label": "x"}]},
        {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7}, {"action": "label"}]},
        {
            "name": "r",
            "waypoints": [
                {"x": 1, "y": 1, "z": 7},
                {"action": "label", "label": "a"},
                {"action": "label", "label": "a"},
            ],
        },
    ],
)
def test_parse_invalid_route(raw: object) -> None:
    with pytest.raises(RouteError):
        RouteFileLoader.parse(raw)


def test_load_missing_and_bad_json(tmp_path: Path) -> None:
    with pytest.raises(RouteError):
        RouteFileLoader.load(tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(RouteError):
        RouteFileLoader.load(bad)


def test_rope_route_without_input_backend_rejected() -> None:
    with pytest.raises(ValueError):
        Cavebot(
            Route("r", "", [Waypoint(1, 1, 7, "rope")]),
            MINIMAP,
            RecordingClicker(),
            WorldState(),
            game_region=GAME,
        )


# -- navigation ----------------------------------------------------------------


def test_walk_clicks_minimap_toward_waypoint_then_completes() -> None:
    sim = Sim([walk(105, 98)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    center = (MINIMAP[0] + MINIMAP[2] // 2, MINIMAP[1] + MINIMAP[3] // 2)
    assert sim.clicker.clicks == [((center[0] + 5, center[1] - 2), ClickSide.LEFT)]

    sim.pos = Position(104, 99, 7)  # within 1 tile counts as reached
    sim.step()
    assert sim.reached == [0]
    assert not sim.bot.is_active() and sim.bot.alarm is None


def test_looping_route_starts_over_after_the_last_waypoint() -> None:
    sim = Sim([walk(110, 100), walk(110, 110)], Position(110, 100, 7))
    sim.route.loop = True
    sim.bot.start()
    sim.step()
    sim.pos = Position(110, 110, 7)
    sim.step()
    assert sim.reached == [0, 1] and sim.route.current == 0 and sim.bot.is_active()


def test_far_waypoint_click_is_clamped_to_radar() -> None:
    sim = Sim([walk(1000, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    (x, _y), _side = sim.clicker.clicks[0]
    assert MINIMAP[0] < x < MINIMAP[0] + MINIMAP[2]


def test_no_reclick_while_moving_reclick_when_idle() -> None:
    sim = Sim([walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    for i in range(1, 30):  # walking: position changes every tick
        sim.pos = Position(100 + i // 3, 100, 7)
        sim.step()
    assert len(sim.clicker.clicks) == 1
    for _ in range(25):  # stand still 1.25 s > reclick_interval
        sim.step()
    assert len(sim.clicker.clicks) == 2


def test_multi_waypoint_route_runs_in_order() -> None:
    sim = Sim([walk(110, 100), walk(110, 110)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.pos = Position(110, 100, 7)
    sim.step()
    assert sim.route.current == 1 and sim.bot.is_active()
    sim.step()
    sim.pos = Position(110, 110, 7)
    sim.step()
    assert sim.reached == [0, 1] and not sim.bot.is_active()


def test_label_goto_loops_route() -> None:
    wps = [
        Waypoint(0, 0, 0, "label", "start"),
        walk(110, 100),
        Waypoint(0, 0, 0, "goto", "start"),
    ]
    sim = Sim(wps, Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.pos = Position(110, 100, 7)
    sim.step()
    sim.pos = Position(100, 100, 7)  # moved off: route must still be on wp 1
    sim.step()
    assert sim.bot.is_active() and sim.route.current == 1 and sim.reached == [1]


# doc: docs/prs/refill.md#check-waypoint
def test_check_jumps_to_town_once_on_refill_now() -> None:
    wps = [
        Waypoint(0, 0, 0, "label", "hunt"),
        walk(100, 100),
        Waypoint(0, 0, 0, "check", "town"),
        walk(110, 100),
        Waypoint(0, 0, 0, "goto", "hunt"),
        Waypoint(0, 0, 0, "label", "town"),
        walk(120, 100),
        Waypoint(0, 0, 0, "goto", "hunt"),
    ]
    sim = Sim(wps, Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    assert sim.route.current == 3  # not due: past the check
    sim.route.current = 1
    sim.bot.refill_now = True
    sim.step()
    assert sim.route.current == 6 and not sim.bot.refill_now
    sim.route.current = 1
    sim.step()
    assert sim.route.current == 3  # the jump used it up


def test_a_lookahead_leaves_refill_now_pressed() -> None:
    """Fights look ahead past the check every tick: that must not use up the press."""
    wps = [
        Waypoint(0, 0, 0, "label", "hunt"),
        walk(100, 100),
        Waypoint(0, 0, 0, "check", "town"),
        walk(110, 100),
        Waypoint(0, 0, 0, "goto", "hunt"),
        Waypoint(0, 0, 0, "label", "town"),
        walk(120, 100),
    ]
    sim = Sim(wps, Position(100, 100, 7))
    sim.bot.refill_now = True
    assert sim.bot._positional_from(2, peek=True) == 6  # the lookahead follows the jump
    assert sim.bot.refill_now  # still pressed for the real check
    sim.bot.refill_now = False
    assert sim.bot._positional_from(2, peek=True) == 3


# doc: docs/prs/potion-count.md#potion-count
def test_check_jumps_to_town_while_potions_are_low() -> None:
    wps = [
        walk(100, 100),
        Waypoint(0, 0, 0, "check", "town"),
        walk(110, 100),
        Waypoint(0, 0, 0, "label", "town"),
        walk(120, 100),
    ]
    low = [True]
    sim = Sim(wps, Position(100, 100, 7), supplies_low=lambda: low[0])
    sim.bot.start()
    sim.step()
    assert sim.route.current == 4
    low[0], sim.route.current = False, 0
    sim.step()
    assert sim.route.current == 2


def test_a_check_with_a_tile_decides_once_the_bot_stands_on_it() -> None:
    low = [True]
    for due, after in ((True, 4), (False, 2)):
        wps = [
            walk(100, 100),
            Waypoint(105, 100, 7, "check", "town"),
            walk(110, 100),
            Waypoint(0, 0, 0, "label", "town"),
            walk(120, 100),
        ]
        low[0] = due
        sim = Sim(wps, Position(100, 100, 7), supplies_low=lambda: low[0])
        sim.bot.start()
        sim.step()
        assert sim.route.current == 1  # walks to the check first
        sim.pos = Position(105, 100, 7)
        sim.step()
        assert sim.route.current == after


@pytest.mark.parametrize(("due", "after"), [(True, 4), (False, 2)])
def test_a_check_read_in_the_background_waits_on_its_tile_with_the_same_answer(
    due: bool, after: int
) -> None:
    """The potion search held the tick ~1 s live (Forest Fury 2026-12-11 12:51:36):
    read on a worker from the tick's frame, the bot waits on the check meanwhile."""
    wps = [
        walk(100, 100),
        Waypoint(105, 100, 7, "check", "town"),
        walk(110, 100),
        Waypoint(0, 0, 0, "label", "town"),
        walk(120, 100),
    ]
    shot = np.zeros((4, 4, 3), np.uint8)
    gate, seen = threading.Event(), []

    def low(frame: np.ndarray) -> bool:
        seen.append(frame)
        gate.wait(5)
        return due

    sim = Sim(wps, Position(100, 100, 7), supplies_low=low, screen=lambda: shot, background=True)
    sim.bot.start()
    sim.step()
    sim.pos = Position(105, 100, 7)
    for _ in range(3):
        sim.step()
        assert sim.route.current == 1 and sim.reached == [0]  # waits on the check
    gate.set()
    _step_until(sim, lambda: sim.route.current != 1)
    assert sim.route.current == after and seen == [shot]


@pytest.mark.parametrize("low", [True, False])
def test_potions_are_counted_after_a_fight_and_the_bot_leaves_when_low(low: bool) -> None:
    """151 mana potions at one check, none left before the next one (2026-12-30)."""
    wps = [
        walk(150, 100),
        Waypoint(0, 0, 0, "check", "town"),
        walk(110, 100),
        Waypoint(0, 0, 0, "label", "town"),
        walk(120, 100),
    ]
    counts: list[int] = []

    def supplies(frame: np.ndarray | None = None, unread_low: bool = True) -> bool:
        counts.append(1)
        assert unread_low is (len(counts) > 1)  # after a fight "does not read" is not low
        return low

    scripts = SimpleNamespace(targeting_turned_off=False)
    shot = np.zeros((4, 4, 3), np.uint8)
    sim = Sim(
        wps, Position(100, 100, 7), supplies_low=supplies, screen=lambda: shot,
        background=True, scripts=scripts,
    )  # fmt: skip
    sim.bot.start()
    sim.step()
    assert not counts  # no fight yet
    sim.bot.resume(after_fight=True)
    _step_until(sim, lambda: bool(counts) and sim.bot._count_job is None)
    assert (sim.bot.refill_now, scripts.targeting_turned_off) == (low, False)
    sim.bot.resume(after_fight=True)
    sim.step()
    assert len(counts) == 1  # leaving already, or counted less than 10 s ago
    sim.pos = Position(150, 100, 7)
    _step_until(sim, lambda: sim.route.current > 1)
    assert sim.route.current == (4 if low else 2)


def test_low_potions_in_an_endless_fight_send_the_bot_home_with_targeting_on() -> None:
    """2026-12-31: 81 health potions down to 6 in one fight, no check on the way."""
    wps = [
        walk(150, 100),
        Waypoint(0, 0, 0, "check", "town"),
        walk(110, 100),
        Waypoint(0, 0, 0, "label", "town"),
        walk(120, 100),
        Waypoint(130, 100, 7, "deposit"),
    ]
    low = [False]
    sim = Sim(
        wps, Position(100, 100, 7), supplies_low=lambda *_a, **_k: low[0],
        screen=lambda: np.zeros((4, 4, 3), np.uint8), background=True,
        scripts=SimpleNamespace(targeting_turned_off=False),
    )  # fmt: skip
    sim.bot.start()
    sim.step()

    def fight(seconds: int) -> None:  # the loop never walks: no step()
        for _ in range(seconds * 10):
            sim.now += 0.1
            sim.bot.count_in_fight()
            time.sleep(0.0005)  # the count runs on its worker

    fight(30)
    assert not sim.bot.refill_now
    low[0] = True
    fight(45)
    assert sim.bot.refill_now
    assert not sim.bot.holds_attacks()
    sim.pos = Position(150, 100, 7)
    _step_until(sim, lambda: sim.route.current == 4)
    assert not sim.bot.holds_attacks()  # past the check too, all the way out


def test_label_goto_and_say_with_a_tile_wait_for_the_bot_to_stand_there() -> None:
    wps = [
        Waypoint(100, 100, 7, "label", "top"),
        Waypoint(103, 100, 7, "say", "hi"),
        Waypoint(105, 100, 7, "goto", "top"),
    ]
    sim = Sim(wps, Position(101, 100, 7))
    sim.bot.start()
    sim.step()
    assert sim.route.current == 0  # walks to the label first
    sim.pos = Position(100, 100, 7)
    sim.step()
    assert sim.route.current == 1
    sim.step()
    assert sim.fake.sent_lines == []  # not on the say tile yet
    sim.pos = Position(103, 100, 7)
    for _ in range(5):
        sim.step()
    assert sim.fake.sent_lines == ["K enter", "K h", "K i", "K enter"]
    sim.step(1.0)
    assert sim.route.current == 2
    sim.pos = Position(105, 100, 7)
    sim.step()
    assert sim.route.current == 1  # goto jumps on its tile: after label "top" is the say
    assert RouteFileLoader.parse(
        {"name": "r", "waypoints": [{"x": 1, "y": 2, "z": 7, "action": "label", "label": "a"}]}
    ).waypoints[0] == Waypoint(1, 2, 7, "label", "a")


def test_check_needs_an_existing_label() -> None:
    raw = {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7}, {"action": "check", "label": "x"}]}
    with pytest.raises(RouteError, match="check target"):
        RouteFileLoader.parse(raw)


# doc: docs/prs/refill.md#say-key-waypoints
def test_say_types_one_key_per_tick_then_holds_before_moving_on() -> None:
    wps = [walk(100, 100), Waypoint(0, 0, 0, "say", "Hi Bob"), walk(110, 100)]
    sim = Sim(wps, Position(100, 100, 7))
    sim.bot.start()
    for _ in range(15):
        sim.step()
    keys = ["K enter", "K h", "K i", "K space", "K b", "K o", "K b", "K enter"]
    assert sim.fake.sent_lines == keys
    assert sim.route.current == 1
    sim.step(1.0)
    assert sim.route.current == 2


def test_key_resends_a_press_the_wire_limiter_dropped() -> None:
    sim = Sim([Waypoint(0, 0, 0, "key", "F5"), walk(110, 100)], Position(100, 100, 7))
    limited = RateLimitedInput(sim.fake, RateLimiter(rate=1.0, capacity=1.0, clock=lambda: sim.now))
    limited.reserve = 0.0
    limited.press_combo("F1")  # empties the bucket
    sim.bot._input = limited
    sim.bot.start()
    sim.step()
    assert sim.fake.sent_lines == ["K F1"]  # dropped
    sim.step(1.0)
    assert sim.fake.sent_lines == ["K F1", "K F5"]


def test_drag_moves_holds_moves_and_lets_go_one_command_per_tick() -> None:
    sim = Sim([Waypoint(0, 0, 0, "drag", "100 200 300 400"), walk(110, 100)], Position(100, 100, 7))
    sim.bot.start()
    for _ in range(5):
        sim.step()
    a, b = sim.clicker.to_wire((100, 200)), sim.clicker.to_wire((300, 400))
    assert sim.fake.sent_lines == [f"A {a[0]} {a[1]}", "H L", f"A {b[0]} {b[1]}", "R L"]
    sim.step(1.0)
    assert sim.route.current == 1


def test_drag_needs_the_absolute_clicker() -> None:
    clicker = RecordingClicker()
    clicker._screen = None
    with pytest.raises(ValueError, match="absolute"):
        Sim([Waypoint(0, 0, 0, "drag", "1 2 3 4")], Position(100, 100, 7), clicker=clicker)


# doc: docs/prs/scripts.md#script-priority
def test_wait_holds_the_route_for_its_seconds() -> None:
    sim = Sim([Waypoint(0, 0, 0, "wait", "2"), walk(110, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.step(1.5)
    assert sim.route.current == 0
    sim.step(1.0)
    assert sim.route.current == 1 and sim.fake.sent_lines == []


def test_script_waypoint_starts_the_script_then_moves_on(tmp_path: Path) -> None:
    (tmp_path / "s.py").write_text("def run(bot):\n    yield bot.goto('back')\n")
    runner = ScriptRunner(tmp_path)
    wps = [Waypoint(0, 0, 0, "script", "s"), walk(110, 100), Waypoint(0, 0, 0, "label", "back")]
    sim = Sim(wps, Position(100, 100, 7), scripts=runner)
    sim.bot.start()
    sim.step()
    assert runner.running == "s"
    attach(runner, cavebot=sim.bot)
    while runner.running:
        runner.step(sim.state, sim.fake)
    assert sim.route.current == 2  # bot.goto jumped the route


# doc: docs/prs/position-tracking.md#script-tile
def test_script_waits_out_the_step_and_runs_again_when_the_floor_stays(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    (tmp_path / "s.py").write_text("def run(bot):\n    yield 0.0\n")
    runner = ScriptRunner(tmp_path)
    script = Waypoint(101, 100, 7, "script", "s")
    wps = [walk(100, 100), script, Waypoint(101, 100, 7, "label", "end"), walk(150, 100, 8)]
    sim = Sim(wps, Position(100, 100, 7), scripts=runner)
    sim.bot.start()
    sim.step()
    sim.pos = Position(101, 100, 7)
    sim.step()
    assert runner.running is None and sim.route.current == 1  # still mid-step
    sim.step(0.5)
    assert runner.running == "s"
    assert "script 's' from 101,100,7 (), still 0.50 s" in caplog.text
    runner.step(sim.state, sim.fake)
    sim.step()
    assert sim.route.current == 2
    sim.step(4.0)
    assert sim.route.current == 2  # waits for the wagon, no resync on floor 7
    sim.step(1.5)
    assert sim.route.current == 1  # floor 7 after 5 s: the script again


@pytest.mark.parametrize(
    ("action", "label"),
    [("say", "hi!"), ("key", "ctrl 1"), ("drag", "1 2 3"), ("wait", "soon"), ("script", "a b")],
)
def test_bad_say_or_key_label_refused(action: str, label: str) -> None:
    raw = {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7}, {"action": action, "label": label}]}
    with pytest.raises(RouteError, match=action):
        RouteFileLoader.parse(raw)


# -- tile actions ------------------------------------------------------------


def test_rope_presses_hotkey_clicks_tile_and_waits_for_floor_up() -> None:
    sim = Sim([Waypoint(100, 100, 7, "rope"), walk(100, 100, 6)], Position(100, 100, 7))
    sim.bot.start()
    for _ in range(4):
        sim.step()  # arrived: stands 0.2 s first
    assert sim.fake.sent_lines == []
    sim.step()
    assert sim.fake.sent_lines == ["K F9"]
    assert sim.clicker.clicks == [((440, 176), ClickSide.LEFT)]
    sim.step()  # still on z 7: no spam before reclick_interval
    assert len(sim.clicker.clicks) == 1
    sim.pos = Position(100, 100, 6)
    sim.step()
    assert sim.reached[0] == 0


def test_ladder_right_clicks_adjacent_tile() -> None:
    sim = Sim([Waypoint(101, 99, 7, "ladder")], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    assert sim.clicker.clicks == [((440 + 32, 176 - 32), ClickSide.RIGHT)]
    assert sim.fake.sent_lines == []
    sim.pos = Position(101, 99, 6)
    sim.step()
    assert sim.reached == [0] and not sim.bot.is_active()


def test_shovel_digs_then_steps_in_and_expects_floor_down() -> None:
    sim = Sim([Waypoint(100, 101, 7, "shovel")], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    assert sim.fake.sent_lines == ["K F10"]
    assert sim.clicker.clicks == [((440, 208), ClickSide.LEFT)] * 2
    sim.pos = Position(100, 101, 8)
    sim.step()
    assert sim.reached == [0]


def test_ladder_down_a_sewer_grate_is_done() -> None:
    sim = Sim([Waypoint(100, 100, 7, "ladder"), walk(105, 100, 8)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    assert sim.clicker.clicks[0][1] is ClickSide.RIGHT
    sim.pos = Position(100, 100, 8)
    sim.step()
    assert sim.reached == [0] and sim.bot.route.current == 1


def test_step_presses_its_key_once_on_its_tile_then_moves_on() -> None:
    # doc: docs/prs/steps.md#step-waypoint
    wps = [Waypoint(100, 101, 7, "step", "d"), walk(110, 100, 8)]
    sim = Sim(wps, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert sim.fake.sent_lines == ["K s"]  # taps onto the step tile
    sim.pos = Position(100, 101, 7)
    for _ in range(15):
        sim.step()  # the step did not move the player: still one press
    assert sim.fake.sent_lines == ["K s", "K d"]
    sim.pos = Position(101, 101, 8)  # fell through the hole
    sim.step(0.4)  # over 0.5 s after the press, under 1 s: the hold is over
    assert sim.reached == [0] and sim.route.current == 1
    assert sim.fake.sent_lines.count("K d") == 1


def test_a_step_that_teleports_far_re_anchors_the_position_at_the_next_waypoint() -> None:
    """2026-12-08: after the Aragonia tortoise the radar count kept the old
    spot and the bot walked diagonals; the far next waypoint re-anchors it."""
    wps = [Waypoint(100, 101, 7, "step", "w"), walk(1600, 900, 7)]
    sim = Sim(wps, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()  # walks onto the step tile
    sim.pos = Position(100, 101, 7)
    for _ in range(15):
        sim.step()
    assert sim.fake.sent_lines.count("K w") == 1
    sim.pos = Position(130, 140, 7)  # the radar count's wrong guess after the teleport
    sim.step(0.6)
    assert sim.route.current == 1
    assert sim.state.position_hint == Position(1600, 900, 7)


def test_a_far_teleport_a_step_early_goes_on_at_the_landing() -> None:
    """Middle Spike 2027-01-02 14:22: the teleporter took the player while the route stood
    at its step. The count had the old x, y on floor 11, a far later waypoint was near
    them, and the bot gave the route up and stood at the landing for good."""
    wps = [
        Waypoint(100, 101, 8, "stand"),
        Waypoint(100, 101, 8, "step", "w"),
        walk(1600, 900, 11),
        *[walk(1600 + n, 900, 11) for n in range(1, 30)],
        Waypoint(105, 107, 11, "stairs"),
        walk(105, 107, 10),
    ]
    sim = Sim(wps, Position(100, 101, 8), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert sim.route.current == 1
    sim.pos = Position(100, 101, 11)
    sim.step(0.05)
    assert sim.route.current == 2
    assert sim.state.position_hint == Position(1600, 900, 11)


def test_stairs_before_a_long_walk_keep_the_position() -> None:
    """Forest Fury 2026-12-09: stairs down, then a waypoint 35 sqm away."""
    wps = [Waypoint(100, 101, 4, "step", "a"), walk(135, 105, 5)]
    sim = Sim(wps, Position(100, 101, 4), walk_keys=True)
    sim.bot.start()
    for _ in range(15):
        sim.step()
    assert sim.fake.sent_lines.count("K a") == 1
    sim.pos = Position(99, 102, 5)  # down the stairs, next to them
    sim.step(0.6)
    assert sim.route.current == 1 and sim.state.position_hint is None


def test_a_step_down_a_hole_keeps_the_position() -> None:
    wps = [Waypoint(100, 101, 7, "step", "s"), walk(110, 100, 8)]
    sim = Sim(wps, Position(100, 101, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    sim.pos = Position(100, 102, 8)  # fell through the hole
    sim.step(0.6)
    assert sim.route.current == 1 and sim.state.position_hint is None


def test_a_walk_that_overshoots_onto_the_steps_stairs_counts_the_step() -> None:
    """Forest Fury 2026-12-09 10:42: the walk to the step ran onto its stairs,
    the resync went back up the stairs before it and the hunt looped."""
    wps = [
        Waypoint(108, 101, 6, "step", "w"),  # up to floor 5
        walk(100, 104, 5),
        Waypoint(106, 100, 5, "step", "d"),  # down onto 107,100
        walk(106, 115, 6),
    ]
    sim = Sim(wps, Position(100, 104, 5), walk_keys=True)
    sim.bot.start()
    sim.route.current = 2
    sim.step()
    sim.pos = Position(107, 101, 6)  # the walk key ran on, down the stairs
    sim.step(0.6)
    assert sim.route.current == 3


def test_step_label_is_a_walk_key() -> None:
    raw = {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7, "action": "step", "label": "w"}]}
    assert RouteFileLoader.parse(raw).waypoints[0].label == "w"
    raw["waypoints"][0]["label"] = "F5"  # type: ignore[index]
    with pytest.raises(RouteError, match="step label"):
        RouteFileLoader.parse(raw)


def test_action_retried_when_floor_does_not_change() -> None:
    sim = Sim([Waypoint(100, 100, 7, "ladder")], Position(100, 100, 7))
    sim.bot.start()
    for _ in range(25):
        sim.step()
    assert len(sim.clicker.clicks) == 2


# -- stuck / floor change / stop -----------------------------------------------


def test_stuck_same_position_raises_alarm_and_keeps_trying() -> None:
    sim = Sim([walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    for _ in range(1190):  # 59.5 s standing still
        sim.step()
    assert sim.bot.alarm is None
    for _ in range(20):
        sim.step()
    assert sim.bot.is_active() and sim.bot.alarm == "stuck"
    clicks = len(sim.clicker.clicks)
    run_until(sim, sim.now + 10)
    assert len(sim.clicker.clicks) > clicks  # still clicking the waypoint
    sim.pos = Position(101, 100, 7)
    sim.step()
    assert sim.bot.alarm is None  # moving again


def run_until(sim: Sim, seconds: float) -> None:
    while sim.now < seconds - 1e-9:
        sim.step()


def test_blocked_sidesteps_left_then_skips_walk_waypoint() -> None:
    sim = Sim([walk(120, 100), walk(140, 100)], Position(100, 100, 7))
    sim.bot.start()
    run_until(sim, 3.2)
    assert sim.clicker.clicks[-1] == ((70, 69), ClickSide.LEFT)  # north of an east walk
    sim.pos = Position(100, 99, 7)
    sim.step()
    assert sim.route.current == 1


def test_blocked_tries_right_side_second_then_still_goes_stuck() -> None:
    sim = Sim([walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    run_until(sim, 6.2)
    targets = [t for t, _ in sim.clicker.clicks]
    assert (70, 69) in targets and targets[-1] == (70, 71)
    run_until(sim, 61.0)
    assert sim.bot.alarm == "stuck"
    targets = [t for t, _ in sim.clicker.clicks]
    assert targets.count((70, 69)) == 1 and targets.count((70, 71)) == 1


def test_blocked_non_walk_waypoint_is_retried_not_skipped() -> None:
    sim = Sim([Waypoint(120, 100, 7, "node"), walk(140, 100)], Position(100, 100, 7))
    sim.bot.start()
    run_until(sim, 3.2)
    sim.pos = Position(100, 99, 7)
    sim.step()
    assert sim.route.current == 0


def test_unreadable_position_sends_nothing_and_still_times_out() -> None:
    sim = Sim([walk(120, 100)], Position(100, 100, 7))
    sim.pos = None
    sim.bot.start()
    for _ in range(1220):
        sim.step()
    assert sim.clicker.clicks == [] and sim.bot.alarm == "stuck"


def test_unexpected_floor_change_resyncs_to_waypoint_on_new_floor() -> None:
    sim = Sim([walk(110, 100), walk(120, 100), walk(130, 100, 8)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.pos = Position(100, 100, 8)  # fell through a hole
    sim.step()
    assert sim.route.current == 2 and sim.bot.is_active()
    sim.step()
    assert sim.clicker.clicks[-1][0][0] > MINIMAP[0] + MINIMAP[2] // 2  # walking east


# doc: docs/prs/position-lost.md#wait-on-an-unknown-floor
def test_floor_with_no_waypoint_alarms_lost_and_waits_for_the_floor_back() -> None:
    sim = Sim([walk(110, 100), walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.pos = Position(100, 100, 9)  # a misread floor
    sim.step()
    assert sim.bot.is_active() and sim.bot.alarm == "lost"
    clicks = len(sim.clicker.clicks)
    sim.step()
    assert len(sim.clicker.clicks) == clicks  # waits, does not walk blind
    sim.pos = Position(100, 100, 7)  # the floor reads right again
    sim.step()
    assert sim.bot.alarm is None and sim.route.current == 0
    sim.step(3.0)
    assert len(sim.clicker.clicks) > clicks  # walking on


def test_go_to_walks_to_the_picked_waypoint_next() -> None:
    sim = Sim([walk(110, 100), walk(120, 100), walk(130, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.bot.go_to(2)
    sim.pos = Position(130, 100, 7)
    sim.step()
    assert sim.reached == [2] and not sim.bot.is_active()


def test_stop_mid_route_and_restart() -> None:
    sim = Sim([walk(110, 100), walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()
    sim.pos = Position(110, 100, 7)
    sim.step()
    sim.bot.stop()
    clicks = len(sim.clicker.clicks)
    sim.step()
    assert not sim.bot.is_active() and len(sim.clicker.clicks) == clicks
    sim.bot.start()
    assert sim.route.current == 0 and sim.bot.is_active()


def test_switch_route_starts_the_new_route_at_waypoint_zero() -> None:
    sim = Sim([walk(110, 100), walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.route.current = 1
    new_route = Route("other", "", [walk(130, 100), walk(140, 100)], loop=False)
    sim.bot.switch_route(new_route)
    assert sim.bot.route is new_route and new_route.current == 0 and sim.bot.is_active()


def test_screen_not_ok_sends_nothing() -> None:
    sim = Sim([walk(110, 100)], Position(100, 100, 7))
    sim.state.screen_ok = False
    sim.bot.start()
    sim.step()
    assert sim.clicker.clicks == []


def test_runs_from_game_loop_move_step() -> None:
    sim = Sim([walk(110, 100)], Position(100, 100, 7))
    loop = GameLoop(
        sim.state,
        sim.fake,
        LoopConfig(enable_f12_monitor=False),
        move_provider=lambda _s: sim.bot.is_active(),
        move_action=sim.bot.step,
    )
    sim.bot.start()
    loop.tick()
    assert len(sim.clicker.clicks) == 1
    sim.pos = Position(110, 100, 7)
    loop.tick()
    assert not sim.bot.is_active()


# -- F-06: stuck-timer reset on MOVE re-entry ---------------------------------


def test_resume_resets_stuck_timer_on_move_reentry() -> None:
    """F-06: re-entering MOVE calls resume(), which resets the stuck timer.

    Time spent in a fight/IDLE (the loop is NOT in MOVE, so the cavebot's
    step() is not called and only the clock advances) must not count toward
    "stuck". When MOVE is (re)entered the loop calls Cavebot.resume()
    (loop.py _enter_state), restarting _last_move so the first MOVE step
    after re-entry does not immediately halt as stuck.
    """
    sim = Sim([walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()  # clock=0.05; _last_move set while in MOVE

    # Simulate a >stuck_timeout fight/IDLE: the loop leaves MOVE, so the
    # cavebot's step() is not called and only the clock advances.
    sim.now += 61.0  # 61 s > stuck_timeout (60 s)

    # The loop calls resume() when the state transitions back to MOVE.
    sim.bot.resume()

    # The first MOVE step after re-entry must NOT immediately halt as stuck.
    sim.step()
    assert sim.bot.alarm is None
    assert sim.bot.is_active()


def test_stuck_still_alarms_without_resume_after_long_idle() -> None:
    """Contrast for F-06: without resume() a long idle WOULD halt as stuck.

    Proves the resume() call on MOVE re-entry (not the passage of time alone)
    is what prevents the false stuck halt -- i.e. the fix is load-bearing.
    """
    sim = Sim([walk(120, 100)], Position(100, 100, 7))
    sim.bot.start()
    sim.step()  # clock=0.05; _last_move set

    # Long fight/IDLE with NO resume() (the bug: timer not reset).
    sim.now += 61.0
    sim.step()
    assert sim.bot.alarm == "stuck"
    assert sim.bot.is_active()  # alarm only, still trying


def test_loop_calls_cavebot_resume_on_move_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F-06 wiring: entering MOVE calls cavebot.resume() (loop._enter_state).

    Closes the "verify it is actually called" requirement with a test: a MOVE
    transition dispatches through _enter_state, which calls cavebot.resume()
    so a long fight/loot never trips the stuck halt on the first MOVE.
    """
    sim = Sim([walk(110, 100)], Position(100, 100, 7))
    loop = GameLoop(
        sim.state,
        sim.fake,
        LoopConfig(enable_f12_monitor=False),
        modules=DecisionModules(cavebot=sim.bot),
    )
    resumed: list[float] = []
    original_resume = sim.bot.resume

    def _spy_resume(after_fight: bool = False) -> None:
        original_resume(after_fight)
        resumed.append(sim.now)

    monkeypatch.setattr(sim.bot, "resume", _spy_resume)
    sim.bot.start()
    loop.tick()
    assert loop.current_state is BotState.MOVE
    assert resumed, "cavebot.resume() not called on MOVE entry"


def test_busy_clicker_is_stepped_not_rerequested_and_cancelled_on_advance() -> None:
    """P5: a pending click is driven one step per tick, never re-queued."""

    class SlowClicker(RecordingClicker):
        def __init__(self) -> None:
            super().__init__()
            self.pending = 0
            self.steps = 0

        @property
        def busy(self) -> bool:
            return self.pending > 0

        def request(self, target: tuple[int, int], **kw: object) -> None:
            super().request(target)
            self.pending = 5

        def step(self) -> bool | None:
            self.steps += 1
            self.pending -= 1
            return None

        def cancel(self) -> None:
            super().cancel()
            self.pending = 0

    sim = Sim([walk(105, 100)], Position(100, 100, 7))
    slow = SlowClicker()
    sim.clicker = slow
    sim.bot._clicker = slow
    sim.bot.start()
    for _ in range(30):  # 1.5 s idle: past reclick_interval while busy
        sim.step()
        if len(slow.clicks) > 1:
            break
    assert slow.steps >= 5  # first step on request, then one per tick
    sim.pos = Position(105, 100, 7)
    cancels = slow.cancels
    sim.step()
    assert sim.reached == [0] and slow.cancels > cancels


# -- T3.F10.K1: node, stand and lure ------------------------------------------


@pytest.mark.parametrize(
    ("action", "near", "reached"),
    [("node", 3, True), ("node", 4, False), ("stand", 1, False), ("stand", 0, True)],
)
def test_arrival_distance_per_action(action: str, near: int, reached: bool) -> None:
    sim = Sim([Waypoint(110, 100, 7, action)], Position(100, 100, 7))
    sim.bot.start()
    sim.pos = Position(110 - near, 100, 7)
    sim.step()
    assert (sim.reached == [0]) is reached


def test_lure_waypoint_holds_attacks_until_reached() -> None:
    sim = Sim([Waypoint(110, 100, 7, "lure"), walk(120, 100)], Position(100, 100, 7))
    sim.state.selected_target = Monster(name="Wolf")
    loop = GameLoop(
        sim.state,
        sim.fake,
        LoopConfig(enable_f12_monitor=False),
        modules=DecisionModules(cavebot=sim.bot),
    )
    sim.bot.start()
    assert sim.bot.luring()
    loop.tick()
    assert loop.current_state is BotState.MOVE
    sim.pos = Position(110, 100, 7)
    loop.tick()  # lure reached; the next waypoint is a plain walk
    assert not sim.bot.luring()
    loop.tick()
    assert loop.get_stats()["state"] == BotState.ATTACK.value


# -- T8.F5.K1: stairs ---------------------------------------------------------


def test_stairs_walks_onto_the_tile_and_is_done_on_a_floor_change() -> None:
    sim = Sim([Waypoint(105, 100, 7, "stairs"), walk(110, 100, 6)], Position(100, 100, 7))
    sim.bot.start()
    sim.pos = Position(104, 100, 7)
    sim.step()
    assert sim.reached == []  # next to the stairs is not on them
    sim.pos = Position(105, 100, 6)  # stepped on, went up
    sim.step()
    assert sim.reached == [0] and sim.route.current == 1 and sim.bot.is_active()


# -- arrow-key walking ------------------------------------------------------


def pressed(sim: Sim) -> list[str]:
    """The walk keys pressed down, in order (a held key's release is left out)."""
    return [line[2:] for line in sim.fake.sent_lines if line.startswith("D ")]


#: Steps of 0.05 s for two presses of 0.7 s that did not move: blocked.
_BLOCK_STEPS = 30


def test_walk_keys_needs_an_input_backend() -> None:
    route = Route("test", "", [walk(100, 103)], loop=False)
    state = WorldState(client_focused=True, screen_ok=True)
    with pytest.raises(ValueError, match="walk_keys"):
        Cavebot(route, MINIMAP, RecordingClicker(), state, game_region=GAME, walk_keys=True)


def test_walk_keys_presses_one_arrow_per_step() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"] and sim.clicker.clicks == []
    sim.step()  # still on the old tile: no second press yet
    assert pressed(sim) == ["s"]
    sim.pos = Position(100, 101, 7)
    sim.step()  # moved: next step at once
    assert pressed(sim) == ["s"] * 2
    for _ in range(15):  # 0.7 s without moving: maybe a lag, press once more
        sim.step()
    assert pressed(sim)[2] == "s"
    for _ in range(15):  # still not moved: blocked, press around it
        sim.step()
    assert pressed(sim)[3] in ("a", "d")


def test_walk_keys_go_around_stairs_and_step_tiles() -> None:
    # doc: docs/prs/steps.md#floor-change-tiles
    wps = [walk(100, 104), Waypoint(100, 101, 7, "stairs"), Waypoint(101, 99, 7, "step", "w")]
    sim = Sim(wps, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert pressed(sim)[0] in ("a", "d", "z", "c")  # not down onto the stairs


def test_walk_keys_avoid_a_tile_that_moved_the_player() -> None:
    # doc: docs/prs/steps.md#floor-change-tiles
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"]
    sim.pos = Position(130, 130, 7)  # the tile below was a teleport
    sim.step()
    sim.pos = Position(100, 100, 7)  # back again
    sim.step(1.0)
    assert pressed(sim)[-1] != "s"


def test_a_fight_chase_is_no_jump() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"]
    sim.bot.resume()  # back from a fight that chased the character away
    sim.pos = Position(110, 100, 7)
    sim.step()
    sim.pos = Position(100, 100, 7)
    sim.step(1.0)
    assert pressed(sim)[-1] == "s"  # the tile below is still walkable


# doc: docs/prs/near-targeting.md#skip-passed-waypoints
def _chased_ahead(middle: Waypoint, **kw: Any) -> Sim:
    """Waypoint 0 at (100, 110); a fight chased the character to (112, 110)."""
    route = [walk(100, 110), walk(105, 110), middle, walk(115, 110), walk(140, 110)]
    sim = Sim(route, Position(100, 100, 7), **kw)
    sim.bot.start()
    sim.pos = Position(112, 110, 7)
    return sim


def test_after_a_fight_the_farthest_no_farther_waypoint_is_next() -> None:
    sim = _chased_ahead(walk(110, 110))
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 3  # 3 tiles away; 4 is farther than waypoint 0


def test_after_a_fight_no_skip_past_an_action_waypoint() -> None:
    sim = _chased_ahead(Waypoint(110, 110, 7, "stairs"))
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 1


def test_no_skip_when_the_option_is_off_or_not_after_a_fight() -> None:
    sim = _chased_ahead(walk(110, 110), skip_waypoints_passed_in_fight=False)
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 0
    sim = _chased_ahead(walk(110, 110))
    sim.bot.resume()
    assert sim.route.current == 0


def _room_fight(route: list[Waypoint], stood: list[tuple[int, int]], **kw: Any) -> Sim:
    """A fight from waypoint 0 that stood on *stood*, ending back at the first tile."""
    sim = Sim(route, Position(100, 100, 7), **kw)
    sim.bot.start()
    for x, y in stood:
        sim.pos = Position(x, y, 7)
        sim.bot.note_fight_tile()
    sim.pos = Position(*stood[0], 7)
    return sim


_ROOM = [walk(100, 100), walk(105, 100), walk(110, 100), walk(115, 100), walk(140, 100)]


def test_after_a_fight_the_waypoints_it_came_near_are_skipped() -> None:
    sim = _room_fight(_ROOM, [(101, 101), (106, 102), (110, 97), (113, 100), (101, 100)])
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 4  # the way out


def test_after_a_fight_a_waypoint_not_come_near_stops_the_skip() -> None:
    sim = _room_fight(_ROOM, [(101, 101), (106, 102), (115, 100), (101, 100)])
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 2  # 110 was never near: walk there


def test_after_a_fight_an_action_waypoint_and_its_approach_are_never_skipped() -> None:
    route = [walk(100, 100), walk(105, 100), Waypoint(110, 100, 7, "stairs"), walk(115, 100)]
    sim = _room_fight(route, [(101, 101), (106, 100), (110, 101), (114, 100), (101, 100)])
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 1  # the walk waypoint leading onto the stairs


def test_after_a_fight_the_walk_before_an_action_waypoint_is_kept() -> None:
    route = [walk(100, 100), walk(103, 100), walk(106, 100), Waypoint(108, 100, 7, "stairs")]
    sim = _room_fight(route, [(101, 101), (103, 101), (106, 101), (101, 100)])
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 2


def test_fight_tiles_count_for_one_fight_only() -> None:
    sim = _room_fight(_ROOM, [(101, 101), (106, 102), (110, 97), (113, 100), (101, 100)])
    sim.bot.resume()  # not after a fight: nothing skipped, tiles forgotten
    assert sim.route.current == 0
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 0


def test_covered_skip_off_with_the_option() -> None:
    sim = _room_fight(
        _ROOM,
        [(101, 101), (106, 102), (110, 97), (113, 100), (101, 100)],
        skip_waypoints_passed_in_fight=False,
    )
    sim.bot.resume(after_fight=True)
    assert sim.route.current == 0


def test_walk_keys_hold_the_key_until_the_way_turns_or_stops() -> None:
    sim = Sim([walk(100, 103), walk(96, 102)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    sim.pos = Position(100, 101, 7)
    sim.step()  # same way on: the key stays down
    assert sim.fake.sent_lines == ["D s", "D s"]
    sim.pos = Position(100, 102, 7)
    sim.step()  # waypoint 0 reached
    sim.step()  # waypoint 1 is left: let go of down, hold left
    assert sim.fake.sent_lines[2:] == ["U s", "D a"]
    sim.state.selected_target = Monster("Rat", 100.0)
    sim.step()  # a fight: let go
    assert sim.fake.sent_lines[-1] == "U a"
    sim.bot.stop()
    assert sim.fake.sent_lines[-1] == "U a"  # nothing held twice


# doc: docs/prs/route-trust.md#walked-lines
def test_walk_keys_trust_the_route_over_a_wrong_wall_on_the_map(tmp_path: Path) -> None:
    tile = np.full((256, 256, 3), (0, 255, 255), np.uint8)  # all wall...
    tile[0:30, 5:7] = 100  # ...but a 2-wide corridor going south
    tile[10, 5:7] = (0, 255, 255)  # a row the client's map gets wrong
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    route = [walk(5, 4), walk(5, 16), walk(6, 20)]
    sim = Sim(route, Position(5, 4, 7), walk_keys=True, cost_map=CostMap(tmp_path))
    sim.bot.start()
    sim.bot._stuck_allowed_until = 1e9  # right after a fight, as in the sewer log
    for _ in range(5):
        sim.step()
    assert sim.route.current == 1  # not skipped to a waypoint "with a way"
    assert pressed(sim)[-1] == "s"  # walking south through the row


def _step_until_planned(sim: Sim) -> None:
    for _ in range(5):  # the first step reaches waypoint 0, then the walk is planned
        sim.step()
        if sim.bot.planned_path:
            return


def _corridor_map(
    tmp_path: Path, blocked: tuple[int, int] | None = None, hole: tuple[int, int] | None = None
) -> CostMap:
    """A 3-wide corridor x 4..6 going south; *blocked* on the cost map, *hole*
    yellow on the colour map (a floor change)."""
    cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
    cost[0:30, 4:7] = 100
    colour = np.full((256, 256, 3), 80, np.uint8)
    if blocked is not None:
        cost[blocked[1], blocked[0]] = (0, 255, 255)
    if hole is not None:
        colour[hole[1], hole[0]] = (0, 255, 255)
    (tmp_path / "cost").mkdir()
    cv2.imwrite(str(tmp_path / "cost" / "0_0_7.png"), cost)
    cv2.imwrite(str(tmp_path / "0_0_7.png"), colour)
    return CostMap(tmp_path / "cost")


def test_the_walk_key_is_tapped_beside_stairs(tmp_path: Path) -> None:
    """2026-12-31: a held key walked one tile further, onto the stairs."""
    costs = _corridor_map(tmp_path, hole=(5, 8))
    sim = Sim([walk(5, 7)], Position(5, 4, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    assert sim.fake.sent_lines == ["D s"]
    sim.pos = Position(5, 6, 7)
    sim.bot._target = (5, 7, 7)
    sim.bot._press_walk_key((0, 1))
    assert sim.fake.sent_lines[-2:] == ["U s", "K s"]


def test_stairs_walked_onto_by_mistake_do_not_close_the_tile_aimed_at(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    sim = Sim([walk(5, 20)], Position(5, 6, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    change = SimpleNamespace(to=(5, 9, 6))
    sim.bot._floor_changes = lambda x, y, z: (change,) if (x, y) == (5, 8) else ()  # type: ignore
    sim.bot._previous_pos, sim.bot._target = Position(5, 7, 7), (6, 8, 7)
    sim.bot._learn_jump(Position(5, 10, 6))
    assert (6, 8, 7) not in sim.bot._jumped
    sim.bot._learn_jump(Position(30, 30, 6))  # nowhere near the stairs' top: the tile did it
    assert (6, 8, 7) in sim.bot._jumped


def test_a_tile_black_on_the_minimap_is_never_walked(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path)
    colour = cv2.imread(str(tmp_path / "0_0_7.png"))
    assert colour is not None
    colour[8, 5] = 0  # black on the minimap, walkable on the cost map
    cv2.imwrite(str(tmp_path / "0_0_7.png"), colour)
    costs = CostMap(tmp_path / "cost")
    assert not costs.walkable(5, 8, 7) and costs.walkable(5, 7, 7)
    sim = Sim([walk(5, 4), walk(5, 12)], Position(5, 4, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    _step_until_planned(sim)
    assert sim.bot.planned_path and (5, 8) not in sim.bot.planned_path


# doc: docs/prs/avoid-holes.md#floor-change-tiles
def test_walk_keys_go_around_a_hole_on_the_straight_way(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    assert costs.floor_change(5, 8, 7) and not costs.floor_change(5, 7, 7)
    sim = Sim([walk(5, 4), walk(5, 12)], Position(5, 4, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    _step_until_planned(sim)
    assert sim.bot.planned_path and (5, 8) not in sim.bot.planned_path


def test_walk_keys_walk_onto_a_hole_when_it_is_the_waypoint(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    route = [walk(5, 4), Waypoint(5, 8, 7, "stairs")]
    sim = Sim(route, Position(5, 4, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    _step_until_planned(sim)
    assert sim.bot.planned_path[-1] == (5, 8)  # the route asks for it: onto it


# doc: docs/prs/client-hotkeys.md#leave-floor
def test_a_floor_with_no_reachable_waypoint_goes_to_the_next_one_on_it(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path)  # no floor change to leave by
    route = [walk(5, 4, 6), walk(5, 12, 6), walk(20, 20, 7)]  # (20, 20) is off the corridor
    sim = Sim(route, Position(5, 4, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.pos = Position(5, 4, 7)  # a fight chased the character up a ramp
    sim.step()
    assert sim.route.current == 2 and sim.bot.alarm is None  # tried anyway, not "lost"


# doc: docs/prs/client-hotkeys.md#keep-route-on-a-wrong-floor
def test_a_step_onto_a_closed_off_platform_goes_back_down_and_on(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    # waypoint 2 is on floor 7 but off the corridor: the platform does not reach it
    route = [walk(5, 4, 6), walk(5, 12, 6), walk(100, 100, 7), walk(5, 20, 6)]
    sim = Sim(route, Position(5, 4, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    assert sim.route.current == 1
    sim.pos = Position(5, 4, 7)  # waypoint 0's step led up onto the platform
    _step_until_planned(sim)
    assert sim.route.current == 1  # not resynced to waypoint 2: the route stays put
    assert sim.bot.planned_path[-1] == (5, 8)  # back down by the stairs
    sim.pos = Position(5, 8, 6)
    sim.step()
    assert sim.route.current == 1 and sim.bot.alarm is None  # goes on where it left off


# doc: docs/prs/client-hotkeys.md#leave-floor
def test_stuck_with_no_reachable_waypoint_on_the_floor_leaves_by_the_floor_change(
    tmp_path: Path,
) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    route = [walk(5, 4, 6), walk(5, 12, 6), walk(100, 100, 7)]  # (100, 100) is off the corridor
    sim = Sim(route, Position(5, 4, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.pos = Position(5, 4, 7)  # a fight chased the character onto a closed-off platform
    sim.bot._skip_unreachable(sim.pos, sim.bot._map_walkable)  # stuck: no way to waypoint 2
    _step_until_planned(sim)
    assert sim.bot.planned_path[-1] == (5, 8)  # off this floor, not to (100, 100)
    sim.pos = Position(5, 8, 6)  # back down
    sim.step()
    assert sim.route.current == 1 and sim.bot.alarm is None


# doc: docs/prs/client-hotkeys.md#waypointless-floor
def test_a_floor_with_no_waypoint_is_left_and_a_dead_exit_not_taken_again(
    tmp_path: Path,
) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    sim = Sim([walk(5, 4, 6), walk(5, 12, 6)], Position(5, 4, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.pos = Position(5, 4, 7)  # chased up onto a roof with no waypoint
    _step_until_planned(sim)
    assert sim.bot.planned_path[-1] == (5, 8) and sim.bot.alarm is None
    sim.pos = Position(5, 8, 8)  # those stairs led to another floor with no waypoint
    sim.step()
    assert (5, 8, 7) in sim.bot._dead_exits
    sim.pos = Position(5, 4, 7)
    sim.step()
    assert sim.bot.alarm == "lost"  # the only floor change is the dead one


# doc: docs/prs/client-hotkeys.md#climb-back-after-a-fall
def test_after_a_fall_a_way_out_that_goes_further_down_is_not_taken_again(
    tmp_path: Path,
) -> None:
    costs = _corridor_map(tmp_path, hole=(5, 8))
    # floors 7 and 8 have waypoints, but the corridor reaches none of them
    route = [walk(5, 4, 6), walk(5, 12, 6), walk(100, 100, 7), walk(200, 200, 8)]
    sim = Sim(route, Position(5, 4, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.pos = Position(5, 4, 7)  # fell through a hole during a fight
    _step_until_planned(sim)
    assert (5, 4, 6) in sim.bot._jumped  # the hole is avoided from now on
    assert sim.bot.planned_path[-1] == (5, 8)  # the nearest way out
    sim.pos = Position(5, 8, 8)  # it was another hole: further from floor 6
    sim.step()
    assert (5, 8, 7) in sim.bot._dead_exits  # never taken again: no bouncing 7 <-> 8


# doc: docs/prs/avoid-holes.md#route-lines-last
def test_route_lines_only_where_the_map_shows_no_way(tmp_path: Path) -> None:
    costs = _corridor_map(tmp_path, blocked=(5, 8))  # a way around it exists
    sim = Sim([walk(5, 4), walk(5, 12)], Position(5, 4, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    _step_until_planned(sim)
    assert sim.bot.planned_path and (5, 8) not in sim.bot.planned_path


def test_walked_tiles_are_the_lines_between_waypoints_on_one_floor() -> None:
    from moonlight.cavebot.route import walked_tiles

    wps = [walk(0, 0), walk(3, 0), walk(3, 0, z=6), walk(3, 2)]
    # The floor-6 waypoint breaks the line: (3, 0, 7) to (3, 2, 7) are not neighbours.
    assert walked_tiles(wps, loop=False) == {(0, 0, 7), (1, 0, 7), (2, 0, 7), (3, 0, 7)}


def test_walk_keys_follow_the_cost_map_around_a_wall(tmp_path: Path) -> None:
    tile = np.full((256, 256, 3), 100, np.uint8)
    tile[0:10, 4] = (0, 255, 255)  # wall at x = 4, y 0..9; walk around below it
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    costs = CostMap(tmp_path)
    assert next_step((3, 5, 7), (6, 5, 7), costs.walkable)[:2] == ((0, 1), 13)  # type: ignore[index]
    assert next_step((3, 5, 7), (3, 2, 7), costs.walkable) == ((0, -1), 3, [(3, 4), (3, 3), (3, 2)])
    sim = Sim([walk(6, 5)], Position(3, 5, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"]


def test_cost_map_no_path_when_walled_in(tmp_path: Path) -> None:
    tile = np.full((256, 256, 3), (0, 255, 255), np.uint8)
    tile[50, 50] = 100
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    assert next_step((50, 50, 7), (60, 50, 7), CostMap(tmp_path).walkable, margin=5) is None
    assert CostMap(tmp_path / "missing").empty


def test_walk_keys_remember_every_blocked_tile() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"]
    for _ in range(_BLOCK_STEPS):  # an NPC stands below: try around it
        sim.step()
    assert pressed(sim)[-1] == "a"
    sim.pos = Position(99, 100, 7)
    sim.step()
    assert pressed(sim)[-1] == "s"
    for _ in range(_BLOCK_STEPS):  # that way is blocked too: not down again, not back right
        sim.step()
    assert pressed(sim)[-1] == "a"
    sim.pos = Position(98, 100, 7)
    sim.step()
    assert pressed(sim)[-1] == "s"


def test_walk_keys_forget_a_blocked_tile_after_a_while() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    for _ in range(_BLOCK_STEPS):
        sim.step()
    assert pressed(sim)[-1] == "a"
    sim.pos = Position(99, 100, 7)
    sim.step(13.0)  # the NPC left meanwhile
    sim.pos = Position(100, 100, 7)
    sim.step()
    assert pressed(sim)[-1] == "s"  # straight through again


#: Creatures on all 8 tiles around the player (slot (7, 5)).
_RING = [(6, 4), (7, 4), (8, 4), (6, 5), (8, 5), (6, 6), (7, 6), (8, 6)]


def _creature_sim(monkeypatch: pytest.MonkeyPatch, slots: list[tuple[int, int]]) -> Sim:
    """Keys mode, waypoint below, *slots* show up after the first step and block it."""
    seen: list[tuple[int, int]] = []
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: seen)
    sim = Sim(
        [walk(100, 104)],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
    )
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"]  # nothing seen yet
    seen.extend(slots)
    for _ in range(_BLOCK_STEPS):  # the step down did nothing: blocked
        sim.step()
    return sim


def test_walk_keys_avoid_creatures_after_a_block(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _creature_sim(monkeypatch, [(6, 5)])  # a creature left of the player
    assert pressed(sim)[-1] == "d"


def test_walk_keys_plan_again_when_a_creature_moves_into_the_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[int, int]] = []
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: seen)
    sim = Sim(
        [walk(100, 104)],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
    )
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["s"]
    seen.append((7, 6))  # a rat steps onto the tile below
    sim.step(0.5)  # once the view settled, before the 0.7 s key retry
    assert pressed(sim)[-1] != "s"  # around it, not into it


def test_walk_keys_step_diagonally_past_creatures(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _creature_sim(monkeypatch, [(6, 5), (8, 5), (7, 4), (7, 6)])  # only the free corners
    assert pressed(sim)[-1] in ("z", "c")


def test_walk_keys_stuck_without_seeing_creatures() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.state.monsters = [Monster("Rat", 100.0)]
    sim.bot.start()
    for _ in range(400):  # every tile around bumped, the scan saw nothing
        sim.step()
        if sim.bot.stuck_on_creatures:
            break
    assert sim.bot.stuck_on_creatures
    assert len(set(pressed(sim))) == 8  # tried all 8 tiles first


def test_walk_keys_stuck_when_creatures_close_every_way(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _creature_sim(monkeypatch, _RING)
    assert pressed(sim)[-1] in ("a", "d")  # nothing to fight: a tile not bumped
    assert not sim.bot.stuck_on_creatures
    sim.state.monsters = [Monster("Rat", 100.0)]
    for _ in range(_BLOCK_STEPS):
        sim.step()
    assert sim.bot.stuck_on_creatures  # the loop's targeting takes over
    n = len(pressed(sim))
    sim.state.selected_target = sim.state.monsters[0]
    for _ in range(_BLOCK_STEPS):  # fighting: no key
        sim.step()
    sim.state.selected_target = None
    sim.bot.on_target_killed()  # the loop calls it after a kill
    for _ in range(_BLOCK_STEPS):  # the way is still closed: stuck again, still no key
        sim.step()
    assert sim.bot.stuck_on_creatures
    assert len(pressed(sim)) == n
    slots = [(6, 5)]  # the others died: the tile below is free again
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: slots)
    for _ in range(_BLOCK_STEPS):
        sim.step()
    assert not sim.bot.stuck_on_creatures
    assert pressed(sim)[n:][:1] == ["s"]


def test_walk_keys_try_unbumped_tiles_with_an_empty_battle_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _creature_sim(monkeypatch, _RING)  # the scan says creatures close every way
    assert pressed(sim)[-1] in ("a", "d")  # not the bumped tile below
    for _ in range(_BLOCK_STEPS):  # that tile is blocked too: the other side next
        sim.step()
    assert set(pressed(sim)) == {"s", "a", "d"}  # down, then both sides
    assert not sim.bot.stuck_on_creatures


def test_walk_keys_fight_through_instead_of_a_long_detour(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tile = np.full((256, 256, 3), (0, 255, 255), np.uint8)
    tile[100:105, 100] = 100  # a corridor down to the waypoint
    tile[100, 100:121] = tile[100:105, 120] = tile[104, 100:121] = 100  # a long loop around
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    seen = [(7, 6)]
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: seen)
    sim = Sim(
        [walk(100, 104)],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
        cost_map=CostMap(tmp_path),
    )
    sim.state.monsters = [Monster("Rat", 100.0)]
    sim.bot.start()
    for _ in range(_BLOCK_STEPS + 1):  # the step down is blocked by the rat below
        sim.step()
    assert pressed(sim) == ["s", "s"]  # a lag? pressed twice
    assert sim.bot.stuck_on_creatures
    assert sim.clicker.clicks == [((440, 176 + 32), ClickSide.RIGHT)]  # the rat, not row 0
    seen.clear()  # the rat died
    sim.state.monsters = []
    sim.bot.on_target_killed()
    for _ in range(_BLOCK_STEPS):
        sim.step()
    assert sim.bot.route.current == 0  # not skipped: the corridor is open again
    assert pressed(sim)[2:3] == ["s"]


def _seeing_sim(monkeypatch: pytest.MonkeyPatch, slots: list[tuple[int, int]]) -> Sim:
    """Keys mode, waypoint below, the scan sees *slots* from the first tick, Rats listed."""
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: slots)
    sim = Sim(
        [walk(100, 104)],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
    )
    sim.state.monsters = [Monster("Rat", 100.0)]
    sim.bot.start()
    sim.step()
    return sim


def test_walk_keys_walk_around_a_creature_ahead_without_bumping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _seeing_sim(monkeypatch, [(7, 6)])  # a rat on the tile below
    assert pressed(sim) in (["a"], ["d"], ["z"], ["c"])  # around it, not "s"
    assert not sim.bot.stuck_on_creatures


def test_walk_keys_walk_into_closing_creatures_before_standing_stuck(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _seeing_sim(monkeypatch, _RING)  # no way around, but no bump yet
    assert pressed(sim) == ["s"]  # straight in: the scan can be a tile off
    assert not sim.bot.stuck_on_creatures
    for _ in range(_BLOCK_STEPS):  # it bumped: now targeting takes over
        sim.step()
    assert sim.bot.stuck_on_creatures


def test_walk_keys_stand_still_while_a_target_is_selected(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _creature_sim(monkeypatch, [(6, 5)])  # the way around on the right is open
    sim.state.monsters = [Monster("Rat", 100.0)]
    sim.state.selected_target = sim.state.monsters[0]
    n = len(pressed(sim))
    for hp in range(90, 0, -10):  # 9 s fight: no arrow, no stuck alarm
        sim.state.selected_target = Monster("Rat", float(hp))
        sim.step(1.0)
    assert pressed(sim)[n:] == []
    sim.state.selected_target = None  # it died: walk on
    sim.step(1.0)
    assert pressed(sim)[n:] == ["d"]  # the bumped tile below is still blocked


def test_walk_keys_ignore_the_scrolling_view_right_after_a_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slots = [(6, 5)]  # a creature left of the player, the waypoint further left
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: slots)
    sim = Sim(
        [walk(96, 100)],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
    )
    sim.bot.start()
    sim.step()
    for _ in range(_BLOCK_STEPS):
        sim.step()
    around = pressed(sim)[-1]
    assert around in ("s", "w")
    sim.pos = Position(100, 101 if around == "s" else 99, 7)
    sim.step()  # the view still shows the creature on its old screen slot: a tile off
    assert pressed(sim)[-1] == "a"  # not back to the blocked tile's row


def test_walk_keys_skip_unreachable_waypoints_until_one_has_a_way(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tile = np.full((256, 256, 3), 100, np.uint8)
    tile[99:102, 109:112] = (0, 255, 255)  # walls all around waypoint 0
    tile[100, 110] = 100
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    sim = Sim(
        [walk(110, 100), walk(100, 104, z=6), walk(100, 104)],
        Position(100, 100, 7),
        walk_keys=True,
        cost_map=CostMap(tmp_path),
    )
    sim.bot.start()
    with caplog.at_level("INFO", logger="moonlight.cavebot.cavebot"):
        for _ in range(3 * _BLOCK_STEPS):  # walks into the wall first: the map can be wrong
            sim.step()
            if sim.route.current == 2:
                break
    for _ in range(_BLOCK_STEPS // 2):
        sim.step()
    assert sim.route.current == 2  # waypoint 1 is on another floor: skipped too
    assert "waypoint 0 unreachable, skipping to 2" in caplog.text
    assert pressed(sim)[0] == "d" and pressed(sim)[-1] == "s"
    assert sim.bot.is_active()


# doc: docs/prs/client-hotkeys.md#next-waypoint-when-stuck
def test_walk_keys_with_no_way_anywhere_try_the_next_waypoint_on_the_floor(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tile = np.full((256, 256, 3), 100, np.uint8)
    for y in (100, 110):  # walls all around both waypoints
        tile[y - 1 : y + 2, 109:112] = (0, 255, 255)
        tile[y, 110] = 100
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    sim = Sim(
        [walk(110, 100), walk(110, 110)],
        Position(100, 100, 7),
        walk_keys=True,
        cost_map=CostMap(tmp_path),
    )
    sim.bot.start()
    with caplog.at_level("INFO", logger="moonlight.cavebot.cavebot"):
        while sim.now < 30 and "trying waypoint 1" not in caplog.text:
            sim.step()
    assert "no way to waypoint 0, trying waypoint 1" in caplog.text
    assert sim.route.current == 1 and sim.bot.is_active()


def test_walk_keys_never_skips_back_to_the_waypoint_it_stands_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    # 2026-11-01 live: the skip wrapped around the looping route onto the waypoint
    # just reached, which was reached again at once: 12 -> 13 -> 12 ten times a second.
    tile = np.full((256, 256, 3), 100, np.uint8)
    tile[99:102, 109:112] = (0, 255, 255)  # walls all around waypoint 2
    tile[100, 110] = 100
    cv2.imwrite(str(tmp_path / "0_0_7.png"), tile)
    sim = Sim(
        [
            Waypoint(0, 0, 0, "label", "hunt"),
            walk(100, 100),
            walk(110, 100),
            Waypoint(0, 0, 0, "goto", "hunt"),
        ],
        Position(100, 100, 7),
        walk_keys=True,
        cost_map=CostMap(tmp_path),
    )
    sim.bot.start()
    with caplog.at_level("INFO", logger="moonlight.cavebot.cavebot"):
        while sim.now < 30 and "no way past" not in caplog.text:
            sim.step()
    assert "skipping to 1" not in caplog.text
    assert "no way past the blocked tiles" in caplog.text
    assert sim.bot.is_active()


def test_walk_keys_blocked_waits_and_alarms_after_stuck_timeout() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    while sim.now < 55:  # every tile around bumped, nothing to fight
        sim.step()
    assert sim.bot.is_active() and sim.bot.alarm is None  # keeps retrying
    assert len(set(pressed(sim))) == 8
    while sim.now < 65:
        sim.step()
    assert sim.bot.is_active() and sim.bot.alarm == "stuck"  # alarm, still trying


def test_walk_keys_blocked_alarm_clears_when_the_way_is_free() -> None:
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    while sim.now < 65:
        sim.step()
    assert sim.bot.alarm == "stuck"
    sim.pos = Position(100, 101, 7)  # the player stepped aside
    sim.step()
    assert sim.bot.is_active() and sim.bot.alarm is None


# -- finddepo -----------------------------------------------------------------


def test_pick_locker_takes_the_nearest_free_tile_next_to_a_locker() -> None:
    from moonlight.cavebot.town import pick_locker

    lockers = {(10, 4), (12, 4)}
    south = {(10, 5), (12, 5)}
    assert pick_locker(lockers, (12, 6), lambda x, y: (x, y) in south) == ((12, 4), (12, 5))
    taken = {(12, 5)}
    free = lambda x, y: (x, y) in south and (x, y) not in taken  # noqa: E731
    assert pick_locker(lockers, (12, 6), free) == ((10, 4), (10, 5))
    assert pick_locker(lockers, (12, 6), lambda x, y: False) is None


def _depot_sim(monkeypatch: pytest.MonkeyPatch, lockers: set[tuple[int, int]]) -> Sim:
    import moonlight.cavebot.cavebot as cb

    seen: dict[str, set[tuple[int, int]]] = {"creatures": set()}
    monkeypatch.setattr(cb, "find_lockers", lambda frame, grid: lockers)
    monkeypatch.setattr(cb, "find_creatures", lambda frame, grid, *_: sorted(seen["creatures"]))
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "finddepo"), walk(120, 100)], Position(100, 100, 7),
              frames=lambda: frame)  # fmt: skip
    sim.seen = seen  # type: ignore[attr-defined]
    sim.bot.start()
    return sim


def test_finddepo_walks_to_the_free_tile_below_the_nearest_locker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Lockers in slots (7, 3) and (9, 3): the player (slot 7, 5) is at 100,100.
    sim = _depot_sim(monkeypatch, {(7, 3), (9, 3)})
    sim.seen["creatures"] = {(7, 4)}  # type: ignore[attr-defined]  # someone at the first
    run_until(sim, 0.6)  # stood still long enough for a settled view
    assert sim.bot.depot_locker == (102, 98, 7)
    assert sim.clicker.clicks  # walking to 102,99
    sim.pos = Position(102, 99, 7)
    sim.step()
    assert sim.route.current == 1


def test_finddepo_waits_while_every_locker_is_taken_then_alarms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _depot_sim(monkeypatch, {(7, 3)})
    sim.seen["creatures"] = {(7, 4)}  # type: ignore[attr-defined]
    run_until(sim, 299)
    assert sim.bot.alarm is None and sim.route.current == 0 and not sim.clicker.clicks
    run_until(sim, 304)
    assert sim.bot.alarm == "depot_taken" and sim.bot.is_active()
    sim.seen["creatures"] = set()  # type: ignore[attr-defined]
    run_until(sim, 307)
    assert sim.bot.alarm is None and sim.bot.depot_locker == (100, 98, 7)
    sim.pos = Position(100, 99, 7)
    sim.step()
    assert sim.route.current == 1


def test_finddepo_one_tile_off_its_spot_is_not_done_without_a_locker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#finddepo-waypoint
    # Owner 2026-11-07: the walk ran one tile past 100,100 and the route went
    # on to deposit with no locker picked, so no stash ever opened.
    sim = _depot_sim(monkeypatch, set())
    sim.pos = Position(101, 100, 7)
    run_until(sim, 2)
    assert sim.route.current == 0 and sim.bot.depot_locker is None


# -- deposit ------------------------------------------------------------------


def _deposit_sim(
    monkeypatch: pytest.MonkeyPatch,
    seen: dict[str, tuple[int, int]],
    items: dict[str, list[tuple[int, int]]],
    **kw: Any,
) -> Sim:
    """*seen*: the stash's spot; *items*: per picture, its spots right of the game
    window, the next look taking the next one (a dragged stack is gone)."""
    import moonlight.cavebot.cavebot as cb
    import moonlight.looting.drop_items as di

    right = GAME[0] + GAME[2]
    monkeypatch.setattr(cb, "find_picture", lambda frame, path: seen.get(path.name))

    def find_item(side: np.ndarray, path: Path) -> tuple[int, int] | None:
        spots = items.get(path.name) or []
        if not spots:
            return None
        x, y = spots[0]
        on_left = x < GAME[0]
        if on_left != (side.shape[1] == GAME[0]):
            return None  # the other side panel
        return (x, y) if on_left else (x - right, y)

    def count_items(side: np.ndarray, path: Path) -> int:
        on_left = side.shape[1] == GAME[0]
        return sum((x < GAME[0]) == on_left for x, _ in items.get(path.name) or [])

    monkeypatch.setattr(di, "find_item", find_item)
    monkeypatch.setattr(di, "count_items", count_items)
    monkeypatch.setattr("moonlight.perception.gear.hide_worn", lambda frame: frame)
    frame = np.zeros((10, right + 300, 3), np.uint8)
    pictures = [Path(name) for name in items]
    sim = Sim([Waypoint(0, 0, 0, "deposit"), walk(110, 100)], Position(100, 99, 7),
              frames=lambda: frame, deposit_pictures=lambda: pictures,
              clicker=SteppedClicker(), **kw)  # fmt: skip
    sim.bot.start()
    sim.bot.depot_locker = (100, 98, 7)
    sim.step()  # sees the position
    sim.now += 0.5  # the view settled
    return sim


def test_deposit_drags_each_listed_item_onto_the_stash_then_goes_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, tuple[int, int]] = {}
    right = GAME[0] + GAME[2]
    items = {"gold coin.png": [(right + 10, 200)], "fish.png": [(right + 50, 240)]}
    sim = _deposit_sim(monkeypatch, seen, items)
    sim.step()
    sim.step()  # queued, then sent
    assert [side for _, side in sim.clicker.clicks] == [ClickSide.RIGHT]
    seen["depot_stash.png"] = (300, 400)
    stash = sim.clicker.to_wire((300, 400))
    for name in ("gold coin.png", "fish.png"):
        spot = items[name][0]
        for _ in range(6):  # the look, the drag's 4 sends and its start
            sim.step()
        a = sim.clicker.to_wire(spot)
        drag = [f"A {a[0]} {a[1]}", "H L", f"A {stash[0]} {stash[1]}", "R L"]
        assert sim.fake.sent_lines[-4:] == drag
        items[name].pop()  # the stack is in the stash now
        sim.step()
        sim.step(1.0)  # the hold after the drag
        assert sim.route.current == 0
    sim.step()  # nothing listed is left
    assert sim.route.current == 1 and sim.bot.alarm is None


def test_deposit_finds_items_left_of_the_game_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """Forest Fury 2026-12-09: elven hooves in a left side backpack stayed."""
    items = {"elven hoof.png": [(50, 120)]}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items)
    for _ in range(10):
        sim.step()
    a = sim.clicker.to_wire((50, 120))
    assert f"A {a[0]} {a[1]}" in sim.fake.sent_lines


def test_deposit_with_an_empty_list_goes_on_once_the_stash_is_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, {})
    for _ in range(4):
        sim.step()
    assert sim.route.current == 1 and sim.fake.sent_lines == []


def test_deposit_skips_an_item_that_will_not_go_in(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Forest Fury 2026-12-09: an adventurer backpack on the list stopped the deposit."""
    caplog.set_level(logging.INFO)
    right = GAME[0] + GAME[2]
    items = {"backpack.png": [(right + 10, 200)], "fish.png": [(right + 50, 240)]}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items)
    for _ in range(40):  # the stash takes no backpack: 3 tries, then the fish
        sim.step(0.5)
        if sim.fake.sent_lines.count("H L") == 4:
            items["fish.png"] = []  # the fish went in
    assert sim.route.current == 1
    assert sim.fake.sent_lines.count("H L") == 4
    assert "done, 1 stacks in the stash" in caplog.text  # the backpack's tries stored nothing


def test_deposit_stores_every_item_that_does_not_stack(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """2026-12-12: swampling clubs slide into the stored one's slot; the deposit took 3
    and left the rest as refused."""
    caplog.set_level(logging.INFO)
    right = GAME[0] + GAME[2]
    items = {"swampling club.png": [(right + 10, 200)] * 5}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items)
    drags = 0
    for _ in range(80):
        sim.step(0.5)
        if sim.fake.sent_lines.count("H L") > drags:
            drags += 1
            items["swampling club.png"].pop()  # stored: the next club slides in
    assert sim.route.current == 1
    assert drags == 5
    assert "skipped" not in caplog.text
    assert "done, 5 stacks in the stash" in caplog.text


def test_deposit_moves_nothing_while_it_cannot_see_what_is_worn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The panel missing for a moment is waited for; missing for good, he says so and goes on."""

    right = GAME[0] + GAME[2]
    items = {"mercenary sword.png": [(right + 10, 200)]}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items)
    monkeypatch.setattr("moonlight.perception.gear.hide_worn", lambda _frame: None)
    for _ in range(10):
        sim.step(0.5)
    assert sim.route.current == 0
    for _ in range(20):
        sim.step(0.5)
    assert sim.route.current == 1
    assert sim.fake.sent_lines.count("H L") == 0
    assert sim.bot.notice is not None and "inventory panel" in sim.bot.notice


def _step_until(sim: Sim, done: Callable[[], bool], ticks: int = 400) -> None:
    """Step (giving the deposit worker a moment each tick) until *done*."""
    for _ in range(ticks):
        if done():
            return
        sim.step()
        time.sleep(0.002)
    raise AssertionError("never done")


def test_deposit_in_the_background_drags_the_same_items(monkeypatch: pytest.MonkeyPatch) -> None:
    """The look runs on a worker; the drags are the ones the in-tick look made."""
    import moonlight.cavebot.cavebot as cb

    monkeypatch.setattr(cb, "_still_at", lambda frame, path, spot: True)
    right = GAME[0] + GAME[2]
    items = {"gold coin.png": [(right + 10, 200)], "fish.png": [(right + 50, 240)]}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items, background=True)
    stash = sim.clicker.to_wire((300, 400))
    for name in ("gold coin.png", "fish.png"):
        a = sim.clicker.to_wire(items[name][0])
        drag = [f"A {a[0]} {a[1]}", "H L", f"A {stash[0]} {stash[1]}", "R L"]

        def dragged(d: list[str] = drag) -> bool:
            return sim.fake.sent_lines[-4:] == d

        _step_until(sim, dragged)
        items[name].pop()
        sim.step()
        sim.step(1.0)
    _step_until(sim, lambda: sim.route.current == 1)
    assert sim.fake.sent_lines.count("H L") == 2 and sim.bot.alarm is None


def test_deposit_in_the_background_never_holds_the_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow look (1.7 s live) no longer stops the tick: it returns at once."""
    import threading

    import moonlight.cavebot.cavebot as cb

    gate = threading.Event()
    look = cb._DepositLook.find_from

    def slow(self: Any, start: int, skip: frozenset[Path]) -> Any:
        gate.wait(5)
        return look(self, start, skip)

    monkeypatch.setattr(cb._DepositLook, "find_from", slow)
    monkeypatch.setattr(cb, "_still_at", lambda frame, path, spot: True)
    right = GAME[0] + GAME[2]
    items = {"fish.png": [(right + 50, 240)]}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items, background=True)
    for _ in range(5):
        started = time.monotonic()
        sim.step()
        assert time.monotonic() - started < 0.5
    assert "H L" not in sim.fake.sent_lines  # still looking
    gate.set()
    _step_until(sim, lambda: "H L" in sim.fake.sent_lines)


def test_deposit_looks_again_when_the_item_moved_during_the_look(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import moonlight.cavebot.cavebot as cb

    caplog.set_level(logging.INFO)
    checks = iter([False, True])
    monkeypatch.setattr(cb, "_still_at", lambda frame, path, spot: next(checks))
    right = GAME[0] + GAME[2]
    items = {"fish.png": [(right + 50, 240)]}
    sim = _deposit_sim(monkeypatch, {"depot_stash.png": (300, 400)}, items, background=True)
    _step_until(sim, lambda: "H L" in sim.fake.sent_lines)
    assert "moved during the look, looking again" in caplog.text
    assert sim.fake.sent_lines.count("H L") == 1


def test_still_at_finds_the_item_in_place_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("moonlight.perception.gear.hide_worn", lambda frame: frame)
    import moonlight.cavebot.cavebot as cb
    import moonlight.looting.drop_items as di

    pic = np.zeros((32, 32, 3), np.uint8)
    monkeypatch.setattr(di, "_load", lambda path: (pic, None))
    at = {"spot": (50, 60)}

    def find_item(crop: np.ndarray, path: Path) -> tuple[int, int] | None:
        return at["spot"]

    monkeypatch.setattr(di, "find_item", find_item)
    frame = np.zeros((300, 300, 3), np.uint8)
    # crop top-left is (spot - 16 - 3): the crop centre 19,19 is the spot itself
    at["spot"] = (19, 19)
    assert cb._still_at(frame, Path("fish.png"), (100, 100))
    at["spot"] = (40, 19)
    assert not cb._still_at(frame, Path("fish.png"), (100, 100))
    assert not cb._still_at(None, Path("fish.png"), (100, 100))


def test_deposit_clicks_again_and_alarms_while_the_stash_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _deposit_sim(monkeypatch, {}, {"fish.png": [(900, 200)]})
    run_until(sim, 4)
    assert len(sim.clicker.clicks) == 2 and sim.bot.alarm == "deposit"
    assert sim.route.current == 0 and sim.fake.sent_lines == []


def test_finddepo_looks_as_soon_as_its_tile_is_in_view(monkeypatch: pytest.MonkeyPatch) -> None:
    # Its tile 100,100 is blocked by a player: the bot is 3 tiles off.
    sim = _depot_sim(monkeypatch, {(7, 3)})
    sim.pos = Position(97, 100, 7)
    run_until(sim, 0.6)
    assert sim.bot.depot_locker == (97, 98, 7)


def test_finddepo_reads_the_lockers_only_once_the_player_stands_still(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#finddepo-waypoint
    # Mid-step the view is scrolled: a locker read then lands a tile off.
    sim = _depot_sim(monkeypatch, {(7, 3)})
    for x in range(95, 99):  # walking in, a new tile every 0.3 s
        sim.pos = Position(x, 100, 7)
        sim.step(0.3)
    assert sim.bot.depot_locker is None
    run_until(sim, sim.now + 0.6)
    assert sim.bot.depot_locker == (98, 98, 7)


def test_walk_keys_turn_the_chat_off_instead_of_calling_the_tile_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#chat-toggle
    import moonlight.cavebot.cavebot as cb

    chat: list[tuple[bool, tuple[int, int]]] = [(True, (500, 600))]
    monkeypatch.setattr(cb, "find_chat", lambda frame: chat[0])
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([walk(100, 104)], Position(100, 100, 7), walk_keys=True, frames=lambda: frame,
              clicker=SteppedClicker())  # fmt: skip
    sim.bot.start()
    for _ in range(_BLOCK_STEPS + 2):  # the keys typed into the chat: click it off
        sim.step()
    assert sim.clicker.clicks == [((500, 600), ClickSide.LEFT)]
    assert pressed(sim)[-1] == "s"  # not walking around a free tile
    chat[0] = (False, (500, 600))
    for _ in range(_BLOCK_STEPS):  # the chat is off now: a real block
        sim.step()
    assert pressed(sim)[-1] in ("a", "d")


def test_find_chat_tells_the_on_button_from_the_off_one(tmp_path: Path) -> None:
    import cv2

    from moonlight.cavebot.town import find_chat

    rng = np.random.default_rng(0)
    on = rng.integers(0, 255, (12, 46, 3), np.uint8)
    off = on.copy()
    off[:, 20:] = 255 - off[:, 20:]  # alike, but not the same
    cv2.imwrite(str(tmp_path / "chat_on.png"), on)
    cv2.imwrite(str(tmp_path / "chat_off.png"), off)
    frame = np.zeros((100, 200, 3), np.uint8)
    frame[40:52, 100:146] = off
    assert find_chat(frame, anchors=tmp_path) == (False, (123, 46))
    frame[40:52, 100:146] = on
    assert find_chat(frame, anchors=tmp_path) == (True, (123, 46))
    npc = on.copy()
    npc[:, :20] = 255 - npc[:, :20]  # the coloured "Chat On" of an NPC talk
    cv2.imwrite(str(tmp_path / "chat_npc.png"), npc)
    frame[40:52, 100:146] = npc
    assert find_chat(frame, anchors=tmp_path) == (True, (123, 46))
    frame[80:92, 10:56] = npc  # the main chat bar's, below the NPC window's
    assert find_chat(frame, anchors=tmp_path) == (True, (33, 86))
    assert find_chat(np.zeros((100, 200, 3), np.uint8), anchors=tmp_path) is None
    assert find_chat(np.zeros((1, 1, 3), np.uint8), anchors=tmp_path) is None  # smaller


def test_bank_talks_in_the_npcs_tab_with_the_chat_on_then_turns_it_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#bank-deposit
    import moonlight.cavebot.cavebot as cb

    clicker = SteppedClicker()
    # The chat starts on; each click on its button flips it.
    monkeypatch.setattr(cb, "find_chat", lambda frame: (len(clicker.clicks) % 2 == 0, (500, 600)))
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "bank"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: frame, clicker=clicker)  # fmt: skip
    sim.bot.start()
    run_until(sim, 10)  # 17 keys, the pauses (about 2 s) and 3 clicks
    assert sim.bot.alarm is None
    assert sim.route.current == 1
    chat_clicks = [c for c in clicker.clicks if c[0] == (500, 600)]
    assert len(chat_clicks) == 3  # off before Shift+F11, on, off at the end
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    line = ["h", "i", "enter", *"deposit", "space", *"all", "enter", "y", "e", "s", "enter"]
    assert keys == ["shift+F11", *line]  # doc: docs/prs/random-delays.md#one-bank-round


def test_trade_buys_each_row_and_buys_a_potion_again_when_its_total_did_not_go_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#trade-waypoint
    import moonlight.cavebot.cavebot as cb

    clicker = SteppedClicker()
    # The chat starts on; each click on its button flips it.
    monkeypatch.setattr(cb, "find_chat", lambda frame: (
        [c[0] for c in clicker.clicks].count((500, 600)) % 2 == 0, (500, 600)))  # fmt: skip
    looks = iter([None] * 3)  # the window shows on the 4th look
    monkeypatch.setattr(cb, "find_picture", lambda frame, path: next(looks, (700, 400)))
    rows_looked: list[str] = []

    def row(frame: np.ndarray, at: tuple[int, int], item: str) -> tuple[int, int]:
        rows_looked.append(item)
        return at[0] + 53, at[1] + 44

    monkeypatch.setattr(cb, "find_item_row", row)
    mana = iter([10, 10, 10, 20])  # the first buy did not arrive
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "trade"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: frame, clicker=clicker,
              potion_counts=lambda: {"health": 5, "mana": next(mana, 20)})  # fmt: skip
    sim.route.buy = [("strong mana potion", 50), ("rope", 0)]
    sim.bot.start()
    run_until(sim, 40)
    assert sim.bot.alarm is None and sim.route.current == 1
    points = [c[0] for c in clicker.clicks]
    # the potion found by its icon, twice (bought again); the rope has none: first row
    assert rows_looked == ["strong mana potion", "strong mana potion"]
    assert points.count((817, 395)) == 1  # the Buy switch
    assert points.count((816, 725)) == 3  # Buy: the potion twice, the rope once
    keys = "".join(line[2:] for line in sim.fake.sent_lines if line.startswith("K "))
    assert keys.count("strong") == 2 and keys.count("rope") == 1
    last_key = [line for line in sim.fake.sent_lines if line.startswith("K ")][-1]
    assert last_key == "K esc"  # closes the trade window before walking on
    a, b = clicker.to_wire((680, 683)), clicker.to_wire((680 + 46, 683))
    full = clicker.to_wire((680 + 93, 683))  # its price is read there
    drag = [f"A {a[0]} {a[1]}", "H L", f"A {full[0]} {full[1]}", f"A {b[0]} {b[1]}", "R L"]
    mouse = [line for line in sim.fake.sent_lines if line[0] in "AHR"]
    assert mouse == drag * 2  # the rope's 0 % leaves the slider at 1


def test_trade_looks_for_the_chat_and_window_on_the_full_screen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # On Linux the tick frame holds only the calibrated regions: the chat
    # button and the trade window are black there, so trade never started.
    import moonlight.cavebot.cavebot as cb

    tick, screen = np.zeros((10, 10, 3), np.uint8), np.zeros((10, 10, 3), np.uint8)
    seen: list[np.ndarray] = []

    def chat(frame: np.ndarray) -> tuple[bool, tuple[int, int]]:
        seen.append(frame)
        return False, (500, 600)

    monkeypatch.setattr(cb, "find_chat", chat)
    sim = Sim([Waypoint(100, 100, 7, "trade"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: tick, screen=lambda: screen, clicker=SteppedClicker())  # fmt: skip
    sim.bot.start()
    run_until(sim, 2)
    assert seen and all(frame is screen for frame in seen)


def test_trade_buys_a_potion_at_most_twice_when_its_total_never_goes_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#trade-waypoint
    import moonlight.cavebot.cavebot as cb

    clicker = SteppedClicker()
    monkeypatch.setattr(cb, "find_chat", lambda frame: (
        [c[0] for c in clicker.clicks].count((500, 600)) % 2 == 0, (500, 600)))  # fmt: skip
    monkeypatch.setattr(cb, "find_picture", lambda frame, path: (700, 400))
    monkeypatch.setattr(cb, "find_item_row", lambda frame, at, item: (at[0] + 53, at[1] + 44))
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "trade"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: frame, clicker=clicker,
              potion_counts=lambda: {"health": 5, "mana": 10})  # fmt: skip
    sim.route.buy = [("strong mana potion", 50), ("strong health potion", 50)]
    sim.bot.start()
    run_until(sim, 60)
    assert sim.route.current == 1
    keys = "".join(line[2:] for line in sim.fake.sent_lines if line.startswith("K "))
    assert keys.count("mana") == 2 and keys.count("health") == 2


def _shop(monkeypatch: pytest.MonkeyPatch, mana: Callable[[int], int | None], **kw: Any) -> Sim:
    """A trade of mana potions; *mana* gives the total after so many Buy clicks."""
    import moonlight.cavebot.cavebot as cb

    clicker = SteppedClicker()
    monkeypatch.setattr(cb, "find_chat", lambda frame: (
        [c[0] for c in clicker.clicks].count((500, 600)) % 2 == 0, (500, 600)))  # fmt: skip
    monkeypatch.setattr(cb, "find_picture", lambda frame, path: (700, 400))
    monkeypatch.setattr(cb, "find_item_row", lambda frame, at, item: (at[0] + 53, at[1] + 44))

    def counts() -> dict[str, int | None]:
        return {"health": 5, "mana": mana([c[0] for c in clicker.clicks].count((816, 725)))}

    sim = Sim([Waypoint(100, 100, 7, "trade"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: np.zeros((10, 10, 3), np.uint8), clicker=clicker,
              potion_counts=counts, **kw)  # fmt: skip
    sim.route.buy = [("mana potion", 80)]
    sim.bot.start()
    return sim


def test_enough_potions_after_the_trade_go_hunting(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(monkeypatch, lambda buys: 40 + 100 * buys, potions_needed={"health": 0, "mana": 60})
    run_until(sim, 30)
    assert sim.route.current == 1 and sim.bot.leave_game is None
    assert _typed(sim).count("mana") == 1


def test_too_few_potions_after_the_trade_are_bought_again(monkeypatch: pytest.MonkeyPatch) -> None:
    # 10 more a time: 50, then 60 (still the trigger), then 70
    sim = _shop(monkeypatch, lambda buys: 40 + 10 * buys, potions_needed={"mana": 60})
    run_until(sim, 60)
    assert sim.route.current == 1 and sim.bot.leave_game is None
    assert _typed(sim).count("mana") == 3


def test_no_potions_to_be_had_leaves_the_game(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(monkeypatch, lambda buys: 12, potions_needed={"mana": 60})
    run_until(sim, 120)
    assert sim.route.current == 0 and not sim.bot.is_active()
    assert sim.bot.leave_game is not None and "mana 12" in sim.bot.leave_game
    assert _typed(sim).count("mana") == 6  # three trades, each tries its row twice


def test_a_trade_keeps_room_for_the_loot(monkeypatch: pytest.MonkeyPatch) -> None:
    def slider(sim: Sim) -> int:
        moves = [line for line in sim.fake.sent_lines if line[0] == "A"]
        return int(moves[2].split()[1]) - int(moves[0].split()[1])

    full = _shop(monkeypatch, lambda buys: 100 + buys, potions_needed={"mana": 60})
    run_until(full, 30)
    roomy = _shop(
        monkeypatch, lambda buys: 100 + buys, potions_needed={"mana": 60}, free_cap=lambda: 500
    )
    run_until(roomy, 30)
    assert slider(roomy) == pytest.approx(slider(full) / 2, abs=slider(full) * 0.03)
    # too few potions: they go before the loot
    few = _shop(
        monkeypatch, lambda buys: 40 + 100 * buys, potions_needed={"mana": 60}, free_cap=lambda: 200
    )
    run_until(few, 30)
    assert slider(few) == slider(full)
    # with plenty of room the loot keeps its 250 oz all the same (2026-12-30: 1 oz left)
    empty = _shop(
        monkeypatch, lambda buys: 1 + 100 * buys, potions_needed={"mana": 60}, free_cap=lambda: 1000
    )
    run_until(empty, 30)
    assert slider(empty) == pytest.approx(slider(full) * 3 / 4, abs=slider(full) * 0.03)


def test_potions_bought_again_for_the_hunt_take_the_loots_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _shop(
        monkeypatch, lambda buys: 40 + 10 * buys, potions_needed={"mana": 60}, free_cap=lambda: 300
    )
    counts: dict[str, int | None] = {"mana": 40}
    assert sim.bot._with_loot_room(60, counts) == pytest.approx(10)  # 50 of 300 oz to spend
    sim.bot._shop_redos = 1
    assert sim.bot._with_loot_room(60, counts) == pytest.approx(40)  # 200 of 300 oz
    # enough mana: only the health row may take the room
    sim.bot._potions_needed = {"health": 60, "mana": 60}
    counts = {"health": 40, "mana": 200}
    assert sim.bot._with_loot_room(60, counts, "mana") == pytest.approx(10)
    assert sim.bot._with_loot_room(60, counts, "health") == pytest.approx(40)


def test_a_route_sets_its_own_loot_room(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(
        monkeypatch, lambda buys: 40 + 10 * buys, potions_needed={"mana": 60}, free_cap=lambda: 500
    )
    counts: dict[str, int | None] = {"mana": 200}
    assert sim.bot._with_loot_room(100, counts) == pytest.approx(50)  # 250 of 500 oz
    sim.bot.route.loot_room = 100
    assert sim.bot._with_loot_room(100, counts) == pytest.approx(80)  # 400 of 500 oz
    sim.bot.route.loot_room, sim.bot._shop_redos = 50, 1
    assert sim.bot._with_loot_room(100, {"mana": 40}) == pytest.approx(90)  # never more than 50


def test_route_file_loot_room() -> None:
    raw: dict[str, Any] = {"name": "r", "waypoints": [{"x": 1, "y": 1, "z": 7}]}
    assert RouteFileLoader.parse(raw).loot_room is None
    assert RouteFileLoader.parse({**raw, "loot_room": 100}).loot_room == 100
    for bad in (-1, 1.5, True, "100"):
        with pytest.raises(RouteError, match="loot_room"):
            RouteFileLoader.parse({**raw, "loot_room": bad})


def test_a_buy_row_knows_its_potion_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(monkeypatch, lambda buys: 100, potions_needed={"mana": 60})
    sim.bot._talk = [
        ("count", 80, 0),
        "enter",
        ("mana", 0, 0),
        ("count", 80, 0),
        ("health", 3, 0),
        False,
    ]
    kinds = []
    for step in (0, 3):
        sim.bot._sends_done = step
        kinds.append(sim.bot._row_kind())
    assert kinds == ["mana", "health"]


def test_the_slider_moves_on_until_the_price_is_the_rows_share(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-30: it stood at 31 % instead of 60 %, unseen: 90 mana potions of 288.
    import moonlight.cavebot.cavebot as cb

    sim = _shop(monkeypatch, lambda buys: 100 + buys, potions_needed={"mana": 60})
    left = sim.bot._clicker.to_wire((680, 683))[0]
    right = sim.bot._clicker.to_wire((680 + 93, 683))[0]

    def at() -> float:
        moves = [line for line in sim.fake.sent_lines if line[0] == "A"]
        return (int(moves[-1].split()[1]) - left) / (right - left)

    def price(frame: object, trade_at: object) -> int:
        share = at()
        return round(10_000 * (1.0 if share > 0.99 else max(0.0, share - 0.3)))  # falls short

    monkeypatch.setattr(cb, "read_price", price)
    let_go: list[float] = []
    up = sim.fake.mouse_up

    def mouse_up(side: ClickSide) -> None:
        let_go.append(price(None, (0, 0)))
        up(side)

    monkeypatch.setattr(sim.fake, "mouse_up", mouse_up)
    sim.route.buy = [("mana potion", 60)]
    run_until(sim, 40)
    assert sim.route.current == 1
    assert let_go == [pytest.approx(6000, abs=250)]


def test_a_slider_that_swings_past_the_amount_still_ends_near_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-30 22:38: 87 % instead of 69 % after five moves, 45 health potions.
    import moonlight.cavebot.cavebot as cb

    sim = _shop(monkeypatch, lambda buys: 100 + buys, potions_needed={"mana": 60})
    left = sim.bot._clicker.to_wire((680, 683))[0]
    right = sim.bot._clicker.to_wire((680 + 93, 683))[0]

    def price(frame: object, trade_at: object) -> int:
        moves = [line for line in sim.fake.sent_lines if line[0] == "A"]
        share = (int(moves[-1].split()[1]) - left) / (right - left)
        # Three times as steep around the wanted amount.
        return round(10_000 * min(1.0, max(0.0, 0.69 + 3 * (share - 0.61))))

    monkeypatch.setattr(cb, "read_price", price)
    let_go: list[float] = []
    up = sim.fake.mouse_up

    def mouse_up(side: ClickSide) -> None:
        let_go.append(price(None, (0, 0)))
        up(side)

    monkeypatch.setattr(sim.fake, "mouse_up", mouse_up)
    sim.route.buy = [("mana potion", 69)]
    run_until(sim, 40)
    assert sim.route.current == 1
    assert let_go == [pytest.approx(6900, abs=350)]


@pytest.mark.parametrize(
    ("empty", "goes", "says"),
    [((), True, None), (None, True, None), (("boots",), True, "boots"), (("weapon",), False, None)],
)
def test_the_gear_is_looked_at_before_the_hunt(
    monkeypatch: pytest.MonkeyPatch, empty: tuple[str, ...] | None, goes: bool, says: str | None
) -> None:
    sim = _shop(monkeypatch, lambda buys: 100 + buys, empty_slots=lambda: empty)
    run_until(sim, 40)
    assert (sim.route.current == 1) == goes
    assert (sim.bot.leave_game is None) == goes
    assert sim.bot.notice == (says and f"hunting with no {says} on")


def test_a_slot_covered_for_a_moment_is_not_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    looks = iter([("weapon",), ("weapon",)])
    sim = _shop(monkeypatch, lambda buys: 100 + buys, empty_slots=lambda: next(looks, ()))
    run_until(sim, 40)
    assert sim.route.current == 1 and sim.bot.leave_game is None


@pytest.mark.parametrize(
    ("gold", "says"),
    [
        ([744_000, 731_600], None),
        ([72_000, 60_000], None),
        ([60_000, 48_000], "only 48,000 gold left, enough for about 4 more shopping trips"),
        ([None, 9_000], "only 9,000 gold left, enough for about 1 more shopping trips"),
        ([60_000, None], None),
    ],
)
def test_little_gold_after_the_trade_warns(
    monkeypatch: pytest.MonkeyPatch, gold: list[int | None], says: str | None
) -> None:
    import moonlight.cavebot.cavebot as cb

    looks = iter(gold)
    monkeypatch.setattr(cb, "read_gold", lambda frame, at: next(looks))
    sim = _shop(monkeypatch, lambda buys: 100 + buys)
    run_until(sim, 40)
    assert sim.route.current == 1 and sim.bot.notice == says


def test_check_ahead_only_while_hunting() -> None:
    wps = [
        Waypoint(100, 100, 7, "trade"), walk(101, 100), Waypoint(0, 0, 0, "label", "Hunt"),
        walk(102, 100), Waypoint(0, 0, 0, "check", "Town"), Waypoint(0, 0, 0, "goto", "Hunt"),
        Waypoint(0, 0, 0, "label", "Town"), walk(103, 100), Waypoint(104, 100, 7, "bank"),
    ]  # fmt: skip
    sim = Sim(wps, Position(100, 100, 7), clicker=SteppedClicker())
    ahead = []
    for index in range(len(wps)):
        sim.route.current = index
        ahead.append(sim.bot.check_ahead())
    assert ahead == [False, True, True, True, True, True, False, False, False]


def test_an_unread_count_after_the_trade_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(monkeypatch, lambda buys: None, potions_needed={"mana": 60})
    run_until(sim, 40)
    assert sim.route.current == 1 and sim.bot.leave_game is None


def test_bank_alarms_after_3_min_of_a_chat_that_will_not_turn_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # doc: docs/prs/depot.md#retry-alarm
    import moonlight.cavebot.cavebot as cb

    monkeypatch.setattr(cb, "find_chat", lambda frame: (False, (500, 600)))
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "bank"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: frame, clicker=SteppedClicker())  # fmt: skip
    sim.bot.start()
    run_until(sim, 170)
    assert sim.bot.alarm is None
    run_until(sim, 185)
    assert sim.bot.alarm == "bank" and sim.route.current == 0 and sim.bot.is_active()


# -- echo raids (docs/prs/echo-raid.md) ---------------------------------------


def _echo_sim(
    monkeypatch: pytest.MonkeyPatch,
    waypoints: list[Waypoint],
    echo_slots: list[tuple[int, int]],
    **kw: Any,
) -> Sim:
    """Keys mode at 100,100,7 (slot (7, 5)); the scan sees triggers on *echo_slots*."""
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: [])
    monkeypatch.setattr("moonlight.cavebot.echo_raids.find_echo_raids", lambda _f, _g: echo_slots)
    shots = Path(tempfile.mkdtemp()) / "echo_raids"
    monkeypatch.setattr("moonlight.cavebot.echo_raids.ECHO_RAID_SHOTS_DIR", shots)
    # The swirl turns: every scan sees it changed (the motion check has its own tests).
    monkeypatch.setattr(
        "moonlight.cavebot.echo_raids.turned", lambda _before, after: dict.fromkeys(after, 1.0)
    )
    sim = Sim(
        waypoints,
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
        **kw,
    )
    sim.state.hp_percent = 100.0
    sim.bot.start()
    return sim


def test_avoid_walks_around_an_echo_raid(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _echo_sim(monkeypatch, [walk(100, 104)], [(7, 6)])  # the trigger right below
    sim.step()
    assert sim.bot.echo_raids.tiles == {(100, 101)}
    assert pressed(sim)[0] in ("a", "d", "z", "c")  # around, never down onto it


def test_avoid_skips_a_waypoint_on_an_echo_raid(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _echo_sim(monkeypatch, [walk(100, 103), walk(100, 96)], [(7, 8)])  # on waypoint 0
    sim.step()  # the scan sees it
    sim.step()
    assert sim.route.current == 1


def _next_to_echo_raid(
    monkeypatch: pytest.MonkeyPatch, waypoints: list[Waypoint] | None = None
) -> tuple[Sim, list[tuple[int, int]]]:
    """Use mode: walks east toward the trigger at 102,100 and stops next to it, settled."""
    echo = [(9, 5)]
    sim = _echo_sim(monkeypatch, waypoints or [walk(100, 104)], echo, trigger_echo_raids=True)
    sim.step()  # the scan sees it
    sim.step()
    assert pressed(sim)[-1] == "d"  # next to it, not onto it
    sim.pos = Position(101, 100, 7)
    echo[:] = [(8, 5)]  # the view follows the player
    sim.step()
    assert sim.clicker.clicks == []  # the view still scrolls: a click would land a tile off
    sim.step(0.5)
    return sim, echo


def _sides(sim: Sim) -> list[ClickSide]:
    return [side for _pixel, side in sim.clicker.clicks]


# doc: docs/prs/echo-raid.md#use
def test_use_right_clicks_then_left_clicks_the_echo_raid(monkeypatch: pytest.MonkeyPatch) -> None:
    sim, _echo = _next_to_echo_raid(monkeypatch)
    pixel = sim.bot._tile_pixel((102, 100), Position(101, 100, 7))
    assert sim.clicker.clicks == [(pixel, ClickSide.RIGHT)]
    sim.step(0.5)
    assert len(sim.clicker.clicks) == 1  # waits 1 s
    sim.step(0.6)
    assert sim.clicker.clicks[-1] == (pixel, ClickSide.LEFT)


def test_use_saves_a_screenshot_one_second_after_each_echo_raid_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim, _echo = _next_to_echo_raid(monkeypatch)
    shots = echo_raids_module.ECHO_RAID_SHOTS_DIR
    assert not shots.exists()  # the right-click was just sent
    sim.step(1.1)
    (shot,) = shots.iterdir()
    assert shot.name.endswith("_102_100_7_right.png")


def test_use_goes_back_to_the_route_once_the_echo_raid_is_gone(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sim, echo = _next_to_echo_raid(monkeypatch, [walk(100, 104), walk(102, 101)])
    echo.clear()  # the right-click triggered it
    with caplog.at_level("INFO", logger="moonlight.cavebot"):
        sim.step(1.1)
    assert "echo raid at 102,100,7 triggered" in caplog.text
    assert sim.bot.echo_raids.goal is None and sim.route.current == 0  # the one it walked to


# doc: docs/prs/near-targeting.md#echo-wait
def test_cavebot_stands_still_2_s_after_an_echo_raid_next_to_the_player_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim, echo = _next_to_echo_raid(monkeypatch, [walk(100, 104)])
    echo.clear()  # the right-click triggered it
    sim.step(1.1)
    keys = len(pressed(sim))
    sim.step(1.0)
    sim.step(0.8)
    assert len(pressed(sim)) == keys  # still waiting
    sim.step(0.3)
    assert len(pressed(sim)) > keys  # walks on


def test_use_never_clicks_an_echo_raid_again_after_three_tries(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    sim, echo = _next_to_echo_raid(monkeypatch)
    with caplog.at_level("INFO", logger="moonlight.cavebot"):
        for _ in range(6):
            sim.step(1.1)
    R, L = ClickSide.RIGHT, ClickSide.LEFT
    assert _sides(sim) == [R, L, R, L, R, L]
    assert "did not trigger after 3 tries, ignoring it" in caplog.text
    assert sim.bot.echo_raids.goal is None
    for _ in range(40):
        sim.step(1.0)  # seen all along: still ignored
    assert len(sim.clicker.clicks) == 6 and sim.bot.echo_raids.goal is None
    echo.clear()
    for _ in range(31):
        sim.step(1.0)  # off the screen for 30 s
    echo[:] = [(8, 5)]
    sim.step(1.0)  # the scan sees it
    sim.step(1.0)
    assert sim.bot.echo_raids.goal is None  # a coffin, not an echo raid: never again
    assert (102, 100, 7) in echo_raids_module.load_duds()  # kept after a restart


def test_use_never_reads_echo_raids_mid_step(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # bot.log 2026-11-01: "triggered" 0.3 s after "triggering", the tile read a step off
    echo = [(10, 5)]
    sim = _echo_sim(monkeypatch, [walk(100, 104)], echo, trigger_echo_raids=True)
    sim.step()  # the scan sees it
    sim.step()
    assert sim.bot.echo_raids.goal == (103, 100, 7)
    sim.pos = Position(101, 100, 7)  # the frame already scrolled on this tick
    echo[:] = [(9, 5)]
    with caplog.at_level("INFO", logger="moonlight.cavebot"):
        for _ in range(3):
            sim.step(0.1)
    assert "triggered" not in caplog.text and sim.bot.echo_raids.goal == (103, 100, 7)


@pytest.mark.parametrize("unsafe", ["monster", "low_hp"])
def test_use_waits_for_no_monsters_and_hp(monkeypatch: pytest.MonkeyPatch, unsafe: str) -> None:
    sim = _echo_sim(monkeypatch, [walk(100, 104)], [(8, 5)], trigger_echo_raids=True)
    if unsafe == "monster":
        sim.state.monsters = [Monster("Rat", 100.0)]
    else:
        sim.state.hp_percent = 49.0
    sim.step()
    sim.step()
    assert "d" not in pressed(sim)


def test_use_never_triggers_with_targeting_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Carlin 2026-12-09 11:36: a fire decoration on the way to the depot was clicked."""
    sim = _echo_sim(monkeypatch, [walk(100, 104)], [(8, 5)], trigger_echo_raids=True)
    sim.bot.walk_past_monsters = True  # the route's targeting_off
    for _ in range(5):
        sim.step()
    assert "d" not in pressed(sim) and not sim.clicker.clicks


def test_walked_tiles_with_two_waypoints_on_one_tile() -> None:
    # bot.log 2026-11-01 14:23: a stand and a rope on one tile raised ZeroDivisionError
    wps = [walk(100, 100), Waypoint(100, 100, 7, "rope"), walk(102, 100)]
    assert walked_tiles(wps, loop=False) == {(100, 100, 7), (101, 100, 7), (102, 100, 7)}


def test_walk_keys_fight_an_ignored_creature_on_the_exact_tile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: [(7, 6)])
    sim = Sim(
        [Waypoint(100, 101, 7, "stand")],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
    )
    sim.state.monsters = [Monster("Ghost", 100.0)]
    sim.bot.fight_in_range = False  # targeting ignores the ghost
    sim.bot.start()
    for _ in range(_BLOCK_STEPS):
        sim.step()
    taps = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    assert taps == ["s", "s"]  # into it (tapped: a stand), then the bump
    assert sim.bot.stuck_on_creatures
    assert sim.clicker.clicks == [((440, 176 + 32), ClickSide.RIGHT)]  # the ghost on the stand tile


def test_find_item_row_tells_a_potion_from_the_stronger_ones_by_its_icon() -> None:
    import cv2

    from moonlight.cavebot.town import ITEMS_DIR, find_item_row

    frame = np.full((500, 400, 3), 60, np.uint8)
    for row, name in enumerate(("great_mana_potion", "strong_mana_potion", "mana_potion")):
        rgba = cv2.imread(str(ITEMS_DIR / f"{name}.png"), cv2.IMREAD_UNCHANGED)
        assert rgba is not None
        sprite = rgba[:, :, 2::-1]
        alpha = rgba[:, :, 3:] > 0
        y = 100 + 35 * row
        spot = frame[y : y + 32, 120:152]
        spot[:] = np.where(alpha, sprite, spot)
    trade_at = (150, 70)  # the list starts 25 px under it
    assert find_item_row(frame, trade_at, "mana potion") == (136, 186)
    assert find_item_row(frame, trade_at, "great mana potion") == (136, 116)
    assert find_item_row(frame, trade_at, "health potion") is None


MOTION_REGION = (0, 0, 150, 110)  # 10 px tiles


def test_a_still_echo_raid_lookalike_is_never_marked_turning() -> None:
    frame = np.random.default_rng(1).integers(0, 255, (110, 150, 3), dtype=np.uint8)
    look = echo_raids_module.sprite_looks(frame, MOTION_REGION, {(5, 5)}, 0, 0)
    assert set(look) == {(5, 5)}
    for _ in range(5):  # a coffin: the same pixels every look
        again = echo_raids_module.sprite_looks(frame, MOTION_REGION, {(5, 5)}, 0, 0)
        assert echo_raids_module.turned(look, again) == {}
        look = again


def test_a_turning_echo_raid_is_marked_once_its_sprite_changes() -> None:
    rng = np.random.default_rng(2)
    frame = rng.integers(0, 255, (110, 150, 3), dtype=np.uint8)
    looks = echo_raids_module.sprite_looks(frame, MOTION_REGION, {(5, 5)}, 0, 0)
    assert echo_raids_module.turned({}, looks) == {}  # one look: not yet
    changed = frame.copy()
    changed[40:60, 40:60] = rng.integers(0, 255, (20, 20, 3), dtype=np.uint8)  # its arms
    after = echo_raids_module.sprite_looks(changed, MOTION_REGION, {(5, 5)}, 0, 0)
    assert set(echo_raids_module.turned(looks, after)) == {(5, 5)}


def test_only_a_turning_echo_raid_becomes_the_goal(monkeypatch: pytest.MonkeyPatch) -> None:
    slots = [(5, 5), (9, 5)]  # world tiles 5,5 and 9,5 with the grid's corner at 0,0
    monkeypatch.setattr("moonlight.cavebot.echo_raids.find_echo_raids", lambda _f, _g: slots)
    raids = echo_raids_module.EchoRaids(
        True,
        SimpleNamespace(busy=False),  # type: ignore[arg-type]
        lambda: None,
        lambda: None,
        lambda _t, _p: (0, 0),
    )
    rng = np.random.default_rng(3)
    frame = rng.integers(0, 255, (110, 150, 3), dtype=np.uint8)
    pos = Position(7, 5, 7)
    raids.see(frame, MOTION_REGION, 0, 0, pos, 0.0)
    frame = frame.copy()
    frame[40:60, 80:100] = rng.integers(0, 255, (20, 20, 3), dtype=np.uint8)  # 9,5 turns
    raids.see(frame, MOTION_REGION, 0, 0, pos, 1.0)

    def step() -> echo_raids_module.EchoStep:
        return raids.step(
            walk(20, 20), pos, 1.0,
            fight=lambda: False, hp=100.0, settled=False, rescan=lambda: True, index=0,
        )  # fmt: skip

    assert step().replan and raids.goal == (9, 5, 7)
    slots[:] = [(5, 5)]
    raids.see(frame, MOTION_REGION, 0, 0, pos, 2.0)  # 9,5 gone (someone triggered it)
    assert step().resume and raids.goal is None
    assert step().walk == walk(20, 20)  # the still one is never picked


def test_step_waits_until_the_player_stands_still_on_its_tile() -> None:
    """Tainted Caves 2026-11-26: the key went out the tick the player arrived and
    the step landed one sqm off the hole."""
    wps = [Waypoint(100, 101, 7, "step", "d"), walk(110, 100, 8)]
    sim = Sim(wps, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    sim.pos = Position(100, 101, 7)
    sim.step(0.01)  # just arrived: no key yet
    assert "K d" not in sim.fake.sent_lines
    for _ in range(15):
        sim.step()  # 0.5 s still on the tile
    assert sim.fake.sent_lines.count("K d") == 1


def test_step_that_left_the_floor_unchanged_is_tried_again_then_stops() -> None:
    """Tainted Caves 2026-11-26: 'w' from the hole's stand sqm landed one sqm off it."""
    wps = [Waypoint(100, 101, 7, "step", "s"), walk(110, 100, 8)]
    sim = Sim(wps, Position(100, 101, 7), walk_keys=True)
    sim.bot.start()
    from moonlight.cavebot.cavebot import _STEP_RETRIES

    for attempt in range(_STEP_RETRIES + 1):
        sim.pos = Position(100, 101, 7)
        for _ in range(15):
            sim.step()  # stands still, presses the key
        assert sim.fake.sent_lines.count("K s") == attempt + 1
        sim.pos = Position(101, 102, 7)  # one sqm off, same floor
        for _ in range(20):
            sim.step()
        if attempt < _STEP_RETRIES:
            assert sim.bot.alarm is None and sim.route.current == 0
    assert sim.bot.alarm == "wrong_floor"


def test_a_blocked_step_keeps_trying_before_it_stops() -> None:
    """Forest Fury 2026-12-09 15:36: a monster on the ramp, 'w' never moved the
    player and the five tries ran out in 4 s."""
    wps = [Waypoint(100, 101, 7, "step", "w"), walk(100, 90, 6)]
    sim = Sim(wps, Position(100, 101, 7), walk_keys=True)
    sim.bot.start()
    for _ in range(400):  # 20 s on the step's tile
        sim.step()
    assert sim.bot.alarm is None and sim.fake.sent_lines.count("K w") > 6
    for _ in range(600):  # 30 s more: blocked for good
        sim.step()
    assert sim.bot.alarm == "wrong_floor"


def test_step_into_a_portal_waits_for_the_new_floor() -> None:
    """Crimson Court 2026-12-08: the portal's first frames still showed floor 12,
    on the portal sqm and then at the far landing; the bot walked back."""
    wps = [Waypoint(100, 101, 12, "step", "d"), Waypoint(500, 500, 5, "stand")]
    sim = Sim(wps, Position(100, 101, 12), walk_keys=True)
    sim.bot.start()
    for _ in range(15):
        sim.step()  # stands still, presses the key
    assert sim.fake.sent_lines.count("K d") == 1
    sim.pos = Position(101, 101, 12)  # on the portal, the old floor still shown
    for _ in range(5):
        sim.step()
    sim.pos = Position(500, 500, 12)  # far landing, floor not read yet
    for _ in range(5):
        sim.step()
    assert sim.fake.sent_lines.count("K d") == 1 and sim.route.current == 1
    sim.pos = Position(500, 500, 5)
    for _ in range(5):
        sim.step()
    assert sim.bot.alarm is None and sim.fake.sent_lines.count("K d") == 1


def test_near_floor_change_holds_drops_before_a_rope_spot() -> None:
    """2026-11-26: items dropped next to a rope spot held the bot there 6 s."""
    rope = Waypoint(100, 105, 7, "rope")
    stand = Waypoint(100, 105, 7, "stand")
    sim = Sim([walk(100, 101), stand, stand, rope, walk(100, 120)], Position(100, 90, 7))
    sim.bot.start()
    assert not sim.bot.near_floor_change  # the rope is far off
    sim.pos = Position(100, 101, 7)
    sim.bot.route.current = 1
    assert sim.bot.near_floor_change
    sim.bot.route.current = 4  # past the rope
    assert not sim.bot.near_floor_change


def test_walk_keys_tap_the_last_step_onto_a_rope_spot() -> None:
    """2026-11-26: a held key walked one tile past the rope spot and back."""
    stand = Waypoint(100, 102, 7, "stand")
    sim = Sim([stand, Waypoint(100, 102, 7, "rope")], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert sim.fake.sent_lines[-1] == "D s"  # held on the way
    sim.pos = Position(100, 101, 7)
    sim.step()
    assert sim.fake.sent_lines[-2:] == ["U s", "K s"]  # tapped onto the spot


def test_walk_keys_tap_the_last_step_onto_a_step_tile() -> None:
    """2026-12-15: a held key walked past the tile before the stairs and back (a dance)."""
    sim = Sim([Waypoint(100, 102, 7, "step", "d")], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    assert sim.fake.sent_lines[-1] == "D s"  # held on the way
    sim.pos = Position(100, 101, 7)
    sim.step()
    assert sim.fake.sent_lines[-2:] == ["U s", "K s"]  # tapped onto the step tile


def test_describe_names_the_waypoint_and_where_the_bot_stands() -> None:
    sim = Sim([walk(105, 98)], Position(100, 100, 7))
    assert sim.bot.describe() == "cavebot not running"
    sim.bot.start()
    assert sim.bot.describe() == "cavebot on waypoint 0 (walk at 105,98,7), standing at 100,100,7"
    sim.pos = None
    assert sim.bot.describe().endswith("position unknown")


def test_walking_waypoint_keeps_drops_walking_to_a_stand_until_a_tile_off() -> None:
    """2026-11-28: a drop round on a stand waypoint stopped the walk."""
    route = [Waypoint(100, 105, 7, "stand"), Waypoint(100, 110, 7, "step")]
    sim = Sim(route, Position(100, 100, 7))
    sim.bot.start()
    assert sim.bot.walking_waypoint
    sim.pos = Position(100, 104, 7)
    assert not sim.bot.walking_waypoint  # a tile off: the round waits
    sim.bot.route.current = 1
    sim.pos = Position(100, 100, 7)
    assert not sim.bot.walking_waypoint  # a step needs the exact tile


def test_the_same_waypoint_unreachable_3_times_in_5_min_relocates_then_halts() -> None:
    """2026-11-28: a closed door kept YalaharElves looping 209 -> 217 -> 218 for 10 min."""
    sim = Sim([walk(100, 101), walk(100, 105)], Position(100, 100, 7))
    sim.bot.start()
    assert not sim.bot._unreachable_again(1)
    sim.now += 100
    assert not sim.bot._unreachable_again(1)
    sim.now += 250  # the first is over 5 min old now
    assert not sim.bot._unreachable_again(1)
    sim.now += 10
    assert sim.bot._unreachable_again(1)
    # 2026-12-15: the first loop is a wrong position: search the whole map, go on
    assert sim.bot.alarm is None and sim.bot.is_active()
    assert sim.state.position_hint == Position(0, 0, 0)
    for _ in range(2):
        sim.now += 10
        assert not sim.bot._unreachable_again(1)
    sim.now += 10
    assert sim.bot._unreachable_again(1)  # again within 10 min: halt
    assert sim.bot.alarm == "unreachable_loop" and not sim.bot.is_active()


def test_after_a_relocate_the_route_goes_on_from_the_nearest_waypoint() -> None:
    sim = Sim([walk(100, 101), walk(200, 200), walk(300, 305)], Position(100, 100, 7))
    sim.bot.start()
    sim.bot.route.current = 1
    sim.bot._relocate(sim.now)
    sim.pos = Position(300, 300, 7)  # the whole-map search found the player here
    sim.step()
    assert sim.bot.route.current == 2


def test_deposit_drops_the_throwaway_items_first(monkeypatch: pytest.MonkeyPatch) -> None:
    # owner 2026-11-28: remove the throwaway items before depositing.
    class Drop:
        dropping_all, asked = False, 0

        def drop_all(self) -> None:
            self.dropping_all, self.asked = True, self.asked + 1

    seen: dict[str, tuple[int, int]] = {}
    drop = Drop()
    sim = _deposit_sim(monkeypatch, seen, {})
    sim.bot.drop_items = drop
    for _ in range(3):
        sim.step()
    assert drop.asked == 1 and sim.clicker.clicks == []  # the locker waits
    drop.dropping_all = False  # the round ended
    sim.step()
    sim.step()
    assert drop.asked == 1 and [s for _, s in sim.clicker.clicks] == [ClickSide.RIGHT]


# doc: docs/prs/client-hotkeys.md#climb-back-after-a-fall
def test_after_a_fall_the_way_up_is_taken_not_the_nearer_hole_down(tmp_path: Path) -> None:
    """YalaharElves 2026-11-29 22:56: fell 7->8, the nearest floor change was a
    hole to 9, then one to the dragons on 10."""
    (tmp_path / "cost").mkdir()
    for z in (7, 8, 9):
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100  # the corridor x 4..6 on every floor
        colour = np.full((256, 256, 3), 80, np.uint8)
        if z == 8:
            colour[10, 5] = (0, 255, 255)  # 2 sqm away: leads down (yellow under it on 9)
            colour[2, 5] = (0, 255, 255)  # 6 sqm away: leads up (yellow over it on 7)
        if z == 9:
            colour[10, 5] = (0, 255, 255)
        if z == 7:
            colour[2, 5] = (0, 255, 255)
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), colour)
    costs = CostMap(tmp_path / "cost")
    route = [walk(5, 20, 7), walk(100, 100, 7)]
    sim = Sim(route, Position(5, 20, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.route.current = 1  # waypoint 1 (100, 100, 7) is out of reach
    sim.pos = Position(5, 8, 8)  # fell through a hole during a fight
    _step_until_planned(sim)
    assert sim.bot.planned_path[-1] == (5, 2)  # up toward floor 7, not (5, 10) down


# doc: docs/prs/client-hotkeys.md#climb-back-after-a-fall
def test_after_a_fall_a_ladder_up_is_used_when_walking_onto_it_does_nothing(
    tmp_path: Path,
) -> None:
    """YalaharElves 2026-11-29 23:35: the way up from floor 8 is a ladder."""
    (tmp_path / "cost").mkdir()
    for z in (7, 8):
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100
        colour = np.full((256, 256, 3), 80, np.uint8)
        colour[2, 5] = (0, 255, 255)  # the ladder on 8, the hole over it on 7
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), colour)
    costs = CostMap(tmp_path / "cost")
    route = [walk(5, 20, 7), walk(100, 100, 7)]
    sim = Sim(route, Position(5, 20, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.route.current = 1
    sim.pos = Position(5, 8, 8)  # fell through a hole
    _step_until_planned(sim)
    assert sim.bot._floor_exit is not None and sim.bot._floor_exit.action == "stairs"
    sim.pos = Position(5, 2, 8)  # on the ladder: nothing happened
    sim.step()
    assert sim.bot._floor_exit is not None and sim.bot._floor_exit.action == "ladder"
    for _ in range(5):
        sim.step()
    assert sim.bot._expected_z == 7  # the ladder was used (right click)
    sim.pos = Position(5, 2, 7)  # climbed up
    sim.step()
    assert sim.bot._floor_exit is None and sim.route.current == 1


def test_a_far_waypoint_on_the_new_floor_is_not_resynced_to(tmp_path: Path) -> None:
    """After a fall in Yalahar the Ab'Dendriel floor-8 ladder (1000 sqm away)
    counted as the floor's waypoint (bot.log 2026-11-29 23:42)."""
    costs = _corridor_map(tmp_path)
    route = [walk(5, 4, 6), walk(5, 12, 6), walk(1000, 1000, 7)]
    sim = Sim(route, Position(5, 4, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.pos = Position(5, 4, 7)
    sim.step()
    assert sim.route.current != 2 and sim.bot.alarm == "lost"


# doc: docs/prs/client-hotkeys.md#resume-on-the-other-floor
def test_resumed_on_the_floor_above_the_route_goes_back_to_the_step_down(tmp_path: Path) -> None:
    """VenoreTaintedCaves4 2026-11-30 16:13: resumed at the depot waypoint with the
    character on the harbour above; the route skipped on instead of taking the ramp."""
    (tmp_path / "cost").mkdir()
    for z in (6, 7):
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), np.full((256, 256, 3), 80, np.uint8))
    costs = CostMap(tmp_path / "cost")
    route = [
        walk(5, 4, 6), Waypoint(5, 8, 6, "step", "s"), walk(5, 12, 7), walk(5, 16, 7),
        walk(5, 20, 6),
    ]  # fmt: skip
    sim = Sim(route, Position(5, 6, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.route.current = 3  # the depot waypoint, on floor 7
    sim.step()
    sim.step()
    assert sim.route.current == 1  # the step down, then 2 and 3 as usual


def _corridor_on(tmp_path: Path, floors: tuple[int, ...]) -> CostMap:
    (tmp_path / "cost").mkdir()
    for z in floors:
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), np.full((256, 256, 3), 80, np.uint8))
    return CostMap(tmp_path / "cost")


def test_a_floor_change_next_to_the_routes_own_goes_on_not_back(tmp_path: Path) -> None:
    """Forest Fury 2026-12-11 12:28 and 12:39: a tile next to the stairs down took the
    player down while the route stood at them; the resync went back to the stairs
    up and the whole leg upstairs was walked again."""
    costs = _corridor_on(tmp_path, (3, 4))
    route = [
        Waypoint(5, 2, 4, "step", "s"), walk(5, 4, 3), walk(5, 20, 3),
        Waypoint(5, 8, 3, "stand"), Waypoint(5, 8, 3, "step", "s"), walk(5, 14, 4),
    ]  # fmt: skip
    sim = Sim(route, Position(5, 6, 3), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.route.current = 3  # walking to the stairs down
    sim.step()
    assert sim.route.current == 3
    sim.pos = Position(5, 8, 4)  # a tile beside them took the player down
    sim.step()
    assert sim.route.current == 5  # on, not back to the stairs up (0)


def test_a_floor_change_with_a_leg_left_still_goes_back(tmp_path: Path) -> None:
    costs = _corridor_on(tmp_path, (3, 4))
    route = [
        Waypoint(5, 2, 4, "step", "s"), walk(5, 4, 3), walk(5, 20, 3),
        Waypoint(5, 8, 3, "step", "s"), walk(5, 14, 4),
    ]  # fmt: skip
    sim = Sim(route, Position(5, 4, 3), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.route.current = 2  # the leg to 5,20 is still to walk
    sim.step()
    sim.pos = Position(5, 9, 4)
    sim.step()
    assert sim.route.current == 0  # back up, the leg is walked


# doc: docs/prs/client-hotkeys.md#climb-back-after-a-fall
def test_a_fall_onto_the_ladder_up_uses_it_from_the_tile(tmp_path: Path) -> None:
    """YalaharElves 2026-12-01 18:20: the fall landed on the ladder tile 32753,31287,8
    and the bot waited as 'lost': its own tile was never looked at."""
    (tmp_path / "cost").mkdir()
    for z in (7, 8):
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100
        colour = np.full((256, 256, 3), 80, np.uint8)
        colour[2, 5] = (0, 255, 255)  # the ladder on 8, the hole over it on 7
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), colour)
    costs = CostMap(tmp_path / "cost")
    route = [walk(5, 20, 7), walk(100, 100, 7)]
    sim = Sim(route, Position(5, 20, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.step()
    sim.route.current = 1
    sim.pos = Position(5, 2, 8)  # landed on the ladder
    for _ in range(8):
        sim.step()
    assert sim.bot.alarm is None
    assert sim.bot._expected_z == 7  # the ladder is being used


# doc: docs/prs/client-hotkeys.md#resume-on-the-other-floor
def test_a_stairs_that_does_not_change_the_floor_stops_the_route_instead_of_looping(
    tmp_path: Path,
) -> None:
    """StonerefinerCave 2026-12-01: a hole's rope spot was a 'stairs': the bot stood on
    it, reached it, resynced to it, reached it again, hundreds of times a second."""
    (tmp_path / "cost").mkdir()
    for z in (6, 7):
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), np.full((256, 256, 3), 80, np.uint8))
    costs = CostMap(tmp_path / "cost")
    route = [walk(5, 4, 6), Waypoint(5, 8, 6, "stairs"), walk(5, 12, 7)]
    sim = Sim(route, Position(5, 8, 6), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.route.current = 1
    for _ in range(40):
        sim.step(0.1)
    assert sim.bot.alarm == "floor_change"
    assert not sim.bot._active


def test_a_floor_misread_for_a_moment_keeps_the_route_where_it_was() -> None:
    """A one-tick floor 8 on floor 7 sent the bot up the stairs of the way back
    to town, which stand on the same tile as the hunt's waypoint (2026-12-02)."""
    sim = Sim(
        [
            Waypoint(100, 100, 7, "stairs"),  # the way back's stairs
            walk(105, 100, 8),  # the way back, one floor up
            walk(103, 100),  # the hunt goes on here
            walk(110, 100),
        ],
        Position(100, 100, 7),
    )
    sim.bot.start()
    sim.route.current = 2
    sim.step()
    was = sim.route.current
    sim.pos = Position(100, 100, 8)  # misread ...
    sim.step()
    sim.now += 3.5  # ... for over 3 s (2026-12-02 13:50)
    sim.pos = Position(100, 100, 7)  # right again
    sim.step()
    assert sim.route.current == was != 0


def test_a_blocked_way_past_a_door_script_runs_the_script_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 2026-12-02: door_up ran once, the door stayed shut, the bot tried the door
    # tile 100 times. Standing at the stand, stuck past the script: run it again.
    route = [
        Waypoint(100, 100, 7, "stand"),
        Waypoint(0, 0, 0, "script", label="door_up"),
        walk(100, 96),
        walk(100, 90),
    ]
    sim = Sim(route, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    here = Position(100, 100, 7)
    sim.route.current = 2  # the script just ran
    with caplog.at_level("INFO", logger="moonlight.cavebot.cavebot"):
        assert sim.bot._redo_script(here)
        assert sim.route.current == 1
        assert "running it again" in caplog.text
        sim.route.current = 2
        assert sim.bot._redo_script(here)  # 2nd
        sim.route.current = 2
        assert sim.bot._redo_script(here)  # 3rd
        sim.route.current = 2
        assert not sim.bot._redo_script(here)  # not a 4th in a minute
    sim.route.current = 2
    sim.now += 61.0
    assert sim.bot._redo_script(here)


def test_a_blocked_way_after_the_depot_break_waits_and_never_breaks_again(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 2026-12-29 23:22: a player stood next to the locker, the 7 minute break ran twice.
    route = [
        Waypoint(100, 100, 7, "deposit"),
        Waypoint(0, 0, 0, "script", label="cavebot_rotate"),
        Waypoint(0, 0, 0, "script", label="Depo_Break"),
        walk(100, 104),
        walk(100, 110),
    ]
    sim = Sim(route, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    here = Position(100, 100, 7)
    sim.route.current = 3
    sim.bot._blocked = {(100, 101, 7): sim.now + 12.0}
    assert not sim.bot._redo_script(here)
    with caplog.at_level("INFO", logger="moonlight.cavebot.cavebot"):
        sim.bot._skip_unreachable(here, lambda x, y, z: True)
        assert sim.route.current == 3 and "after the break is blocked, waiting" in caplog.text
        assert sim.bot._blocked[(100, 101, 7)] < sim.now + 12.0  # tried again soon
        sim.now += 31.0
        sim.bot._skip_unreachable(here, lambda x, y, z: True)
    assert sim.route.current == 4  # waited long enough


def test_a_blocked_way_far_from_the_script_stand_does_not_run_it_again() -> None:
    route = [
        Waypoint(100, 100, 7, "stand"),
        Waypoint(0, 0, 0, "script", label="door_up"),
        walk(100, 96),
    ]
    sim = Sim(route, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.route.current = 2
    far = Position(100, 90, 7)  # chased far off
    assert not sim.bot._redo_script(far)


def _gate() -> Sim:
    """Tony's gate: a stand, the talk, then the way on behind the gate."""
    route = [
        Waypoint(100, 100, 7, "stand"),
        *(Waypoint(0, 0, 0, "say", label=word) for word in ("hi", "pass", "arena")),
        walk(100, 95),
        walk(93, 94),
        walk(85, 94),
    ]
    sim = Sim(route, Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    return sim


def _typed(sim: Sim) -> str:
    keys = [line.split(" ", 1)[1] for line in sim.fake.sent_lines if line.startswith("K ")]
    return "".join(k if len(k) == 1 else " " for k in keys)


def test_a_guard_that_does_not_let_the_bot_past_is_asked_again() -> None:
    """2026-12-29: asked once, then 48 minutes at the gate."""
    sim = _gate()
    run_until(sim, 90.0)  # nothing ever moves: refused every time
    assert _typed(sim).count("arena") >= 3
    assert sim.route.current <= 4  # never on to the waypoints behind the gate


def test_the_talk_at_a_gate_opens_the_chat_with_its_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-12-31: with the client's Enter hotkey gone, "pass" walked him about."""
    import moonlight.cavebot.cavebot as cb

    clicker = SteppedClicker()
    chat_on: list[bool] = []

    def find_chat(_frame: object) -> tuple[bool, tuple[int, int]]:
        chat_on.append([c[0] for c in clicker.clicks].count((500, 600)) % 2 == 1)
        return chat_on[-1], (500, 600)

    monkeypatch.setattr(cb, "find_chat", find_chat)
    route = [
        Waypoint(100, 100, 7, "stand"),
        *(Waypoint(0, 0, 0, "say", label=word) for word in ("hi", "pass", "arena")),
        walk(100, 95),
    ]
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim(route, Position(100, 100, 7), frames=lambda: frame, clicker=clicker)
    sim.bot.start()
    while sim.route.current < 4:
        sim.step()
        assert sim.now < 60.0
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    assert keys == ["shift+F11", *"hi", "enter", *"pass", "enter", *"arena", "enter"]
    assert [c[0] for c in clicker.clicks] == [(500, 600)] * 2  # on once, off once
    assert not chat_on[-1]


def test_let_past_the_guard_the_route_goes_on() -> None:
    sim = _gate()
    while _typed(sim).count("arena") < 2:
        sim.step()
        assert sim.now < 90.0
    sim.pos = Position(100, 95, 7)  # the second time they let the character past
    run_until(sim, sim.now + 2.5)
    assert sim.route.current == 5
    assert sim.bot._talk_stand is None


def test_a_gate_blocked_after_a_skip_still_goes_back_to_the_talk() -> None:
    sim = _gate()
    sim.route.current = 4
    here = Position(100, 100, 7)
    assert sim.bot._redo_talk(here, lambda x, y, z: True)
    sim.route.current = 6  # a fight skipped waypoints meanwhile
    sim.now += 21.0
    assert sim.bot._redo_talk(here, lambda x, y, z: True)
    assert sim.route.current == 0


def test_no_talk_again_when_the_stand_is_out_of_reach() -> None:
    sim = _gate()
    sim.route.current = 4
    assert not sim.bot._redo_talk(Position(100, 95, 7), lambda x, y, z: False)
    assert not sim.bot._redo_talk(Position(100, 60, 7), lambda x, y, z: True)


def _two_floor_corridor(tmp_path: Path) -> CostMap:
    """The corridor x 4..6 on floors 6 and 7, stairs between them at 5,10."""
    (tmp_path / "cost").mkdir()
    for z in (6, 7):
        cost = np.full((256, 256, 3), (0, 255, 255), np.uint8)
        cost[0:30, 4:7] = 100
        colour = np.full((256, 256, 3), 80, np.uint8)
        colour[10, 5] = (0, 255, 255)
        cv2.imwrite(str(tmp_path / "cost" / f"0_0_{z}.png"), cost)
        cv2.imwrite(str(tmp_path / f"0_0_{z}.png"), colour)
    return CostMap(tmp_path / "cost")


def test_stairs_taken_by_accident_lead_back_not_into_the_hunt_loop(tmp_path: Path) -> None:
    """YalaharMagicians 2026-12-03 17:42: on the way to refill a fight stepped onto
    tower stairs; the resync went on with the hunt loop's waypoint up there."""
    costs = _two_floor_corridor(tmp_path)
    route = [walk(5, 4, 6), walk(5, 6, 6)] + [walk(5, 12 + k % 10, 7) for k in range(38)]
    sim = Sim(route, Position(5, 12, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.route.current = 20  # the way to refill
    sim.step()
    sim.pos = Position(5, 9, 6)  # up the stairs
    sim.step()
    sim.step()
    assert sim.route.current == 20  # the refill goes on
    assert sim.bot._floor_exit is not None and sim.bot._floor_exit.z == 6  # back down


def test_stairs_taken_by_accident_just_before_the_route_does_go_on(tmp_path: Path) -> None:
    costs = _two_floor_corridor(tmp_path)
    route = [walk(5, 14, 7), walk(5, 12, 7), walk(5, 6, 6), walk(5, 4, 6)]
    sim = Sim(route, Position(5, 14, 7), walk_keys=True, cost_map=costs)
    sim.bot.start()
    sim.route.current = 1
    sim.step()
    sim.pos = Position(5, 9, 6)
    sim.step()
    assert sim.route.current == 2


def test_started_far_from_every_waypoint_begins_at_the_start() -> None:
    # 2026-12-03: started in the Yalahar depot on a Venore route; the nearest
    # waypoint, 450 sqm off on the Ab'Dendriel way, was taken and never reached.
    wps = [Waypoint(0, 0, 0, "label", "Start"), walk(100, 100, 7), walk(600, 100, 7)]
    sim = Sim(wps, Position(1000, 100, 7))
    sim.bot.start(nearest=True)
    assert sim.route.current == 0


def test_started_near_a_waypoint_goes_on_from_it() -> None:
    wps = [Waypoint(0, 0, 0, "label", "Start"), walk(100, 100, 7), walk(600, 100, 7)]
    sim = Sim(wps, Position(590, 100, 7))
    sim.bot.start(nearest=True)
    assert sim.route.current == 2


def test_use_logs_each_echo_raid_seen_and_why_it_waits(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # 2026-12-03 Poacher Caves: an echo raid in view was never clicked and the log
    # said nothing about it.
    caplog.set_level(logging.INFO, logger="moonlight.cavebot.echo_raids")
    sim = _echo_sim(monkeypatch, [walk(100, 104)], [(9, 5)], trigger_echo_raids=True)
    sim.state.hp_percent = 30.0
    sim.step()
    sim.step()
    sim.step()
    text = caplog.text
    assert "echo raid seen at 102,100,7, to trigger" in text
    assert text.count("HP 30 % under 50 %") == 1  # once, not every tick


def test_a_kill_looks_for_echo_raids_mid_fight(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _echo_sim(monkeypatch, [walk(100, 104)], [], trigger_echo_raids=True)
    monkeypatch.setattr("moonlight.cavebot.echo_raids.find_echo_raids", lambda _f, _g: [(9, 5)])
    sim.now += 5.0  # standing in the fight: the view is settled
    sim.bot.on_target_killed()
    assert sim.bot.echo_raids.tiles == {(102, 100)}


def test_walk_keys_keep_the_way_when_a_creature_moves_off_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Owner 2026-12-04: in a busy depot every player's step planned the way again
    # and the character went up, down, up between two rows.
    seen: list[tuple[int, int]] = []
    monkeypatch.setattr("moonlight.cavebot.cavebot.find_creatures", lambda _f, _g, *_: seen)
    sim = Sim(
        [walk(104, 100)],
        Position(100, 100, 7),
        walk_keys=True,
        frames=lambda: np.zeros((1, 1, 3), np.uint8),
    )
    sim.bot.start()
    sim.step()
    assert pressed(sim) == ["d"]
    seen.append((8, 5))  # a player steps onto the tile right
    sim.step(0.5)
    around = pressed(sim)[-1]
    assert around != "d"
    seen[:] = [(6, 4)]  # it walks off, behind the character
    sim.step(0.5)
    assert pressed(sim)[-1] == around  # the way chosen, not back and forth


def test_an_echo_raid_on_a_floor_change_is_walked_onto_not_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Forest Fury 2026-12-12 15:45: a trigger on the stand tile of the stairs
    down (waypoint 165) was skipped; the next waypoint was a floor below, the
    resync went back to the stairs and the route stopped (floor_change alarm)."""
    stairs = Waypoint(100, 103, 7, "step", "s")
    sim = _echo_sim(monkeypatch, [stairs, walk(100, 110, 8)], [(7, 8)])  # on the stairs' tile
    sim.step()  # the scan sees it
    for _ in range(3):
        sim.step()
    assert sim.route.current == 0  # not skipped
    assert sim.bot.alarm is None
    assert "s" in pressed(sim)  # walks to it


def test_a_built_in_script_waypoint_is_not_marked_broken(tmp_path: Path) -> None:
    """account_rotate and cavebot_rotate are built in: no file in the scripts
    folder, yet the Cavebot list marked them "(broken script)" (owner 2026-12-13)."""
    from moonlight.cavebot.tab import BROKEN_MARK, CavebotTab, waypoint_table

    names = ("account_rotate", "cavebot_rotate", "nope")
    wps = [Waypoint(0, 0, 7, "script", name) for name in names]
    tab = CavebotTab.__new__(CavebotTab)
    tab.ctx = type("Ctx", (), {"broken_scripts": set()})()
    rows = waypoint_table(Route("r", waypoints=wps), None, tab._runs_badly).split("\n")[1:]
    assert [row.endswith(BROKEN_MARK) for row in rows] == [False, False, True]


def test_a_restart_after_a_finished_depot_script_goes_on_after_it() -> None:
    """YalaharElves 2026-12-13 16:53-17:15: the timed recalibration restarted the bot
    as Depo_Break ended; the last waypoint done was that script (no tile), so the
    restart took the nearest walk waypoint, before the deposit: deposit and a
    10-minute break again, four times in a row."""
    from moonlight.cavebot import cavebot as cb

    route = [
        walk(100, 100), walk(102, 100), Waypoint(0, 0, 0, "deposit", ""),
        Waypoint(0, 0, 0, "script", "Depo_Break"), walk(110, 100),
    ]  # fmt: skip
    cb._save_progress("test", 3)  # Depo_Break done
    sim = Sim(route, Position(102, 100, 7))
    sim.route.name = "test"
    sim.bot.start(nearest=True)
    assert sim.route.current == 4


def test_in_town_part_from_the_checks_jump_to_the_last_shop() -> None:
    wps = [
        Waypoint(100, 100, 7, "trade"), walk(101, 100), Waypoint(0, 0, 0, "label", "Hunt"),
        walk(102, 100), Waypoint(0, 0, 0, "check", "Town"), Waypoint(0, 0, 0, "goto", "Hunt"),
        Waypoint(0, 0, 0, "label", "Town"), walk(103, 100), Waypoint(104, 100, 7, "bank"),
    ]  # fmt: skip
    sim = Sim(wps, Position(100, 100, 7), clicker=SteppedClicker())
    sim.bot.start()
    town = []
    for index in range(len(wps)):
        sim.route.current = index
        town.append(sim.bot.in_town_part())
    assert town == [True, False, False, False, False, False, True, True, True]


def test_a_route_without_a_check_has_no_town_part() -> None:
    sim = Sim([walk(100, 100), walk(101, 100)], Position(100, 100, 7), clicker=SteppedClicker())
    sim.bot.start()
    assert not sim.bot.in_town_part()


def test_potions_bought_only_once_the_trade_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(monkeypatch, lambda buys: 40 + 100 * buys, potions_needed={"mana": 60})
    during = []
    while sim.route.current == 0 and sim.now < 30:
        during.append(sim.bot.potions_bought_at)
        sim.step()
    assert len(during) > 10 and set(during) == {None}
    assert sim.bot.potions_bought_at is not None


@pytest.mark.parametrize("mana", [70, None])
def test_potions_not_seen_to_arrive_are_no_purchase(
    monkeypatch: pytest.MonkeyPatch, mana: int | None
) -> None:
    sim = _shop(monkeypatch, lambda buys: mana, potions_needed={"mana": 60})
    run_until(sim, 90)
    assert sim.route.current == 1  # enough left, or not read: the hunt goes on
    assert sim.bot.potions_bought_at is None


def test_a_purchase_that_arrives_at_the_second_try_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = _shop(monkeypatch, lambda buys: 40 if buys < 2 else 140, potions_needed={"mana": 60})
    run_until(sim, 60)
    assert sim.route.current == 1 and sim.bot.potions_bought_at is not None


@pytest.mark.parametrize(
    ("following", "needed"),
    [
        ([Waypoint(100, 100, 7, "bank")], True),
        ([walk(102, 100), Waypoint(103, 100, 7, "trade")], True),
        ([Waypoint(0, 0, 0, "goto", "Bank"), Waypoint(100, 101, 7, "script", "x"),
          Waypoint(0, 0, 0, "label", "Bank"), Waypoint(100, 102, 7, "bank")], True),
        ([walk(120, 100), Waypoint(121, 100, 7, "bank")], False),
        ([Waypoint(100, 100, 6, "bank")], False),
        ([walk(102, 100)], False),
    ],
)  # fmt: skip
def test_an_npc_next_at_the_same_shop_keeps_the_tab(
    following: list[Waypoint], needed: bool
) -> None:
    shop = Waypoint(100, 100, 7, "trade")
    sim = Sim([shop, *following], Position(100, 100, 7), clicker=SteppedClicker(),
              frames=lambda: np.zeros((10, 10, 3), np.uint8))  # fmt: skip
    sim.bot._bought = 5.0, shop
    sim.route.current = 1
    assert sim.bot.potions_bought_at == (None if needed else 5.0)


def _watch_shop(sim: Sim, events: list[str]) -> None:
    """Runs the shop visit; adds "free" whenever a chat tab could be clicked before its end."""
    began = False
    while sim.route.current == 0 and sim.now < 60:
        sim.step()
        began = began or sim.bot.talking
        if began and sim.route.current == 0:
            if not sim.bot.shopping or sim.bot.potions_bought_at is not None:
                events.append("free")
    if sim.bot.potions_bought_at is not None:
        events.append("bought")


def test_the_npcs_tab_stays_until_the_last_gold_is_read_and_the_trade_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import moonlight.cavebot.cavebot as cb

    events: list[str] = []
    sim = _shop(monkeypatch, lambda buys: 100 + buys, potions_needed={"mana": 60})

    def gold(_frame: np.ndarray, _at: tuple[int, int]) -> int:
        assert sim.bot.shopping and sim.bot.potions_bought_at is None
        events.append("gold")
        return 700_000

    press = sim.fake.press_combo

    def press_combo(combo: str) -> None:
        if combo == "esc":
            assert sim.bot.shopping and sim.bot.potions_bought_at is None
            events.append("esc")
        press(combo)

    monkeypatch.setattr(cb, "read_gold", gold)
    monkeypatch.setattr(sim.fake, "press_combo", press_combo)
    _watch_shop(sim, events)
    assert events == ["gold", "gold", "esc", "bought"]


def test_the_npcs_tab_stays_while_it_buys_again(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    # 10 more a time: 50, then 60 (still the trigger), then 70
    sim = _shop(monkeypatch, lambda buys: 40 + 10 * buys, potions_needed={"mana": 60})
    _watch_shop(sim, events)
    assert _typed(sim).count("mana") == 3 and events == ["bought"]
    assert not sim.bot.shopping


def test_the_npcs_tab_stays_while_the_gear_is_looked_at(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    looks = iter([("weapon",), ("weapon",)])
    sim = _shop(monkeypatch, lambda buys: 100 + buys, empty_slots=lambda: next(looks, ()))
    _watch_shop(sim, events)
    assert next(looks, None) is None and events == ["bought"]


def test_no_purchase_when_the_gear_keeps_the_bot_from_hunting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sim = _shop(monkeypatch, lambda buys: 100 + buys, empty_slots=lambda: ("weapon",))
    run_until(sim, 40)
    assert sim.bot.leave_game is not None and sim.bot.potions_bought_at is None


def _cost_map(tmp_path: Path, wall: set[tuple[int, int]] | None = None) -> CostMap:
    """Open ground at x, y 0-255 on floor 7, but for *wall*."""
    image = np.full((256, 256, 3), 120, np.uint8)
    for x, y in wall or ():
        image[y, x] = (0, 255, 255)
    (tmp_path / "cost").mkdir()
    cv2.imwrite(str(tmp_path / "cost" / "0_0_7.png"), image)
    return CostMap(tmp_path / "cost")


def test_a_turn_walked_past_is_not_walked_back_to(tmp_path: Path) -> None:
    """Svargrond 2027-01-02 13:21:39: a slow tick carried the player past the turn at a
    waypoint; the bot stepped back to it and turned again."""
    wps = [walk(102, 103), walk(102, 90)]
    sim = Sim(wps, Position(100, 104, 7), walk_keys=True, cost_map=_cost_map(tmp_path))
    sim.bot.start()
    sim.step()
    sim.pos = Position(100, 103, 7)
    sim.step()
    sim.pos = Position(100, 102, 7)  # the turn was a tile before
    sim.step()
    assert sim.reached == [0] and sim.route.current == 1
    assert pressed(sim)[-1] != "s"


def test_a_waypoint_the_way_leads_back_to_is_still_walked_to(tmp_path: Path) -> None:
    """Past the gap in the wall, the only way on: no skip, back to the gap."""
    wall = {(x, 99) for x in range(80, 121) if x != 101}
    wps = [walk(101, 101), walk(101, 90)]
    sim = Sim(wps, Position(102, 103, 7), walk_keys=True, cost_map=_cost_map(tmp_path, wall))
    bot = sim.bot
    assert not bot._passed(Position(101, 103, 7), 0)
    assert bot._passed(Position(101, 100, 7), 0)


@pytest.mark.parametrize("action", ["stairs", "stand", "check"])
def test_only_plain_walking_is_skipped_as_passed(tmp_path: Path, action: str) -> None:
    label = "town" if action == "check" else ""
    wps = [walk(102, 103), Waypoint(102, 90, 7, action, label), Waypoint(0, 0, 0, "label", "town")]
    sim = Sim(wps, Position(100, 102, 7), walk_keys=True, cost_map=_cost_map(tmp_path))
    assert not sim.bot._passed(Position(100, 102, 7), 0)


def test_a_restart_does_not_walk_back_to_the_waypoint_it_reached_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each timed recalibration went on from the last waypoint reached, behind him."""
    monkeypatch.setattr("moonlight.cavebot.cavebot._load_progress", lambda: {"test": 0})
    wps = [walk(100, 100), walk(110, 100), walk(110, 110)]
    sim = Sim(wps, Position(103, 100, 7), walk_keys=True, cost_map=_cost_map(tmp_path))
    sim.bot.start(nearest=True)
    assert sim.route.current == 1


def test_a_late_tick_is_no_teleport() -> None:
    """2027-01-02 13:24:02: 1.8 s without a tick, the held key walked six tiles on and
    the floor tile was avoided from then on as a teleport."""
    sim = Sim([walk(130, 100)], Position(100, 100, 7), walk_keys=True)
    sim.bot.start()
    sim.step()
    sim.pos = Position(106, 100, 7)
    sim.step(1.8)
    assert sim.bot._jumped == set()
    sim.pos = Position(112, 100, 7)  # as far in one short tick: a teleport
    sim.step()
    assert sim.bot._jumped == {(107, 100, 7)}


def test_a_check_without_a_tile_is_read_on_the_way_and_holds_no_tick() -> None:
    """Middle Spike 2026-12-31: every check held the tick 0.4 s at its turn, a walk
    key down. Read before the turn, and waited for when it is not done there."""
    wps = [
        walk(120, 100),
        Waypoint(0, 0, 0, "check", "town"),
        walk(120, 110),
        Waypoint(0, 0, 0, "label", "town"),
        walk(100, 100),
    ]
    shot = np.zeros((4, 4, 3), np.uint8)
    gate, seen = threading.Event(), []

    def low(frame: np.ndarray) -> bool:
        seen.append(threading.current_thread())
        gate.wait(5)
        return True

    sim = Sim(
        wps, Position(100, 100, 7), supplies_low=low, screen=lambda: shot, background=True,
        walk_keys=True,
    )  # fmt: skip
    sim.bot.start()
    sim.step()
    assert seen == []  # still far
    sim.pos = Position(113, 100, 7)
    sim.step()
    sim.pos = Position(119, 100, 7)
    for _ in range(3):
        sim.step()
    assert sim.reached == [0] and sim.route.current == 1  # not read yet: waits
    gate.set()
    _step_until(sim, lambda: sim.route.current != 1)
    assert sim.route.current == 4  # low: to town
    assert len(seen) == 1 and seen[0] is not threading.main_thread()


def test_a_low_read_from_a_passed_check_does_not_count_after_the_shop() -> None:
    wps = [walk(120, 100), Waypoint(0, 0, 0, "check", "town"), Waypoint(0, 0, 0, "label", "town"),
           walk(100, 100)]  # fmt: skip
    shot = np.zeros((4, 4, 3), np.uint8)
    sim = Sim(
        wps, Position(115, 100, 7), supplies_low=lambda _f: True, screen=lambda: shot,
        background=True, walk_keys=True,
    )  # fmt: skip
    sim.bot.start()
    sim.step()
    assert sim.bot._check_job is not None
    sim.bot.refill_now = True
    sim.pos = Position(119, 100, 7)
    sim.step()
    assert sim.route.current == 3 and sim.bot._check_job is None


def test_a_creature_standing_still_does_not_change_the_way_mid_step() -> None:
    """2027-01-02 13:26: down, up, down, up beside one standing creature: part of the
    step was done on screen already, and the creature read a tile off."""
    _, _, width, height = GAME
    tw, th = width / 15, height / 11
    slid = [0.0]
    sim: Sim

    def frames() -> np.ndarray:
        out = np.full((GAME[1] + height, GAME[0] + width, 3), 90, np.uint8)
        assert sim.pos is not None
        for x, y, part in ((7.0, 5.0, 0.0), (112.0 - sim.pos.x, 106.0 - sim.pos.y, slid[0])):
            left = GAME[0] + round((x + part) * tw) + 5
            top = GAME[1] + round(y * th) - 10
            out[top : top + 4, left : left + 31] = 0
            out[top + 1 : top + 3, left + 1 : left + 30] = (0, 192, 0)
        return out

    sim = Sim([walk(110, 100)], Position(100, 100, 7), walk_keys=True, frames=frames)
    sim.bot.start()
    sim.step()
    assert sim.bot._creatures == {(105, 101)}
    for x, slid[0] in ((101, 0.65), (102, 0.3), (103, 0.05), (104, -0.2)):
        sim.pos = Position(x, 100, 7)
        sim.step()
        assert sim.bot._creatures == {(105, 101)}
    assert set(pressed(sim)) == {"d"}
