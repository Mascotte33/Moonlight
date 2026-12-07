"""The GUI Start button does not undo a safety trip while the rule still holds."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from moonlight.gui.app import GuiApp


def test_start_is_refused_while_a_rule_is_tripped() -> None:
    loop = SimpleNamespace(paused=False, stopped=False, healing_only=True)
    rules = SimpleNamespace(tripped=lambda: ["hp_critical"])
    ctrl = SimpleNamespace(loop=loop, server=SimpleNamespace(rules=rules))
    ctx = SimpleNamespace(controller=ctrl, bot_running=lambda: True, paused=True)
    calls: list[str] = []
    app: Any = SimpleNamespace(
        ctx=ctx,
        _held=True,
        apply_config=lambda: calls.append("apply"),
        start_bot=lambda **_kw: calls.append("start"),
        _update_topbar=lambda: calls.append("topbar"),
    )
    GuiApp.resume_bot(app)
    assert calls == []
    assert loop.healing_only is True
    assert app._held is True
