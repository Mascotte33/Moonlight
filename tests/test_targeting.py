"""Unit tests for moonlight.targeting.targeting (monster rows, target choice)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from moonlight.core.config import BotConfig, ConfigError
from moonlight.core.state import Monster, Position, WorldState
from moonlight.targeting.targeting import (
    MonsterRow,
    TargetingAction,
    TargetingConfig,
    TargetingDecision,
    _step_toward_creature,
    target_slot,
)


def state(monsters: list[Monster], selected: Monster | None = None) -> WorldState:
    s = WorldState.default()
    s.monsters = monsters
    s.selected_target = selected
    return s


def rows(*monster_rows: MonsterRow, default: MonsterRow | None = None) -> TargetingDecision:
    return TargetingDecision(
        TargetingConfig(monsters=monster_rows, default_monster=default or MonsterRow())
    )


def picked(targeting: TargetingDecision, s: WorldState) -> int | None:
    action = targeting.decide(s, 0.0)
    if action is None:
        return None
    assert action.kind == "select"
    return action.battle_list_row


def test_empty_battle_list_is_idle() -> None:
    assert picked(rows(), state([])) is None


def test_priority_wins_over_hp() -> None:
    monsters = [Monster("Rat", 10.0), Monster("Cyclops", 90.0, battle_list_row=1)]
    assert picked(rows(MonsterRow("cyclops", priority=3)), state(monsters)) == 1


def test_hp_wins_over_row() -> None:
    monsters = [Monster("Rat", 80.0, battle_list_row=0), Monster("Rat", 20.0, battle_list_row=1)]
    assert picked(rows(), state(monsters)) == 1


# doc: docs/prs/GUI_visual_changes.md#target-order
@pytest.mark.parametrize(
    ("target_order", "expected_row"), [("lowest hp", 1), ("highest hp", 2), ("battle list", 0)]
)
def test_target_order_picks_among_the_same_priority(target_order: str, expected_row: int) -> None:
    monsters = [
        Monster("Rat", 50.0, battle_list_row=0),
        Monster("Rat", 20.0, battle_list_row=1),
        Monster("Rat", 80.0, battle_list_row=2),
    ]
    targeting = TargetingDecision(TargetingConfig(target_order=target_order))
    assert picked(targeting, state(monsters)) == expected_row
    boss = TargetingConfig(monsters=(MonsterRow("cyclops", priority=3),), target_order=target_order)
    with_boss = [*monsters, Monster("Cyclops", 99.0, battle_list_row=3)]
    assert picked(TargetingDecision(boss), state(with_boss)) == 3  # priority still first


def test_unknown_target_order_is_refused() -> None:
    with pytest.raises(ValueError, match="target_order"):
        TargetingDecision(TargetingConfig(target_order="closest"))


def test_lowest_row_breaks_a_tie() -> None:
    monsters = [Monster("Rat", 50.0, battle_list_row=2), Monster("Rat", 50.0, battle_list_row=1)]
    assert picked(rows(), state(monsters)) == 1


def test_stuck_targeting_attacks_the_top_row_first() -> None:
    monsters = [Monster("Rat", 90.0), Monster("Cyclops", 10.0, battle_list_row=1)]
    stuck = TargetingDecision(
        TargetingConfig(monsters=(MonsterRow("cyclops", priority=3),)), attack_top_row_first=True
    )
    assert picked(stuck, state(monsters)) == 0  # the nearest, in the way


def test_stays_on_a_valid_target() -> None:
    weak = Monster("Rat", 10.0, battle_list_row=0)
    selected = Monster("Rat", 90.0, battle_list_row=1)
    assert picked(rows(), state([weak, selected], selected)) is None


def test_finishes_the_current_target_when_a_higher_priority_appears() -> None:
    selected = Monster("Rat", 10.0, battle_list_row=0)
    boss = Monster("Cyclops", 100.0, battle_list_row=1)
    targeting = rows(MonsterRow("Cyclops", priority=5))
    assert picked(targeting, state([selected, boss], selected)) is None
    assert picked(targeting, state([boss], None)) == 1


def test_leaves_a_selected_never_attack_monster() -> None:
    rat = Monster("Rat", 50.0, battle_list_row=0)
    wolf = Monster("Wolf", 50.0, battle_list_row=1)
    assert picked(rows(MonsterRow("rat", ignore=True)), state([rat, wolf], rat)) == 1


def test_selected_target_that_left_is_replaced() -> None:
    gone = Monster("Rat", 10.0, battle_list_row=3)
    assert picked(rows(), state([Monster("Wolf", 50.0)], gone)) == 0


def test_ignored_row_is_never_chosen() -> None:
    rat = Monster("RAT", 1.0, battle_list_row=0)
    targeting = rows(MonsterRow("rat", ignore=True))
    assert picked(targeting, state([rat])) is None
    assert picked(targeting, state([rat, Monster("Wolf", 99.0, battle_list_row=1)])) == 1
    assert picked(targeting, state([rat], rat)) is None  # never switched to, nothing else


def test_nameless_monster_uses_default_monster() -> None:
    nameless = Monster("", 50.0, battle_list_row=0)
    rat = Monster("Rat", 50.0, battle_list_row=1)
    assert picked(rows(MonsterRow("Rat", priority=2)), state([nameless, rat])) == 1
    assert picked(rows(default=MonsterRow(priority=3)), state([nameless, rat])) == 0
    assert picked(rows(default=MonsterRow(ignore=True)), state([nameless])) is None


def test_players_are_never_chosen() -> None:
    assert picked(rows(), state([Monster("Bob", 10.0, is_player=True)])) is None


def test_row_center_matches_the_reader_geometry() -> None:
    targeting = TargetingDecision(None, (100, 200, 170, 300), ui_scale=1.0)
    assert targeting.row_center(0) == (100 + 23 + 66, 200 + 11 + 11)
    assert targeting.row_center(3) == (189, 200 + 11 + 3 * 22 + 11)
    scaled = TargetingDecision(None, (0, 0, 340, 600), ui_scale=2.0)
    assert scaled.row_center(1) == (46 + 133, 22 + 44 + 22)


def test_row_center_without_a_region_raises() -> None:
    with pytest.raises(ValueError, match="battle_list"):
        TargetingDecision().row_center(0)


@pytest.mark.parametrize(
    "row",
    [
        MonsterRow("rat", priority=0),
        MonsterRow("rat", priority=6),
        MonsterRow("rat", movement="run"),
        MonsterRow("rat", hotkey="F 6"),
        MonsterRow(""),
    ],
)
def test_bad_rows_refused(row: MonsterRow) -> None:
    with pytest.raises(ValueError):
        TargetingConfig(monsters=(row,)).validate()


def test_duplicate_names_refused_ignoring_case() -> None:
    with pytest.raises(ValueError, match="duplicate"):
        TargetingConfig(monsters=(MonsterRow("Rat"), MonsterRow("rat"))).validate()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("mode", "all"),
        ("creatures", ["Rat"]),
        ("prefer_low_hp", True),
        ("max_monsters_to_engage", 4),
        ("player_protection", True),
    ],
)
def test_old_config_keys_raise(key: str, value: object) -> None:
    data = BotConfig.default().to_dict()
    data["modules"]["targeting"][key] = value
    with pytest.raises(ConfigError, match=key):
        BotConfig.from_dict(data)


def test_rows_load_from_json() -> None:
    data = BotConfig.default().to_dict()
    data["modules"]["targeting"]["monsters"] = [
        {"name": "cyclops", "priority": 3, "hotkey": "F6", "minimum_mana": 10},
        {"name": "rat", "ignore": True},
    ]
    cfg = BotConfig.from_dict(data)
    assert cfg.targeting is not None
    assert cfg.targeting.monsters[0] == MonsterRow("cyclops", 3, False, "F6", 10, "follow")
    assert cfg.targeting.monsters[1].ignore


# -- unreachable drop ----------------------------------------------------------


def stuck_state(slots: tuple[tuple[int, int], ...] = ((7, 2),), hp: float = 100.0) -> WorldState:
    wolf = Monster("Wolf", hp, name_hash="w", battle_list_row=0)
    rat = Monster("Rat", 100.0, name_hash="r", battle_list_row=1)
    s = state([wolf, rat], wolf)
    s.creature_slots = slots
    return s


def test_stuck_hp_steps_toward_the_nearest_far_creature() -> None:
    targeting = rows()
    s = stuck_state(((7, 4), (11, 5), (7, 2)))  # (7, 4) is adjacent; (7, 2) is nearest
    assert targeting.decide(s, 0.0) is None
    assert targeting.decide(s, 3.9) is None
    assert targeting.decide(s, 4.0) == TargetingAction(
        "step_closer", 0, (0, -1), "Wolf hp stuck at 100, step closer"
    )


def test_still_stuck_after_the_step_ignores_the_target_and_picks_the_next() -> None:
    targeting = rows()
    s = stuck_state()
    targeting.decide(s, 0.0)
    targeting.decide(s, 4.0)
    assert targeting.decide(s, 7.9) is None
    assert picked_at(targeting, s, 8.0) == 1
    assert targeting.is_unreachable(s.monsters[0])


def picked_at(targeting: TargetingDecision, s: WorldState, now: float) -> int | None:
    action = targeting.decide(s, now)
    return None if action is None else action.battle_list_row


def test_an_hp_change_resets_the_watch() -> None:
    targeting = rows()
    targeting.decide(stuck_state(), 0.0)
    targeting.decide(stuck_state(hp=90.0), 3.0)  # HP moved: watch restarts
    assert targeting.decide(stuck_state(hp=90.0), 4.0) is None
    action = targeting.decide(stuck_state(hp=90.0), 7.0)
    assert action is not None and action.kind == "step_closer"


def test_ignored_target_can_be_chosen_again_after_10_seconds() -> None:
    targeting = rows()
    s = stuck_state()
    s.selected_target = None  # the outline is gone: only the rat is chosen meanwhile
    targeting.decide(stuck_state(), 0.0)
    targeting.decide(stuck_state(), 4.0)
    targeting.decide(stuck_state(), 8.0)  # ignored until 18.0
    assert picked_at(targeting, s, 17.9) == 1
    assert picked_at(targeting, s, 18.0) == 0


def test_lone_stuck_target_asks_for_a_pause() -> None:
    targeting = rows()
    s = stuck_state()
    s.monsters = s.monsters[:1]  # the wolf only
    targeting.decide(s, 0.0)
    assert targeting.decide(s, 3.9) is None
    assert targeting.decide(s, 4.0) == TargetingAction(
        "pause", 0, reason="Wolf hp stuck at 100, nothing else to attack"
    )
    assert targeting.decide(s, 4.1) is None  # the watch starts over


@pytest.mark.parametrize(
    ("square", "hps"), [((6, 5), (17.0,)), (None, (19.0,))], ids=["red square", "same hp"]
)
def test_a_lone_target_next_to_the_player_is_fought_on(
    square: tuple[int, int] | None, hps: tuple[float, ...]
) -> None:
    """2026-12-31: a few misses on a bat at 17 % turned targeting off for 5 s."""
    targeting = rows()
    s = stuck_state(((6, 5),), hp=17.0)
    s.monsters = s.monsters[:1]
    s.target_square_slot, s.creature_hp_percents = square, hps
    targeting.decide(s, 0.0)
    assert all(targeting.decide(s, t) is None for t in (4.0, 8.0, 19.9))
    action = targeting.decide(s, 20.0)  # nothing hits it: give it up after all
    assert action is not None and action.kind == "pause"


def test_a_lone_far_target_with_another_creature_beside_still_pauses() -> None:
    targeting = rows()
    s = stuck_state(((6, 5), (10, 5)), hp=17.0)
    s.monsters = s.monsters[:1]
    s.creature_hp_percents = (100.0, 17.0)
    targeting.decide(s, 0.0)
    action = targeting.decide(s, 4.0)
    assert action is not None and action.kind == "pause"


def test_no_creature_slot_means_no_step() -> None:
    targeting = rows()
    for slots in ((), ((7, 4), (8, 5))):  # none, or only adjacent ones
        s = stuck_state(slots)
        targeting.decide(s, 0.0)
        assert targeting.decide(s, 4.0) is None


def test_a_bad_chase_hotkey_is_refused() -> None:
    with pytest.raises(ValueError, match="toggle_chase_hotkey"):
        TargetingDecision(TargetingConfig(toggle_chase_hotkey="not a key"))


def test_step_closer_never_lands_on_an_echo_raid() -> None:
    # doc: docs/prs/echo-raid.md#avoid
    assert _step_toward_creature(((9, 3),)) == (1, 0)
    assert _step_toward_creature(((9, 3),), ((8, 5),)) == (0, -1)  # the other way
    assert _step_toward_creature(((7, 2),), ((7, 4),)) is None  # no other way


# -- near-targeting: only monsters within N tiles, clicked on screen -----------


def near(
    slots: tuple[tuple[int, int], ...],
    hps: tuple[float, ...],
    target_order: str = "lowest hp",
) -> tuple[TargetingDecision, WorldState]:
    targeting = TargetingDecision(
        TargetingConfig(only_attack_within_range=True, target_order=target_order)
    )
    s = state([Monster("Troll", 100.0, name_hash="t", battle_list_row=0)])
    s.creature_slots, s.creature_hp_percents = slots, hps
    return targeting, s


def test_in_range_pick_is_the_lowest_screen_hp() -> None:
    targeting, s = near(((8, 5), (6, 4), (7, 2)), (90.0, 40.0, 70.0))
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "select_on_screen"
    assert action.creature_slot == (6, 4)


def test_battle_list_order_picks_the_nearest_in_range() -> None:
    targeting, s = near(((9, 7), (8, 5)), (10.0, 90.0), target_order="battle list")
    action = targeting.decide(s, 0.0)
    assert action is not None and action.creature_slot == (8, 5)


def test_creatures_beyond_range_are_never_picked() -> None:
    targeting, s = near(((11, 5), (7, 1)), (10.0, 10.0))
    assert targeting.decide(s, 0.0) is None
    assert not targeting.fight_in_range(s, 0.0)


def test_selected_target_is_kept_when_it_leaves_range() -> None:
    targeting, s = near(((12, 5),), (50.0,))
    s.selected_target = s.monsters[0]
    assert targeting.decide(s, 0.0) is None
    assert targeting.fight_in_range(s, 0.0)


def test_skipped_tile_is_left_alone_for_10_seconds() -> None:
    targeting, s = near(((8, 5),), (50.0,))
    action = targeting.decide(s, 0.0)
    assert action is not None
    targeting.skip_tile(action.creature_tile, 0.0, "nothing selected")
    assert targeting.decide(s, 9.0) is None
    assert not targeting.fight_in_range(s, 9.0)
    assert targeting.decide(s, 10.5) is not None


def test_a_skipped_creature_that_steps_stays_skipped() -> None:
    # owner 2026-11-28: an ignored tainted soul was clicked again after each step.
    targeting, s = near(((8, 5),), (50.0,))
    action = targeting.decide(s, 0.0)
    assert action is not None
    targeting.skip_tile(action.creature_tile, 0.0, "tainted soul is ignored")
    s.creature_slots = ((8, 6),)  # it stepped south
    assert targeting.decide(s, 1.0) is None
    s.creature_slots = ((8, 8),)  # two steps between looks
    assert targeting.decide(s, 2.0) is None


def test_fight_without_the_option_is_any_battle_list_monster() -> None:
    s = state([Monster("Troll", 100.0, name_hash="t", battle_list_row=0)])
    assert rows().fight_in_range(s, 0.0)


# doc: docs/prs/near-targeting.md#unreachable
def walled(
    slots: tuple[tuple[int, int], ...],
    wall: Callable[[int, int, int], bool],
    hps: tuple[float, ...] | None = None,
) -> tuple[TargetingDecision, WorldState]:
    """Near-targeting at world 100,100,7 (the player's slot) with *wall* tiles."""
    targeting = TargetingDecision(TargetingConfig(only_attack_within_range=True), wall=wall)
    s = state([Monster("Elf", 100.0, name_hash="e", battle_list_row=0)])
    s.position = Position(100, 100, 7)
    s.creature_slots = slots
    s.creature_hp_percents = hps or (50.0,) * len(slots)
    return targeting, s


def _x_wall(x: int, y: int, z: int) -> bool:
    return x == 102  # a wall column two tiles right of the player, top to bottom


def test_a_creature_behind_a_wall_is_never_picked() -> None:
    targeting, s = walled(((10, 5),), _x_wall)  # world 103,100: the far side
    assert targeting.decide(s, 0.0) is None
    assert not targeting.fight_in_range(s, 0.0)


def test_the_reachable_creature_is_picked_over_one_behind_a_wall() -> None:
    targeting, s = walled(((10, 5), (6, 5)), _x_wall, hps=(10.0, 90.0))
    action = targeting.decide(s, 0.0)
    assert action is not None and action.creature_slot == (6, 5)


def test_a_wall_with_a_gap_lets_the_bot_walk_round() -> None:
    targeting, s = walled(((10, 5),), lambda x, y, z: x == 102 and y != 96)
    action = targeting.decide(s, 0.0)
    assert action is not None and action.creature_slot == (10, 5)


def test_a_way_round_off_screen_does_not_count() -> None:
    # The gap is above the screen (rows reach y 95): no way on screen.
    targeting, s = walled(((10, 5),), lambda x, y, z: x == 102 and y > 94)
    assert targeting.decide(s, 0.0) is None


def test_other_creatures_block_the_way() -> None:
    # A creature at 9,5 walled in on every other side by creatures and walls.
    ring = ((8, 4), (8, 5), (8, 6), (9, 4), (9, 6), (10, 4), (10, 6))
    targeting, s = walled(((9, 5), *ring), lambda x, y, z: x == 103, hps=(5.0,) + (90.0,) * 7)
    action = targeting.decide(s, 0.0)
    assert action is not None and action.creature_slot != (9, 5)


def test_a_creature_next_to_the_player_is_always_reachable() -> None:
    boxed = ((6, 4), (6, 5), (6, 6), (7, 4), (7, 6), (8, 4), (8, 6))
    targeting, s = walled(((8, 5), *boxed), lambda x, y, z: True, hps=(5.0,) + (90.0,) * 7)
    action = targeting.decide(s, 0.0)
    assert action is not None and action.creature_slot == (8, 5)


def test_unknown_tiles_count_as_floor() -> None:
    targeting, s = walled(((10, 5),), _x_wall)
    s.position = Position(0, 0, 0)  # no position: no walls known
    assert targeting.decide(s, 0.0) is not None


def test_unreachable_creature_is_logged_once_per_tile(caplog: pytest.LogCaptureFixture) -> None:
    targeting, s = walled(((10, 5),), _x_wall)
    with caplog.at_level("INFO", logger="moonlight.targeting.targeting"):
        targeting.decide(s, 0.0)
        targeting.decide(s, 1.0)
    lines = [r.getMessage() for r in caplog.records if "no way" in r.getMessage()]
    assert lines == ["targeting: creature at 103,100,7: no way, skipped"]


# doc: docs/prs/attack-types.md#keep-distance
def keep_distance_state(target_slot: tuple[int, int]) -> WorldState:
    wolf = Monster("Wolf", hp_percent=60.0, battle_list_row=0)
    s = state([wolf], wolf)
    s.creature_slots = (target_slot,)
    s.creature_hp_percents = (60.0,)
    return s


def test_keep_distance_steps_away_from_a_close_target() -> None:
    targeting = rows(MonsterRow(name="Wolf", movement="keep distance"))
    action = targeting.decide(keep_distance_state((8, 5)), 0.0)  # right next to the player
    assert action is not None and action.kind == "step_away"
    assert action.step[0] == -1  # away from the target on the right
    assert targeting.decide(keep_distance_state((8, 5)), 0.2) is None  # one step per 0.4 s
    assert targeting.decide(keep_distance_state((8, 5)), 0.5) is not None
    assert targeting.decide(keep_distance_state((10, 5)), 1.0) is None  # 3 tiles: far enough


def test_keep_distance_keeps_its_path_for_the_view() -> None:
    targeting = rows(MonsterRow(name="Wolf", movement="keep distance"))
    action = targeting.decide(keep_distance_state((8, 5)), 0.0)
    path = targeting.keep_distance_path
    assert action is not None and path[0] == (7 + action.step[0], 5 + action.step[1])
    assert max(abs(path[-1][0] - 8), abs(path[-1][1] - 5)) >= 3  # goal 3 tiles from the wolf
    assert targeting.decide(keep_distance_state((8, 5)), 0.2) is None
    assert targeting.keep_distance_path == path  # kept between steps
    targeting.decide(keep_distance_state((10, 5)), 1.0)  # far enough: nothing to walk
    assert targeting.keep_distance_path == []


def test_keep_distance_walks_around_creatures_blocking_the_far_side() -> None:
    s = keep_distance_state((8, 5))
    s.creature_slots = ((8, 5), (6, 4), (6, 5), (6, 6))  # boxed in on the left
    s.creature_hp_percents = (60.0, 100.0, 100.0, 100.0)
    action = rows(MonsterRow(name="Wolf", movement="keep distance")).decide(s, 0.0)
    assert action is not None and action.step in ((0, -1), (0, 1))  # up or down, never onto one


def test_keep_distance_never_steps_into_a_wall() -> None:
    s = keep_distance_state((8, 5))
    s.position = Position(100, 100, 7)
    # Every tile left of the player (world x below 100) is a wall: flee up or down.
    targeting = TargetingDecision(
        TargetingConfig(monsters=(MonsterRow(name="Wolf", movement="keep distance"),)),
        walkable=lambda x, y, z: x >= 100,
    )
    action = targeting.decide(s, 0.0)
    assert action is not None and action.step[0] == 0


def test_keep_distance_with_no_safe_tile_runs_furthest_away() -> None:
    s = keep_distance_state((8, 5))
    s.creature_slots = tuple((x, y) for x in range(15) for y in range(11) if x >= 8)
    s.creature_hp_percents = (60.0,) * len(s.creature_slots)
    action = rows(MonsterRow(name="Wolf", movement="keep distance")).decide(s, 0.0)
    assert action is not None and action.step[0] == -1  # toward the free left edge


def test_follow_row_does_not_step_away() -> None:
    assert rows(MonsterRow(name="Wolf")).decide(keep_distance_state((8, 5)), 0.0) is None


def test_follow_row_walks_to_its_target_itself() -> None:
    # The client's chase walks around fire fields: the bot walks over them (owner 2026-12-02).
    targeting = rows(MonsterRow(name="Wolf"))
    action = targeting.decide(keep_distance_state((11, 5)), 0.0)
    assert action is not None and action.kind == "step_closer" and action.step == (1, 0)
    assert targeting.decide(keep_distance_state((11, 5)), 0.2) is None  # one step per 0.4 s
    assert targeting.decide(keep_distance_state((11, 5)), 0.5) is not None


def test_follow_row_presses_the_next_step_as_soon_as_the_last_one_is_taken() -> None:
    targeting = rows(MonsterRow(name="Wolf"))
    s = keep_distance_state((11, 5))
    s.position = Position(100, 100, 7)
    assert targeting.decide(s, 0.0) is not None
    s.position = Position(101, 100, 7)  # the step is taken, the screen still slides
    s.game_view_sliding = True
    action = targeting.decide(s, 0.1)
    assert action is not None and action.kind == "step_closer" and action.step == (1, 0)
    assert targeting.decide(s, 0.15) is None  # not taken yet: no second press


def test_follow_row_walks_around_a_wall_to_its_target() -> None:
    s = keep_distance_state((10, 5))
    s.position = Position(100, 100, 7)
    # A wall right of the player, open at the top row only: go up first.
    targeting = TargetingDecision(
        TargetingConfig(monsters=(MonsterRow(name="Wolf"),)),
        walkable=lambda x, y, z: x != 101 or y < 98,
    )
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "step_closer" and action.step[1] == -1


def test_a_stuck_target_is_left_for_a_monster_next_to_the_player() -> None:
    # 2026-11-21: an amazon at 8 % behind two others in a corridor; the bot stepped
    # into the wall and kept it 16 s while the two next to it hit.
    from moonlight.core.state import Monster
    from moonlight.targeting.targeting import (
        ADJACENT_STUCK_SECONDS,
        TargetingConfig,
        TargetingDecision,
    )

    far = Monster(name="amazon", hp_percent=8.0, battle_list_row=0, name_hash="a")
    near = Monster(name="amazon", hp_percent=100.0, battle_list_row=1, name_hash="a")
    state = WorldState(
        monsters=[far, near],
        selected_target=far,
        creature_slots=((7, 6), (8, 6), (7, 8)),
    )
    decision = TargetingDecision(TargetingConfig())
    decision.decide(state, 0.0)
    decision.decide(state, ADJACENT_STUCK_SECONDS + 0.1)
    assert decision.is_unreachable(far)
    action = decision.decide(state, ADJACENT_STUCK_SECONDS + 0.2)
    assert action is not None and action.battle_list_row == 1  # the one in reach


def test_row_click_point_lands_on_the_row_and_varies() -> None:
    targeting = TargetingDecision(None, (100, 200, 156, 300), ui_scale=1.0)
    cx, cy = targeting.row_center(2)
    points = {targeting.row_click_point(2) for _ in range(50)}
    assert len(points) > 10
    for x, y in points:
        assert 100 + 23 <= x < 100 + 156
        assert cy - 11 < y < cy + 11
    assert abs(cx - min(x for x, _ in points)) > 5


# Battle-list targeting (only_attack_within_range off) with the walk map
# (owner 2026-11-29: elf scouts behind fences were attacked from the battle list).


def _battle_list(
    slots: tuple[tuple[int, int], ...],
    hps: tuple[float, ...],
    selected: Monster | None = None,
) -> tuple[TargetingDecision, WorldState]:
    targeting = TargetingDecision(TargetingConfig(), wall=_x_wall)
    s = state(
        [Monster("Elf Scout", hp, name_hash=f"e{i}", battle_list_row=i) for i, hp in enumerate(hps)]
    )
    s.position = Position(100, 100, 7)
    s.creature_slots, s.creature_hp_percents = slots, hps
    s.selected_target = selected
    return targeting, s


def test_battle_list_selects_nothing_when_every_creature_is_behind_a_wall() -> None:
    targeting, s = _battle_list(((10, 5), (11, 4)), (100.0, 80.0))
    assert targeting.decide(s, 0.0) is None


def test_battle_list_still_selects_when_one_creature_has_a_way() -> None:
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 80.0))
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "select"


