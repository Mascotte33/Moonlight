"""After a death: Ok, the blessing route, then the route the character died on."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from moonlight.cavebot.route import Route
from moonlight.cavebot.route_plan import temple_city
from moonlight.core.death_recovery import BACK_FOR, GIVE_UP_AFTER, MAX_PER_DAY, DeathRecovery
from moonlight.hardware.input import FakeInput
from tests.test_loop import FakeClock, make_loop, make_state


def _route(folder: Path, name: str) -> None:
    raw = {"name": name, "waypoints": [{"x": 1, "y": 1, "z": 7, "action": "walk"}]}
    (folder / f"{name}.json").write_text(json.dumps(raw), encoding="utf-8")


class _Cavebot:
    def __init__(self, name: str) -> None:
        self.route = Route(name=name)
        self.ran: list[str] = []

    def switch_route(self, route: Route) -> None:
        self.route = route
        self.ran.append(route.name)

    def release_walk_key(self) -> None:
        pass


@pytest.fixture
def routes(tmp_path: Path) -> Path:
    for name in ("BlessingsFACC", "Hunt 8-28"):
        _route(tmp_path, name)
    return tmp_path


def _recovery(routes: Path, clock: FakeClock, cavebot: Any) -> DeathRecovery:
    return DeathRecovery("BlessingsFACC", routes, clock, lambda: cavebot)


def test_back_in_game_runs_the_blessing_route_then_the_hunt(routes: Path) -> None:
    clock, cavebot = FakeClock(), _Cavebot("Hunt 8-28")
    rec = _recovery(routes, clock, cavebot)
    assert rec.begin() is None and rec.active
    oks: list[int] = []
    assert rec.step(False, lambda: oks.append(1)) is None  # dead: Ok
    clock.advance(1.0)
    rec.step(False, lambda: oks.append(1))  # not again within 3 s
    assert oks == [1]
    rec.step(True, lambda: oks.append(1))
    clock.advance(BACK_FOR)
    assert rec.step(True, lambda: oks.append(1)) is None
    assert not rec.active and cavebot.ran == ["BlessingsFACC"]
    assert rec.back_to_hunt() and cavebot.ran == ["BlessingsFACC", "Hunt 8-28"]
    assert not rec.back_to_hunt()  # only once


def test_route_done_without_a_death_does_nothing(routes: Path) -> None:
    assert not _recovery(routes, FakeClock(), _Cavebot("BlessingsFACC")).back_to_hunt()


def test_a_death_on_the_blessing_route_keeps_the_hunt_to_go_back_to(routes: Path) -> None:
    clock, cavebot = FakeClock(), _Cavebot("Hunt 8-28")
    rec = _recovery(routes, clock, cavebot)
    rec.begin()
    rec.step(True, lambda: None)
    clock.advance(BACK_FOR)
    rec.step(True, lambda: None)  # now on BlessingsFACC
    assert rec.begin() is None
    assert rec.route_after == "Hunt 8-28"


def test_too_many_deaths_or_no_route_stop_the_bot(routes: Path) -> None:
    clock, cavebot = FakeClock(), _Cavebot("Hunt 8-28")
    rec = _recovery(routes, clock, cavebot)
    for _ in range(MAX_PER_DAY):
        assert rec.begin() is None
    assert rec.begin() == f"{MAX_PER_DAY} deaths in 24 h"
    clock.advance(24 * 3600)
    assert rec.begin() is None
    assert DeathRecovery("", routes, clock, lambda: cavebot).begin() == "no blessing route set"
    missing = DeathRecovery("Nope", routes, clock, lambda: cavebot)
    assert missing.begin() == "blessing route 'Nope' not loaded"


def test_not_back_in_two_minutes_gives_up(routes: Path) -> None:
    clock = FakeClock()
    rec = _recovery(routes, clock, _Cavebot("Hunt 8-28"))
    rec.begin()
    clock.advance(GIVE_UP_AFTER)
    assert rec.step(False, lambda: None) == "not back in game 120 s after the death"
    assert not rec.active


def test_the_loop_presses_ok_instead_of_stopping(routes: Path) -> None:
    ws = make_state(hp=50.0)
    inp = FakeInput()
    alerts: list[str] = []
    cavebot = _Cavebot("Hunt 8-28")
    gl, clock = make_loop(ws, inp, alert=alerts.append)
    gl.death_recovery = _recovery(routes, clock, cavebot)
    gl.tick()
    ws.hp_percent = 0.0
    for _ in range(6):  # 3 s empty: dead; then Ok (no button found: Enter)
        gl.tick()
        clock.advance(1.0)
    assert not gl.stop_requested and gl.death_recovery.active
    assert any(line.lower() == "k enter" for line in inp.sent_lines), inp.sent_lines
    ws.hp_percent = 100.0  # back at the temple
    for _ in range(3):
        gl.tick()
        clock.advance(1.0)
    assert cavebot.ran == ["BlessingsFACC"] and not gl.stop_requested
    assert alerts and "blessing route" in alerts[0]


def test_temples_are_found_on_their_floor_only() -> None:
    assert temple_city(32360, 31784, 7) == "Carlin"
    assert temple_city(32360, 31784, 8) is None
    assert temple_city(33213, 32454, 1) == "Darashia"
