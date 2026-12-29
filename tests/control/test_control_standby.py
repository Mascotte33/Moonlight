from __future__ import annotations

import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import zmq

from moonlight.control.endpoints import Endpoints
from moonlight.control.standby import CALIBRATING, StandbyServer
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.state import WorldState
from moonlight.gui import app as app_module
from moonlight.gui.app import GuiApp
from moonlight.hardware.input import FakeInput

unix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="systemd notify sockets are Unix sockets"
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def tcp_endpoints(tmp_path: Path) -> Endpoints:
    return Endpoints(
        f"tcp://127.0.0.1:{free_port()}", f"tcp://127.0.0.1:{free_port()}", tmp_path / "state.json"
    )


def command(cmd: str, command_id: str = "t") -> bytes:
    return json.dumps({"schema_version": 1, "id": command_id, "cmd": cmd}).encode()


def ask(endpoint: str, cmd: str) -> dict[str, Any]:
    ctx = zmq.Context()
    req = ctx.socket(zmq.REQ)
    try:
        req.connect(endpoint)
        req.send(command(cmd))
        assert req.poll(5000)
        reply: dict[str, Any] = json.loads(req.recv())
        return reply
    finally:
        req.close(linger=0)
        ctx.term()


def notify_listener(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> socket.socket:
    path = tmp_path / "notify"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    listener.bind(str(path))
    listener.setblocking(False)
    monkeypatch.setenv("NOTIFY_SOCKET", str(path))
    return listener


def notified(listener: socket.socket) -> list[bytes]:
    messages = []
    while True:
        try:
            messages.append(listener.recv(64))
        except BlockingIOError:
            return messages


def test_pause_stop_and_estop_release_all_inputs(tmp_path: Path) -> None:
    released: list[str] = []
    standby = StandbyServer(tcp_endpoints(tmp_path), lambda: released.append("X"))
    for cmd in ("pause", "stop", "estop"):
        assert json.loads(standby.handle(command(cmd)))["ok"] is True
    assert released == ["X", "X", "X"]
    assert standby.stop_command == "estop"


def test_resume_and_reload_are_refused_while_calibrating(tmp_path: Path) -> None:
    released: list[str] = []
    standby = StandbyServer(tcp_endpoints(tmp_path), lambda: released.append("X"))
    for cmd in ("resume", "reload_config"):
        reply = json.loads(standby.handle(command(cmd)))
        assert reply["ok"] is False
        assert reply["error"] == CALIBRATING
    assert json.loads(standby.handle(command("heartbeat")))["ok"] is True
    assert standby.stop_command is None


def test_a_failed_release_is_reported(tmp_path: Path) -> None:
    def release() -> None:
        raise OSError("serial gone")

    standby = StandbyServer(tcp_endpoints(tmp_path), release)
    reply = json.loads(standby.handle(command("pause")))
    assert reply["ok"] is False
    assert "serial gone" in reply["error"]


def test_the_snapshot_says_starting_until_a_stop(tmp_path: Path) -> None:
    standby = StandbyServer(tcp_endpoints(tmp_path), lambda: None)
    reply = json.loads(standby.handle(command("get_snapshot")))
    snap = reply["snapshot"]
    assert snap["schema_version"] == 1
    assert snap["bot"]["state"] == "starting"
    assert snap["bot"]["live_mode"] is False
    assert snap["vitals"] == {"hp_pct": None, "mana_pct": None, "conditions": []}
    assert snap["position"] is None
    assert snap["safety"] == {"tripped": []}
    standby.handle(command("stop"))
    assert standby.snapshot()["bot"]["state"] == "stopped"


@unix_only
def test_ready_is_sent_once_the_command_socket_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listener = notify_listener(monkeypatch, tmp_path)
    endpoints = tcp_endpoints(tmp_path)
    standby = StandbyServer(endpoints, lambda: None, publish_every=0.05)
    try:
        assert b"READY=1" not in notified(listener)
        standby.start()
        assert b"READY=1" in notified(listener)
        assert ask(endpoints.command, "heartbeat")["ok"] is True
        assert json.loads(endpoints.state_file.read_text())["bot"]["state"] == "starting"
    finally:
        standby.close()
        listener.close()


def test_a_second_bot_on_the_same_socket_is_refused(tmp_path: Path) -> None:
    endpoints = tcp_endpoints(tmp_path)
    first = StandbyServer(endpoints, lambda: None)
    second = StandbyServer(endpoints, lambda: None)
    first.start()
    try:
        with pytest.raises(RuntimeError, match="already answers"):
            second.start()
    finally:
        first.close()


def gui_app(endpoints: Endpoints, released: list[str]) -> Any:
    ctx = SimpleNamespace(
        controller=None,
        bot_running=lambda: False,
        paused=False,
        state=WorldState(),
    )
    app: Any = SimpleNamespace(
        ctx=ctx,
        control=True,
        pc_silent_after=None,
        hp_critical_below=None,
        hardware=SimpleNamespace(release_all=lambda: released.append("X")),
        state=ctx.state,
        log=None,
        _held=True,
        _retry_at=0.0,
        _recalibrate=False,
        _start_error="",
        _standby=None,
        _update_topbar=lambda: None,
        _ask_profile=lambda _name: None,
    )
    app.rewards = SimpleNamespace(running=False)
    app._control = lambda loop: GuiApp._control(app, loop)
    return app


@unix_only
def test_the_gui_is_ready_before_calibration_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    listener = notify_listener(monkeypatch, tmp_path)
    endpoints = tcp_endpoints(tmp_path)
    monkeypatch.setattr(Endpoints, "default", classmethod(lambda cls: endpoints))
    seen: dict[str, Any] = {}

    def calibrate(**_kw: Any) -> GameLoop:
        seen["notified"] = notified(listener)
        seen["reply"] = ask(endpoints.command, "get_snapshot")
        raise RuntimeError("calibration: Tibia is not in front, waiting to search it")

    monkeypatch.setattr(app_module, "build_gui_loop", calibrate)
    released: list[str] = []
    app = gui_app(endpoints, released)
    app._standby = GuiApp._serve_standby(app)
    try:
        GuiApp.start_bot(app)
        assert b"READY=1" in seen["notified"]
        assert seen["reply"]["ok"] is True
        assert seen["reply"]["snapshot"]["bot"]["state"] == "starting"
        assert app._standby is not None
        assert released == []
    finally:
        app._standby.close()
        listener.close()


def test_a_stop_during_calibration_sticks_after_the_real_server_takes_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    endpoints = tcp_endpoints(tmp_path)
    monkeypatch.setattr(Endpoints, "default", classmethod(lambda cls: endpoints))
    monkeypatch.setattr(app_module, "picked_config", lambda: Path("default.json"))
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))

    def calibrate(**_kw: Any) -> GameLoop:
        assert ask(endpoints.command, "estop")["ok"] is True
        return loop

    monkeypatch.setattr(app_module, "build_gui_loop", calibrate)
    released: list[str] = []
    app = gui_app(endpoints, released)
    app._standby = GuiApp._serve_standby(app)
    try:
        GuiApp.start_bot(app)
        assert released == ["X"]
        assert app._standby is None
        server = app.ctx.controller.server
        assert server.stop_commanded is True
        assert loop.kill_switch_active
        assert ask(endpoints.command, "resume")["ok"] is False
    finally:
        app.ctx.controller.stop("test over")


def test_the_owners_start_clears_a_remote_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def calibrate(**_kw: Any) -> GameLoop:
        raise RuntimeError("calibration: Tibia is not in front, waiting to search it")

    monkeypatch.setattr(app_module, "build_gui_loop", calibrate)
    app = gui_app(tcp_endpoints(tmp_path), [])
    app._standby = StandbyServer(tcp_endpoints(tmp_path), lambda: None)
    app._standby.handle(command("stop"))
    GuiApp.start_bot(app)
    assert app._standby.stop_command == "stop"
    GuiApp.start_bot(app, raise_client=True)
    assert app._standby.stop_command is None
