"""T40: BotConfig -- defaults, JSON load, validation, fail closed."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from moonlight.core.config import MODULES, BotConfig, ConfigError
from moonlight.extras.extras import ExtrasConfig
from moonlight.healing.healing import CureRule, HealingConfig, HealingRule
from moonlight.refill.refill import RefillConfig
from moonlight.scripts.scripts import ScriptsConfig
from moonlight.targeting.targeting import AreaRule


def route_file(d: Path, name: str = "hunt") -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.json").write_text(
        json.dumps({"name": name, "waypoints": [{"x": 100, "y": 100, "z": 7}]})
    )


def raw(**modules: dict[str, Any]) -> dict[str, Any]:
    """Minimal valid config; *modules* override sections."""
    sections: dict[str, Any] = {name: {"enabled": False} for name in MODULES}
    sections.update(modules)
    return {"profile": "p", "modules": sections}


def test_old_walk_keys_in_cavebot_still_loads(tmp_path: Path) -> None:
    route_file(tmp_path / "routes")
    data = raw(cavebot={"enabled": True, "route": "hunt", "walk_keys": True})
    data["routes_dir"] = str(tmp_path / "routes")
    path = tmp_path / "moonlight_config.json"
    path.write_text(json.dumps(data))
    assert BotConfig.load(path).walk_keys is True


def test_default_is_valid() -> None:
    cfg = BotConfig.default()
    assert cfg.healing is not None and cfg.targeting is not None
    assert cfg.cavebot is None and cfg.refill is None


def test_load_roundtrip(tmp_path: Path) -> None:
    route_file(tmp_path / "routes")
    data = raw(
        healing={"enabled": True, "spell_cooldown_ms": 800},
        cavebot={"enabled": True, "route": "hunt", "rope_hotkey": "F5"},
        looting={"enabled": True},
        refill={"enabled": True, "trigger_cap": 80.0, "cap_below": 300},
    )
    data["routes_dir"] = str(tmp_path / "routes")
    data["loop"] = {"tick_rate": 10.0, "enable_f12_monitor": False}
    data["serial_port"] = "COM7"
    data["walk_keys"] = True
    # F-09: looting / refill need their perception sources wired (T34).
    data["monster_name_source"] = True
    data["capacity_source"] = True
    path = tmp_path / "moonlight_config.json"
    path.write_text(json.dumps(data))
    cfg = BotConfig.load(path)
    assert cfg.healing == HealingConfig(spell_cooldown_ms=800)
    assert cfg.cavebot is not None and cfg.cavebot.route.name == "hunt"
    assert cfg.cavebot.rope_hotkey == "F5" and cfg.walk_keys is True
    assert cfg.refill is not None and cfg.refill.cap_below == 300  # the old used cap % is dropped
    assert cfg.loop.tick_rate == 10.0 and cfg.serial_port == "COM7"
    assert cfg.targeting is None
    assert cfg.monster_name_source is True and cfg.capacity_source is True


def test_looting_loads_a_config_saved_with_the_loot_window_keys() -> None:
    data = raw(
        looting={
            "enabled": True,
            "move_all_hotkey": None,
            "max_items_per_loot": 25,
            "min_cap_to_loot": 10.0,
        }
    )
    assert BotConfig.from_dict(data).looting is not None


def test_refill_follows_the_cavebot_and_loads_old_route_file_keys(tmp_path: Path) -> None:
    route_file(tmp_path / "routes")
    old = {"enabled": False, "route_name": "refill", "stop_cap": 50.0, "deposit_hotkey": "F5"}
    assert BotConfig.from_dict(raw(refill={**old, "enabled": True})).refill is None
    data = raw(cavebot={"enabled": True, "route": "hunt"}, refill=old)
    data["routes_dir"] = str(tmp_path / "routes")
    assert BotConfig.from_dict(data).refill == RefillConfig()


# doc: docs/prs/scripts-page.md#ticked-scripts
def test_old_script_timers_become_ticks_and_pauses() -> None:
    cfg = BotConfig.from_dict(raw(scripts={"enabled": True, "timers": "eat 60, rope 2.5"}))
    assert cfg.scripts == ScriptsConfig(("eat", "rope"), {"eat": 60000, "rope": 2500})
    off = BotConfig.from_dict(raw(scripts={"enabled": False, "timers": "eat 60"}))
    assert off.scripts == ScriptsConfig((), {"eat": 60000})  # the switch was off: no ticks
    assert BotConfig.from_dict(off.to_dict()).scripts == off.scripts
    old = raw()
    del old["modules"]["scripts"]
    assert BotConfig.from_dict(old).scripts == ScriptsConfig()
    with pytest.raises(ConfigError):
        BotConfig.from_dict(raw(scripts={"enabled": True, "timers": "eat"}))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.pop("modules"),
        lambda d: d["modules"].pop("healing"),
        lambda d: d["modules"]["healing"].pop("enabled"),
        lambda d: d["modules"]["healing"].update(enabled="yes"),
        lambda d: d.update(bogus=1),
        lambda d: d["modules"].update(bogus={"enabled": False}),
        lambda d: d["modules"].update(healing={"enabled": True, "nope": 1}),
        lambda d: d["modules"].update(healing={"enabled": True, "spell_cooldown_ms": "800"}),
        lambda d: d["modules"].update(healing={"enabled": True, "spell_cooldown_ms": 0}),
        # P2: an old healing section is refused, not migrated.
        lambda d: d["modules"].update(healing={"enabled": True, "emergency_spell": "exura gran"}),
        lambda d: d["modules"].update(
            healing={"enabled": True, "rules": [{"kind": "spell", "hotkey": "F1"}]}
        ),
        lambda d: d["modules"].update(targeting={"enabled": True, "max_monsters_to_engage": True}),
        lambda d: d.update(loop={"tick_rate": -1.0}),
        lambda d: d["modules"].update(cavebot={"enabled": True}),
        lambda d: d["modules"].update(cavebot={"enabled": True, "route": "missing"}),
    ],
)
def test_fail_closed(mutate: Any) -> None:
    data = raw()
    mutate(data)
    with pytest.raises(ConfigError):
        BotConfig.from_dict(data)


def test_old_minimap_start_is_ignored() -> None:
    data = raw()
    data["minimap_start"] = [100, 200, 7]
    assert BotConfig.from_dict(data) == BotConfig.from_dict(raw())


def test_clicker_open_loop_switch_and_validation() -> None:
    """F-14: open-loop clicking is a config switch; bad values fail closed."""
    assert BotConfig.default().clicker.open_loop is False
    data = raw()
    data["clicker"] = {"open_loop": True, "mouse_scale": 1.5, "settle_ms": 25}
    cfg = BotConfig.from_dict(data)
    assert cfg.clicker.open_loop and cfg.clicker.mouse_scale == 1.5
    data["clicker"] = {"settle_ms": 500}
    with pytest.raises(ConfigError):
        BotConfig.from_dict(data)


def test_attack_spells_section_rejected() -> None:
    data = raw(attack_spells={"enabled": False})
    with pytest.raises(ConfigError, match="attack_spells"):
        BotConfig.from_dict(data)


def test_area_rules_load_from_json() -> None:
    data = raw(
        targeting={
            "enabled": True,
            "area_rules": [{"hotkey": "F5", "minimum_adjacent_monsters": 3, "minimum_mana": 30}],
            "attack_cooldown_ms": 1500,
        }
    )
    targeting = BotConfig.from_dict(data).targeting
    assert targeting is not None
    # doc: docs/prs/attack-types.md#area-kinds
    # The old key is read as minimum_monsters of an "around me" 3x3 square.
    assert targeting.area_rules == (AreaRule("F5", minimum_monsters=3, minimum_mana=30),)
    assert targeting.attack_cooldown_ms == 1500


def test_an_area_shape_survives_a_save() -> None:
    rule = {"hotkey": "F5", "kind": "on a tile", "area": [[0, 0], [1, -2]]}
    data = raw(targeting={"enabled": True, "area_rules": [rule]})
    targeting = BotConfig.from_dict(BotConfig.from_dict(data).to_dict()).targeting
    assert targeting is not None
    assert targeting.area_rules == (AreaRule("F5", "on a tile", area=((0, 0), (1, -2))),)


def test_an_old_percent_mana_minimum_is_dropped() -> None:
    data = raw(
        targeting={"enabled": True, "area_rules": [{"hotkey": "F5", "minimum_mana_percent": 30.0}]}
    )
    targeting = BotConfig.from_dict(data).targeting
    assert targeting is not None and targeting.area_rules == (AreaRule("F5"),)


def test_an_old_healing_mana_floor_is_dropped() -> None:
    data = raw(
        healing={
            "enabled": True,
            "rules": [
                {
                    "kind": "spell",
                    "hotkey": "F1",
                    "hp_below_percent": 85.0,
                    "minimum_mana_percent": 80.0,
                }
            ],
        }
    )
    healing = BotConfig.from_dict(data).healing
    assert healing is not None and healing.rules == (HealingRule("spell", "F1", 85.0),)


@pytest.mark.parametrize(
    "targeting",
    [
        {"area_rules": [{"hotkey": "F5", "minimum_monsters": 0}]},
        {"area_rules": [{"hotkey": "F5", "kind": "cone"}]},
        {"area_rules": [{"hotkey": "F5", "area": []}]},
        {"area_rules": [{"hotkey": "F5", "area": [[7, 0]]}]},
        {"area_rules": [{"hotkey": "", "minimum_monsters": 2}]},
        {"area_rules": [{"hotkey": "F5", "minimum_mana": 1.5}]},
        {"area_rules": [{"minimum_monsters": 2}]},
        {"attack_cooldown_ms": -1},
        {"default_monster": {"minimum_mana": -5}},
    ],
)
def test_bad_attack_settings_rejected(targeting: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        BotConfig.from_dict(raw(targeting={"enabled": True, **targeting}))


def test_healing_rules_and_cures_load_from_json_lists() -> None:
    data = raw(
        healing={
            "enabled": True,
            "rules": [{"kind": "potion", "hotkey": "F3", "hp_below_percent": 40}],
            "cures": [{"condition": "poison", "enabled": True, "hotkey": "shift+F1"}],
        }
    )
    healing = BotConfig.from_dict(data).healing
    assert healing is not None
    assert healing.rules == (HealingRule("potion", "F3", hp_below_percent=40.0),)
    assert healing.cures == (CureRule("poison", True, "shift+F1"),)


def test_load_missing_or_bad_json(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        BotConfig.load(tmp_path / "nope.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ConfigError):
        BotConfig.load(bad)
    top = tmp_path / "list.json"
    top.write_text("[]")
    with pytest.raises(ConfigError):
        BotConfig.load(top)


def test_to_dict_roundtrip_default() -> None:
    cfg = BotConfig.default()
    assert BotConfig.from_dict(cfg.to_dict()) == cfg


def test_save_roundtrip_every_section(tmp_path: Path) -> None:
    route_file(tmp_path / "routes")
    data = raw(
        healing={
            "enabled": True,
            "rules": [{"kind": "spell", "hotkey": "F1", "mp_below_percent": 20}],
            "cures": [{"condition": "burn", "enabled": True, "hotkey": "F9"}],
        },
        targeting={"enabled": True},
        alarms={"low_hp_threshold": 25.0},
        cavebot={"enabled": True, "route": "hunt", "rope_hotkey": "F5"},
        looting={"enabled": True},
        refill={"enabled": True, "cap_below": 300},
    )
    data.update(
        serial_port="COM7",
        routes_dir=str(tmp_path / "routes"),
        loop={"tick_rate": 10.0},
        clicker={"open_loop": True},
        monster_name_source=True,
        capacity_source=True,
    )
    cfg = BotConfig.from_dict(data)
    path = tmp_path / "saved.json"
    cfg.save(path)
    assert BotConfig.load(path) == cfg


def test_off_module_keeps_its_values(tmp_path: Path) -> None:
    """T0.F1.K4: an off module's values round-trip, and the bot sees it off."""
    data = raw(healing={"enabled": False, "spell_cooldown_ms": 800})
    cfg = BotConfig.from_dict(data)
    assert cfg.healing is None
    assert cfg.off["healing"] == HealingConfig(spell_cooldown_ms=800)
    path = tmp_path / "saved.json"
    cfg.save(path)
    assert json.loads(path.read_text())["modules"]["healing"]["spell_cooldown_ms"] == 800
    assert BotConfig.load(path) == cfg


