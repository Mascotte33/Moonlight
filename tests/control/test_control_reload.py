from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.hardware.input import FakeInput


def reload_reply(tmp_path: Path, reload: Callable[[], bool] | None) -> dict[str, object]:
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))
    endpoints = Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json")
    server = ControlServer(loop, endpoints, SafetyRules(backend), reload=reload)
    raw = json.dumps({"schema_version": 1, "id": "r1", "cmd": "reload_config"}).encode()
    reply: dict[str, object] = json.loads(server.handle(raw))
    return reply


def broken() -> bool:
    raise ValueError("bad route file")


@pytest.mark.parametrize(
    ("reload", "ok", "error"),
    [
        (None, False, "reload_config is not supported"),
        (lambda: True, True, None),
        (lambda: False, False, "the new config needs a restart"),
        (broken, False, "reload_config failed: bad route file"),
    ],
)
def test_reload_config_reports_what_happened(
    tmp_path: Path, reload: Callable[[], bool] | None, ok: bool, error: str | None
) -> None:
    reply = reload_reply(tmp_path, reload)
    assert reply["ok"] is ok
    assert reply.get("error") == error
