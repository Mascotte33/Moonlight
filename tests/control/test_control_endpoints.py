from __future__ import annotations

from pathlib import Path

import pytest

from moonlight.control.endpoints import Endpoints, check_endpoint, runtime_dir


@pytest.mark.parametrize(
    "endpoint",
    ["ipc:///run/user/1000/moonlight/command", "tcp://127.0.0.1:5555", "tcp://100.101.2.3:5555"],
)
def test_loopback_tailscale_and_ipc_are_allowed(endpoint: str) -> None:
    assert check_endpoint(endpoint) == endpoint


@pytest.mark.parametrize(
    "endpoint",
    [
        "tcp://0.0.0.0:5555",
        "tcp://*:5555",
        "tcp://192.168.1.5:5555",
        "tcp://100.128.0.1:5555",
        "tcp://localhost:5555",
        "tcp://127.0.0.1",
        "udp://127.0.0.1:5555",
    ],
)
def test_other_binds_are_refused(endpoint: str) -> None:
    with pytest.raises(ValueError):
        check_endpoint(endpoint)


def test_endpoints_refuse_a_public_bind(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Endpoints("tcp://0.0.0.0:1", "ipc://x", tmp_path / "s.json")


def test_defaults_follow_xdg_runtime_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    defaults = Endpoints.default()
    assert defaults.telemetry == "ipc:///run/user/1000/moonlight/telemetry"
    assert defaults.command == "ipc:///run/user/1000/moonlight/command"
    assert defaults.state_file == Path("/run/user/1000/moonlight/state.json")
    monkeypatch.delenv("XDG_RUNTIME_DIR")
    assert runtime_dir() == Path("/tmp/moonlight")