def test_a_selected_target_behind_a_wall_is_left_at_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 60.0), selected=scout)
    with caplog.at_level("INFO", logger="moonlight.targeting.targeting"):
        action = targeting.decide(s, 0.0)
    assert "has no way, leaving it" in caplog.text
    assert action is not None and action.battle_list_row == 1  # the one with a way


def test_a_selected_target_with_no_bar_at_its_hp_is_kept() -> None:
    # Its bar is not seen (off screen, or the bar scan missed it): no way to tell.
    scout = Monster("Elf Scout", 30.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5), (6, 5)), (30.0, 90.0), selected=scout)
    s.creature_hp_percents = (100.0, 90.0)
    action = targeting.decide(s, 0.0)
    assert action is None or action.kind != "select"
    assert not targeting.is_unreachable(scout)


def test_a_row_behind_a_wall_is_skipped_before_it_is_clicked() -> None:
    # Row 0 (at 30 %, picked first by HP) stands behind the wall, row 1 has a
    # way: row 1 is selected at once, row 0 never clicked (owner 2026-11-29).
    targeting, s = _battle_list(((10, 5), (6, 5)), (30.0, 100.0))
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "select" and action.battle_list_row == 1


def test_a_row_whose_hp_shows_on_one_reachable_creature_may_be_picked() -> None:
    # Two at 100 %: one behind the wall, one with a way. Either row may be it.
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 100.0))
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "select"


