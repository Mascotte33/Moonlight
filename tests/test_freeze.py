"""A loop that stops ticking writes every thread's stack."""

from __future__ import annotations

import faulthandler
import signal
import time
from pathlib import Path

import pytest

from moonlight.core import freeze


def test_a_late_tick_writes_the_stacks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(freeze, "FREEZE_SECONDS", 0.2)
    path = tmp_path / "stacks.txt"
    freeze.enable(path)
    try:
        freeze.tick()
        time.sleep(0.5)
        assert "test_a_late_tick_writes_the_stacks" in path.read_text()
    finally:
        freeze.loop_ended()
        faulthandler.disable()
        faulthandler.unregister(signal.SIGUSR1)
        monkeypatch.setattr(freeze, "_file", None)


def test_without_enable_tick_does_nothing() -> None:
    freeze.tick()
    freeze.loop_ended()
