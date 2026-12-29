from __future__ import annotations

from typing import Any

import pytest

from moonlight.control.snapshot import build_snapshot
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.state import Position, WorldState
from moonlight.hardware.input import FakeInput


def snapshot(
    world: WorldState, arduino: bool | None = None, live_mode: bool = False
) -> dict[str, Any]:
    loop = GameLoop(world, FakeInput(), LoopConfig(enable_f12_monitor=False))
    loop.live_mode = live_mode
    return build_snapshot(
        loop,
        seq=3,
        state="running",
        uptime_s=1.23456,
        tripped=[],
        arduino_connected=arduino,
        version="0.1.0",
    )


def test_an_unread_screen_reports_no_vitals_and_no_position() -> None:
    snap = snapshot(WorldState())
    assert snap["vitals"] == {"hp_pct": None, "mana_pct": None, "conditions": []}
    assert snap["position"] is None
    assert snap["activity"] == {"kind": "idle"}
    assert snap["safety"] == {"tripped": []}
    assert snap["bot"] == {
        "state": "running",
        "uptime_s": 1.235,
        "live_mode": False,
        "version": "0.1.0",
    }
    assert set(snap) == {
        "schema_version",
        "seq",
        "ts",
        "bot",
        "vitals",
        "position",
        "activity",
        "safety",
    }


def test_a_read_screen_reports_vitals_and_position() -> None:
    world = WorldState(
        screen_ok=True,
        hp_percent=104.0,
        mp_percent=42.26,
        position=Position(32000, 31000, 7),
        active_status_icons=frozenset({"poison", "burn"}),
    )
    snap = snapshot(world, arduino=True, live_mode=True)
    assert snap["vitals"] == {"hp_pct": 100.0, "mana_pct": 42.3, "conditions": ["burn", "poison"]}
    assert snap["position"] == {"x": 32000, "y": 31000, "z": 7}
    assert snap["safety"] == {"tripped": [], "arduino_connected": True}
    assert snap["bot"]["live_mode"] is True


@pytest.mark.parametrize("arduino", [True, False, None])
@pytest.mark.parametrize("live_mode", [True, False])
def test_live_mode_is_the_loops_flag_whatever_the_arduino(
    arduino: bool | None, live_mode: bool
) -> None:
    snap = snapshot(WorldState(), arduino=arduino, live_mode=live_mode)
    assert snap["bot"]["live_mode"] is live_mode
