"""Targeting tab: the row-to-config step (no window opened)."""

from __future__ import annotations

import pytest

from moonlight.core.config import BotConfig, ConfigError
from moonlight.gui.tab_base import Option, write_option
from moonlight.targeting.tab import (
    MOVEMENT_LABELS,
    AreaRuleFields,
    MonsterRowFields,
    TargetingSettings,
    apply_targeting,
)
from moonlight.targeting.targeting import MOVEMENTS, SQUARE_AREA

DEFAULT_ROW = MonsterRowFields("", "1", False, "", "", "follow")
NAMED_ROW = MonsterRowFields("a", "1", False, "", "", "follow")
SETTINGS = TargetingSettings("1500", "6")


def test_rows_become_default_monster_named_rows_and_area_rules() -> None:
    monsters = [
        MonsterRowFields("", "2", False, "F5", "10", "none"),
        MonsterRowFields(" Troll ", "4", False, "F6", "", "none"),
        MonsterRowFields("Rat", "1", True, "", "", "follow"),
    ]
    areas = [
        AreaRuleFields("F7", "around me", "3", "25"),
        AreaRuleFields("F8", "wave", "1", "", area=((0, -1), (0, -2))),
    ]
    cfg = apply_targeting(BotConfig.default(), monsters, areas, SETTINGS)
    targeting = cfg.targeting
    assert targeting is not None
    assert (targeting.default_monster.priority, targeting.default_monster.hotkey) == (2, "F5")
    assert targeting.default_monster.minimum_mana == 10
    assert [(r.name, r.priority, r.ignore, r.hotkey, r.movement) for r in targeting.monsters] == [
        ("Troll", 4, False, "F6", "none"),
        ("Rat", 1, True, "", "follow"),
    ]
    assert [
        (r.hotkey, r.kind, r.minimum_monsters, r.minimum_mana, r.area) for r in targeting.area_rules
    ] == [
        ("F7", "around me", 3, 25.0, SQUARE_AREA),
        ("F8", "wave", 1, 0.0, ((0, -1), (0, -2))),
    ]
    assert (targeting.attack_cooldown_ms, targeting.unreachable_after_seconds) == (1500, 6.0)


def test_chase_toggle_key_is_saved() -> None:
    settings = TargetingSettings("1500", "6", " F9 ")
    cfg = apply_targeting(BotConfig.default(), [DEFAULT_ROW], [], settings)
    assert cfg.targeting is not None
    assert cfg.targeting.toggle_chase_hotkey == "F9"


def test_target_order_is_saved() -> None:
    settings = TargetingSettings("1500", "6", "", "battle list")
    cfg = apply_targeting(BotConfig.default(), [DEFAULT_ROW], [], settings)
    assert cfg.targeting is not None
    assert cfg.targeting.target_order == "battle list"
    assert BotConfig.from_dict(cfg.to_dict()).targeting == cfg.targeting


# doc: docs/prs/kiting.md#kiting
def test_chase_limit_by_monsters_is_saved() -> None:
    settings = TargetingSettings("1500", "6", chase_below_monsters="3")
    cfg = apply_targeting(BotConfig.default(), [DEFAULT_ROW], [], settings)
    assert cfg.targeting is not None and cfg.targeting.chase_below_monsters == 3


def test_challenge_key_hp_and_ticks_are_saved() -> None:
    settings = TargetingSettings(
        "1500", "6", challenge_hotkey="ctrl+F7", challenge_below_hp_percent="30"
    )
    rows = [DEFAULT_ROW, NAMED_ROW._replace(challenge=True), NAMED_ROW._replace(name="b")]
    t = apply_targeting(BotConfig.default(), rows, [], settings).targeting
    assert t is not None
    assert (t.challenge_hotkey, t.challenge_below_hp_percent) == ("ctrl+F7", 30)
    assert [row.challenge for row in (t.default_monster, *t.monsters)] == [False, True, False]


