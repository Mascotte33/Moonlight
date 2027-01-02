"""T1.F5.K1: attack hotkeys -- area rules first, then the target row's hotkey."""

from __future__ import annotations

import pytest

from moonlight.core.state import Monster, Position, WorldState
from moonlight.hardware.input import FakeInput
from moonlight.targeting.attack_hotkeys import AttackHotkeys, AttackPress, PremiumAttack
from moonlight.targeting.targeting import AreaRule, MonsterRow, TargetingConfig, target_slot

#: The 8 slots around the player's (7, 5).
AROUND = ((6, 4), (7, 4), (8, 4), (6, 5), (8, 5), (6, 6), (7, 6), (8, 6))
ROW = MonsterRow(name="cyclops", hotkey="F6", minimum_mana=10)


def state(slots: tuple[tuple[int, int], ...] = (), mana: int = 80) -> WorldState:
    ws = WorldState()
    ws.creature_slots = slots
    ws.mp_points = mana
    return ws


def hotkeys(*rules: AreaRule) -> AttackHotkeys:
    return AttackHotkeys(TargetingConfig(area_rules=rules))


def test_area_rule_fires_at_n_adjacent_not_at_n_minus_1() -> None:
    attack = hotkeys(AreaRule("F5", minimum_monsters=3))
    assert attack.decide(state(AROUND[:3]), ROW, 0.0) == AttackPress("F5")
    assert attack.decide(state(AROUND[:2]), ROW, 0.0) == AttackPress("F6")


def test_every_square_around_counts_and_a_far_slot_does_not() -> None:
    attack = hotkeys(AreaRule("F5", minimum_monsters=8))
    assert attack.decide(state(AROUND), ROW, 0.0) == AttackPress("F5")
    two_away = (*AROUND[:7], (9, 5))
    assert attack.decide(state(two_away), ROW, 0.0) == AttackPress("F6")


def test_first_due_rule_wins_and_area_comes_before_the_row() -> None:
    attack = hotkeys(
        AreaRule("F7", minimum_monsters=4),
        AreaRule("F5", minimum_monsters=2),
        AreaRule("F8", minimum_monsters=1),
    )
    assert attack.decide(state(AROUND[:4]), ROW, 0.0) == AttackPress("F7")
    assert attack.decide(state(AROUND[:2]), ROW, 0.0) == AttackPress("F5")
    assert attack.decide(state(AROUND[:1]), ROW, 0.0) == AttackPress("F8")


def test_mana_minimum_is_in_mana_points() -> None:
    attack = hotkeys(AreaRule("F5", minimum_monsters=1, minimum_mana=200))
    assert attack.decide(state(AROUND[:1], mana=199), ROW, 0.0) == AttackPress("F6")
    assert attack.decide(state(AROUND[:1], mana=200), ROW, 0.0) == AttackPress("F5")


def test_mana_minimum_blocks_a_rule_and_the_row() -> None:
    attack = hotkeys(AreaRule("F5", minimum_monsters=1, minimum_mana=30))
    assert attack.decide(state(AROUND[:1], mana=29), ROW, 0.0) == AttackPress("F6")
    assert attack.decide(state(AROUND[:1], mana=5), ROW, 0.0) is None


def test_unknown_mana_blocks_rules_with_a_minimum_only() -> None:
    attack = hotkeys(AreaRule("F5", minimum_monsters=1, minimum_mana=1))
    assert attack.decide(state(AROUND[:1], mana=0), ROW, 0.0) is None
    melee_free = MonsterRow(hotkey="F6")
    assert attack.decide(state(mana=0), melee_free, 0.0) == AttackPress("F6")


def test_empty_row_hotkey_is_melee_only() -> None:
    assert hotkeys().decide(state(), MonsterRow(), 0.0) is None


def test_cooldown_is_shared_by_area_and_row_keys() -> None:
    attack = hotkeys(AreaRule("F5", minimum_monsters=3))
    inp = FakeInput()
    attack.send("F5", inp, 10.0)
    assert attack.decide(state(), ROW, 11.9) is None  # the row key waits too
    assert attack.decide(state(), ROW, 12.0) == AttackPress("F6")
    assert inp.sent_lines == ["K F5"]


