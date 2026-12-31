"""A typed login or password never reaches the log (2026-12-30: bot.log held them)."""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any, cast

import pytest

from moonlight.core.safety import RateLimitedInput, RateLimiter
from moonlight.gui.loop_factory import _quiet
from moonlight.hardware.input import FakeInput
from moonlight.scripts.scripts import _secret_press


def _wire(capacity: float = 100.0) -> RateLimitedInput:
    return RateLimitedInput(FakeInput(), RateLimiter(rate=1.0, capacity=capacity))


def test_secret_script_typing_is_hidden_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    wire = _wire()
    runner = cast(Any, SimpleNamespace(input=wire, wait_typing_gap=lambda: None))
    _secret_press(runner, "shift+q")
    assert "shift+q" not in caplog.text
    assert "key (hidden)" in caplog.text
    wire.press_combo("f5")
    assert "key f5" in caplog.text


def test_login_on_start_typing_is_hidden_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    wire = _wire()
    _quiet(wire, True)
    wire.press_combo("shift+q")
    assert "shift+q" not in caplog.text


def test_a_dropped_secret_key_is_hidden_too(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    wire = _wire(capacity=1.0)
    _quiet(wire, True)
    wire.press_combo("shift+q")
    assert wire.dropped == 1
    assert "shift+q" not in caplog.text
