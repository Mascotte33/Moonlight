"""T40: the bot wiring (build_loop seam) and its headless integration smoke."""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from moonlight.calibration.calibrate import REGIONS, CalibrationProfile, Region
from moonlight.cavebot.route import Route, Waypoint
from moonlight.core import wiring
from moonlight.core.config import BotConfig, CavebotConfig, ConfigError
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.state import Position, WorldState
from moonlight.hardware.input import FakeInput
from moonlight.looting.looting import LootingConfig
from moonlight.refill.refill import RefillConfig
from moonlight.targeting.targeting import MonsterRow, TargetingConfig


def make_profile() -> CalibrationProfile:
    p = CalibrationProfile(landmark=(100, 100))
    # status_icons is optional now; the order keeps every box where it was.
    names = (*REGIONS[:5], "status_icons", *REGIONS[5:])
    for i, name in enumerate(names):
        p.set_region(name, Region(10 + 40 * i, 20, 30, 10))
    return p


def with_bar_borders(frame: np.ndarray) -> np.ndarray:
    """*frame* with the border rows the client draws under the HP and MP bars."""
    profile = make_profile()
    for name in ("hp_bar", "mp_bar"):
        x, y, w, h = profile.get_region(name).to_tuple
        frame[y + h, x : x + w] = 120
    return frame


def blank_screen() -> np.ndarray:
    """A black 800x600 screen showing only the bars' border rows."""
    return with_bar_borders(np.zeros((600, 800, 3), dtype=np.uint8))


def write_profile(d: Path, name: str = "default") -> None:
    d.mkdir(parents=True, exist_ok=True)
    make_profile().save(d / f"{name}.json")


def test_check_module_regions_reports_missing() -> None:
    """F-11: check_module_regions names the missing region(s) per enabled module."""
    profile = make_profile()
    del profile.regions["game_grid"]  # break cavebot only
    cfg = replace(
        BotConfig.default(),
        cavebot=CavebotConfig(Route("hunt", waypoints=[Waypoint(100, 100, 7)])),
    )
    report = wiring.check_module_regions(profile, cfg)
    assert report["cavebot"] == ["game_grid"]
    assert report["healing"] == []
    assert report["targeting"] == ["game_grid"]  # targeting scans it for creatures
    assert report["alarms"] == []
    # Only enabled modules appear in the report.
    assert set(report) == {"healing", "targeting", "cavebot", "alarms", "scripts", "extras"}


def test_check_module_regions_all_present() -> None:
    """F-11: a complete profile yields an empty (OK) report for every module."""
    profile = make_profile()
    cfg = replace(
        BotConfig.default(),
        cavebot=CavebotConfig(Route("hunt", waypoints=[Waypoint(100, 100, 7)])),
    )
    report = wiring.check_module_regions(profile, cfg)
    assert report["cavebot"] == []
    assert all(missing == [] for missing in report.values())


# -- headless smoke ---------------------------------------------------------------


def test_headless_smoke_all_modules(tmp_path: Path) -> None:
    """Real build_loop wiring: FakeInput + synthetic frames, a few ticks."""
    cfg = replace(
        BotConfig.default(),
        loop=LoopConfig(enable_f12_monitor=False),
        cavebot=CavebotConfig(Route("hunt", waypoints=[Waypoint(100, 100, 7)])),
        looting=LootingConfig(),
        refill=RefillConfig(cap_below=300),
        templates_dir=tmp_path / "templates",
        # F-09: enable the perception sources these modules require.
        monster_name_source=True,
        capacity_source=True,
    ).validate()
    rng = np.random.default_rng(0)
    frames = [
        with_bar_borders(rng.integers(0, 256, (600, 800, 3), dtype=np.uint8)) for _ in range(3)
    ]
    calls = iter(range(10**6))

    def frame_provider() -> np.ndarray:
        return frames[next(calls) % len(frames)]

    state = WorldState()
    inp = FakeInput()
    now = [0.0]

    def sleep(dt: float) -> None:
        now[0] += max(0.0, dt)

    loop = wiring.build_loop(
        cfg,
        make_profile(),
        inp,
        frame_provider=frame_provider,
        state=state,
        clock=lambda: now[0],
        sleep_fn=sleep,
    )
    for _ in range(5):
        loop.tick()
        now[0] += 0.05
    assert next(calls) == 5  # P1: exactly one capture per tick, shared by all
    assert loop.modules.cavebot is not None
    # F-20: every module that sends shares the loop's wire limiter.
    m = loop.modules
    assert m.cavebot is not None and m.looting is not None
    for backend in (m.cavebot._input, m.cavebot._clicker._input, m.looting._input):
        assert backend is loop.input
    snap = state.snapshot()
    assert snap.screen_ok and snap.last_update > 0  # perception wrote WorldState


