"""T0.F3.K1: tab options write the right BotConfig (no window opened)."""

from __future__ import annotations

from pathlib import Path

import pytest

from moonlight.core.config import BotConfig, ConfigError
from moonlight.gui.tab_base import Option, combo_from_key, read_option, write_option
from moonlight.looting.looting import LootingConfig

HP = Option("Low HP %", "alarms.low_hp_threshold", "slider", min=0, max=100)


def test_dotted_write_sets_the_field() -> None:
    cfg = write_option(BotConfig.default(), HP, 65.0)
    assert cfg.alarms.low_hp_threshold == 65.0
    assert cfg.targeting == BotConfig.default().targeting


def test_top_level_and_nested_fields() -> None:
    cfg = write_option(BotConfig.default(), Option("Sim", "simulation", "switch"), True)
    assert cfg.simulation is True
    cfg = write_option(cfg, Option("Baud", "serial_baudrate", "entry"), "9600")
    assert cfg.serial_baudrate == 9600


def test_slider_float_fits_an_int_field() -> None:
    opt = Option("Cooldown", "healing.spell_cooldown_ms", "slider", min=0, max=2000)
    cfg = write_option(BotConfig.default(), opt, 499.6)
    assert cfg.healing is not None and cfg.healing.spell_cooldown_ms == 500


def test_write_into_none_section_creates_it() -> None:
    wait = Option("Wait", "looting.wait_ms", "entry")
    cfg = write_option(BotConfig.default(), wait, "500")
    # The value lands in the section; the module stays off until its switch.
    assert cfg.looting is None
    assert read_option(cfg, wait.field) == 500
    on = write_option(cfg, Option("Looting", "looting.enabled", "switch"), True)
    assert on.looting is not None and on.looting.wait_ms == 500


def test_enabled_switch_off_keeps_values() -> None:
    wait = Option("Wait", "looting.wait_ms", "entry")
    switch = Option("Looting", "looting.enabled", "switch")
    cfg = write_option(write_option(BotConfig.default(), switch, True), wait, "500")
    cfg = write_option(cfg, switch, False)
    assert cfg.looting is None
    assert read_option(cfg, "looting.enabled") is False
    assert read_option(cfg, wait.field) == 500


@pytest.mark.parametrize("value", [-1.0, 101.0])
def test_out_of_range_refused(value: float) -> None:
    with pytest.raises(ConfigError):
        write_option(BotConfig.default(), HP, value)


def test_unknown_field_and_bad_number_refused() -> None:
    with pytest.raises(ConfigError):
        write_option(BotConfig.default(), Option("X", "healing.nope", "entry"), "1")
    with pytest.raises(ConfigError):
        read_option(BotConfig.default(), "clicker.nope")
    with pytest.raises(ConfigError):
        write_option(BotConfig.default(), Option("Baud", "serial_baudrate", "entry"), "fast")


def test_blank_entry_writes_none_into_optional_field() -> None:
    port = Option("Port", "serial_port", "entry")
    cfg = write_option(BotConfig.default(), port, "COM3")
    assert cfg.serial_port == "COM3"
    assert write_option(cfg, port, "").serial_port is None


def test_tick_rate_option_writes_loop_tick_rate() -> None:
    from moonlight.gui.settings_tab import OPTIONS

    (tick,) = [o for o in OPTIONS if o.field == "loop.tick_rate"]
    cfg = write_option(BotConfig.default(), tick, 30.0)
    assert cfg.loop.tick_rate == 30.0
    with pytest.raises(ConfigError):
        write_option(cfg, tick, 61.0)


def _switch(name: str) -> Option:
    from moonlight.cavebot.tab import SWITCH
    from moonlight.gui.settings_tab import MODULE_SWITCHES

    (option,) = [o for o in [*MODULE_SWITCHES, SWITCH] if o.field == f"{name}.enabled"]
    return option


def test_looting_switch_off_and_on_keeps_values() -> None:
    cfg = write_option(BotConfig.default(), _switch("looting"), True)
    cfg = write_option(cfg, Option("Wait", "looting.wait_ms", "entry"), "7")
    cfg = write_option(cfg, _switch("looting"), False)
    assert cfg.looting is None
    cfg = write_option(cfg, _switch("looting"), True)
    assert cfg.looting is not None and cfg.looting.wait_ms == 7


def test_cavebot_switch_without_route_refused() -> None:
    from moonlight.cavebot.tab import SWITCH

    with pytest.raises(ConfigError, match="route"):
        write_option(BotConfig.default(), SWITCH, True)


def test_off_module_without_kept_values_shows_defaults() -> None:
    cfg = BotConfig.default()
    assert cfg.looting is None and "looting" not in cfg.off
    assert read_option(cfg, "looting.wait_ms") == LootingConfig().wait_ms
    assert read_option(cfg, "cavebot.rope_hotkey") is None


def test_route_dropdown_shows_the_route_name_only() -> None:
    # doc: docs/prs/route-menu.md#route-name
    from moonlight.cavebot.route import Route, Waypoint

    route = Route("amazon_camp", waypoints=[Waypoint(32824, 31936 + i, 7) for i in range(115)])
    assert str(route) == "amazon_camp"  # not ~40000 px of waypoints in the dropdown


