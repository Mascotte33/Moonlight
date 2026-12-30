"""Offline tests for user scripts: the generator API, waits, timers, find."""

# doc: docs/prs/scripts.md#script-api

from __future__ import annotations

import importlib.util
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from moonlight.cavebot.route import Route, Waypoint
from moonlight.core.safety import RateLimitedInput, RateLimiter
from moonlight.core.state import WorldState
from moonlight.hardware.input import FakeInput
from moonlight.scripts.scripts import Bot, ScriptRunner, ScriptsConfig, parse_timers, script_error
from tests.script_modules import attach


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def runner(tmp_path: Path, clock: Clock | None = None, **srcs: str) -> ScriptRunner:
    for name, src in srcs.items():
        (tmp_path / f"{name}.py").write_text(src)
    return ScriptRunner(tmp_path, clock=clock or Clock())


def ticks(r: ScriptRunner, inp: FakeInput, n: int, snap: WorldState | None = None) -> None:
    for _ in range(n):
        r.step(snap or WorldState(), inp)


PRESS_WAIT_SAY = """
def run(bot):
    yield bot.press("f2")
    yield 1
    yield bot.say("hi")
"""


def test_one_command_per_tick_and_a_wait(tmp_path: Path) -> None:
    clock = Clock()
    r, inp = runner(tmp_path, clock, s=PRESS_WAIT_SAY), FakeInput()
    assert r.start("s")
    ticks(r, inp, 5)
    assert inp.sent_lines == ["K f2"]  # waiting
    clock.now = 1.0
    ticks(r, inp, 6)
    assert inp.sent_lines == ["K f2", "K enter", "K h", "K i", "K enter"]
    assert r.running is None


def test_reads_hp_from_the_tick(tmp_path: Path) -> None:
    src = "def run(bot):\n    if bot.hp < 50:\n        yield bot.press('f3')\n"
    r, inp = runner(tmp_path, s=src), FakeInput()
    r.start("s")
    ticks(r, inp, 3, WorldState(hp_percent=40.0))
    assert inp.sent_lines == ["K f3"]


def test_a_command_the_limiter_dropped_is_sent_again(tmp_path: Path) -> None:
    clock = Clock()
    fake = FakeInput()
    limited = RateLimitedInput(fake, RateLimiter(rate=1.0, capacity=1.0, clock=clock))
    limited.reserve = 0.0
    limited.press_combo("F1")  # empties the bucket
    r = runner(tmp_path, clock, s="def run(bot):\n    yield bot.press('f2')\n")
    r.start("s")
    assert not r.step(WorldState(), limited)  # f2 dropped
    clock.now = 1.0
    assert r.step(WorldState(), limited)
    assert fake.sent_lines == ["K F1", "K f2"]


BROKEN = ["def run(bot):\n    yield 1 / 0\n", "x = (", "import sys; sys.exit()"]


@pytest.mark.parametrize("src", BROKEN)
def test_a_broken_script_stops_without_crashing(tmp_path: Path, src: str) -> None:
    r, inp = runner(tmp_path, s=src), FakeInput()
    if r.start("s"):
        ticks(r, inp, 2)
    assert r.running is None and inp.sent_lines == []


# doc: docs/prs/scripts-page.md#ticked-scripts
def test_a_ticked_script_runs_at_once_then_its_pause_after_it_ended(tmp_path: Path) -> None:
    clock = Clock()
    src = "def run(bot):\n    yield bot.press('f5')\n    yield 10\n"
    r, inp = runner(tmp_path, clock, eat=src), FakeInput()
    r.timers = ScriptsConfig(("eat",), {"eat": 60000}).timers()
    assert r.poll() == "eat"
    ticks(r, inp, 3)
    clock.now = 10.0
    ticks(r, inp, 2)  # the wait is over: the script ends at 10 s
    assert r.poll() is None
    clock.now = 69.0
    assert r.poll() is None
    clock.now = 70.0
    assert r.poll() == "eat"