def test_off_entry_for_enabled_module_refused() -> None:
    cfg = BotConfig.default()
    with pytest.raises(ConfigError, match="healing"):
        replace(cfg, off={"healing": HealingConfig()}).validate()


# doc: docs/prs/auto-calibration.md#game-window
def test_a_saved_window_title_is_ignored() -> None:
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE

    assert BotConfig.default().window_title == TIBIA_WINDOW_TITLE
    cfg = replace(BotConfig.default(), window_title="Tibia - Gunzodus")
    assert BotConfig.from_dict(cfg.to_dict()).window_title == TIBIA_WINDOW_TITLE


def test_old_game_map_key_is_ignored() -> None:
    data = BotConfig.default().to_dict()
    assert "game_map" not in data
    assert BotConfig.from_dict({**data, "game_map": "igla"}) == BotConfig.default()


def test_extras_have_no_switch() -> None:
    cfg = BotConfig.from_dict(raw(extras={"enabled": True, "food": True, "food_hotkey": "F10"}))
    assert cfg.extras.food_hotkey == "F10"  # an old file's "enabled" is ignored
    assert "enabled" not in cfg.to_dict()["modules"]["extras"]
    old = raw()
    del old["modules"]["extras"]
    assert BotConfig.from_dict(old).extras == ExtrasConfig()  # every extra off
    with pytest.raises(ConfigError):
        BotConfig.from_dict(raw(extras={"food": True}))