def test_no_field_is_shown_by_two_tabs() -> None:
    from moonlight.gui.app import TAB_ORDER

    fields = [o.field for tab_class in TAB_ORDER for o in tab_class.options]
    assert sorted(f for f in set(fields) if fields.count(f) > 1) == []


@pytest.mark.parametrize(
    ("cfg", "name", "reason"),
    [
        (BotConfig.default(), "cavebot", "Cavebot needs a route"),
    ],
)
def test_refused_switch_has_a_plain_reason(cfg: BotConfig, name: str, reason: str) -> None:
    from moonlight.gui.settings_tab import plain_reason

    with pytest.raises(ConfigError) as exc:
        write_option(cfg, _switch(name), True)
    assert plain_reason(str(exc.value)).startswith(reason)


@pytest.mark.parametrize(
    ("text", "value"), [("25", 25), ("24.6", 25), ("99", 60), ("0", 1), ("abc", 10), ("", 10)]
)
def test_typed_slider_value_is_a_whole_number(text: str, value: int) -> None:
    from moonlight.gui.tab_base import typed_value

    assert typed_value(text, 1, 60, fallback=10) == value


def test_whole_number_fits_a_float_field() -> None:
    cfg = write_option(BotConfig.default(), HP, 65)
    assert cfg.alarms.low_hp_threshold == 65


@pytest.mark.parametrize(
    ("keysym", "keycode", "state", "combo"),
    [
        ("F1", 0x70, 0, "F1"),
        ("F2", 0x71, 0x4, "ctrl+F2"),
        ("A", 0x41, 0x1, "shift+a"),
        ("exclam", 0x31, 0x1, "shift+1"),
        ("Next", 0x22, 0x20000, "alt+pgdn"),
        ("space", 0x20, 0, "space"),
    ],
)
def test_a_key_press_becomes_a_device_combo(
    keysym: str, keycode: int, state: int, combo: str
) -> None:
    assert combo_from_key(keysym, keycode, state) == combo


@pytest.mark.parametrize("keysym", ["Control_L", "Shift_R", "Alt_L", "Caps_Lock"])
def test_a_lone_modifier_is_no_combo(keysym: str) -> None:
    assert combo_from_key(keysym, 0x11, 0x4) is None


# doc: docs/prs/extras.md#extras
def test_extras_options_write_in_order() -> None:
    from moonlight.gui.settings_tab import ALARMS_OPTIONS, EXTRAS_OPTIONS

    cfg = BotConfig.default()
    values = {"extras.food_hotkey": "F9", "extras.food": True, "extras.player_minutes": "2.5"}
    for option in [*EXTRAS_OPTIONS, *ALARMS_OPTIONS]:
        if option.field in values:
            cfg = write_option(cfg, option, values[option.field])
    assert cfg.extras.food and cfg.extras.food_hotkey == "F9"
    assert cfg.extras.player_minutes == 2.5
    with pytest.raises(ConfigError):
        write_option(cfg, Option("", "extras.haste", "checkbox"), True)


def test_each_extra_is_one_row_hotkey_then_checkbox() -> None:
    from moonlight.gui.settings_tab import EXTRAS_OPTIONS

    fields = [option.field for option in EXTRAS_OPTIONS]
    for name in ("food", "haste", "buff", "spell_buff", "ring", "amulet"):
        at = fields.index(f"extras.{name}_hotkey")
        hotkey, box = EXTRAS_OPTIONS[at], EXTRAS_OPTIONS[at + 1]
        assert hotkey.label and hotkey.control == "hotkey"
        assert box.field == f"extras.{name}"
        assert box.label == "" and box.control == "checkbox"
    assert all(option.control != "switch" for option in EXTRAS_OPTIONS)


def test_rotation_logout_hotkey_is_kept_while_it_has_no_accounts_file() -> None:
    from moonlight.gui.settings_tab import MODULE_SWITCHES, ROTATION_OPTIONS

    assert all(not option.field.startswith("rotation") for option in MODULE_SWITCHES)
    switch, cavebot_switch, bless, hotkey, accounts_file, client_exe = ROTATION_OPTIONS
    assert cavebot_switch.field == "cavebot_rotate" and cavebot_switch.control == "switch"
    assert bless.field == "death_bless_route" and bless.control == "entry"
    assert write_option(BotConfig.default(), bless, "BlessingsFACC").death_bless_route == (
        "BlessingsFACC"
    )
    assert not write_option(BotConfig.default(), cavebot_switch, False).cavebot_rotate
    assert switch.field == "rotation.enabled" and switch.control == "switch"
    cfg = write_option(BotConfig.default(), hotkey, "ctrl+q")
    assert cfg.rotation is None  # off: no accounts file
    assert cfg.off["rotation"].logout_hotkey == "ctrl+q"
    cfg = write_option(cfg, client_exe, "tibia/client.exe")
    assert cfg.rotation is None and cfg.off["rotation"].client_exe == Path("tibia/client.exe")
    cfg = write_option(cfg, accounts_file, "accounts.txt")  # picking the file turns it on
    assert cfg.rotation is not None and cfg.rotation.accounts_file == Path("accounts.txt")
    assert write_option(cfg, accounts_file, "").rotation is None
    off = write_option(cfg, switch, False)  # the switch turns it off, the file is kept
    assert off.rotation is None and off.off["rotation"].accounts_file == Path("accounts.txt")
    assert read_option(off, "rotation.enabled") is False
    assert write_option(off, switch, True).rotation is not None