def test_monsters_behind_a_wall_do_not_hold_the_cavebot() -> None:
    # 2026-11-29: two elf scouts behind a fence kept the bot standing in a doorway.
    targeting, s = _battle_list(((10, 5), (11, 4)), (100.0, 100.0))
    assert not targeting.fight_in_range(s, 0.0)


def test_a_monster_with_a_way_holds_the_cavebot() -> None:
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 60.0))
    assert targeting.fight_in_range(s, 0.0)


def test_without_a_walk_map_every_monster_holds_the_cavebot() -> None:
    targeting, s = _battle_list(((10, 5),), (100.0,))
    targeting._wall = None
    assert targeting.fight_in_range(s, 0.0)


def test_a_left_target_with_nothing_else_is_deselected() -> None:
    # 2026-11-29: the client kept attacking an elf scout behind a fence and
    # the cavebot stood still while it was selected.
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5),), (100.0,), selected=scout)
    action = targeting.decide(s, 0.0)  # left: no way, dropped the same tick
    assert action is not None and action.kind == "deselect"
    assert targeting.decide(s, 0.5) is None  # one Esc a second
    action = targeting.decide(s, 1.2)
    assert action is not None and action.kind == "deselect"


def test_a_left_target_is_replaced_not_deselected_when_another_has_a_way() -> None:
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 60.0), selected=scout)
    targeting.decide(s, 0.0)
    action = targeting.decide(s, 0.1)
    assert action is not None and action.kind == "select" and action.battle_list_row == 1


