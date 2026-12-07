from __future__ import annotations

import socket
from pathlib import Path

from moonlight.control.attach import attach
from moonlight.control.endpoints import Endpoints
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.state import WorldState
from moonlight.hardware.input import FakeInput


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def test_attach_serves_without_running_the_loop(tmp_path: Path) -> None:
    loop = GameLoop(WorldState(), FakeInput(), LoopConfig(enable_f12_monitor=False))
    endpoints = Endpoints(
        f"tcp://127.0.0.1:{free_port()}", f"tcp://127.0.0.1:{free_port()}", tmp_path / "s.json"
    )
    server = attach(
        loop, pc_silent_after=2.0, hp_critical_below=25.0, reload=None, endpoints=endpoints
    )
    server.start()
    try:
        assert loop.stopped
        assert len(server._threads) == 1
        with loop.state.lock():
            loop.state.screen_ok = True
            loop.state.hp_percent = 10.0
        assert server.rules.tripped() == ["hp_critical"]
    finally:
        server.close()
        server.close()
