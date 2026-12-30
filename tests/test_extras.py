"""Offline tests for the extras: presses, player timer, alarms, pictures."""

# doc: docs/prs/extras.md#extras

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.core.state import WorldState
from moonlight.extras.extras import (
    BUFF_GONE_SECONDS,
    BUFF_REST_SECONDS,
    BUFF_TRIES,
    ICONS,
    NPCS_TAB,
    PM_RGB,
    PZ_HOLD_SECONDS,
    TAB_RED,
    Extras,
    ExtrasConfig,
    locate,
    pm_shown,
    save_screenshot,
)

#: Every extra on but the buff potion and spell buff (see their own tests).
ALL = ExtrasConfig(
    food=True,
    food_hotkey="F1",
    haste=True,
    haste_hotkey="F2",
    buff_hotkey="F3",
    spell_buff_hotkey="F6",
    ring=True,
    ring_hotkey="F4",
    amulet=True,
    amulet_hotkey="F5",
)
PICTURE = np.zeros((2, 2, 3), np.uint8)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def extras(
    config: ExtrasConfig, clock: Clock, *icons: str, pictures: tuple[str, ...] = ()
) -> Extras:
    """An Extras that sees *icons*; *pictures* are the loaded ones (default: all)."""
    names = pictures or tuple(ICONS)
    e = Extras(config, clock=clock, pictures={n: PICTURE for n in names})
    e.icons = frozenset(icons)
    return e


def test_food_ring_amulet_when_their_picture_shows() -> None:
    clock = Clock()
    assert extras(ALL, clock).due(walking=False) is None
    assert extras(ALL, clock, "hungry").due(walking=False) == "F1"
    assert extras(ALL, clock, "ring_empty").due(walking=False) == "F4"
    assert extras(ALL, clock, "amulet_empty").due(walking=False) == "F5"


def test_one_key_waits_between_presses() -> None:
    clock = Clock()
    e = extras(ALL, clock, "hungry")
    e.pressed("F1")
    clock.now = 1.0
    assert e.due(walking=False) is None
    clock.now = 2.0
    assert e.due(walking=False) == "F1"


def test_food_pauses_when_still_hungry_after_three_presses() -> None:
    clock = Clock()
    e = extras(ALL, clock, "hungry")
    for press in range(3):
        clock.now = press * 2.0
        assert e.due(walking=False) == "F1"
        e.pressed("F1")
    clock.now = 6.0
    assert e.due(walking=False) is None
    assert not e.config.food


def test_food_presses_count_again_once_the_hungry_icon_went_away() -> None:
    clock = Clock()
    e = extras(ALL, clock, "hungry")
    for press in range(3):
        clock.now = press * 2.0
        e.pressed("F1")
    e.icons = frozenset()
    e.due(walking=False)
    e.icons = frozenset({"hungry"})
    clock.now = 6.0
    assert e.due(walking=False) == "F1"


def test_haste_only_walking_without_haste_or_pz() -> None:
    clock = Clock()
    assert extras(ALL, clock).due(walking=True) == "F2"
    assert extras(ALL, clock).due(walking=False) is None
    assert extras(ALL, clock, "haste").due(walking=True) is None
    assert extras(ALL, clock, "pz").due(walking=True) is None
    # No haste picture: the bot cannot tell, so it never presses.
    assert extras(ALL, clock, pictures=("pz",)).due(walking=True) is None


def test_no_haste_for_a_moment_after_the_pz_icon() -> None:
    # Owner 2026-12-14: haste in the depot; the icon row read empty for ~1 s.
    clock = Clock()
    e = extras(ALL, clock, "pz")
    assert e.due(walking=True) is None
    e.icons = frozenset()  # the read lost every icon
    clock.now = 1.0
    assert e.due(walking=True) is None
    clock.now = 1.0 + PZ_HOLD_SECONDS
    assert e.due(walking=True) == "F2"  # out of the pz for real


# doc: docs/prs/near-targeting.md#haste-in-fight
def test_only_haste_skips_the_other_extras() -> None:
    clock = Clock()
    assert extras(ALL, clock, "hungry").due(walking=True, only_haste=True) == "F2"
    assert extras(ALL, clock, "hungry", "haste").due(walking=True, only_haste=True) is None
    # the ring goes back on in fights too (owner 2026-11-28)
    assert extras(ALL, clock, "ring_empty", "haste").due(walking=True, only_haste=True) == "F4"


def test_buff_when_its_icon_is_missing() -> None:
    clock = Clock()
    buff = replace(ALL, food=False, haste=False, buff=True)
    ex = extras(buff, clock)
    assert ex.due(walking=True, only_haste=True, fighting=True) is None  # maybe a misread
    clock.now += BUFF_GONE_SECONDS
    assert ex.due(walking=True, only_haste=True, fighting=True) == "F3"
    assert ex.due(walking=True) is None  # on the road and in town: not a drop
    assert ex.due(walking=True, only_haste=True, fighting=True, hp=40.0) is None
    ex.icons = frozenset({"buff"})
    assert ex.due(walking=True, only_haste=True, fighting=True) is None
    ex.icons = frozenset({"pz"})
    clock.now += BUFF_GONE_SECONDS * 2
    assert ex.due(walking=True, only_haste=True, fighting=True) is None


