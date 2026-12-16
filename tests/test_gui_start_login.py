"""Only a Start the owner made without a hold types the account in."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from moonlight.gui import app as app_module
from moonlight.gui.app import GuiApp


@pytest.mark.parametrize(
    ("held", "control", "raise_client", "login"),
    [
        (True, True, False, False),
        (True, False, False, False),
        (False, True, False, False),
        (False, True, True, True),
        (False, False, False, True),
    ],
)
def test_only_an_unheld_start_logs_in(
    monkeypatch: pytest.MonkeyPatch, held: bool, control: bool, raise_client: bool, login: bool
) -> None:
    seen: list[bool] = []

    def build(**kw: Any) -> None:
        seen.append(kw["login"])
        raise RuntimeError("stop here")

    monkeypatch.setattr(app_module, "build_gui_loop", build)
    app: Any = SimpleNamespace(
        ctx=SimpleNamespace(bot_running=lambda: False),
        _held=held,
        control=control,
        hardware=None,
        state=None,
        _start_error="",
        _retry_at=0.0,
        _recalibrate=False,
        _standby=None,
    )
    GuiApp.start_bot(app, raise_client=raise_client)
    assert seen == [login]


def test_a_failed_timed_recalibration_starts_on_the_saved_calibration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Owner 2026-12-15: at 00:19 a timed recalibration did not find the Cap box
    (its number did not read) and the bot stood still all night."""
    seen: list[bool] = []

    def build(**kw: Any) -> None:
        seen.append(kw["recalibrate"])
        raise RuntimeError("Cap box not found: open it in Tibia")

    monkeypatch.setattr(app_module, "build_gui_loop", build)
    app: Any = SimpleNamespace(
        ctx=SimpleNamespace(bot_running=lambda: False),
        _held=False,
        control=True,
        hardware=None,
        state=None,
        _start_error="",
        _retry_at=0.0,
        _recalibrate=True,
    )
    app.start_bot = lambda **kw: GuiApp.start_bot(app, **kw)
    GuiApp.start_bot(app)
    assert seen == [True, False]  # the saved calibration is tried at once
    assert not app._recalibrate