def test_rotation_is_on_when_it_has_an_accounts_file(tmp_path: Path) -> None:
    route_file(tmp_path / "routes")
    section = {"accounts_file": "accounts.txt", "client_exe": "tibia/client.exe"}
    data = raw(cavebot={"enabled": True, "route": "hunt"}, rotation=section)
    data["routes_dir"] = str(tmp_path / "routes")
    cfg = BotConfig.from_dict(data)
    assert cfg.rotation is not None and cfg.rotation.accounts_file == Path("accounts.txt")
    assert cfg.rotation.client_exe == Path("tibia/client.exe")
    assert cfg.to_dict()["modules"]["rotation"]["enabled"] is True
    assert BotConfig.from_dict(cfg.to_dict()) == cfg
    old = raw()
    del old["modules"]["rotation"]
    assert BotConfig.from_dict(old).rotation is None
    assert BotConfig.from_dict(raw(rotation={"accounts": []})).rotation is None  # old file
    with pytest.raises(ConfigError):  # old accounts are not read: move them to the file
        BotConfig.from_dict(raw(rotation={"accounts": [{"login": "a", "password": "b"}]}))
    off = BotConfig.from_dict(raw(rotation={"logout_hotkey": "ctrl+l"}))
    assert off.off["rotation"].accounts_file is None  # no file: off, values kept
    saved = off.to_dict()["modules"]["rotation"]
    assert off.rotation is None and saved["logout_hotkey"] == "ctrl+l"