def test_the_buff_potion_rests_when_there_is_none_left() -> None:
    clock = Clock()
    ex = extras(replace(ALL, food=False, haste=False, buff=True), clock)
    presses = 0
    ex.due(walking=True, only_haste=True, fighting=True)
    for _ in range(300):  # five minutes of fighting without the icon coming on
        clock.now += 1.0
        key = ex.due(walking=True, only_haste=True, fighting=True)
        if key is not None:
            ex.pressed(key)
            presses += 1
    assert presses == BUFF_TRIES
    clock.now += BUFF_REST_SECONDS
    assert ex.due(walking=True, only_haste=True, fighting=True) == "F3"


def test_spell_buff_when_its_icon_is_missing() -> None:
    clock = Clock()
    spell = replace(ALL, spell_buff=True)
    assert extras(spell, clock).due(walking=False) == "F6"
    assert extras(spell, clock, "spell_buff").due(walking=False) is None
    assert extras(spell, clock, pictures=("hungry",)).due(walking=False) is None  # no picture


def test_player_timer_alarm_refill_and_reset() -> None:
    clock = Clock()
    config = ExtrasConfig(player_minutes=1.0, player_refill=True, player_alarm=True)
    e = extras(config, clock)
    here = WorldState(players=("abc",))
    e.observe(here)
    clock.now = 59.0
    e.observe(here)
    assert e.alarm() is None and not e.refill_due
    clock.now = 60.0
    e.observe(here)
    assert e.alarm() == "player in sight over 1 min" and e.refill_due
    clock.now = 61.0
    e.observe(here)
    assert not e.refill_due  # once, at the limit
    clock.now = 120.0  # gone 59 s: the timer stays
    e.observe(WorldState())
    assert e.staying
    clock.now = 121.0  # gone 60 s: reset
    e.observe(WorldState())
    assert not e.staying and e.alarm() is None


def test_zero_minutes_alarms_as_soon_as_a_player_is_listed() -> None:
    e = extras(ExtrasConfig(player_minutes=0, player_alarm=True), Clock())
    assert e.alarm() is None
    e.observe(WorldState(players=("abc",)))
    assert e.alarm() == "player in sight over 0 min"


def test_pm_alarm() -> None:
    clock = Clock()
    assert extras(ExtrasConfig(pm_alarm=True), clock, "pm").alarm() == "private message"
    assert extras(ExtrasConfig(), clock, "pm").alarm() is None


def test_a_received_pm_is_found_by_its_light_blue() -> None:
    frame = np.full((40, 200, 3), 70, np.uint8)
    assert not pm_shown(frame)
    frame[30:38, 5:15] = PM_RGB  # 80 pixels: one short chat line has ~490
    assert pm_shown(frame)
    e = Extras(ExtrasConfig(pm_alarm=True), grab=lambda: frame, clock=Clock(), pictures={})
    e.observe(WorldState())
    assert e.alarm() == "private message"


def test_an_unread_pm_tab_is_found_by_its_red_name_right_of_npcs() -> None:
    npcs = cv2.imread(str(NPCS_TAB), cv2.IMREAD_GRAYSCALE)
    assert npcs is not None
    frame = np.full((300, 600, 3), 70, np.uint8)
    h, w = npcs.shape
    frame[250 : 250 + h, 300 : 300 + w][np.asarray(npcs) > 0] = 0
    frame[252:260, 200:290] = TAB_RED  # a channel left of NPCs unread: no alarm
    assert not pm_shown(frame, npcs)
    frame[252:260, 380:400] = TAB_RED  # the tab right of NPCs: a new private message
    assert pm_shown(frame, npcs)
    assert not pm_shown(frame)


def test_an_extra_on_needs_a_hotkey() -> None:
    with pytest.raises(ValueError):
        ExtrasConfig(food=True).validate()
    with pytest.raises(ValueError):
        ExtrasConfig(player_minutes=-1).validate()


def test_find_icons_and_scan_once_a_second() -> None:
    rng = np.random.default_rng(1)
    frame = rng.integers(0, 255, (60, 80, 3), dtype=np.uint8)
    pictures = {
        "hungry": frame[10:20, 30:45].copy(),
        "pm": rng.integers(0, 255, (10, 10, 3), dtype=np.uint8),
    }
    assert locate(frame, pictures["hungry"]) == (30, 10)
    assert locate(frame, pictures["pm"]) is None
    clock, grabs = Clock(), []

    def grab() -> np.ndarray:
        grabs.append(1)
        return frame

    e = Extras(ALL, grab=grab, clock=clock, pictures=pictures)
    e.observe(WorldState())  # searches hungry
    clock.now = 0.5
    e.observe(WorldState())
    assert e.icons == {"hungry"} and len(grabs) == 1
    clock.now = 1.0
    e.observe(WorldState())  # hungry at its spot, pm searched
    assert e.icons == {"hungry"} and len(grabs) == 2
    frame[10:20, 30:45] = 0  # no longer hungry
    clock.now = 2.0
    e.observe(WorldState())
    assert e.icons == frozenset()