def test_a_turned_off_area_rule_is_skipped() -> None:
    attack = hotkeys(
        AreaRule("F7", minimum_monsters=1, enabled=False),
        AreaRule("F5", minimum_monsters=1),
    )
    assert attack.decide(state(AROUND[:2]), ROW, 0.0) == AttackPress("F5")


# doc: docs/prs/first-spell.md#fresh-cooldown
def test_a_new_target_gets_its_first_spell_as_soon_as_the_game_takes_one() -> None:
    keys = AttackHotkeys(TargetingConfig(attack_cooldown_ms=4000))
    keys.send("F5", FakeInput(), 0.0)  # the last spell on the old target
    assert keys.decide(state(), ROW, 2.1) is None  # same target: wait the 4 s
    keys.new_target()  # it died, the next one is selected
    # 2026-12-30: pressed 0.8 s after exori the game refused F6, and it then waited 6 s
    assert keys.decide(state(), ROW, 0.8) is None
    assert keys.decide(state(), ROW, 2.1) == AttackPress("F6")


def test_a_followed_target_gets_its_spell_only_next_to_the_player() -> None:
    ws = state(((10, 5),))
    ws.selected_target = Monster("cyclops", 100.0)
    ws.creature_hp_percents = (100.0,)
    assert hotkeys().decide(ws, ROW, 0.0) is None
    ws.creature_slots = ((8, 5),)
    assert hotkeys().decide(ws, ROW, 0.0) == AttackPress("F6")


# doc: docs/prs/attack-types.md#area-kinds
def test_around_me_counts_creatures_on_the_drawn_shape() -> None:
    cross = ((0, -1), (0, 1), (-1, 0), (1, 0))
    attack = hotkeys(AreaRule("F5", minimum_monsters=2, area=cross))
    assert attack.decide(state(((7, 4), (7, 6))), ROW, 0.0) == AttackPress("F5")
    assert attack.decide(state(((7, 4), (8, 4))), ROW, 0.0) == AttackPress("F6")  # a corner


def test_wave_turns_to_the_side_with_most_creatures() -> None:
    beam = ((0, -1), (0, -2), (0, -3))  # drawn facing up
    attack = hotkeys(AreaRule("F5", "wave", minimum_monsters=2, area=beam))
    left = ((6, 5), (5, 5), (7, 4))
    assert attack.decide(state(left), ROW, 0.0) == AttackPress("F5", turn_key="ctrl+left")
    right = ((8, 5), (10, 5))
    assert attack.decide(state(right), ROW, 0.0) == AttackPress("F5", turn_key="ctrl+right")
    assert attack.decide(state(((7, 6),)), ROW, 0.0) == AttackPress("F6")  # 1 below


def test_on_a_tile_aims_where_most_creatures_are_hit() -> None:
    attack = hotkeys(AreaRule("F5", "on a tile", minimum_monsters=3))  # 3x3 square
    pack = ((11, 2), (12, 2), (12, 3), (2, 8))
    assert attack.decide(state(pack), ROW, 0.0) == AttackPress("F5", aim_slot=(11, 3))
    assert attack.decide(state(pack[:2]), ROW, 0.0) == AttackPress("F6")


def test_on_a_tile_never_aims_at_a_wall() -> None:
    ws = state(((11, 2), (12, 2), (12, 3)))
    ws.position = Position(100, 100, 7)
    # World x 104 (slot 11) is a wall: the next best 3-hit centre is slot 12.
    attack = AttackHotkeys(
        TargetingConfig(area_rules=(AreaRule("F5", "on a tile", minimum_monsters=3),)),
        walkable=lambda x, y, z: x != 104,
    )
    assert attack.decide(ws, ROW, 0.0) == AttackPress("F5", aim_slot=(12, 3))


def test_target_slot_picks_the_nearest_matching_bar() -> None:
    ws = state(((2, 2), (9, 6), (12, 5)))
    ws.creature_hp_percents = (50.0, 52.0, 10.0)
    ws.selected_target = Monster("cyclops", hp_percent=50.0)
    assert target_slot(ws) == (9, 6)
    ws.selected_target = None
    assert target_slot(ws) is None


