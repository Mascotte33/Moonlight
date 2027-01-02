"""Offline tests for normal or strong potions by the character's level."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.cavebot.route import Waypoint
from moonlight.core.client_hotkeys import bot_keys
from moonlight.core.config import BotConfig
from moonlight.core.potion_tier import PotionTier
from moonlight.core.state import Position, WorldState
from moonlight.healing.healing import HealingConfig, HealingDecision, HealingRule
from moonlight.perception.potions import PotionCounter
from moonlight.refill.refill import RefillConfig, supplies_low
from tests.test_cavebot import Sim, SteppedClicker, run_until, walk
from tests.test_potions import slot


def tier(level: Callable[[], int | None]) -> PotionTier:
    return PotionTier(level, "ctrl+F3", "ctrl+F4", 50)


@pytest.mark.parametrize(("level", "strong"), [(49, False), (50, True), (61, True), (None, False)])
def test_strong_potions_start_at_level_50(level: int | None, strong: bool) -> None:
    t = tier(lambda: level)
    word = "strong " if strong else ""
    assert t.strong is strong
    # the rule holds whichever kind the route's buy list names
    for name in ("mana potion", "strong mana potion"):
        assert t.item(name) == f"{word}mana potion"
    assert t.item("health potion") == f"{word}health potion"
    assert t.item("great mana potion") == "great mana potion" and t.item("rope") == "rope"
    assert t.hotkey("mana", "F4") == ("ctrl+F4" if strong else "F4")


def test_without_both_strong_keys_nothing_changes() -> None:
    t = PotionTier(lambda: 61, "ctrl+F3", "")
    assert not t.strong
    assert t.item("strong mana potion") == "strong mana potion"
    assert t.hotkey("health", "F3") == "F3"


def test_an_unread_level_in_the_depot_changes_nothing() -> None:
    levels: list[int | None] = [61, None, 46]
    t = tier(lambda: levels.pop(0))
    assert t.strong
    assert t.pick_in_depot() == []  # strong potions must not go away on a bad look
    assert t.strong
    assert t.pick_in_depot() == ["strong health potion", "strong mana potion"]
    assert not t.strong


@pytest.mark.parametrize(
    ("level", "health", "mana"), [(46, "F3", "F4"), (61, "ctrl+F3", "ctrl+F4")]
)
def test_healing_presses_the_keys_of_the_level(level: int, health: str, mana: str) -> None:
    rules = (
        HealingRule("spell", "F1", hp_below_percent=50.0),
        HealingRule("potion", "F3", hp_below_percent=50.0),
        HealingRule("potion", "F4", mp_below_percent=50.0),
    )
    healer = HealingDecision(HealingConfig(rules=rules), potion_key=tier(lambda: level).hotkey)
    state = WorldState(client_focused=True, screen_ok=True)
    state.hp_percent, state.mp_percent = 40.0, 40.0
    assert [a.hotkey for a in healer.decide(state)] == ["F1", health]
    state.hp_percent = 90.0  # healed: now the mana potion's turn
    assert [a.hotkey for a in healer.decide(state)] == [mana]


def save_slot(folder: Path, name: str, pic: np.ndarray) -> None:
    alpha = np.full(pic.shape[:2], 255, np.uint8)
    alpha[22:, 4:] = 0  # the count
    folder.mkdir(exist_ok=True)
    cv2.imwrite(str(folder / name), np.dstack([cv2.cvtColor(pic, cv2.COLOR_RGB2BGR), alpha]))


def test_only_the_potions_of_the_level_are_counted(tmp_path: Path) -> None:
    save_slot(tmp_path / "mana", "mana_potion.png", slot(1, "105"))
    save_slot(tmp_path / "mana", "strong_mana_potion.png", slot(2, "88"))
    frame = np.zeros((300, 400, 3), np.uint8)
    frame[200:231, 50:85], frame[200:231, 100:135] = slot(1, "105"), slot(2, "88")
    level = [46]
    t = tier(lambda: level[0])
    counter = PotionCounter(lambda: frame, tmp_path, strong=t.strong_for)
    assert counter.counts()["mana"] == 105
    level[0] = 50
    t.pick_in_depot()
    assert counter.counts()["mana"] == 88
    assert PotionCounter(lambda: frame, tmp_path).counts()["mana"] == 105


def test_a_level_up_in_a_hunt_changes_nothing_until_the_depot() -> None:
    """2026-12-30: level 50 between two fights, and the mana potions were gone."""
    level = [49]
    t = tier(lambda: level[0])
    low = supplies_low(
        RefillConfig(mana_potions_below=10), lambda: np.zeros((60, 60, 3), np.uint8), lambda: {}, t
    )
    assert low is not None and t.hotkey("mana", "F4") == "F4"
    level[0] = 50
    low()
    assert t.hotkey("mana", "F4") == "F4" and t.hotkey("health", "F3") == "F3"
    assert t.item("mana potion") == "mana potion"  # nor does a shop
    assert t.pick_in_depot() == ["health potion", "mana potion"]
    assert t.hotkey("mana", "F4") == "ctrl+F4" and t.item("mana potion") == "strong mana potion"


@pytest.mark.parametrize(
    ("strong", "normal", "key"),
    [(0, 70, "F4"), (12, 70, "F4"), (90, 70, "ctrl+F4"), (0, 0, "ctrl+F4"), (None, 70, "ctrl+F4")],
)
def test_a_start_picks_the_potions_he_carries(
    strong: int | None, normal: int | None, key: str
) -> None:
    def stock(is_strong: bool) -> dict[str, int | None]:
        return {"health": 36, "mana": strong if is_strong else normal}

    t = PotionTier(lambda: 50, "ctrl+F3", "ctrl+F4", 50, stock=stock)
    assert t.hotkey("mana", "F4") == key
    assert t.hotkey("health", "F3") == "ctrl+F3"
    assert t.item("mana potion") == ("mana potion" if key == "F4" else "strong mana potion")
    t.pick_in_depot()
    assert t.hotkey("mana", "F4") == "ctrl+F4"


def test_with_an_unread_level_he_drinks_what_he_carries() -> None:
    """2026-12-31: the Skills window scrolled down, only strong potions on him."""
    now, counted = [0.0], []
    carried: dict[bool, dict[str, int | None]] = {
        True: {"health": None, "mana": 0},
        False: {"health": 5, "mana": 0},
    }

    def stock(strong: bool) -> dict[str, int | None]:
        counted.append(strong)
        return carried[strong]

    levels: list[int | None] = [None]
    t = PotionTier(lambda: levels[0], "ctrl+F3", "ctrl+F4", 50, clock=lambda: now[0], stock=stock)
    assert t.hotkey("mana", "F4") == "F4"
    carried[True] = {"health": 5, "mana": 30}
    now[0] = 30.0
    assert t.hotkey("mana", "F4") == "F4" and len(counted) == 2  # a count holds the tick
    now[0] = 61.0
    assert t.hotkey("mana", "F4") == "ctrl+F4" and t.hotkey("health", "F3") == "F3"
    carried[False] = {"health": 5, "mana": 90}
    now[0] = 200.0
    assert t.hotkey("mana", "F4") == "ctrl+F4"  # never another kind in a hunt
    levels[0] = 46
    now[0] = 206.0
    assert t.hotkey("mana", "F4") == "F4"  # the level reads again: it decides


def test_another_account_is_picked_again() -> None:
    level = [49]
    t = tier(lambda: level[0])
    assert not t.strong
    level[0] = 66
    assert not t.strong
    t.forget()
    assert t.strong


def shop(
    monkeypatch: pytest.MonkeyPatch,
    level: int,
    row: Callable[[str], tuple[int, int] | None],
) -> Sim:
    import moonlight.cavebot.cavebot as cb

    clicker = SteppedClicker()
    monkeypatch.setattr(cb, "find_chat", lambda frame: (
        [c[0] for c in clicker.clicks].count((500, 600)) % 2 == 0, (500, 600)))  # fmt: skip
    monkeypatch.setattr(cb, "find_picture", lambda frame, path: (700, 400))
    monkeypatch.setattr(cb, "find_item_row", lambda frame, at, item: row(item))
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "trade"), walk(110, 100)], Position(100, 100, 7),
              frames=lambda: frame, clicker=clicker, potion_tier=tier(lambda: level))  # fmt: skip
    sim.route.buy = [("strong mana potion", 80), ("health potion", 80)]
    return sim


def typed(sim: Sim) -> str:
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    return "".join(" " if k == "space" else k for k in keys)


@pytest.mark.parametrize(
    ("level", "items"),
    [(46, ["mana potion", "health potion"]), (61, ["strong mana potion", "strong health potion"])],
)
def test_the_trade_buys_the_potions_of_the_level(
    monkeypatch: pytest.MonkeyPatch, level: int, items: list[str]
) -> None:
    looked: list[str] = []

    def row(item: str) -> tuple[int, int]:
        looked.append(item)
        return 753, 444

    sim = shop(monkeypatch, level, row)
    sim.bot.start()
    run_until(sim, 60)
    assert sim.route.current == 1 and looked == items
    assert typed(sim).count("strong") == (2 if level >= 50 else 0)
    assert not sim.bot.talking


def test_a_search_that_shows_nothing_is_typed_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-29: the search box came out empty and the trade waited for good."""
    sim: Sim

    def row(item: str) -> tuple[int, int] | None:
        return (753, 444) if typed(sim).count(item) >= 2 or "mana" in item else None

    sim = shop(monkeypatch, 46, row)
    sim.bot.start()
    run_until(sim, 5)
    assert sim.bot.talking
    run_until(sim, 90)
    assert sim.route.current == 1
    assert typed(sim).count("health potion") == 2 and typed(sim).count("mana potion") == 1


