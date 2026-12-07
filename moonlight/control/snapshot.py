"""state.v1: one full snapshot of the bot."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from moonlight.core.loop import BotState

if TYPE_CHECKING:
    from moonlight.core.loop import GameLoop

_ACTIVITY = {BotState.ATTACK: "fighting", BotState.LOOT: "looting", BotState.MOVE: "walking"}


def _pct(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 1)


def build_snapshot(
    loop: GameLoop,
    *,
    seq: int,
    state: str,
    uptime_s: float,
    tripped: list[str],
    arduino_connected: bool | None,
    version: str,
) -> dict[str, Any]:
    """A state.v1 snapshot; vitals and position are null while the screen is not read."""
    world = loop.state.snapshot()
    seen = world.screen_ok
    pos = world.position
    safety: dict[str, Any] = {"tripped": tripped}
    if arduino_connected is not None:
        safety["arduino_connected"] = arduino_connected
    return {
        "schema_version": 1,
        "seq": seq,
        "ts": time.time(),
        "bot": {
            "state": state,
            "uptime_s": round(max(0.0, uptime_s), 3),
            "live_mode": arduino_connected is not None,
            "version": version,
        },
        "vitals": {
            "hp_pct": _pct(world.hp_percent) if seen else None,
            "mana_pct": _pct(world.mp_percent) if seen else None,
            "conditions": sorted(world.active_status_icons),
        },
        "position": (
            {"x": pos.x, "y": pos.y, "z": pos.z} if seen and (pos.x, pos.y) != (0, 0) else None
        ),
        "activity": {"kind": _ACTIVITY.get(loop.current_state, "idle")},
        "safety": safety,
    }
