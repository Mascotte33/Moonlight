"""Only Start in the bot window turns live mode on; Pause and Stop there turn it off."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from moonlight.control.attach import attach
from moonlight.control.endpoints import Endpoints
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.state import WorldState
from moonlight.gui import app as app_module
from moonlight.gui.app import GuiApp
from moonlight.hardware.input import FakeInput


class Window:
    def __init__(self, tmp_path: Path, *, control: bool = True) -> None:
        self.backend = FakeInput()
        world = WorldState(client_focused=True, screen_ok=True, hp_percent=80.0)
        self.loop = GameLoop(world, self.backend, LoopConfig(enable_f12_monitor=False))
        self.server = (
            attach(
                self.loop,
                pc_silent_after=None,
                hp_critical_below=None,
                reload=None,
                endpoints=Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json"),
            )
            if control
            else None
        )
        app: Any = SimpleNamespace(
            ctx=SimpleNamespace(
                controller=SimpleNamespace(loop=self.loop, server=self.server, state=None),
                bot_running=lambda: True,
                paused=False,
                state=world,
            ),
            rewards=SimpleNamespace(running=False, stop=lambda: None),
            _held=True,
            apply_config=lambda: None,
            _update_topbar=lambda: None,
        )
        self.app = app
        app._live_mode_off = lambda: GuiApp._live_mode_off(app)

    def remote(self, cmd: str) -> bool:
        assert self.server is not None
        raw = json.dumps({"schema_version": 1, "id": "t", "cmd": cmd}).encode()
        return bool(json.loads(self.server.handle(raw))["ok"])

    def press(self) -> bool:
        self.loop.input.limiter.reset()
        world = self.loop.state.snapshot()
        return self.loop._send(world, lambda: self.loop.input.press_combo("F1"), heal=True)


def test_start_turns_live_mode_on_and_input_flows(tmp_path: Path) -> None:
    window = Window(tmp_path)
    window.remote("pause")
    assert window.remote("resume")
    assert (window.loop.live_mode, window.press()) == (False, False)
    GuiApp.resume_bot(window.app)
    assert (window.loop.live_mode, window.press()) == (True, True)


def test_a_refused_start_leaves_live_mode_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = Window(tmp_path)
    assert window.server is not None
    window.remote("pause")
    monkeypatch.setattr(window.server.rules, "resume", lambda _loop: "tripped meanwhile")
    GuiApp.resume_bot(window.app)
    assert window.loop.live_mode is False


@pytest.mark.parametrize("button", [GuiApp.pause_bot, GuiApp.stop_bot])
def test_pause_and_stop_turn_live_mode_off_and_release(tmp_path: Path, button: Any) -> None:
    window = Window(tmp_path)
    GuiApp.resume_bot(window.app)
    window.loop.input.hold_combo("shift")
    window.backend.sent_lines.clear()
    button(window.app)
    assert window.backend.sent_lines == ["X"]
    assert (window.loop.live_mode, window.press()) == (False, False)
    window.remote("resume")
    assert (window.loop.live_mode, window.press()) == (False, False)
    GuiApp.resume_bot(window.app)
    assert (window.loop.live_mode, window.press()) == (True, True)


def test_a_reward_run_reports_live_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        Endpoints,
        "default",
        lambda: Endpoints("ipc://unused/t", "ipc://unused/c", tmp_path / "state.json"),
    )
    window = Window(tmp_path)
    app = window.app
    app.control, app.pc_silent_after, app.hp_critical_below = True, None, None
    server = GuiApp._control(app, window.loop)
    assert server is not None
    assert server.snapshot()["bot"]["live_mode"] is False
    app.rewards.running = True
    assert server.snapshot()["bot"]["live_mode"] is True
    assert (window.loop.live_mode, window.press()) == (False, False)
    app.rewards.running = False
    assert server.snapshot()["bot"]["live_mode"] is False


def test_without_a_control_server_pause_still_heals(tmp_path: Path) -> None:
    window = Window(tmp_path, control=False)
    assert window.press()
    GuiApp.pause_bot(window.app)
    assert (window.loop.live_mode, window.press()) == (True, True)
    GuiApp.stop_bot(window.app)
    assert not window.press()
    GuiApp.resume_bot(window.app)
    assert window.press()


class Button:
    def __init__(self) -> None:
        self.state = ""

    def cget(self, _key: str) -> str:
        return self.state

    def configure(self, *, state: str, **_colors: object) -> None:
        self.state = state


def test_start_is_clickable_after_a_remote_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = Window(tmp_path)
    app = window.app
    monkeypatch.setattr(app_module, "set_bar", lambda *_a: None)
    monkeypatch.setattr(app_module, "set_label", lambda *_a, **_kw: None)
    monkeypatch.setattr(app_module, "topbar_text", lambda *_a: ("", "", "IDLE"))
    monkeypatch.setattr(app_module, "STATE_COLORS", {"IDLE": ""})
    app.bar_hp = app.bar_mp = app.lbl_hp = app.lbl_mp = app.lbl_state = app.lbl_dot = None
    app.btn_start, app.btn_pause, app.btn_stop = Button(), Button(), Button()
    app._btn_colors = {b: ("", "") for b in (app.btn_start, app.btn_pause, app.btn_stop)}
    window.remote("resume")
    app._held = False
    GuiApp._update_topbar(app)
    assert app.btn_start.state == "normal"
    GuiApp.resume_bot(app)
    GuiApp._update_topbar(app)
    assert app.btn_start.state == "disabled"