@pytest.mark.parametrize(
    ("key", "ticked"),
    [("ctrl+F7", {"Rat": False, "mutated bat": True, "Hydra": True}),
     ("", {"Rat": False, "mutated bat": True})],
)  # fmt: skip
def test_the_named_challenge_monster_of_an_old_file_is_a_tick(
    key: str, ticked: dict[str, bool]
) -> None:
    cfg = apply_targeting(
        BotConfig.default(),
        [DEFAULT_ROW._replace(hotkey="F6"), NAMED_ROW._replace(name="Rat"),
         NAMED_ROW._replace(name="mutated bat")],
        [], SETTINGS,
    )  # fmt: skip
    data = cfg.to_dict()
    old = data["modules"]["targeting"]
    for row in (old["default_monster"], *old["monsters"]):
        del row["challenge"]
    old.update(challenge_hotkey=key, challenge_monster="Mutated Bat, Hydra")
    t = BotConfig.from_dict(data).targeting
    assert t is not None
    assert {row.name: row.challenge for row in t.monsters} == ticked
    assert all(row.hotkey == "F6" for row in t.monsters if row.name == "Hydra")


def test_lure_count_and_hp_limit_are_saved() -> None:
    settings = TargetingSettings("1500", "6", lure_monsters="3", lure_until_hp_percent="65")
    cfg = apply_targeting(BotConfig.default(), [DEFAULT_ROW], [], settings)
    assert cfg.targeting is not None
    assert (cfg.targeting.lure_monsters, cfg.targeting.lure_until_hp_percent) == (3, 65)


def test_kite_switch_and_limits_are_saved() -> None:
    settings = SETTINGS._replace(
        kite_when_in_danger=True,
        kite_when_monsters_within_one_tile="4",
        kite_when_hp_below_percent="30",
    )
    cfg = apply_targeting(BotConfig.default(), [DEFAULT_ROW], [], settings)
    assert cfg.targeting is not None
    assert cfg.targeting.kite_when_in_danger
    assert cfg.targeting.kite_when_monsters_within_one_tile == 4
    assert cfg.targeting.kite_when_hp_below_percent == 30
    assert BotConfig.from_dict(cfg.to_dict()).targeting == cfg.targeting


def test_a_turned_off_targeting_module_stays_off() -> None:
    cfg = write_option(BotConfig.default(), Option("on", "targeting.enabled", "switch"), False)
    cfg = apply_targeting(
        cfg, [DEFAULT_ROW], [AreaRuleFields("F7", "around me", "2", "")], SETTINGS
    )
    assert cfg.targeting is None
    assert cfg.off["targeting"].area_rules[0].hotkey == "F7"


@pytest.mark.parametrize(
    ("monsters", "areas", "settings", "message"),
    [
        ([DEFAULT_ROW, NAMED_ROW, NAMED_ROW], [], SETTINGS, "duplicate"),
        ([MonsterRowFields("", "9", False, "", "", "follow")], [], SETTINGS, "priority"),
        ([MonsterRowFields("", "x", False, "", "", "follow")], [], SETTINGS, "not a number"),
        ([DEFAULT_ROW], [AreaRuleFields("F7", "around me", "0", "")], SETTINGS, "minimum_monsters"),
        ([DEFAULT_ROW], [], TargetingSettings("-1", "6"), "cooldown"),
        ([DEFAULT_ROW], [], TargetingSettings("1500", "0"), "unreachable"),
    ],
)
def test_a_refused_value_raises_a_config_error(
    monsters: list[MonsterRowFields],
    areas: list[AreaRuleFields],
    settings: TargetingSettings,
    message: str,
) -> None:
    with pytest.raises(ConfigError, match=message):
        apply_targeting(BotConfig.default(), monsters, areas, settings)


def test_every_movement_has_a_menu_text() -> None:
    assert tuple(MOVEMENT_LABELS) == MOVEMENTS


def test_an_unticked_area_rule_is_saved_off() -> None:
    cfg = apply_targeting(
        BotConfig.default(),
        [DEFAULT_ROW],
        [AreaRuleFields("F7", "around me", "2", "", enabled=False)],
        SETTINGS,
    )
    assert cfg.targeting is not None
    assert cfg.targeting.area_rules[0].enabled is False


def test_rows_still_being_filled_in_are_not_saved() -> None:
    cfg = apply_targeting(
        BotConfig.default(),
        [DEFAULT_ROW, DEFAULT_ROW._replace(name=" ")],
        [AreaRuleFields("", "around me", "2", "", enabled=False)],
        SETTINGS,
    )
    assert cfg.targeting is not None
    assert cfg.targeting.monsters == () and cfg.targeting.area_rules == ()
