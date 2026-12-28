"""The reward run's button, its thread, its request file and its verified click."""
# doc: docs/prs/daily-rewards.md#button

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from moonlight.accounts import reward_request
from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.control.standby import StandbyServer
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.gui.loop_factory import verified_click
from moonlight.gui.rewards_runner import RewardsRunner
from moonlight.gui.rotation_tab import CLAIM_TEXT, claim_button_state
from moonlight.hardware.input import ABS_MAX, ClickSide, FakeInput


def test_the_button_only_works_while_the_bot_is_stopped() -> None:
    assert claim_button_state(ready=True, running=False) == (CLAIM_TEXT, True, "")
    text, on, note = claim_button_state(ready=False, running=False)
    assert not on and "Stop the bot first" in note
    text, on, note = claim_button_state(ready=False, running=True)
    assert not on and text.startswith("Claiming") and "F12" in note


class Pointer:
    """A backend whose cursor lands *short* px short on its first *misses* moves."""

    def __init__(self, misses: int, short: int = 12) -> None:
        self.misses, self.short = misses, short
        self.at: tuple[int, int] | None = None
        self.clicks: list[tuple[int, int] | None] = []

    def mouse_to(self, ax: int, ay: int) -> None:
        x, y = ax * 1680 // (ABS_MAX + 1), ay * 1050 // (ABS_MAX + 1)
        if self.misses:
            self.misses -= 1
            y += self.short
        self.at = (x, y)

    def click(self, side: ClickSide) -> None:
        assert side is ClickSide.LEFT
        self.clicks.append(self.at)


def test_a_click_waits_for_the_cursor_to_stand_on_its_spot() -> None:
    pointer = Pointer(misses=2)
    click = verified_click(pointer, lambda: pointer.at, (0, 0, 1680, 1050), sleep=lambda _s: None)
    click(1263, 778)
    assert pointer.clicks == [(1263, 778)]  # the two short moves were not clicked


def test_a_cursor_that_never_gets_there_clicks_nothing() -> None:
    pointer = Pointer(misses=99)
    click = verified_click(pointer, lambda: pointer.at, (0, 0, 1680, 1050), sleep=lambda _s: None)
    with pytest.raises(RuntimeError, match="not on 1263,778"):
        click(1263, 778)
    assert pointer.clicks == []


def test_a_request_is_taken_once(tmp_path: Path) -> None:
    path = tmp_path / "data" / "claim_rewards.request"
    assert not reward_request.take_request(path)
    reward_request.request_rewards(path)
    assert reward_request.take_request(path)
    assert not reward_request.take_request(path)


def _command(cmd: str) -> bytes:
    return json.dumps({"schema_version": 1, "id": "r", "cmd": cmd}).encode()


def test_the_control_socket_asks_for_a_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr("moonlight.control.server.request_rewards", lambda: asked.append("s"))
    monkeypatch.setattr("moonlight.control.standby.request_rewards", lambda: asked.append("b"))
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))
    endpoints = Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json")
    reply = json.loads(
        ControlServer(loop, endpoints, SafetyRules(backend)).handle(_command("claim_rewards"))
    )
    assert reply["ok"]
    standby = StandbyServer(endpoints, lambda: None)
    assert json.loads(standby.handle(_command("claim_rewards")))["ok"]
    assert asked == ["s", "b"]


def test_the_runner_runs_once_and_stops_on_request() -> None:
    started, may_end = threading.Event(), threading.Event()
    seen: list[bool] = []

    def work(stop: Callable[[], bool], log: Callable[[str], None]) -> None:
        started.set()
        may_end.wait(5)
        seen.append(stop())
        log("done")

    lines: list[str] = []
    runner = RewardsRunner(work)
    runner.start(lines.append)
    assert started.wait(5) and runner.running
    runner.start(lines.append)  # a second click while it runs does nothing
    runner.stop()
    may_end.set()
    runner.join(5)
    assert not runner.running and seen == [True] and lines == ["done"]


def test_a_crashing_run_is_reported() -> None:
    def work(_stop: Callable[[], bool], _log: Callable[[str], None]) -> None:
        raise OSError("no screen")

    lines: list[str] = []
    runner = RewardsRunner(work)
    runner.start(lines.append)
    runner.join(5)
    assert lines and "the run failed" in lines[0]
