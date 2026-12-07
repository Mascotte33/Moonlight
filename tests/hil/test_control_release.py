"""Every remote pause, stop and estop and every safety trip releases all inputs (``X``)."""

from __future__ import annotations

import json
import socket
import sys
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from mock_serial import MockBus, MockSerial

from moonlight.control.attach import attach
from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import DecisionModules, GameLoop, LoopConfig
from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.gui.state_bridge import BotController
from moonlight.hardware.input import ArduinoInput, ArduinoInputError


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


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
        rules = SafetyRules(
            self.loop.input,
            pc_silent_after=2.0,
            clock=self.clock,
            world=self.loop.state.snapshot,
            hp_critical_below=30.0,
        )
        self.server = ControlServer(self.loop, endpoints, rules)

    @property
    def serial(self) -> MockSerial:
        return self.bus.current

    def pressed(self) -> None:
        self.ard.hold_combo("shift")
        self.serial.lines_written.clear()

    def see(self, **fields: object) -> None:
        state = self.loop.state
        with state.lock():
            for name, value in {"client_focused": True, "screen_ok": True, **fields}.items():
                setattr(state, name, value)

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


def test_player_nearby_trip_releases_all_inputs_and_holds(rig: Rig) -> None:
    rig.server.step()
    rig.pressed()
    rig.see(players_on_screen=1)
    snap = rig.server.step()
    assert "X" in rig.serial.lines_written
    assert snap["safety"]["tripped"] == ["player_nearby"]
    assert snap["bot"]["state"] == "paused"
    assert rig.loop.stopped


def test_hp_critical_releases_all_inputs_and_keeps_only_heals(rig: Rig) -> None:
    rig.server.step()
    rig.pressed()
    rig.see(hp_percent=12.0)
    snap = rig.server.step()
    assert rig.serial.lines_written == ["X"]
    assert snap["safety"]["tripped"] == ["hp_critical"]
    assert snap["bot"]["state"] == "paused"
    assert not rig.loop.stopped
    world = rig.loop.state.snapshot()
    attack = rig.loop._send(world, lambda: rig.loop.input.press_combo("F5"))
    heal = rig.loop._send(world, lambda: rig.loop.input.press_combo("F1"), heal=True)
    assert (attack, heal) == (False, True)
    assert len(rig.serial.lines_written) == 2


def test_hp_critical_benches_moving_and_attacking_modules(rig: Rig) -> None:
    cavebot, targeting, hotkeys, healing = Mock(), Mock(), Mock(), Mock()
    healing.decide.return_value = []
    rig.loop.all_modules = DecisionModules(
        cavebot=cavebot, targeting=targeting, attack_hotkeys=hotkeys, healing=healing
    )
    rig.see(hp_percent=12.0)
    rig.server.step()
    running = rig.loop.modules
    assert (running.cavebot, running.targeting, running.attack_hotkeys) == (None, None, None)
    assert running.healing is healing
    rig.loop.tick()
    cavebot.release_walk_key.assert_called()
    cavebot.step.assert_not_called()
    healing.decide.assert_called()


def test_resume_waits_for_hp_and_then_attacks_again(rig: Rig) -> None:
    rig.see(hp_percent=12.0)
    rig.server.step()
    assert "hp_critical" in str(rig.send("resume")["error"])
    rig.see(hp_percent=60.0)
    rig.server.step()
    assert rig.send("resume")["ok"] is True
    assert not rig.loop.healing_only
    assert rig.server.step()["bot"]["state"] == "running"


def test_a_player_during_hp_critical_holds_everything(rig: Rig) -> None:
    rig.see(hp_percent=12.0)
    rig.server.step()
    rig.serial.lines_written.clear()
    rig.see(hp_percent=12.0, players_on_screen=1)
    rig.server.step()
    assert rig.serial.lines_written == ["X"]
    assert rig.loop.stopped


@pytest.mark.parametrize("how", ["stop", "kill"])
def test_gui_controller_starts_held_and_releases_on_every_exit(
    rig: Rig, tmp_path: Path, how: str
) -> None:
    endpoints = Endpoints(
        f"tcp://127.0.0.1:{free_port()}", f"tcp://127.0.0.1:{free_port()}", tmp_path / "g.json"
    )
    server = attach(
        rig.loop, pc_silent_after=None, hp_critical_below=30.0, reload=None, endpoints=endpoints
    )
    controller = BotController(rig.loop, join_timeout=5.0, server=server)
    rig.pressed()
    controller.start()
    try:
        assert rig.loop.stopped
        assert "X" in rig.serial.lines_written
        rig.pressed()
        getattr(controller, how)()
        assert "X" in rig.serial.lines_written
        assert server._closing.is_set()
    finally:
        controller.stop("test end")