def test_the_background_scan_never_holds_the_tick_and_sees_the_same() -> None:
    """A whole-window search (236 ms live) runs on a worker; the icons it finds are
    the in-tick scan's, taken at the next observe after it is done."""
    import threading
    import time

    rng = np.random.default_rng(1)
    frame = rng.integers(0, 255, (60, 80, 3), dtype=np.uint8)
    pictures = {"hungry": frame[10:20, 30:45].copy()}
    gate = threading.Event()
    clock = Clock()
    e = Extras(ALL, grab=lambda: frame, clock=clock, pictures=pictures, background=True)
    scan = e._scan

    def slow(frame: np.ndarray) -> frozenset[str]:
        gate.wait(5)
        return scan(frame)

    e._scan = slow  # type: ignore[method-assign]
    started = time.monotonic()
    e.observe(WorldState())
    assert time.monotonic() - started < 0.5 and e.icons == frozenset()  # still looking
    gate.set()
    assert e._scan_job is not None
    e._scan_job.result(5)
    e.observe(WorldState())
    assert e.icons == {"hungry"}


def test_screenshots_keep_the_newest(tmp_path: Path) -> None:
    for i in range(3):
        (tmp_path / f"2026010{i}-000000.png").write_bytes(b"")
    save_screenshot(np.zeros((4, 4, 3), np.uint8), tmp_path, keep=2)
    names = sorted(p.name for p in tmp_path.glob("*.png"))
    assert len(names) == 2 and names[0] == "20260102-000000.png"


def test_a_switched_on_extras_picture_is_searched_every_scan() -> None:
    # 2026-11-21: taking turns with all 7 pictures, a just-hasted character was
    # "not hasted" for up to 7 s and the haste was cast 4 times.
    rng = np.random.default_rng(1)
    pictures = {n: rng.integers(0, 255, (10, 10, 3), np.uint8) for n in ICONS}
    frame = np.zeros((200, 300, 3), np.uint8)
    frame[40:50, 60:70] = pictures["haste"]
    clock = Clock()
    config = ExtrasConfig(haste=True, haste_hotkey="F7")
    e = Extras(config, grab=lambda: frame, clock=clock, pictures=pictures)
    e.observe(WorldState())
    assert "haste" in e.icons  # the first scan finds it
    assert e.due(walking=True) is None  # hasted: no cast


def test_haste_waits_for_its_mana() -> None:
    clock = Clock()
    config = ExtrasConfig(haste=True, haste_hotkey="F7", haste_min_mana=60)
    e = extras(config, clock)
    assert e.due(walking=True, mana=30) is None  # not enough mana: no press
    assert e.due(walking=True, mana=60) == "F7"


def test_no_haste_at_low_hp() -> None:
    # 2026-12-30: five casts in the 20 s before a death took the heals' mana.
    e = extras(ExtrasConfig(haste=True, haste_hotkey="F7", haste_min_mana=60), Clock())
    for hp, key in ((59.0, None), (6.0, None), (60.0, "F7"), (0.0, "F7")):  # 0: not read
        assert e.due(walking=True, only_haste=True, mana=200, fighting=True, hp=hp) == key, hp


def test_a_ring_switched_off_is_pressed_until_the_slot_shows_empty() -> None:
    # owner 2026-11-28: one press left the ring on.
    from moonlight.extras.extras import PRESS_GAP, Extras, ExtrasConfig

    clock = Clock()
    extras = Extras(ExtrasConfig(), grab=None, clock=clock)
    extras.take_ring_off("F9")
    assert extras.due(walking=False, only_haste=True) == "F9"  # in fights too
    extras.pressed("F9")
    assert extras.due(walking=False) is None  # the icon takes a moment
    clock.now += PRESS_GAP * 2
    assert extras.due(walking=False) == "F9"  # still on: again
    extras.pressed("F9")
    extras.icons = frozenset({"ring_empty"})
    clock.now += PRESS_GAP * 2
    assert extras.due(walking=False) is None  # off now
    extras.icons = frozenset()
    assert extras.due(walking=False) is None


def test_the_ring_state_is_remembered(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from moonlight.extras.extras import forget_ring, remember_ring, remembered_ring

    path = tmp_path / "ring.txt"
    assert remembered_ring(path) is None
    remember_ring(True, path)
    assert remembered_ring(path) is True
    remember_ring(False, path)
    assert remembered_ring(path) is False
    forget_ring(path)
    assert remembered_ring(path) is None