def test_rotation_switched_off_keeps_its_accounts_file() -> None:
    switched_off = {"enabled": False, "accounts_file": "accounts.txt"}
    cfg = BotConfig.from_dict(raw(rotation=switched_off))
    assert cfg.rotation is None
    assert cfg.off["rotation"].accounts_file == Path("accounts.txt")
    saved = cfg.to_dict()["modules"]["rotation"]
    assert saved["enabled"] is False and saved["accounts_file"] == "accounts.txt"
    on = BotConfig.from_dict(raw(rotation={**switched_off, "enabled": True}))
    assert on.rotation is not None
    no_file = BotConfig.from_dict(raw(rotation={"enabled": True}))
    assert no_file.rotation is None  # on needs an accounts file


def test_echo_raid_setting_loads_and_rejects_others(tmp_path: Path) -> None:
    # doc: docs/prs/echo-raid.md#setting
    route_file(tmp_path / "routes")
    data = raw(cavebot={"enabled": True, "route": "hunt", "echo_raid": "use"})
    data["routes_dir"] = str(tmp_path / "routes")
    cfg = BotConfig.from_dict(data)
    assert cfg.cavebot is not None and cfg.cavebot.echo_raid == "use"
    assert BotConfig.from_dict(cfg.to_dict()).cavebot == cfg.cavebot
    data["modules"]["cavebot"]["echo_raid"] = "click"
    with pytest.raises(ConfigError, match="echo_raid"):
        BotConfig.from_dict(data)
