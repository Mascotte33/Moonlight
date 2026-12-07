from __future__ import annotations

import socket
import sys
from pathlib import Path

import pytest

from moonlight.control.sd_notify import sd_notify


def test_without_systemd_nothing_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert sd_notify("READY=1") is False


@pytest.mark.skipif(sys.platform == "win32", reason="systemd notify sockets are Unix sockets")
def test_message_reaches_the_notify_socket(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = tmp_path / "notify"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as listener:
        listener.bind(str(path))
        monkeypatch.setenv("NOTIFY_SOCKET", str(path))
        assert sd_notify("WATCHDOG=1") is True
        assert listener.recv(64) == b"WATCHDOG=1"
