from __future__ import annotations

import json
import socket
from pathlib import Path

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
        assert reply["snapshot"]["bot"]["state"] == "running"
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
