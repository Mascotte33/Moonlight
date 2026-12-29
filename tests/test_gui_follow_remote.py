"""With ``--control`` the GUI follows remote commands: a resume unlocks Stop, a stop sticks."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from moonlight.gui import app as app_module
from moonlight.gui.app import GuiApp


def gui(
    *, stopped: bool, stop_commanded: bool = False, running: bool = True, standby: Any = None
) -> Any:
    calls: list[str] = []
    loop = SimpleNamespace(stopped=stopped, paused=False, kill_switch_active=False, died=False)
    server = SimpleNamespace(stop_commanded=stop_commanded)
    ctx = SimpleNamespace(
        controller=SimpleNamespace(loop=loop, server=server),
        bot_running=lambda: running,
        paused=False,
        state=SimpleNamespace(snapshot=lambda: None),
    )
    app: Any = SimpleNamespace(
        ctx=ctx,
        rewards=SimpleNamespace(running=False, stop=lambda: None),
        control=True,
        _held=True,
        _profile_request=None,
        _retry_at=0.0,
        _standby=standby,
        tabs={},
        calls=calls,
        root=SimpleNamespace(after=lambda *_a: None),
        log=SimpleNamespace(warn=lambda msg: calls.append(msg)),
        resume_bot=lambda: calls.append("resume"),
        pause_bot=lambda: calls.append("pause"),
        start_bot=lambda **_kw: calls.append("start"),
        _update_topbar=lambda: None,
        _update_bottombar=lambda: None,
        _layout_lost=lambda _loop: False,
        _recalibration_due=lambda _loop: False,
        _poll=lambda: None,
    )
    app._follow_remote = lambda: GuiApp._follow_remote(app)
    app._keep_running = lambda: GuiApp._keep_running(app)
    return app


def test_a_remote_resume_unlocks_stop_and_f12_then_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "f12_pressed", lambda: True)
    app = gui(stopped=False)
    GuiApp._poll(app)
    assert app._held is False
    assert app.calls == ["pause"]


def test_a_remote_pause_shows_as_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "f12_pressed", lambda: False)
    app = gui(stopped=True)
    app._held = False
    GuiApp._poll(app)
    assert app._held is True


def test_a_remote_stop_is_not_undone_by_a_rebuild(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "f12_pressed", lambda: False)
    app = gui(stopped=True, stop_commanded=True, running=False)
    app._held = False
    GuiApp._poll(app)
    assert "start" not in app.calls
    assert app._held is True


def test_without_a_remote_stop_a_dead_bot_is_rebuilt(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "f12_pressed", lambda: False)
    app = gui(stopped=True, running=False)
    GuiApp._poll(app)
    assert app.calls == ["start"]


def test_a_remote_stop_while_calibrating_stops_the_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(app_module, "f12_pressed", lambda: False)
    app = gui(stopped=True, running=False, standby=SimpleNamespace(stop_commanded=True))
    app.ctx.controller = None
    app._held = False
    GuiApp._poll(app)
    assert "start" not in app.calls
    assert app._held is True


def test_without_a_remote_stop_calibration_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(app_module, "f12_pressed", lambda: False)
    app = gui(stopped=True, running=False, standby=SimpleNamespace(stop_commanded=False))
    app.ctx.controller = None
    GuiApp._poll(app)
    assert app.calls == ["start"]


def test_the_gui_shows_pause_when_the_stuck_bot_paused_itself() -> None:
    app = gui(stopped=False)
    app.ctx.controller.loop.paused = True
    app.ctx.paused = False
    app._keep_running()
    assert app.ctx.paused