# doc: docs/prs/break-scripts.md#run-again-in
def test_run_again_in_replaces_the_pause_of_that_run(tmp_path: Path) -> None:
    clock = Clock()
    src = "def run(bot):\n    bot.run_again_in(100)\n    yield 1\n"
    r, inp = runner(tmp_path, clock, rest=src), FakeInput()
    r.timers = ScriptsConfig(("rest",), {"rest": 60000}).timers()
    assert r.poll() == "rest"
    ticks(r, inp, 1)
    clock.now = 1.0
    ticks(r, inp, 1)  # ends at 1 s
    clock.now = 100.9
    assert r.poll() is None
    clock.now = 101.0
    assert r.poll() == "rest"


def test_ticked_scripts_take_turns_top_first(tmp_path: Path) -> None:
    src = "def run(bot):\n    yield bot.press('f5')\n"
    r, inp = runner(tmp_path, a=src, b=src), FakeInput()
    r.timers = ScriptsConfig(("a", "b")).timers()
    assert r.poll() == "a"
    ticks(r, inp, 3)
    assert r.poll() == "b"


def test_scripts_config_checks_names_and_pauses() -> None:
    assert ScriptsConfig(("eat",)).timers() == [("eat", 1.0)]  # empty pause: 1000 ms
    for bad in (ScriptsConfig(("my script",)), ScriptsConfig(pause_ms={"eat": 49})):
        with pytest.raises(ValueError):
            bad.validate()


def test_parse_timers_reads_the_old_timer_box() -> None:
    assert parse_timers(" eat 60, rope 2.5 ,") == [("eat", 60.0), ("rope", 2.5)]
    for bad in ("eat", "eat 0", "eat sixty", "my script 5"):
        with pytest.raises(ValueError):
            parse_timers(bad)


def test_script_error_says_what_is_wrong() -> None:
    assert script_error("def run(bot):\n    yield 1\n") is None
    assert script_error("def run(bot):\n    x = (\n") == "line 2: '(' was never closed"
    assert script_error("x = 1\n") == "no def run(bot)"


def test_a_failing_ticked_script_is_unticked_with_its_line(tmp_path: Path) -> None:
    r, inp = runner(tmp_path, s="def run(bot):\n    yield 1 / 0\n"), FakeInput()
    r.timers = [("s", 1.0)]
    assert r.poll() == "s"
    ticks(r, inp, 1)
    assert r.running is None and r.timers == []
    assert r.failed == {"s": "line 2: ZeroDivisionError: division by zero"}


def test_a_broken_script_does_not_start_and_is_kept_in_failed(tmp_path: Path) -> None:
    r = runner(tmp_path, s="x = (")
    assert not r.start("s")
    assert r.failed["s"].startswith("line 1: SyntaxError")
    assert not r.start("missing")
    assert "missing" in r.failed


# doc: docs/prs/scripts-page.md#test-now
def test_test_now_starts_before_the_ticked_scripts(tmp_path: Path) -> None:
    src = "def run(bot):\n    yield bot.press('f5')\n"
    r, inp = runner(tmp_path, a=src, t=src), FakeInput()
    r.timers = [("a", 1.0)]
    r.request_test("t")
    assert r.testing
    assert r.poll() == "t" and r.testing
    ticks(r, inp, 3)
    assert not r.testing
    assert r.poll() == "a"


def test_count_reads_the_action_bar_potions(tmp_path: Path) -> None:
    src = "def run(bot):\n    yield bot.press(f\"n{bot.count('mana')}\")\n"
    r, inp = runner(tmp_path, s=src), FakeInput()
    r.potion_counts = lambda: {"health": 3, "mana": 42}
    r.start("s")
    ticks(r, inp, 2)
    assert inp.sent_lines == ["K n42"]


# doc: docs/prs/scripts.md#find-picture
def test_find_returns_the_picture_centre_or_none(tmp_path: Path) -> None:
    import cv2

    rng = np.random.default_rng(1)
    frame = rng.integers(0, 255, (200, 300, 3), dtype=np.uint8)
    cv2.imwrite(str(tmp_path / "pic.png"), cv2.cvtColor(frame[50:70, 100:130], cv2.COLOR_RGB2BGR))
    src = """
def run(bot):
    spot = bot.find("pic.png")
    yield bot.press(f"{spot[0]}x{spot[1]}" if spot else "none")
"""
    r = runner(tmp_path, s=src)
    for shown, line in ((frame, "K 115x60"), (np.zeros_like(frame), "K none")):
        inp = FakeInput()
        r.grab = lambda shown=shown: shown
        r.start("s")
        ticks(r, inp, 2)
        assert inp.sent_lines == [line]