def test_the_strong_keys_are_offered_for_the_client() -> None:
    from dataclasses import replace

    cfg = replace(
        BotConfig.default(), strong_health_hotkey="ctrl+F3", strong_mana_hotkey="ctrl+F4"
    ).validate()
    offered = {k.combo: k.suggested for k in bot_keys(cfg)}
    assert offered["ctrl+F3"] == "strong health potion"
    assert offered["ctrl+F4"] == "strong mana potion"
    assert "ctrl+F3" not in {k.combo for k in bot_keys(BotConfig.default())}


def test_the_pick_at_a_start_runs_beside_the_tick() -> None:
    """2027-01-02 13:24:01: the first potion held the tick 1.8 s, a walk key down."""
    threads: list[threading.Thread] = []

    def level() -> int:
        threads.append(threading.current_thread())
        return 50

    t = tier(level)
    t.pick_ahead()
    t.pick_ahead()
    assert t.hotkey("mana", "F4") == "ctrl+F4"
    assert len(threads) == 1 and threads[0] is not threading.main_thread()


def test_a_failed_pick_ahead_is_picked_in_the_tick() -> None:
    answers: Iterator[Exception | int] = iter([RuntimeError("no screen"), 50])

    def level() -> int:
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    t = tier(level)
    t.pick_ahead()
    assert t.hotkey("mana", "F4") == "ctrl+F4"