def test_frame_cache_captures_once_per_refresh() -> None:
    calls: list[int] = []

    def provider() -> np.ndarray:
        calls.append(1)
        return np.full((2, 2, 3), len(calls), dtype=np.uint8)

    cache = wiring.FrameCache(provider)
    first = cache()  # nothing cached yet: captures
    assert cache() is first and len(calls) == 1
    fresh = cache.refresh()
    assert cache() is fresh and len(calls) == 2


def test_capture_regions_lists_tick_regions_or_falls_back_to_full() -> None:
    profile = make_profile()
    cfg = BotConfig.default()
    names = (
        "battle_list",
        "floor_indicator",
        "game_grid",  # targeting scans it for creatures
        "hp_bar",
        "minimap",
        "mp_bar",
        "status_icons",
    )
    assert wiring.capture_regions(profile, cfg) == [profile.get_region(n).to_tuple for n in names]
    walking = replace(cfg, cavebot=object(), walk_keys=True)  # type: ignore[arg-type]
    grid = profile.get_region("game_grid").to_tuple
    assert grid in (wiring.capture_regions(profile, walking) or [])
    del profile.regions["minimap"]
    assert wiring.capture_regions(profile, cfg) is None  # uncalibrated: full grab


# -- targeting clicks through the shared clicker -----------------------------


def test_targeting_gets_the_clicker_and_battle_list_region() -> None:
    cfg = BotConfig.default()
    assert cfg.targeting is not None  # targeting is on by default
    frame = blank_screen()
    loop = wiring.build_loop(
        cfg, make_profile(), FakeInput(), frame_provider=lambda: frame, state=WorldState()
    )
    targeting = loop.all_modules.targeting
    assert targeting is not None
    assert loop.all_modules.clicker is not None
    left, top, _, _ = make_profile().get_region("battle_list").to_tuple
    assert targeting.row_center(0) == (left + 23 + 66, top + 11 + 11)


# -- map matching wiring --------------------------------------------------------