def test_a_reachable_selected_target_is_never_deselected() -> None:
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((6, 5),), (100.0,), selected=scout)
    assert targeting.decide(s, 0.0) is None
    assert targeting.decide(s, 1.5) is None


def test_the_red_square_tells_which_same_hp_creature_is_the_target() -> None:
    # Two elf scouts at 100 %: one behind the wall, one with a way. The red
    # square sits on the walled one: it is left at once for the other row
    # (owner 2026-11-29). By HP alone it would have been kept.
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 100.0), selected=scout)
    s.target_square_slot = (10, 5)
    action = targeting.decide(s, 0.0)
    assert targeting.is_unreachable(scout)
    assert action is not None and action.kind == "select" and action.battle_list_row == 1


def test_a_red_square_on_a_creature_with_a_way_keeps_the_target() -> None:
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5), (6, 5)), (100.0, 100.0), selected=scout)
    s.target_square_slot = (6, 5)
    assert targeting.decide(s, 0.0) is None
    assert not targeting.is_unreachable(scout)


def test_target_slot_follows_the_red_square() -> None:
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    _, s = _battle_list(((10, 5), (6, 5)), (100.0, 100.0), selected=scout)
    assert target_slot(s) == (6, 5)  # nearest by HP alone
    s.target_square_slot = (10, 5)
    assert target_slot(s) == (10, 5)