def test_a_spell_waits_out_its_own_cooldown_and_the_next_one_goes() -> None:
    from moonlight.targeting.targeting import AreaRule, MonsterRow, TargetingConfig

    exori = AreaRule("F5", minimum_monsters=1, cooldown_ms=4000)
    config = TargetingConfig(area_rules=(exori,), attack_cooldown_ms=0)
    keys = AttackHotkeys(config)
    state = WorldState(creature_slots=((8, 5),), mp_points=100)
    row = MonsterRow(name="troll", hotkey="F6")
    press = keys.decide(state, row, 0.0)
    assert press is not None and press.hotkey == "F5"
    keys.send("F5", FakeInput(), 0.0)
    after = keys.decide(state, row, 1.0)  # F5 cools down: the row's own spell goes
    assert after is not None and after.hotkey == "F6"
    keys.new_target()  # a new target does not reset a spell's own cooldown
    after = keys.decide(state, row, 2.0)
    assert after is not None and after.hotkey == "F6"
    again = keys.decide(state, row, 4.5)  # F5 ready again (random spread only longer: < 4.4 s)
    assert again is not None and again.hotkey == "F5"


def test_the_area_key_is_never_late_for_its_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-31: two random 2 s waits, the single-target key went with two monsters near."""
    monkeypatch.setattr("moonlight.core.random_delay.RANDOM_DELAY_SPREAD", 0.1)
    area = AreaRule("F5", minimum_monsters=2, cooldown_ms=2000)
    keys = AttackHotkeys(TargetingConfig(area_rules=(area,), attack_cooldown_ms=2000))
    row, inp = MonsterRow(hotkey="F6", cooldown_ms=2000), FakeInput()
    for tick in range(4000):
        now = tick * 0.05
        if tick % 70 == 0:
            keys.new_target()
        if (press := keys.decide(state(AROUND[:2]), row, now)) is not None:
            keys.send(press.hotkey, inp, now)
    assert len(inp.sent_lines) > 80 and set(inp.sent_lines) == {"K F5"}


def test_a_press_the_rate_limit_drops_starts_no_cooldown() -> None:
    from moonlight.targeting.targeting import AreaRule, MonsterRow, TargetingConfig

    class Busy(FakeInput):
        dropped = 0

        def press_combo(self, combo: str) -> None:
            self.dropped += 1  # the limiter kept it

    rule = AreaRule("F6", minimum_monsters=1, cooldown_ms=6000)
    keys = AttackHotkeys(TargetingConfig(area_rules=(rule,), attack_cooldown_ms=2000))
    state = WorldState(creature_slots=((8, 5),), mp_points=100)
    keys.send("F6", Busy(), 0.0)
    press = keys.decide(state, MonsterRow(name="witch"), 0.1)
    assert press is not None and press.hotkey == "F6"  # tried again at once


def test_a_premium_character_attacks_with_its_own_key_and_mana() -> None:
    now, playing = [0.0], ["Rich Knight"]
    premium = PremiumAttack(
        lambda: playing[0], "Rich Knight, Other One", "F5", 115, clock=lambda: now[0]
    )
    rules = (
        AreaRule("F6", minimum_mana=40, cooldown_ms=6000),
        AreaRule("F9", kind="wave", minimum_mana=300),
    )
    config = TargetingConfig(area_rules=rules, attack_cooldown_ms=0)
    attack = AttackHotkeys(config, premium=premium)
    row = MonsterRow(name="rat")
    assert attack.decide(state(AROUND[:1], mana=114), row, 0.0) is None
    assert attack.decide(state(AROUND[:1], mana=115), row, 0.0) == AttackPress("F5")
    attack.send("F5", FakeInput(), 0.0)
    assert attack.decide(state(AROUND[:1], mana=200), row, 5.9) is None  # the rule's cooldown
    playing[0], now[0] = "Free Knight", 6.0  # the next account of the rotation
    assert attack.decide(state(AROUND[:1], mana=40), row, 20.0) == AttackPress("F6")


def test_without_a_premium_key_or_name_nothing_changes() -> None:
    rule = AreaRule("F6", minimum_mana=40)
    for names, key in (("", "F5"), ("Rich Knight", "")):
        assert PremiumAttack(lambda: "Rich Knight", names, key, 115).rule(rule) == rule


def test_hurt_an_attack_leaves_the_heal_spell_its_mana_and_none_goes_at_half_hp() -> None:
    rule = AreaRule(hotkey="F5", minimum_monsters=1, minimum_mana=115)
    attack = AttackHotkeys(TargetingConfig(area_rules=(rule,)), heal_mana=60)
    s = state(((8, 5),), mana=150)
    for hp, goes in ((95.0, True), (80.0, False), (0.0, True)):  # 0: HP not read
        s.hp_percent = hp
        assert (attack.decide(s, MonsterRow(), 0.0) is not None) is goes, hp
    s.mp_points = 300
    for hp, goes in ((80.0, True), (50.0, False), (19.0, False)):
        s.hp_percent = hp
        assert (attack.decide(s, MonsterRow(), 0.0) is not None) is goes, hp


def test_surrounded_it_attacks_at_low_hp_and_still_leaves_the_heal_its_mana() -> None:
    rule = AreaRule(hotkey="F5", minimum_monsters=1, minimum_mana=115)
    attack = AttackHotkeys(TargetingConfig(area_rules=(rule,)), heal_mana=60)
    around = ((6, 4), (8, 5), (7, 6))
    s = state(around, mana=175)
    s.hp_percent = 20.0
    assert attack.decide(s, MonsterRow(), 0.0) is not None
    s.mp_points = 174
    assert attack.decide(s, MonsterRow(), 0.0) is None  # the next heal's mana stays
    s.mp_points = 300
    s.creature_slots = (*around[:2], (7, 8), (3, 3))  # two next to it, two further off
    assert attack.decide(s, MonsterRow(), 0.0) is None


def _bat(hp: float = 50.0, slot: tuple[int, int] = (8, 5), name: str = "Mutated Bat") -> WorldState:
    ws = state((slot, (6, 5)), mana=100)
    ws.creature_hp_percents = (hp, 100.0)
    ws.monsters = [Monster(name, hp), Monster("Clay Guardian", 100.0)]
    return ws


def _challenger() -> AttackHotkeys:
    rows = (MonsterRow(name="mutated bat", challenge=True), MonsterRow(name="Mutated Rat"))
    return AttackHotkeys(TargetingConfig(challenge_hotkey="ctrl+F7", monsters=rows), heal_mana=60)


def test_a_bat_next_to_the_player_is_challenged_from_half_hp() -> None:
    # 2026-12-30: a fleeing Mutated Bat led the bot 25 tiles off its route to its death.
    assert _challenger().challenge_due(_bat(50.0), 0.0)
    assert _challenger().challenge_due(_bat(12.0), 0.0)
    assert not _challenger().challenge_due(_bat(51.0), 0.0)


def test_no_challenge_for_another_monster_or_a_bat_out_of_reach() -> None:
    assert not _challenger().challenge_due(_bat(name="Mutated Rat"), 0.0)
    assert not _challenger().challenge_due(_bat(slot=(10, 5)), 0.0)
    assert not AttackHotkeys(TargetingConfig()).challenge_due(_bat(), 0.0)  # no key set


def test_the_default_rows_tick_challenges_every_monster_without_a_row() -> None:
    config = TargetingConfig(
        challenge_hotkey="ctrl+F7",
        default_monster=MonsterRow(challenge=True),
        monsters=(MonsterRow(name="Mutated Rat"), MonsterRow(name="Mutated Bat", challenge=True)),
    )
    attack = AttackHotkeys(config, heal_mana=60)
    assert attack.challenge_due(_bat(), 0.0)
    assert attack.challenge_due(_bat(name="Clay Guardian"), 0.0)
    assert not attack.challenge_due(_bat(name="Mutated Rat"), 0.0)


def test_a_challenge_leaves_the_heal_spells_mana() -> None:
    ws = _bat()
    ws.mp_points = 99  # 40 for the challenge, 60 for the heal
    assert not _challenger().challenge_due(ws, 0.0)


def test_a_challenge_waits_its_own_time_and_does_not_hold_the_attack() -> None:
    attack, backend = _challenger(), FakeInput()
    attack.send_challenge(backend, 0.0)
    assert not attack.challenge_due(_bat(), 4.9)
    assert attack.challenge_due(_bat(), 10.0)
    assert attack.decide(_bat(), ROW, 0.1) == AttackPress("F6")
