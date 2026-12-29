"""Every remote pause, stop and estop and every safety trip releases all inputs (``X``)."""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest
from mock_serial import MockBus, MockSerial

from moonlight.control.attach import attach
from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import DecisionModules, GameLoop, LoopConfig
from moonlight.core.safety import RateLimitedInput, RateLimiter, SafetyRules
from moonlight.core.state import WorldState
from moonlight.gui.loop_factory import LoggedInput
from moonlight.gui.state_bridge import BotController
from moonlight.hardware.cursor_chase import CursorChaseInput
from moonlight.hardware.input import ArduinoInput, ArduinoInputError, ClickSide, InputBackend
from moonlight.healing.healing import HealingAction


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
        self.loop.live_mode = True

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
    assert rig.server.stop_commanded is (cmd != "pause")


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


def test_live_mode_and_disconnect_see_through_every_input_wrapper(rig: Rig) -> None:
    chased = CursorChaseInput(rig.ard, lambda: None, (0, 0, 800, 600))
    wrapped = RateLimitedInput(LoggedInput(chased, lambda _: None), RateLimiter(10.0, 10.0))
    rules = SafetyRules(wrapped)
    assert rules.arduino_connected is True
    rig.bus.plugged = False
    rig.serial.drop()
    with pytest.raises(ArduinoInputError):
        rig.ard.press_combo("F1")
    assert rules.arduino_connected is False
    assert rules.tripped() == ["arduino_disconnected"]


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


def test_a_resume_racing_a_new_trip_never_lifts_its_hold(rig: Rig) -> None:
    rig.server.step()
    rig.loop.hold("test")
    clean = rig.loop.state.snapshot()
    stepped = threading.Event()
    real = rig.server.rules._world
    assert real is not None

    def trip() -> None:
        rig.server.step()
        stepped.set()

    def world() -> WorldState:
        if not stepped.is_set() and rig.server.rules._world is world:
            rig.server.rules._world = real
            rig.see(players_on_screen=1)
            threading.Thread(target=trip, daemon=True).start()
            stepped.wait(1.0)
            return clean
        return real()

    rig.server.rules._world = world
    rig.pressed()
    rig.server.rules.resume(rig.loop)
    assert stepped.wait(5.0)
    assert rig.loop.stopped
    assert "X" in rig.serial.lines_written


def test_hp_critical_releases_all_inputs_and_keeps_only_heals(rig: Rig) -> None:
    rig.server.step()
    rig.pressed()
    rig.see(hp_percent=12.0)
    snap = rig.server.step()
    assert rig.serial.lines_written == ["X"]
    assert snap["safety"]["tripped"] == ["hp_critical"]
    assert snap["bot"]["state"] == "paused"
    assert snap["bot"]["live_mode"] is True
    assert not rig.loop.stopped
    world = rig.loop.state.snapshot()
    attack = rig.loop._send(world, lambda: rig.loop.input.press_combo("F5"))
    heal = rig.loop._send(world, lambda: rig.loop.input.press_combo("F1"), heal=True)
    assert (attack, heal) == (False, True)
    assert len(rig.serial.lines_written) == 2


@pytest.mark.parametrize("hold", ["hold_all_but_heals", "hold"])
def test_a_drag_in_flight_when_a_hold_comes_is_released(rig: Rig, hold: str) -> None:
    rig.see(hp_percent=80.0)
    world = rig.loop.state.snapshot()

    def drag() -> None:
        getattr(rig.loop, hold)("test")
        rig.loop.input.mouse_down(ClickSide.LEFT)

    rig.loop._send(world, drag)
    assert rig.serial.lines_written[-1] == "X"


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


def test_resume_at_critical_hp_heals_only_until_the_next_resume(rig: Rig) -> None:
    rig.see(hp_percent=12.0)
    rig.server.step()
    assert rig.send("resume")["ok"] is True
    assert (rig.loop.stopped, rig.loop.healing_only) == (False, True)
    rig.see(hp_percent=60.0)
    assert rig.server.step()["bot"]["state"] == "paused"
    assert rig.loop.healing_only
    assert rig.send("resume")["ok"] is True
    assert not rig.loop.healing_only
    assert rig.server.step()["bot"]["state"] == "running"