# Faster chase (owner 2026-12-04: walking "clanky" with mobs).


def test_follow_row_turns_with_the_monster_after_each_step() -> None:
    targeting = rows(MonsterRow(name="Wolf"))
    s = keep_distance_state((11, 5))
    s.position = Position(100, 100, 7)
    assert targeting.decide(s, 0.0) is not None  # right, toward it
    s.position = Position(101, 100, 7)  # taken; the wolf ran up meanwhile
    s.creature_slots = ((7, 1),)
    action = targeting.decide(s, 0.05)
    assert action is not None and action.step[1] == -1  # at once, toward where it is now


def test_a_step_that_was_not_pressed_is_planned_again_at_once() -> None:
    # 2026-12-29: looting had the tick, and the step counted as under way for 0.4 s.
    targeting = rows(MonsterRow(name="Wolf"))
    assert targeting.decide(keep_distance_state((11, 5)), 0.0) is not None
    targeting.step_not_sent()
    action = targeting.decide(keep_distance_state((11, 5)), 0.05)
    assert action is not None and action.step == (1, 0)


def test_follow_row_walks_on_while_the_screen_slides_with_no_wait() -> None:
    targeting = rows(MonsterRow(name="Wolf"))
    s = keep_distance_state((11, 5))
    s.position = Position(100, 100, 7)
    targeting.decide(s, 0.0)
    s.position = Position(101, 100, 7)
    s.game_view_sliding = True
    s.creature_slots = ((10, 5),)  # it came one closer
    action = targeting.decide(s, 0.01)
    assert action is not None and action.step == (1, 0)


