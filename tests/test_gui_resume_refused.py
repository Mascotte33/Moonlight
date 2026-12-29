"""The GUI Start button does not undo a safety trip while the rule still holds."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.gui.app import GuiApp
from moonlight.hardware.input import FakeInput


def rules(**world: object) -> SafetyRules:
    seen = WorldState(**{"screen_ok": True, "hp_percent": 80.0, **world})  # type: ignore[arg-type]
    return SafetyRules(FakeInput(), world=lambda: seen, hp_critical_below=30.0)


def controller(**world: object) -> SimpleNamespace:
    loop = SimpleNamespace(
        paused=False, stopped=True, healing_only=False, all_modules=SimpleNamespace(cavebot=None)
    )
    loop.live_mode = False
    loop.end_live_mode = lambda _reason: setattr(loop, "live_mode", False)
    return SimpleNamespace(loop=loop, server=SimpleNamespace(rules=rules(**world)))


def gui(ctrl: SimpleNamespace, calls: list[str], swap_to: SimpleNamespace | None = None) -> Any:
    ctx = SimpleNamespace(controller=ctrl, bot_running=lambda: True, paused=True)

    def apply_config() -> None:
        calls.append("apply")
        if swap_to is not None:
            ctx.controller = swap_to

    return SimpleNamespace(
        ctx=ctx,
        rewards=SimpleNamespace(running=False, stop=lambda: None),
        _held=True,
        apply_config=apply_config,
        start_bot=lambda **_kw: calls.append("start"),
        _update_topbar=lambda: calls.append("topbar"),
    )


def test_start_is_refused_while_a_rule_is_tripped() -> None:
    ctrl = controller(players_on_screen=1)
    calls: list[str] = []
    app = gui(ctrl, calls)
    GuiApp.resume_bot(app)
    assert calls == []
    assert ctrl.loop.stopped is True
    assert app._held is True


def test_start_at_critical_hp_heals_only() -> None:
    ctrl = controller(hp_percent=12.0)
    calls: list[str] = []
    app = gui(ctrl, calls)
    GuiApp.resume_bot(app)
    assert (ctrl.loop.stopped, ctrl.loop.healing_only) == (False, True)
    assert app._held is False


def test_start_that_restarts_the_bot_rechecks_the_rules_of_the_new_one() -> None:
    old, new = controller(), controller(players_on_screen=1)
    calls: list[str] = []
    app = gui(old, calls, swap_to=new)
    GuiApp.resume_bot(app)
    assert calls == ["apply"]
    assert new.loop.stopped is True
    assert new.loop.live_mode is False
    assert app._held is True
