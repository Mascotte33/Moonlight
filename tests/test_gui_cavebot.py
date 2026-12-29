"""Cavebot tab route picker and waypoint table (T3.F1.K1)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from moonlight.cavebot.route import RouteFileLoader, Waypoint
from moonlight.cavebot.tab import (
    POINTER,
    apply_cavebot,
    delete_waypoint,
    drop_route,
    move_waypoint,
    picked_route,
    picked_waypoint,
    refill_now,
    route_names,
    skip_depo_break,
    waypoint_line,
    waypoint_table,
)
from moonlight.core.config import BotConfig, ConfigError


def _routes(tmp_path: Path) -> Path:
    d = tmp_path / "waypoints"
    d.mkdir()
    route = {
        "name": "rotworms",
        "waypoints": [{"x": 100, "y": 200, "z": 7}, {"x": 101, "y": 200, "z": 7, "action": "rope"}],
    }
    (d / "rotworms.json").write_text(json.dumps(route), encoding="utf-8")
    return d


def test_route_names(tmp_path: Path) -> None:
    assert route_names(_routes(tmp_path)) == ["rotworms"]


def test_picking_a_route_writes_cavebot_route(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    values: dict[str, object] = {"cavebot.route": "rotworms", "cavebot.rope_hotkey": "F7"}
    cfg = apply_cavebot(cfg, values)
    assert cfg.off["cavebot"].rope_hotkey == "F7"
    assert picked_route(cfg) == "rotworms"


def test_blank_hotkey_keeps_default(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    cfg = apply_cavebot(cfg, {"cavebot.route": "rotworms", "cavebot.shovel_hotkey": ""})
    assert cfg.off["cavebot"].shovel_hotkey == "F10"


def test_no_route_on_disk_changes_nothing(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    assert apply_cavebot(cfg, {"cavebot.route": "No routes"}) == cfg


def test_table_rows_come_from_the_file(tmp_path: Path) -> None:
    route = RouteFileLoader.load(_routes(tmp_path) / "rotworms.json")
    lines = waypoint_table(route).splitlines()
    assert lines[1].split() == ["1", "walk", "(100,", "200,", "7)"]
    assert lines[2].split() == ["2", "rope", "(101,", "200,", "7)"]
    assert waypoint_table(None) == "No waypoints loaded"


def test_current_waypoint_is_marked(tmp_path: Path) -> None:
    route = RouteFileLoader.load(_routes(tmp_path) / "rotworms.json")
    lines = waypoint_table(route, current=1).splitlines()
    assert lines[2].startswith(POINTER)
    assert not lines[1].startswith(POINTER)
    assert POINTER not in waypoint_table(route)


def test_waypoint_line() -> None:
    assert waypoint_line(1, 2) == "Waypoint 2 of 2"
    assert waypoint_line(None, 2) == "Not running"


def test_live_module_is_none_without_a_running_bot() -> None:
    from types import SimpleNamespace

    from moonlight.gui.state_bridge import GuiContext

    ctx = SimpleNamespace(controller=None, bot_running=lambda: False)
    assert GuiContext.live_module(ctx, "cavebot") is None  # type: ignore[arg-type]
    cavebot = SimpleNamespace(route="r")
    loop = SimpleNamespace(modules=SimpleNamespace(cavebot=cavebot))
    ctx = SimpleNamespace(controller=SimpleNamespace(loop=loop), bot_running=lambda: True)
    assert GuiContext.live_module(ctx, "cavebot") is cavebot  # type: ignore[arg-type]
    assert GuiContext.live_module(ctx, "extras") is None  # type: ignore[arg-type]


def test_start_waypoint_is_given_one_based(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    cfg = apply_cavebot(cfg, {"cavebot.route": "rotworms", "cavebot.start_index": "2"})
    assert cfg.off["cavebot"].start_index == 1


def test_loot_values_are_written(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    cfg = apply_cavebot(cfg, {"looting.wait_ms": "600", "looting.min_hp_to_loot": "50"})
    kept = cfg.off["looting"]
    assert (kept.wait_ms, kept.min_hp_to_loot) == (600, 50.0)
    with pytest.raises(ConfigError, match="outside 0..100"):
        apply_cavebot(cfg, {"looting.min_hp_to_loot": "301"})


def test_loot_tab_has_no_unused_max_items() -> None:
    from moonlight.cavebot.tab import LOOT_OPTIONS

    assert "looting.max_items_per_loot" not in [o.field for o in LOOT_OPTIONS]


def test_switch_on_with_picked_route(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    cfg = apply_cavebot(cfg, {"cavebot.route": "rotworms", "cavebot.enabled": True})
    assert cfg.cavebot is not None and picked_route(cfg) == "rotworms"


def test_switch_on_without_route_refused(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    with pytest.raises(ConfigError, match="cavebot.route"):
        apply_cavebot(cfg, {"cavebot.route": "Pick a route", "cavebot.enabled": True})


def test_every_waypoint_type_has_a_button() -> None:
    from moonlight.cavebot.route import ACTIONS
    from moonlight.cavebot.tab import KIND_SECTIONS

    buttons = tuple(a for _, rows in KIND_SECTIONS for row in rows for a in row)
    # stairs is recorded, step comes from the direction pad
    assert buttons == tuple(a for a in ACTIONS if a not in ("stairs", "step"))


def test_direction_pad_is_every_neighbour_and_the_middle() -> None:
    from moonlight.cavebot.tab import DIRECTIONS

    offsets = [(dx, dy) for _, dx, dy in DIRECTIONS]
    assert offsets == [(dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1)]
    assert dict((a, (dx, dy)) for a, dx, dy in DIRECTIONS)["↑"] == (0, -1)


def test_dropping_the_picked_route_moves_the_cavebot(tmp_path: Path) -> None:
    routes = _routes(tmp_path)
    orcs = (routes / "rotworms.json").read_text(encoding="utf-8").replace("rotworms", "orcs")
    (routes / "orcs.json").write_text(orcs, encoding="utf-8")
    cfg = replace(BotConfig.default(), routes_dir=routes)
    cfg = apply_cavebot(cfg, {"cavebot.route": "rotworms", "cavebot.enabled": True})
    assert drop_route(cfg, "orcs") == cfg
    moved = drop_route(cfg, "rotworms")
    assert moved.cavebot is not None and picked_route(moved) == "orcs"


def test_dropping_the_last_route_turns_the_cavebot_off(tmp_path: Path) -> None:
    cfg = replace(BotConfig.default(), routes_dir=_routes(tmp_path))
    cfg = apply_cavebot(cfg, {"cavebot.route": "rotworms", "cavebot.enabled": True})
    off = drop_route(cfg, "rotworms")
    assert off.cavebot is None and picked_route(off) == ""


def test_picked_waypoint_skips_the_header_and_blank_lines() -> None:
    assert picked_waypoint(1, 3) is None  # header
    assert picked_waypoint(2, 3) == 0
    assert picked_waypoint(4, 3) == 2
    assert picked_waypoint(5, 3) is None


def test_refill_now_flags_the_running_cavebot() -> None:
    from types import SimpleNamespace

    cavebot = SimpleNamespace(refill_now=False)
    assert refill_now(cavebot) == "Refill at the next check waypoint"
    assert cavebot.refill_now is True
    assert refill_now(None) == "Start the bot with Cavebot on first"


def test_refill_now_pressed_during_a_pause_reaches_the_cavebot() -> None:
    # 2026-12-29: F12, Refill now, F12: the press waited for the next restart.
    from types import SimpleNamespace

    from moonlight.cavebot.tab import CavebotTab
    from moonlight.gui.state_bridge import GuiContext

    cavebot = SimpleNamespace(refill_now=False)
    loop = SimpleNamespace(
        modules=SimpleNamespace(cavebot=None), all_modules=SimpleNamespace(cavebot=cavebot)
    )
    controller = SimpleNamespace(is_running=True, loop=loop)
    ctx = GuiContext(state=None, hardware=None, log=None, controller=controller)  # type: ignore[arg-type]
    shown: list[str] = []
    tab = SimpleNamespace(
        ctx=ctx, lbl_msg=SimpleNamespace(configure=lambda text: shown.append(text))
    )
    CavebotTab._refill_now(tab)  # type: ignore[arg-type]
    assert cavebot.refill_now and not ctx.refill_pending
    assert shown == ["Refill at the next check waypoint"]
    controller.is_running, cavebot.refill_now = False, False  # mid restart: the next start takes it
    CavebotTab._refill_now(tab)  # type: ignore[arg-type]
    assert ctx.refill_pending and not cavebot.refill_now


# doc: docs/prs/potion-count.md#waypoint-order
def test_move_waypoint_swaps_with_its_neighbour_and_stops_at_the_ends() -> None:
    a, b, c = Waypoint(1, 1, 7), Waypoint(2, 2, 7), Waypoint(3, 3, 7)
    wps = [a, b, c]
    assert move_waypoint(wps, 1, -1) == 0
    assert wps == [b, a, c]
    assert move_waypoint(wps, 0, -1) == 0  # already on top
    assert move_waypoint(wps, 2, 1) == 2  # already at the bottom
    assert move_waypoint(wps, 1, 1) == 2
    assert wps == [b, c, a]


# doc: docs/prs/echo-click.md#delete-waypoint
def test_delete_waypoint_selects_the_row_below_then_above_then_none() -> None:
    a, b, c = Waypoint(1, 1, 7), Waypoint(2, 2, 7), Waypoint(3, 3, 7)
    wps = [a, b, c]
    assert delete_waypoint(wps, 1) == 1 and wps == [a, c]  # c moved up into row 1
    assert delete_waypoint(wps, 1) == 0 and wps == [a]  # the last row: the one above
    assert delete_waypoint(wps, 0) is None and wps == []


def test_skip_depo_break_leaves_the_flag_the_break_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import moonlight.cavebot.tab as tab

    monkeypatch.setattr(tab, "DEFAULT_SCRIPTS_DIR", tmp_path)
    assert "skipped" in skip_depo_break()
    assert (tmp_path / "skip_depo_break").exists()


def test_the_saved_waypoint_is_the_pointer_while_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import moonlight.cavebot.cavebot as cavebot

    monkeypatch.setattr(cavebot, "ROUTE_PROGRESS_FILE", tmp_path / "progress.json")
    assert cavebot.saved_waypoint("r") is None
    cavebot._save_progress("r", 4)
    assert cavebot.saved_waypoint("r") == 4