def test_find_takes_an_item_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import cv2

    import moonlight.looting.item_catalogue as catalogue

    rgba = np.zeros((32, 32, 4), np.uint8)
    rgba[6:26, 4:28, :3] = np.random.default_rng(2).integers(0, 255, (20, 24, 3))
    rgba[6:26, 4:28, 3] = 255
    look = tmp_path / "rope_look.png"
    cv2.imwrite(str(look), cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
    monkeypatch.setattr(catalogue, "item_pictures", lambda name: [look] if name == "rope" else [])
    frame = np.full((200, 300, 3), 60, np.uint8)
    frame[100:132, 200:232] = np.where(rgba[:, :, 3:] > 0, rgba[:, :, :3], 60)
    src = (
        'def run(bot):\n    spot = bot.find("rope")\n    yield bot.press(f"{spot[0]}x{spot[1]}")\n'
    )
    r, inp = runner(tmp_path, s=src), FakeInput()
    r.grab = lambda: frame
    r.start("s")
    ticks(r, inp, 2)
    assert inp.sent_lines == ["K 216x116"]


# doc: docs/prs/scripts-page.md#test-now
def test_test_now_waits_for_the_client_in_front_then_runs(tmp_path: Path) -> None:
    clock = Clock()
    r = runner(tmp_path, clock, t="def run(bot):\n    yield bot.press('f5')\n")
    in_front = [False]
    r.client_is_foreground = lambda: in_front[0]
    r.request_test("t")
    clock.now = 1.0
    assert r.poll() is None and r.testing  # the bot's window is in front: wait
    in_front[0] = True
    assert r.poll() == "t"


def test_test_now_is_dropped_when_the_client_never_comes_to_front(tmp_path: Path) -> None:
    clock = Clock()
    r = runner(tmp_path, clock, t="def run(bot):\n    yield bot.press('f5')\n")
    r.client_is_foreground = lambda: False
    r.request_test("t")
    clock.now = 4.9
    r.drop_late_test()
    assert r.testing and r.test_missed is None
    clock.now = 5.0
    r.drop_late_test()  # the Scripts tab does this while the loop is paused
    assert not r.testing and r.test_missed == "t not tested: Tibia was not in front and readable"
    r.client_is_foreground = lambda: True
    assert r.poll() is None  # never runs later by surprise


# doc: docs/prs/near-targeting.md#range-script
def test_the_range_script_flips_both_targetings(tmp_path: Path) -> None:
    from moonlight.targeting.targeting import TargetingConfig, TargetingDecision

    src = (Path(__file__).parents[1] / "scripts" / "range_toggle.py").read_text()
    r, inp = runner(tmp_path, range_toggle=src), FakeInput()
    targeting, stuck = TargetingDecision(TargetingConfig()), TargetingDecision(TargetingConfig())
    attach(r, targeting=targeting, stuck_targeting=stuck)
    for expected in (True, False):
        assert r.start("range_toggle")
        ticks(r, inp, 3)
        assert r.running is None and not r.failed
        assert targeting.config.only_attack_within_range is expected
        assert stuck.config.only_attack_within_range is expected


def test_the_range_script_fails_without_targeting(tmp_path: Path) -> None:
    r = runner(tmp_path, s="def run(bot):\n    yield bot.only_monsters_within_range(True)\n")
    assert r.start("s")
    ticks(r, FakeInput(), 3)
    assert "needs targeting on" in r.failed["s"]


# doc: docs/prs/near-targeting.md#targeting-script
def test_the_targeting_scripts_turn_targeting_off_and_on(tmp_path: Path) -> None:
    from moonlight.targeting.targeting import TargetingConfig, TargetingDecision

    folder = Path(__file__).parents[1] / "scripts"
    off, on = ((folder / f"{n}.py").read_text() for n in ("targeting_off", "targeting_on"))
    r, inp = runner(tmp_path, targeting_off=off, targeting_on=on), FakeInput()
    attach(r, targeting=TargetingDecision(TargetingConfig()))
    for name, turned_off in (("targeting_off", True), ("targeting_on", False)):
        assert r.start(name)
        ticks(r, inp, 3)
        assert r.running is None and not r.failed
        assert r.targeting_turned_off is turned_off


def test_the_targeting_script_fails_with_targeting_switched_off(tmp_path: Path) -> None:
    r = runner(tmp_path, s="def run(bot):\n    yield bot.targeting(True)\n")
    attach(r)
    assert r.start("s")
    ticks(r, FakeInput(), 3)
    assert "needs Targeting switched on" in r.failed["s"]


# doc: docs/prs/near-targeting.md#door-scripts
class AbsoluteClicker:
    absolute = True

    def to_wire(self, point: tuple[int, int]) -> tuple[int, int]:
        return point


@pytest.mark.parametrize(
    ("direction", "pixel"),
    [("up", "A 75 45"), ("down", "A 75 65"), ("left", "A 65 55"), ("right", "A 85 55")],
)
def test_the_door_scripts_right_click_the_tile_next_to_the_player(
    tmp_path: Path, direction: str, pixel: str
) -> None:
    clock = Clock()
    source = (Path(__file__).parents[1] / "scripts" / f"door_{direction}.py").read_text()
    r, inp = runner(tmp_path, clock, door=source), FakeInput()
    attach(r, clicker=AbsoluteClicker())
    r.game_grid = (0, 0, 150, 110)  # 15 x 11 tiles of 10 px, the player on (7, 5)
    assert r.start("door")
    ticks(r, inp, 4)  # jump, click, then the wait starts
    assert inp.sent_lines == [pixel, "C R"]
    assert r.running == "door"  # the 0.5 s wait
    clock.now = 0.6
    ticks(r, inp, 2)
    assert r.running is None and not r.failed


def _gate_runner(tmp_path: Path, clock: Clock) -> ScriptRunner:
    source = (Path(__file__).parents[1] / "scripts" / "gate_mechanism.py").read_text()
    r = runner(tmp_path, clock, gate=source)
    attach(r, clicker=AbsoluteClicker())
    r.game_grid = (0, 0, 150, 110)  # 15 x 11 tiles of 10 px, the player on (7, 5)
    return r


def test_the_gate_mechanism_stops_once_teleported(tmp_path: Path) -> None:
    from moonlight.core.state import Position

    clock, inp = Clock(), FakeInput()
    r = _gate_runner(tmp_path, clock)
    here = WorldState(position=Position(32688, 31188, 7))
    assert r.start("gate")
    ticks(r, inp, 4, here)
    assert inp.sent_lines == ["A 65 55", "C R"]  # left first
    clock.now = 1.1
    ticks(r, inp, 3, WorldState(position=Position(32688, 31193, 7)))  # through the gate
    assert r.running is None and not r.failed
    assert inp.sent_lines == ["A 65 55", "C R"]


def test_the_gate_mechanism_fails_when_the_gate_will_not_move(tmp_path: Path) -> None:
    from moonlight.core.state import Position

    clock, inp = Clock(), FakeInput()
    r = _gate_runner(tmp_path, clock)
    here = WorldState(position=Position(32688, 31188, 7))
    assert r.start("gate")
    for step in range(1, 10):
        ticks(r, inp, 4, here)
        clock.now = step * 1.1
    ticks(r, inp, 4, here)
    assert "not teleported" in r.failed["gate"]
    assert inp.sent_lines.count("C R") == 8  # every side and corner tried
    assert "A 85 65" in inp.sent_lines  # down_right


def test_drop_when_cap_low_drops_only_under_the_cap() -> None:
    import importlib.util
    from pathlib import Path

    from moonlight.scripts.scripts import Bot, ScriptRunner

    path = Path(__file__).resolve().parents[1] / "scripts" / "drop_when_cap_low.py"
    spec = importlib.util.spec_from_file_location("drop_when_cap_low", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    started: list[bool] = []

    class Drops:
        def start_now(self) -> None:
            started.append(True)

    for cap, dropped in ((module.CAP_BELOW - 1, True), (module.CAP_BELOW, False), (None, False)):
        runner = ScriptRunner()
        runner.free_cap = lambda cap=cap: cap
        attach(runner, drop_items=Drops())
        started.clear()
        for step in module.run(Bot(runner)):
            for command in step if isinstance(step, list) else []:
                command()
        assert bool(started) is dropped
        assert runner.run_again_in_seconds == module.CHECK_EVERY
    runner = ScriptRunner()
    runner.free_cap = lambda: module.CAP_VERY_LOW - 1  # nearly full: every 5-10 s
    attach(runner, drop_items=Drops())
    for _ in module.run(Bot(runner)):
        pass
    low, high = module.VERY_LOW_EVERY
    assert low <= runner.run_again_in_seconds <= high
    runner = ScriptRunner()
    runner.free_cap = lambda: module.CAP_ALMOST_FULL - 1  # full: drop at once, look again in 1 s
    attach(runner, drop_items=Drops())
    started.clear()
    for step in module.run(Bot(runner)):
        for command in step if isinstance(step, list) else []:
            command()
    assert started and runner.run_again_in_seconds == module.ALMOST_FULL_EVERY


def test_ring_scripts_toggle_extras_ring(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from moonlight.extras.extras import ExtrasConfig

    folder = Path(__file__).resolve().parents[1] / "scripts"
    on, off = ((folder / f"ring_{n}.py").read_text() for n in ("on", "off"))
    r, inp = runner(tmp_path, ring_on=on, ring_off=off), FakeInput()
    taken_off: list[str] = []
    attach(
        r,
        extras=SimpleNamespace(
            config=ExtrasConfig(ring=False, ring_hotkey="f9"), take_ring_off=taken_off.append
        ),
    )
    for name, want in (("ring_on", True), ("ring_off", False)):
        assert r.start(name)
        for _ in range(5):
            r.step(WorldState(), inp)
        assert r.extras.config.ring is want
    assert taken_off == ["f9"]  # Extras presses it until the slot shows empty


def test_the_runner_sees_the_modules_the_loop_rebuilt(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from moonlight.core.loop import DecisionModules

    r = runner(tmp_path)
    current = DecisionModules(cavebot=SimpleNamespace(name="old"))  # type: ignore[arg-type]
    r.modules = lambda: current
    assert r.cavebot is current.cavebot
    current = DecisionModules(cavebot=SimpleNamespace(name="new"))  # type: ignore[arg-type]
    assert r.cavebot is current.cavebot  # no re-attach after a reconfigure


def test_tortoise_eggs_uses_an_egg_on_screen_without_targeting_and_counts_it_once_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cv2

    from moonlight.targeting.targeting import TargetingConfig, TargetingDecision

    folder = Path(__file__).parents[1] / "scripts"
    picture = cv2.imread(str(folder / "tortoise_egg.png"))
    assert picture is not None
    egg = cv2.cvtColor(picture, cv2.COLOR_BGR2RGB)
    sand = np.full((200, 300, 3), (220, 200, 150), dtype=np.uint8)
    shown = sand.copy()
    shown[100 : 100 + egg.shape[0], 50 : 50 + egg.shape[1]] = egg
    (tmp_path / "tortoise_egg.png").write_bytes((folder / "tortoise_egg.png").read_bytes())
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    clock = Clock()
    r, inp = runner(tmp_path, clock, eggs=(folder / "tortoise_eggs.py").read_text()), FakeInput()
    attach(r, clicker=AbsoluteClicker(), targeting=TargetingDecision(TargetingConfig()))
    frames = [shown]
    r.grab = lambda: frames[0]
    assert r.start("eggs")
    ticks(r, inp, 5)
    x, y = 50 + egg.shape[1] // 2, 100 + egg.shape[0] // 2
    assert inp.sent_lines == [f"A {x} {y}", "C R"]
    assert r.targeting_turned_off
    frames[0] = sand  # picked up
    for now in (1.0, 2.0):  # the 0.5 s poll, then targeting back on
        clock.now = now
        ticks(r, inp, 3)
    assert r.running is None and not r.failed
    assert not r.targeting_turned_off
    assert (tmp_path / "data" / "tortoise_eggs.txt").read_text() == "1"


@pytest.mark.parametrize(("kind", "key"), [("dig", "K f10"), ("rope", "K f9")])
@pytest.mark.parametrize(
    ("direction", "pixel"),
    [("up", "A 75 45"), ("down", "A 75 65"), ("left", "A 65 55"), ("right", "A 85 55")],
)
def test_the_dig_and_rope_scripts_use_their_hotkey_on_the_tile_next_to_the_player(
    tmp_path: Path, kind: str, key: str, direction: str, pixel: str
) -> None:
    clock = Clock()
    source = (Path(__file__).parents[1] / "scripts" / f"{kind}_{direction}.py").read_text()
    r, inp = runner(tmp_path, clock, s=source), FakeInput()
    attach(r, clicker=AbsoluteClicker())
    r.game_grid = (0, 0, 150, 110)
    assert r.start("s")
    ticks(r, inp, 3)
    assert inp.sent_lines == [key]
    clock.now = 0.4
    ticks(r, inp, 4)
    assert inp.sent_lines == [key, pixel, "C L"]
    clock.now = 1.5
    ticks(r, inp, 2)
    assert r.running is None and not r.failed


def test_turnips_left_uses_the_turnips_on_the_tile_left_of_the_player(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    source = (Path(__file__).parents[1] / "scripts" / "turnips_left.py").read_text()
    r, inp = runner(tmp_path, clock, s=source), FakeInput()
    attach(r, clicker=AbsoluteClicker())
    r.game_grid = (0, 0, 150, 110)
    monkeypatch.setattr(Bot, "find", lambda self, image: (200, 30))
    assert r.start("s")
    ticks(r, inp, 3)
    assert inp.sent_lines == ["A 200 30", "C R"]
    for now in (0.4, 1.0):  # the 0.3 s crosshair wait
        clock.now = now
        ticks(r, inp, 3)
    assert inp.sent_lines[2:] == ["A 65 55", "C L"]


def test_eggs_reset_starts_a_new_character_at_zero_eggs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last character's 10 eggs must not let the next one skip the hunt."""
    folder = Path(__file__).parents[1] / "scripts"
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "tortoise_eggs.txt").write_text("10")
    r, inp = runner(tmp_path, Clock(), reset=(folder / "eggs_reset.py").read_text()), FakeInput()
    assert r.start("reset")
    ticks(r, inp, 3)
    assert r.running is None and not r.failed
    assert (tmp_path / "data" / "tortoise_eggs.txt").read_text() == "0"


def _run_cult_door(tmp_path: Path, opens_after: str) -> tuple[ScriptRunner, FakeInput]:
    """Run carlin_cult_door from 32399,31804 (door left); the player moves on the first
    step key after *opens_after* ("C R" = the right-click opens it, "C L" = the key)."""
    from moonlight.core.state import Position

    clock, inp = Clock(), FakeInput()
    source = (Path(__file__).parents[1] / "scripts" / "carlin_cult_door.py").read_text()
    r = runner(tmp_path, clock, s=source)
    attach(r, clicker=AbsoluteClicker())
    r.game_grid = (0, 0, 150, 110)
    x, seen = 32399, 0
    assert r.start("s")
    for _ in range(80):
        if len(inp.sent_lines) > seen:
            seen = len(inp.sent_lines)
            if opens_after in inp.sent_lines and inp.sent_lines[-1] == "K a":
                x -= 1  # the door is open: each step key moves one sqm west
        r.step(WorldState(position=Position(x, 31804, 8)), inp)
        clock.now += 0.25
    return r, inp


def test_the_carlin_cult_door_opens_a_closed_door_without_the_key(tmp_path: Path) -> None:
    r, inp = _run_cult_door(tmp_path, "C R")
    assert r.running is None and not r.failed
    assert "K f8" not in inp.sent_lines
    assert inp.sent_lines.count("C R") == 1


def test_the_carlin_cult_door_unlocks_a_locked_door_with_the_key(tmp_path: Path) -> None:
    r, inp = _run_cult_door(tmp_path, "C L")
    assert r.running is None and not r.failed
    assert inp.sent_lines[inp.sent_lines.index("K f8") + 1 :][:2] == ["A 65 55", "C L"]


def test_the_carlin_cult_door_fails_when_it_never_opens(tmp_path: Path) -> None:
    r, inp = _run_cult_door(tmp_path, "never")
    assert "not through" in r.failed["s"]
    assert inp.sent_lines.count("K f8") == 2


def _run_pick(tmp_path: Path, drops: bool) -> tuple[ScriptRunner, FakeInput]:
    """Run pick_right from 32565,31338,9; *drops*: the first pick use lands on floor 10."""
    from moonlight.core.state import Position

    clock, inp = Clock(), FakeInput()
    source = (Path(__file__).parents[1] / "scripts" / "pick_right.py").read_text()
    r = runner(tmp_path, clock, s=source)
    attach(r, clicker=AbsoluteClicker())
    r.game_grid = (0, 0, 150, 110)
    pos = Position(32565, 31338, 9)
    assert r.start("s")
    for _ in range(40):
        if drops and "C L" in inp.sent_lines:
            pos = Position(32566, 31338, 10)
        r.step(WorldState(position=pos), inp)
        clock.now += 0.25
    return r, inp


def test_pick_right_uses_the_pick_on_the_crack_once_when_it_drops(tmp_path: Path) -> None:
    r, inp = _run_pick(tmp_path, drops=True)
    assert r.running is None and not r.failed
    assert inp.sent_lines.count("K f11") == 1
    assert inp.sent_lines[inp.sent_lines.index("K f11") + 1 :][:2] == ["A 85 55", "C L"]


def test_pick_right_fails_when_the_floor_never_changes(tmp_path: Path) -> None:
    r, inp = _run_pick(tmp_path, drops=False)
    assert "still on floor 9" in r.failed["s"]
    assert inp.sent_lines.count("K f11") == 2


def test_blessings_done_goes_back_to_the_profile_died_on(tmp_path: Path) -> None:
    path = Path(__file__).parent.parent / "scripts" / "blessings_done.py"
    spec = importlib.util.spec_from_file_location("blessings_done", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    r = ScriptRunner(tmp_path)
    r.profiles_dir, r.died_on_file = tmp_path, tmp_path / "died_on.txt"
    (tmp_path / "Hunt.json").write_text("{}")
    switched: list[str] = []
    r.switch_profile = switched.append

    route = Route(name="Hunt")
    attach(r, cavebot=SimpleNamespace(route=route))
    r.profile_name = lambda: "Hunt"
    r.note_death()
    r.profile_name = lambda: "Blessings"  # a death on the tour keeps the hunt
    tour = Route(name="Tour", waypoints=[Waypoint(0, 0, 0, "script", "blessings_done")])
    attach(r, cavebot=SimpleNamespace(route=tour))
    r.note_death()

    missing: list[str] | None = ["Fire of the Suns"]

    def look(_bot: Bot) -> Generator[object, None, list[str] | None]:
        yield from ()
        return missing

    module.missing_blessings = look  # type: ignore[attr-defined]
    assert next(module.run(Bot(r))) == 60 and not switched  # one missing: it waits
    missing = []
    assert list(module.run(Bot(r))) == [module.SWITCH_SECONDS]
    assert switched == ["Hunt"] and not r.died_on_file.exists()
    hold = module.run(Bot(r))  # nothing noted now: it waits
    assert [next(hold), next(hold)] == [60, 60] and switched == ["Hunt"]


def test_blessing_potions_shops_until_there_are_80_of_both(tmp_path: Path) -> None:
    path = Path(__file__).parent.parent / "scripts" / "blessing_potions.py"
    spec = importlib.util.spec_from_file_location("blessing_potions", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    r = ScriptRunner(tmp_path)
    route = Route(name="Tour", waypoints=[Waypoint(0, 0, 0, "label", "BuyPotions")])
    attach(r, cavebot=SimpleNamespace(route=route))
    counts: dict[str, int | None] = {"health": 83, "mana": 79}
    r.potion_counts = lambda: counts

    def shops() -> bool:
        return any(isinstance(step, list) for step in module.run(Bot(r)))

    assert shops() and shops()  # two trips
    assert next(module.run(Bot(r))) == 60  # then it stays in town
    counts["mana"] = None
    assert shops()  # not read before the first trip: shop
    assert not shops()  # not read after it: go
    counts["mana"] = 80
    assert not shops() and not r.memory