def test_a_restart_at_critical_hp_starts_held_then_resumes_to_heals_only(
    rig: Rig, tmp_path: Path
) -> None:
    run = tmp_path / "run"
    rig.server.endpoints = Endpoints(f"ipc://{run}/t", f"ipc://{run}/c", run / "state.json")
    rig.see(hp_percent=12.0)
    rig.server.start()
    try:
        deadline = time.monotonic() + 5.0
        while not rig.loop.healing_only and time.monotonic() < deadline:
            time.sleep(0.01)
        assert rig.loop.healing_only
        assert rig.loop.stopped
        world = rig.loop.state.snapshot()
        assert not rig.loop._send(world, lambda: rig.loop.input.press_combo("F1"), heal=True)
        assert rig.send("resume")["ok"] is True
        assert not rig.loop._send(world, lambda: rig.loop.input.press_combo("F1"), heal=True)
        rig.loop.live_mode = True
        heal = rig.loop._send(world, lambda: rig.loop.input.press_combo("F1"), heal=True)
        attack = rig.loop._send(world, lambda: rig.loop.input.press_combo("F5"))
        assert (heal, attack) == (True, False)
    finally:
        rig.server.close()


def test_resume_is_refused_while_hp_critical_has_company(rig: Rig) -> None:
    rig.see(hp_percent=12.0, players_on_screen=1)
    rig.server.step()
    reply = rig.send("resume")
    assert reply["ok"] is False
    assert reply["error"] == "safety rules tripped: player_nearby"
    assert rig.loop.stopped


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


PRESSES: list[Callable[[InputBackend], None]] = [
    lambda wire: wire.press_combo("F1"),
    lambda wire: wire.hold_combo("up"),
    lambda wire: wire.mouse_move(5, 5),
    lambda wire: wire.mouse_to(100, 100),
    lambda wire: wire.click(ClickSide.LEFT),
    lambda wire: wire.mouse_down(ClickSide.LEFT),
]


def sent(rig: Rig) -> list[str]:
    return [line for line in rig.serial.lines_written if line not in ("P", "X")]


def healing_module() -> Mock:
    healing = Mock()
    healing.decide.return_value = [HealingAction("spell", "F1", "low hp")]
    healing.send.side_effect = lambda action, wire: wire.press_combo(action.hotkey)
    return healing


def test_a_control_server_starts_the_loop_with_live_mode_off(rig: Rig) -> None:
    rig.loop.live_mode = True
    ControlServer(rig.loop, rig.server.endpoints, rig.server.rules)
    assert rig.loop.live_mode is False


def test_no_press_reaches_the_wire_before_or_after_a_remote_resume(rig: Rig) -> None:
    rig.loop.hold("started held")
    rig.serial.lines_written.clear()
    for _ in range(2):
        for press in PRESSES:
            rig.loop.input.limiter.reset()
            press(rig.loop.input)
        assert sent(rig) == []
        assert rig.send("resume")["ok"] is True
        assert rig.server.snapshot()["bot"]["live_mode"] is False
    rig.loop.live_mode = True
    for press in PRESSES:
        rig.loop.input.limiter.reset()
        press(rig.loop.input)
    assert len(sent(rig)) == len(PRESSES)


def test_a_remotely_resumed_bot_ticks_without_healing_until_live_mode(rig: Rig) -> None:
    rig.loop.all_modules = DecisionModules(healing=healing_module())
    rig.see(hp_percent=50.0)
    rig.loop.hold("started held")
    assert rig.send("resume")["ok"] is True
    rig.serial.lines_written.clear()
    for _ in range(8):
        rig.loop.tick()
    assert sent(rig) == []
    rig.loop.live_mode = True
    for _ in range(8):
        rig.loop.tick()
    assert sent(rig) != []


def test_death_recovery_waits_for_live_mode(rig: Rig) -> None:
    recovery = Mock(active=True)
    recovery.step.return_value = None
    rig.loop.death_recovery = recovery
    rig.send("pause")
    rig.send("resume")
    rig.loop.tick()
    recovery.step.assert_not_called()
    assert not rig.loop.stop_requested
    rig.loop.live_mode = True
    rig.loop.tick()
    recovery.step.assert_called_once()


@pytest.mark.parametrize("cmd", ["pause", "stop", "estop"])
def test_a_remote_command_turns_live_mode_off_and_releases(rig: Rig, cmd: str) -> None:
    rig.pressed()
    assert rig.send(cmd)["ok"] is True
    assert "X" in rig.serial.lines_written
    assert rig.server.snapshot()["bot"]["live_mode"] is False


def test_a_safety_trip_turns_live_mode_off_and_a_resume_leaves_it_off(rig: Rig) -> None:
    rig.server.step()
    rig.pressed()
    rig.see(players_on_screen=1)
    assert rig.server.step()["bot"]["live_mode"] is False
    assert "X" in rig.serial.lines_written
    rig.see(players_on_screen=0)
    rig.server.step()
    assert rig.send("resume")["ok"] is True
    assert rig.server.step()["bot"]["live_mode"] is False


def test_the_kill_switch_and_the_end_of_the_loop_turn_live_mode_off(rig: Rig) -> None:
    rig.loop.kill()
    assert rig.loop.live_mode is False
    rig.loop.live_mode = True
    rig.loop._shutdown()
    assert rig.loop.live_mode is False
