"""Every remote pause, stop and estop and every safety trip releases all inputs (``X``)."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from mock_serial import MockBus, MockSerial

from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.hardware.input import ArduinoInput, ArduinoInputError


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Rig:
    def __init__(self, bus: MockBus, ard: ArduinoInput, tmp_path: Path) -> None:
        self.bus = bus
        self.ard = ard
        self.clock = Clock()
        self.loop = GameLoop(WorldState(), ard, LoopConfig(enable_f12_monitor=False))
        endpoints = Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json")
        rules = SafetyRules(self.loop.input, pc_silent_after=2.0, clock=self.clock)
        self.server = ControlServer(self.loop, endpoints, rules)

    @property
    def serial(self) -> MockSerial:
        return self.bus.current

    def pressed(self) -> None:
        self.ard.hold_combo("shift")
        self.serial.lines_written.clear()

    def send(self, cmd: str) -> dict[str, object]:
        raw = json.dumps({"schema_version": 1, "id": f"t-{cmd}", "cmd": cmd}).encode()
        reply: dict[str, object] = json.loads(self.server.handle(raw))
        return reply


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Rig]:
    bus = MockBus()
    bus.install(monkeypatch)
    ard = bus.connect()
    try:
        yield Rig(bus, ard, tmp_path)
    finally:
        ard.close()


@pytest.mark.parametrize("cmd", ["pause", "stop", "estop"])
def test_remote_command_releases_all_inputs(rig: Rig, cmd: str) -> None:
    rig.pressed()
    assert rig.send(cmd)["ok"] is True
    assert "X" in rig.serial.lines_written
    assert rig.loop.stopped


def test_stop_and_estop_end_the_loop(rig: Rig) -> None:
    rig.send("stop")
    assert rig.loop.stop_requested
    rig.send("estop")
    assert rig.loop.kill_switch_active


def test_pc_silent_trip_releases_all_inputs(rig: Rig) -> None:
    rig.server.step()
    rig.pressed()
    rig.clock.now = 2.5
    snap = rig.server.step()
    assert "X" in rig.serial.lines_written
    assert snap["safety"]["tripped"] == ["pc_silent"]
    assert snap["bot"]["state"] == "paused"


def test_a_trip_releases_once_not_every_step(rig: Rig) -> None:
    rig.clock.now = 2.5
    rig.server.step()
    rig.pressed()
    rig.server.step()
    assert "X" not in rig.serial.lines_written


def test_arduino_disconnected_trip_holds_the_bot(rig: Rig) -> None:
    rig.server.step()
    rig.bus.plugged = False
    rig.serial.drop()
    with pytest.raises(ArduinoInputError):
        rig.ard.press_combo("F1")
    snap = rig.server.step()
    assert snap["safety"]["tripped"] == ["arduino_disconnected"]
    assert snap["safety"]["arduino_connected"] is False
    assert rig.loop.stopped


def test_resume_after_pause_runs_again(rig: Rig) -> None:
    rig.send("pause")
    assert rig.send("resume")["ok"] is True
    assert not rig.loop.stopped
    assert rig.server.step()["bot"]["state"] == "running"


def test_resume_is_refused_while_a_rule_is_tripped(rig: Rig) -> None:
    rig.send("pause")
    rig.bus.plugged = False
    rig.serial.drop()
    with pytest.raises(ArduinoInputError):
        rig.ard.press_combo("F1")
    reply = rig.send("resume")
    assert reply["ok"] is False
    assert "arduino_disconnected" in str(reply["error"])
    assert rig.loop.stopped


def test_resume_after_stop_is_refused(rig: Rig) -> None:
    rig.send("stop")
    reply = rig.send("resume")
    assert reply["ok"] is False
    assert rig.loop.stopped


def test_server_close_releases_all_inputs(rig: Rig) -> None:
    rig.pressed()
    rig.server.close()
    assert "X" in rig.serial.lines_written
    assert rig.loop.stop_requested


def test_hold_releases_all_inputs(rig: Rig) -> None:
    rig.pressed()
    rig.loop.hold("test")
    assert rig.serial.lines_written == ["X"]
    assert rig.loop.stopped


def test_a_crashed_control_thread_releases_and_stops(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(_snap: object) -> None:
        raise OSError("state dir removed")

    monkeypatch.setattr(rig.server, "_write_state_file", broken)
    rig.pressed()
    with pytest.raises(OSError):
        rig.server._serve(Mock(), Mock())
    assert "X" in rig.serial.lines_written
    assert rig.loop.stopped
    assert rig.loop.stop_requested


def test_no_input_after_hold_even_mid_tick(rig: Rig) -> None:
    snap = WorldState(client_focused=True, screen_ok=True)
    rig.loop.hold("remote pause")
    rig.serial.lines_written.clear()
    assert rig.loop._send(snap, lambda: rig.loop.input.press_combo("F1")) is False
    rig.loop.stopped = False
    rig.loop.kill()
    assert rig.loop._send(snap, lambda: rig.loop.input.press_combo("F1")) is False
    assert rig.serial.lines_written == []


@pytest.mark.skipif(sys.platform == "win32", reason="ipc endpoints are Unix sockets")
def test_a_new_process_starts_held_and_releases(rig: Rig, tmp_path: Path) -> None:
    run = tmp_path / "run"
    rig.server.endpoints = Endpoints(f"ipc://{run}/t", f"ipc://{run}/c", run / "state.json")
    rig.pressed()
    rig.server.start()
    try:
        assert rig.loop.stopped
        assert rig.serial.lines_written[0] == "X"
        assert rig.server.snapshot()["bot"]["state"] == "paused"
    finally:
        rig.server.close()