def test_follow_row_takes_no_step_back_on_a_sliding_frame() -> None:
    # While the screen slides a creature can show a tile off: not straight back.
    targeting = rows(MonsterRow(name="Wolf"))
    s = keep_distance_state((11, 5))
    s.position = Position(100, 100, 7)
    targeting.decide(s, 0.0)
    s.position = Position(101, 100, 7)
    s.game_view_sliding = True
    s.creature_slots = ((4, 5),)  # shows behind on the sliding frame
    action = targeting.decide(s, 0.01)
    assert action is not None and action.step == (1, 0)  # the old path goes on
    s.position = Position(102, 100, 7)
    s.game_view_sliding = False
    s.creature_slots = ((4, 5),)  # still behind on a still frame: turn back
    action = targeting.decide(s, 0.3)
    assert action is not None and action.step[0] == -1


def test_follow_row_plans_again_when_a_step_is_lost() -> None:
    targeting = rows(MonsterRow(name="Wolf"))
    s = keep_distance_state((11, 5))
    s.position = Position(100, 100, 7)
    assert targeting.decide(s, 0.0) is not None
    assert targeting.decide(s, 0.2) is None  # not taken yet
    assert targeting.decide(s, 0.6) is not None  # never taken: again


def test_a_target_with_no_way_is_left_only_3_s() -> None:
    scout = Monster("Elf Scout", 100.0, name_hash="e0", battle_list_row=0)
    targeting, s = _battle_list(((10, 5),), (100.0,), selected=scout)
    targeting.decide(s, 0.0)
    assert targeting.is_unreachable(scout)
    targeting.decide(s, 3.1)
    assert targeting.is_unreachable(scout)  # still no way: left again
    s.creature_slots = ((6, 5),)  # it stepped out to this side
    targeting.decide(s, 6.3)
    assert not targeting.is_unreachable(scout)