def test_start_seeds_minimap_reader(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """make_perceive passes the last known position to MinimapReader."""
    from moonlight.core.state import Position

    captured: dict[str, object] = {}

    class _FakeMinimap:
        def __init__(self, profile: CalibrationProfile, **kwargs: object) -> None:
            captured.update(kwargs)

        def read_position(self, frame: np.ndarray) -> object:
            return None

    monkeypatch.setattr("moonlight.perception.minimap.MinimapReader", _FakeMinimap)
    frame = blank_screen()
    wiring.make_perceive(
        WorldState(), make_profile(), lambda: frame, start=Position(100, 200, 7), map_dir=tmp_path
    )
    assert captured["initial_position"] == Position(100, 200, 7)


def test_lost_minimap_clears_state_position(monkeypatch: pytest.MonkeyPatch) -> None:
    """F-17: a lost tracker publishes "unknown" (0,0,0), not a stale position."""
    from moonlight.core.state import Position

    class _LostMinimap:
        lost = True

        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def read_position(self, frame: np.ndarray) -> object:
            return None

    monkeypatch.setattr("moonlight.perception.minimap.MinimapReader", _LostMinimap)
    state = WorldState()
    state.position = Position(100, 200, 7)
    frame = blank_screen()
    wiring.make_perceive(state, make_profile(), lambda: frame)()
    assert state.screen_ok
    assert state.position == Position(0, 0, 0)


def test_a_covered_hp_bar_is_no_popup_while_another_window_is_in_front() -> None:
    """Owner 2026-12-14: the bot's own window over the HP bar read as a popup, and
    its Esc (every 2 s) closed the GUI's route list."""
    profile = make_profile()
    x, y, w, h = profile.get_region("hp_bar").to_tuple
    frame = blank_screen()
    frame[y : y + h, x + 10 : x + w] = (0, 181, 0)  # the left 10 px are covered
    for in_front in (True, False):
        state = WorldState()

        def foreground(f: bool = in_front) -> bool:
            return f

        wiring.make_perceive(state, profile, lambda: frame, client_is_foreground=foreground)()
        assert state.popup_open is in_front


def test_the_health_is_read_under_an_open_popup(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-29: "You are dead" kept the last health (14%), so no death was seen."""
    monkeypatch.setattr(
        "moonlight.perception.popup.PopupFinder.find", lambda _self, _frame: (50, 60)
    )
    state = WorldState()
    perceive = wiring.make_perceive(state, make_profile(), blank_screen)  # an empty bar
    deadline = time.monotonic() + 5.0
    while state.popup_button is None and time.monotonic() < deadline:
        state.hp_percent = 14.0
        perceive()
    assert state.popup_button == (50, 60) and not state.screen_ok
    assert state.hp_percent == 0.0


def test_perceive_fails_closed_on_a_covered_hp_bar(caplog: pytest.LogCaptureFixture) -> None:
    """A window over the HP bar pauses the bot instead of healing on a made-up HP."""
    profile = make_profile()
    x, y, w, h = profile.get_region("hp_bar").to_tuple
    frame = blank_screen()
    frame[y : y + h, x + 10 : x + w] = (0, 181, 0)  # the left 10 px are covered
    state = WorldState()
    perceive = wiring.make_perceive(state, profile, lambda: frame)
    perceive()
    perceive()
    assert not state.screen_ok
    assert [r.getMessage() for r in caplog.records if "perception failed" in r.getMessage()] == [
        "perception failed: HP bar covered: fill at columns 10..29 of 30"
        " does not start at the left edge"
    ]


def test_tick_grabber_folds_the_cursor_read_into_one_grab_per_tick() -> None:
    """P2 + P5: a clicking tick still makes ONE screen grab (regions + cursor ROI)."""
    from moonlight.hardware.clicker import ClickController
    from moonlight.perception.cursor import CursorReader

    fake = FakeInput(cursor=(80, 80))
    tpl = np.zeros((11, 11), dtype=np.uint8)
    tpl[:, 5] = tpl[5, :] = 255
    tpl[1, 1], tpl[9, 9] = 250, 200
    grabs: list[list[tuple[int, int, int, int]] | None] = []

    class Capture:
        def get_frame(self, regions: list[tuple[int, int, int, int]] | None) -> np.ndarray:
            grabs.append(regions)
            frame = np.full((200, 320, 3), 40, dtype=np.uint8)
            x, y = fake.cursor_position
            frame[y - 5 : y + 6, x - 5 : x + 6] = tpl[:, :, None]
            return frame

    now = [0.0]
    sleeps: list[float] = []
    tick_regions = [(0, 0, 10, 10)]
    grabber = wiring.TickGrabber(
        Capture(),  # type: ignore[arg-type]
        tick_regions,
        20.0,
        clock=lambda: now[0],
        sleep_fn=sleeps.append,
    )
    reader = CursorReader(cursor_region=(0, 0, 320, 200), cursor_templates=[tpl])
    clicker = ClickController(
        fake,
        reader,
        lambda: pytest.fail("full frame used"),
        roi_provider=grabber.roi,
        clock=lambda: now[0],
        sleep_fn=lambda s: None,
    )
    grabber.attach(clicker)
    clicker.request((150, 90))
    result = None
    for _ in range(10):
        n = len(grabs)
        grabber.frame()
        if result is None:
            result = clicker.step()
        assert len(grabs) == n + 1  # never a second grab in a tick
        now[0] += 0.05
    assert result is True and fake.sent_lines[-1] == "C L"
    assert grabs[0] == [*tick_regions, (0, 0, 320, 200)]  # first read: full region
    assert grabs[1] == [*tick_regions, (150 - 48, 90 - 48, 96, 96)]  # then the ROI
    assert grabs[-1] == tick_regions  # idle: no cursor read
    assert sleeps == []  # a tick gap (50 ms) already covers the 20 ms settle
    # A grab sooner than settle after the move waits out the remainder.
    clicker.request((10, 10))
    grabber.frame()
    clicker.step()  # moves
    now[0] += 0.005
    grabber.frame()
    assert sleeps == [pytest.approx(0.015)]


def test_cavebot_starts_at_start_index() -> None:
    route = Route("hunt", waypoints=[Waypoint(100, 100, 7), Waypoint(101, 100, 7)])
    cfg = replace(
        BotConfig.default(),
        loop=LoopConfig(enable_f12_monitor=False),
        cavebot=CavebotConfig(route, start_index=1),
    ).validate()
    loop = wiring.build_loop(
        cfg, make_profile(), FakeInput(), frame_provider=lambda: blank_screen()
    )
    assert loop.modules.cavebot is not None
    assert loop.modules.cavebot.route.current == 1


@pytest.mark.parametrize("targeting_on", [True, False])
def test_stuck_targeting_attacks_every_monster_even_with_targeting_off(targeting_on: bool) -> None:
    route = Route("hunt", waypoints=[Waypoint(100, 100, 7)])
    rows = TargetingConfig(
        monsters=(MonsterRow("Rat", ignore=True, hotkey="F1"),),
        default_monster=MonsterRow(ignore=True),
    )
    cfg = replace(
        BotConfig.default(),
        loop=LoopConfig(enable_f12_monitor=False),
        cavebot=CavebotConfig(route),
        walk_keys=True,
        targeting=rows if targeting_on else None,
        off={} if targeting_on else {"targeting": rows},
    )
    loop = wiring.build_loop(
        cfg.validate(),
        make_profile(),
        FakeInput(),
        frame_provider=lambda: blank_screen(),
    )
    stuck = loop.modules.stuck_targeting
    assert stuck is not None and not stuck.config.default_monster.ignore
    assert stuck.config.monsters == (MonsterRow("Rat", hotkey="F1"),)  # never-attack blockers too
    assert loop.modules.attack_hotkeys is not None  # spells and area rules while stuck
    assert (loop.modules.targeting is not None) == targeting_on


def test_start_index_past_the_end_is_refused() -> None:
    route = Route("hunt", waypoints=[Waypoint(100, 100, 7)])
    cfg = replace(BotConfig.default(), cavebot=CavebotConfig(route, start_index=1))
    with pytest.raises(ConfigError, match="outside 1..1"):
        cfg.validate()


# -- live apply ----------------------------------------------------------------


def _live_loop(cfg: BotConfig, state: WorldState | None = None) -> GameLoop:
    frame = blank_screen()
    return wiring.build_loop(
        cfg, make_profile(), FakeInput(), frame_provider=lambda: frame, state=state
    )


def test_reconfigure_swaps_only_changed_modules() -> None:
    cfg = replace(BotConfig.default(), loop=LoopConfig(enable_f12_monitor=False))
    loop = _live_loop(cfg)
    old = loop.modules
    assert cfg.healing is not None and loop.reconfigure is not None
    new = replace(cfg, healing=replace(cfg.healing, spell_cooldown_ms=800))
    assert loop.reconfigure(new)
    assert loop.modules.healing is not old.healing
    assert loop.modules.targeting is old.targeting
    # Attacks leave the heal spell its mana: they take the new healing rules too.
    assert loop.modules.attack_hotkeys is not old.attack_hotkeys
    assert loop.modules.alarms is old.alarms


def test_attack_hotkeys_follow_the_targeting_section() -> None:
    cfg = replace(BotConfig.default(), loop=LoopConfig(enable_f12_monitor=False))
    loop = _live_loop(cfg)
    old = loop.modules
    assert cfg.targeting is not None and old.attack_hotkeys is not None
    assert loop.reconfigure is not None
    assert loop.reconfigure(replace(cfg, targeting=replace(cfg.targeting, attack_cooldown_ms=900)))
    assert loop.modules.attack_hotkeys is not old.attack_hotkeys
    assert loop.reconfigure(replace(cfg, targeting=None))
    assert loop.modules.attack_hotkeys is None


def test_reconfigure_refuses_what_needs_a_restart() -> None:
    cfg = replace(BotConfig.default(), loop=LoopConfig(enable_f12_monitor=False))
    loop = _live_loop(cfg)
    old = loop.modules
    assert loop.reconfigure is not None
    assert not loop.reconfigure(replace(cfg, loop=LoopConfig(tick_rate=5)))
    assert not loop.reconfigure(replace(cfg, serial_port="COM9"))
    assert loop.modules is old


def test_new_route_starts_at_its_nearest_waypoint() -> None:
    near = Route("b", waypoints=[Waypoint(100, 100, 7), Waypoint(200, 200, 7)])
    cfg = replace(
        BotConfig.default(),
        loop=LoopConfig(enable_f12_monitor=False),
        cavebot=CavebotConfig(Route("a", waypoints=[Waypoint(1, 1, 7)])),
    )
    state = WorldState()
    loop = _live_loop(cfg, state)
    with state.lock():
        state.position = Position(199, 201, 7)
    assert loop.reconfigure is not None and loop.reconfigure(
        replace(cfg, cavebot=CavebotConfig(near))
    )
    assert loop.modules.cavebot is not None
    assert loop.modules.cavebot.route.name == "b"
    assert loop.modules.cavebot.route.current == 1


def test_cavebot_on_or_off_keeps_the_bot_running() -> None:
    off = replace(BotConfig.default(), cavebot=None)
    on = replace(off, cavebot=CavebotConfig(Route("hunt", waypoints=[Waypoint(1, 1, 7)])))
    assert not wiring.needs_restart(off, on)
    assert not wiring.needs_restart(on, off)
    assert not wiring.needs_restart(off, replace(off, looting=LootingConfig()))
    assert not wiring.needs_restart(replace(off, looting=LootingConfig()), off)


def test_perceive_writes_active_status_icons(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Icons:
        def __init__(self, *args: object) -> None:
            pass

        def read_active_conditions(self, frame: np.ndarray) -> frozenset[str]:
            return frozenset({"poison"})

    monkeypatch.setattr("moonlight.perception.status_icons.StatusIconReader", _Icons)
    state = WorldState()
    frame = blank_screen()
    wiring.make_perceive(state, make_profile(), lambda: frame)()
    assert state.screen_ok
    assert state.snapshot().active_status_icons == {"poison"}


def test_perceive_reads_status_icons_every_few_ticks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Condition icons change slowly: read on the first tick, then every Nth one."""
    reads: list[int] = []

    class _Icons:
        def __init__(self, *args: object) -> None:
            pass

        def read_active_conditions(self, frame: np.ndarray) -> frozenset[str]:
            reads.append(1)
            return frozenset({"poison"} if len(reads) == 1 else set())

    monkeypatch.setattr("moonlight.perception.status_icons.StatusIconReader", _Icons)
    state = WorldState()
    frame = blank_screen()
    perceive = wiring.make_perceive(state, make_profile(), lambda: frame)
    for _ in range(wiring.SLOW_READ_EVERY_TICKS):
        perceive()
        assert state.snapshot().active_status_icons == {"poison"}
    assert len(reads) == 1
    perceive()
    assert len(reads) == 2
    assert state.snapshot().active_status_icons == frozenset()


def test_targeting_keeps_game_grid_in_the_capture_regions() -> None:
    """Targeting scans the game grid for creatures even without walk_keys."""
    profile = make_profile()
    grid = profile.get_region("game_grid").to_tuple
    on = BotConfig.default()
    assert on.targeting is not None
    assert grid in (wiring.capture_regions(profile, on) or [])
    off = replace(on, targeting=None)
    assert grid not in (wiring.capture_regions(profile, off) or [])


def test_perceive_writes_the_creature_slots() -> None:
    """With a creature grid, perceive scans the health bars into creature_slots."""
    frame = blank_screen()
    state = WorldState()
    wiring.make_perceive(state, make_profile(), lambda: frame, creature_grid=(0, 0, 150, 110))()
    assert state.screen_ok
    assert state.creature_slots == ()  # no health bar in a black frame


def test_sync_client_map_copies_new_tiles_once(tmp_path: Path) -> None:
    client, maps = tmp_path / "minimap", tmp_path / "tibia"
    client.mkdir()
    (client / "Minimap_Color_31744_30976_7.png").write_bytes(b"color")
    (client / "Minimap_WaypointCost_31744_30976_7.png").write_bytes(b"cost")
    (client / "minimapmarkers.bin").write_bytes(b"x")

    assert wiring.sync_client_map(client, maps) == 2
    assert (maps / "31744_30976_7.png").read_bytes() == b"color"
    assert (maps / "cost" / "31744_30976_7.png").read_bytes() == b"cost"
    assert wiring.sync_client_map(client, maps) == 0


def test_sync_client_map_without_a_client_copies_nothing(tmp_path: Path) -> None:
    assert wiring.sync_client_map(tmp_path / "missing", tmp_path / "tibia") == 0


# doc: docs/prs/profiles.md#resume-place
@pytest.mark.parametrize(("saved", "start_at"), [(None, 0), (2, 2), (1, 0)])
def test_a_restart_goes_on_from_the_last_waypoint_reached(saved: int | None, start_at: int) -> None:
    from moonlight.cavebot import cavebot as cavebot_module

    # 0: Hunt at the camp entrance; 2: the lap's check one tile from it; 1: far away.
    route = Route("lap", waypoints=[Waypoint(10, 10, 7), Waypoint(90, 90, 7), Waypoint(10, 11, 7)])
    if saved is not None:
        cavebot_module._save_progress("lap", saved)
    cfg = replace(
        BotConfig.default(), loop=LoopConfig(enable_f12_monitor=False), cavebot=CavebotConfig(route)
    )
    state = WorldState()
    loop = _live_loop(cfg, state)
    with state.lock():
        state.position = Position(10, 10, 7)
    assert loop.modules.cavebot is not None
    loop.modules.cavebot.start(nearest=True)
    assert loop.modules.cavebot.route.current == start_at


def test_a_restart_just_after_a_floor_change_goes_on_past_it() -> None:
    """2026-11-26: restarted just after a step 6->7, the nearest waypoint on
    floor 7 was a ladder of another leg, climbed for 18 minutes."""
    from moonlight.cavebot import cavebot as cavebot_module

    route = Route(
        "lap",
        waypoints=[
            Waypoint(99, 100, 7, "ladder"),  # another leg's ladder, one tile away
            Waypoint(100, 100, 6),
            Waypoint(100, 100, 6, "step"),  # saved: the step down
            Waypoint(101, 101, 7),  # the way on
        ],
    )
    cavebot_module._save_progress("lap", 2)
    cfg = replace(
        BotConfig.default(), loop=LoopConfig(enable_f12_monitor=False), cavebot=CavebotConfig(route)
    )
    state = WorldState()
    loop = _live_loop(cfg, state)
    with state.lock():
        state.position = Position(100, 101, 7)
    assert loop.modules.cavebot is not None
    loop.modules.cavebot.start(nearest=True)
    assert loop.modules.cavebot.route.current == 3


def test_the_start_position_hint_is_read_once(tmp_path: Path) -> None:
    from moonlight.core.wiring import read_position_hint

    hint = tmp_path / "position_hint.txt"
    hint.write_text("33493,32744,7\n", encoding="utf-8")
    assert read_position_hint(hint) == Position(33493, 32744, 7)
    assert not hint.exists() and read_position_hint(hint) is None


@pytest.mark.parametrize(
    ("in_front", "hidden", "read"),
    [(True, False, True), (False, False, False), (True, True, False)],
)
def test_the_bars_are_read_while_the_layout_does_not_fit(
    in_front: bool, hidden: bool, read: bool
) -> None:
    """2026-12-31 15:06: healing goes on in a layout pause, never blind or into another window."""
    profile = make_profile()
    frame = np.zeros((600, 800, 3), dtype=np.uint8) if hidden else blank_screen()
    x, y, _w, h = profile.get_region("hp_bar").to_tuple
    frame[y : y + h, x : x + 6] = (0, 181, 0)  # 6 of 30 px
    state = WorldState()
    fits = [False]
    perceive = wiring.make_perceive(
        state, profile, lambda: frame, lambda: fits[0], client_is_foreground=lambda: in_front
    )
    perceive()
    assert not state.screen_ok and not state.client_focused
    assert state.bars_ok is read
    assert state.hp_percent == (pytest.approx(20.0) if read else 0.0)


def test_the_moved_battle_list_is_read_in_a_layout_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner 2027-01-02: attacking goes on, so the list is looked for where it is now."""
    from moonlight.perception.battle import BattleReader

    boxes: list[object] = []

    def read(_self: object, _frame: np.ndarray, box: object = None) -> list[object]:
        boxes.append(box)
        return []

    monkeypatch.setattr(BattleReader, "read_battle_list", read)
    found: list[tuple[int, int, int, int] | None] = [(50, 60, 156, 90)]
    monkeypatch.setattr("moonlight.calibration.autofind.find_battle_list", lambda _shot: found[0])
    profile, frame, state = make_profile(), blank_screen(), WorldState()
    x, y, _w, h = profile.get_region("hp_bar").to_tuple
    frame[y : y + h, x : x + 6] = (0, 181, 0)
    state.creature_slots, state.chase_mode = ((1, 1),), "chase"
    wiring.make_perceive(state, profile, lambda: frame, lambda: False)()
    assert state.battle_ok and boxes == [(50, 60, 156, 90)]
    assert not state.creature_slots and state.chase_mode is None  # their place is not known
    found[0] = None
    wiring.make_perceive(state, profile, lambda: frame, lambda: False)()
    assert state.bars_ok and not state.battle_ok
