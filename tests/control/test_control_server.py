from __future__ import annotations

import json
import math
import socket
import sys
from pathlib import Path

import pytest
import zmq

from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.hardware.input import FakeInput


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def test_server_publishes_and_answers_over_zmq(tmp_path: Path) -> None:
    endpoints = Endpoints(
        f"tcp://127.0.0.1:{free_port()}",
        f"tcp://127.0.0.1:{free_port()}",
        tmp_path / "run" / "state.json",
    )
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))
    server = ControlServer(loop, endpoints, SafetyRules(backend), publish_every=0.05)
    server.start()
    ctx = zmq.Context()
    sub = ctx.socket(zmq.SUB)
    req = ctx.socket(zmq.REQ)
    try:
        sub.setsockopt(zmq.SUBSCRIBE, b"")
        sub.connect(endpoints.telemetry)
        req.connect(endpoints.command)
        assert sub.poll(5000)
        published = json.loads(sub.recv())
        assert published["schema_version"] == 1
        assert published["bot"]["live_mode"] is False
        req.send(json.dumps({"schema_version": 1, "id": "s1", "cmd": "get_snapshot"}).encode())
        assert req.poll(5000)
        reply = json.loads(req.recv())
        assert reply["ok"] is True
        assert reply["snapshot"]["bot"]["state"] == "paused"
        req.send(json.dumps({"schema_version": 1, "id": "s2", "cmd": "resume"}).encode())
        assert req.poll(5000)
        assert json.loads(req.recv())["ok"] is True
        req.send(json.dumps({"schema_version": 1, "id": "s3", "cmd": "get_snapshot"}).encode())
        assert req.poll(5000)
        resumed = json.loads(req.recv())["snapshot"]["bot"]
        assert (resumed["state"], resumed["live_mode"]) == ("running", False)
        req.send(b"{}")
        assert req.poll(5000)
        assert json.loads(req.recv())["ok"] is False
        state = json.loads(endpoints.state_file.read_text())
        assert state["schema_version"] == 1
    finally:
        sub.close(linger=0)
        req.close(linger=0)
        ctx.term()
        server.close()
    assert loop.ended.is_set()
    assert server.step()["bot"]["state"] == "stopped"


@pytest.mark.parametrize("seconds", [0.0, -1.0, math.nan, math.inf])
def test_the_dead_man_needs_a_finite_positive_delay(seconds: float) -> None:
    with pytest.raises(ValueError):
        SafetyRules(FakeInput(), seconds)


def test_no_watchdog_once_the_loop_has_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent: list[str] = []
    monkeypatch.setattr("moonlight.control.server.sd_notify", sent.append)
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))
    endpoints = Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json")
    server = ControlServer(loop, endpoints, SafetyRules(backend))
    server.step()
    assert sent == ["WATCHDOG=1"]
    loop.ended.set()
    server.step()
    assert sent == ["WATCHDOG=1"]


@pytest.mark.parametrize("cmd", ["stop", "estop"])
def test_watchdog_keeps_being_fed_after_a_commanded_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, cmd: str
) -> None:
    sent: list[str] = []
    monkeypatch.setattr("moonlight.control.server.sd_notify", sent.append)
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))
    endpoints = Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json")
    server = ControlServer(loop, endpoints, SafetyRules(backend))
    server.handle(json.dumps({"schema_version": 1, "id": "x", "cmd": cmd}).encode())
    loop.ended.set()
    server.step()
    server.step()
    assert sent == ["WATCHDOG=1", "WATCHDOG=1"]


@pytest.mark.skipif(sys.platform == "win32", reason="ipc endpoints are Unix sockets")
def test_a_second_bot_does_not_take_over_the_command_socket(tmp_path: Path) -> None:
    run = tmp_path / "run"
    endpoints = Endpoints(f"ipc://{run}/t", f"ipc://{run}/c", run / "state.json")
    first_backend, second_backend = FakeInput(), FakeInput()
    first = GameLoop(WorldState(), first_backend, LoopConfig(enable_f12_monitor=False))
    second = GameLoop(WorldState(), second_backend, LoopConfig(enable_f12_monitor=False))
    server = ControlServer(first, endpoints, SafetyRules(first_backend))
    server.start()
    try:
        with pytest.raises(RuntimeError, match="already answers"):
            ControlServer(second, endpoints, SafetyRules(second_backend)).start()
    finally:
        server.close()