def test_a_selected_runner_is_chased_past_the_attack_range() -> None:
    targeting = TargetingDecision(
        TargetingConfig(
            monsters=(MonsterRow(name="Wolf"),), only_attack_within_range=True, attack_range_tiles=3
        )
    )
    s = keep_distance_state((13, 5))  # 6 tiles away
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "step_closer"


def _two_wolves() -> WorldState:
    s = keep_distance_state((9, 5))
    s.creature_slots = ((9, 5), (3, 5))  # same HP: two tiles right, four left
    s.creature_hp_percents = (60.0, 60.0)
    s.position = Position(100, 100, 7)
    return s


def test_follow_waits_for_the_red_square_when_two_creatures_share_the_hp() -> None:
    # Owner 2026-12-07: a step to the nearest wolf, then back to the selected one.
    targeting = rows(MonsterRow(name="Wolf"))
    s = _two_wolves()
    assert targeting.decide(s, 0.0) is None  # no guess yet
    s.target_square_slot = (3, 5)  # the selected one is on the left
    action = targeting.decide(s, 0.1)
    assert action is not None and action.step[0] == -1


def test_follow_guesses_the_nearest_when_the_red_square_never_shows() -> None:
    targeting = rows(MonsterRow(name="Wolf"))
    s = _two_wolves()
    assert targeting.decide(s, 0.0) is None
    action = targeting.decide(s, 0.6)
    assert action is not None and action.step == (1, 0)


def test_follow_keeps_its_target_when_the_red_square_drops_out() -> None:
    # Owner 2026-12-14: the square flickered off and the chase went to a nearer
    # creature at the same HP, then back to the target.
    targeting = rows(MonsterRow(name="Wolf"))
    s = _two_wolves()
    s.creature_slots = ((9, 5), (2, 5))  # two tiles right, five left
    s.target_square_slot = (2, 5)  # the selected one is on the left
    action = targeting.decide(s, 0.0)
    assert action is not None and action.step == (-1, 0)
    s.position = Position(99, 100, 7)  # the step is taken: both wolves shift right
    s.creature_slots = ((10, 5), (3, 5))
    s.target_square_slot = None  # the square drops out
    action = targeting.decide(s, 0.6)
    assert action is not None and action.step == (-1, 0)  # still the left one


def test_follow_walks_at_once_when_one_creature_shows_the_hp() -> None:
    targeting = rows(MonsterRow(name="Wolf"))
    s = _two_wolves()
    s.creature_hp_percents = (60.0, 100.0)
    action = targeting.decide(s, 0.0)
    assert action is not None and action.step == (1, 0)


def test_a_new_target_past_the_chase_steps_is_left_and_the_fought_one_followed() -> None:
    # 2026-12-30: a 10-step chase off the route ended among ten monsters.
    far = Monster("Wolf", 100.0, name_hash="w", battle_list_row=0)
    config = TargetingConfig(monsters=(MonsterRow(name="Wolf"),), chase_steps=4)
    targeting = TargetingDecision(config, wall=lambda _x, _y, _z: False)
    s = WorldState(monsters=[far], position=Position(100, 100, 7))
    s.creature_slots, s.creature_hp_percents = ((13, 5),), (100.0,)  # 6 tiles away: 5 steps
    assert targeting.decide(s, 0.0) is None
    assert not targeting.fight_in_range(s, 0.0)  # the route goes on
    s.creature_slots = ((12, 5),)  # 4 steps
    action = targeting.decide(s, 0.1)
    assert action is not None and action.kind == "select"
    s.selected_target, s.creature_slots = far, ((13, 5),)  # it runs
    targeting.decide(s, 0.2)
    assert targeting.fight_in_range(s, 0.2) and not targeting.is_unreachable(far)


def _runner(others: int, *, adjacent: bool = True) -> tuple[TargetingDecision, WorldState]:
    """A wolf at 40 % four tiles off is the target; *others* at full health beside it."""
    config = TargetingConfig(monsters=(MonsterRow(name="Wolf"),), chase_below_monsters=3)
    wolf = Monster("Wolf", 40.0, name_hash="w", battle_list_row=0)
    rest = [Monster("Wolf", 100.0 - i, name_hash="w", battle_list_row=i + 1) for i in range(others)]
    s = WorldState(monsters=[wolf, *rest], selected_target=wolf, position=Position(100, 100, 7))
    beside = ((6, 5), (7, 4), (6, 4)) if adjacent else ((2, 2), (2, 5), (2, 8))
    s.creature_slots = ((11, 5), *beside[:others])
    s.creature_hp_percents = (40.0, *(m.hp_percent for m in rest))
    s.target_square_slot = (11, 5)
    return TargetingDecision(config, wall=lambda _x, _y, _z: False), s


def test_a_runner_is_chased_only_with_fewer_monsters_than_the_limit() -> None:
    # 2026-12-30: one fleeing bat led the bot 25 tiles off its route among ten monsters.
    targeting, s = _runner(1)
    action = targeting.decide(s, 0.0)
    assert action is not None and action.kind == "step_closer"  # two on screen: safe
    targeting, s = _runner(2)
    assert targeting.decide(s, 0.0) is None  # three: it stays where it stands
    assert targeting.fight_in_range(s, 0.0)  # and the route waits for the fight


def test_a_chase_stops_when_more_monsters_come_on_screen() -> None:
    targeting, s = _runner(1)
    assert targeting.decide(s, 0.0) is not None
    _, more = _runner(3)
    more.position = Position(101, 100, 7)
    assert all(targeting.decide(more, t / 10) is None for t in range(1, 8))


def test_holding_its_ground_it_leaves_the_runner_for_one_next_to_it() -> None:
    targeting, s = _runner(2)
    kinds = [a.kind for t in range(40) if (a := targeting.decide(s, t / 10)) is not None]
    assert kinds and set(kinds) == {"select"}


def test_monsters_left_alone_still_count_against_the_chase() -> None:
    targeting, s = _runner(2, adjacent=False)
    kinds = [a.kind for t in range(95) if (a := targeting.decide(s, t / 10)) is not None]
    assert "step_closer" not in kinds and "step_away" not in kinds
