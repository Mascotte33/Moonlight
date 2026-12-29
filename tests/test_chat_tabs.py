"""Chat tab clicks: only for unread private messages, never in a fight, nothing typed."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

import numpy as np
import pytest

from moonlight.chat.panel import LOCAL, Tab, Tabs
from moonlight.chat.tabs import GAP, OTHER_TAB_SECONDS, REST_SECONDS, TRIES
from moonlight.core.loop import AFTER_FIGHT_HOLD_SECONDS, DecisionModules
from moonlight.core.state import Monster
from moonlight.extras.extras import Extras, ExtrasConfig
from moonlight.hardware.clicker import ClickController
from moonlight.hardware.input import FakeInput
from moonlight.perception.cursor import CursorReader
from tests.test_loop import FakeClock, make_loop, make_state

LOCAL_TAB = Tab(LOCAL, (106, 847))
LOG = Tab("Server Log", (202, 847))
NPCS = Tab("NPCs", (298, 847))
PM = Tab("Some Player", (394, 847))
PM2 = Tab("Other Player", (490, 847))
GUILD = Tab("The Guild", (586, 847))


@dataclass
class Chat:
    """The chat log's place: what the last look saw."""

    tabs: Tabs | None = None
    in_town: bool = False

    def look(self, _frame: np.ndarray) -> None: ...


class Bot:
    def __init__(self, *, absolute: bool = True, chat_tabs: bool = True, active: bool = True):
        self.clock = FakeClock()
        self.clock.advance(100.0)
        self.input = FakeInput()
        self.clicks: list[tuple[int, int]] = []
        clicker = ClickController(
            self.input,
            CursorReader(),
            lambda: np.zeros((10, 10, 3), np.uint8),
            screen=(0, 0, 1680, 1050) if absolute else None,
            clock=self.clock,
            sleep_fn=self.clock.sleep,
        )
        self.clicker = clicker
        ask = clicker.request

        def request(target: tuple[int, int], **kw: Any) -> None:
            self.clicks.append(target)
            ask(target, **kw)

        clicker.request = request  # type: ignore[method-assign]
        self.cavebot = MagicMock(
            alarm=None, notice=None, talking=False, hand_busy=False, near_floor_change=False
        )
        self.cavebot.is_active.return_value = active
        self.cavebot.holds_attacks.return_value = False
        self.cavebot.luring.return_value = False
        self.cavebot.waits_for_script = False
        self.cavebot.in_town_part.return_value = False
        self.cavebot.standing_is_meant.return_value = True
        self.cavebot.creature_in_the_way_clicked_until = 0.0
        self.cavebot.potions_bought_at = None
        self.cavebot.shopping = False
        self.chat = Chat()
        self.state = make_state()
        extras = Extras(ExtrasConfig(chat_tabs=chat_tabs), clock=self.clock, pictures={})
        modules = DecisionModules(
            extras=extras,
            cavebot=self.cavebot,
            clicker=clicker,
            chat=self.chat,  # type: ignore[arg-type]
        )
        self.loop, _ = make_loop(self.state, self.input, clock=self.clock, modules=modules)

    def see(
        self,
        open_tab: Tab,
        *unread: Tab,
        chat_on: bool = False,
        private: bool | None = None,
        after: float = GAP * 2,
    ) -> list[tuple[int, int]]:
        """Two looks that agree, the first *after* seconds; the clicks they brought."""
        first = self.look(open_tab, *unread, chat_on=chat_on, private=private, after=after)
        return first + self.look(open_tab, *unread, chat_on=chat_on, private=private)

    def look(
        self,
        open_tab: Tab | None,
        *unread: Tab,
        chat_on: bool = False,
        private: bool | None = None,
        after: float = 1.0,
    ) -> list[tuple[int, int]]:
        """One new look *after* seconds, one tick; the clicks it brought."""
        self.clock.advance(after)
        self.chat.tabs = Tabs(self.clock(), open_tab, unread, LOCAL_TAB, chat_on, private)
        return self.tick()

    def tick(self) -> list[tuple[int, int]]:
        self.clicks.clear()
        self.clock.advance(0.05)
        self.loop.tick()
        return list(self.clicks)


def test_an_unread_private_message_is_opened_then_local_chat_again() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB, LOG, PM) == [PM.centre]
    assert bot.see(PM, LOG, private=True) == [LOCAL_TAB.centre]
    assert bot.see(LOCAL_TAB, LOG) == []


def test_nothing_is_typed() -> None:
    bot = Bot()
    bot.see(LOCAL_TAB, PM)
    bot.see(PM, private=True)
    bot.see(LOCAL_TAB)
    sent = bot.input.sent_lines
    assert len([line for line in sent if line.startswith("C")]) == 2
    assert all(line.split()[0] in ("A", "C") for line in sent)  # pointer moves and clicks only


def test_no_click_without_an_unread_private_message() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB) == []
    assert bot.see(LOCAL_TAB, LOG, NPCS, Tab("Loot", (1, 1)), Tab("Advertising", (2, 2))) == []
    assert bot.see(LOCAL_TAB, after=600) == []


def test_two_unread_private_messages_are_both_opened_before_local_chat() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB, PM, PM2) == [PM.centre]
    assert bot.see(PM, PM2, private=True) == [PM2.centre]
    assert bot.see(PM2, private=True) == [LOCAL_TAB.centre]


@pytest.mark.parametrize(
    ("field", "fight", "calm"),
    [
        ("selected_target", Monster(name="Wolf"), None),  # attacking it
        ("monsters", (Monster(name="Wolf"),), ()),  # one near, not selected yet
        ("attacked_by_player", True, False),
    ],
)
def test_no_click_during_a_fight_then_once_it_is_over(field: str, fight: Any, calm: Any) -> None:
    bot = Bot()
    setattr(bot.state, field, fight)
    assert bot.see(LOCAL_TAB, PM) == []
    assert bot.see(LOCAL_TAB, PM) == []
    setattr(bot.state, field, calm)
    bot.see(LOCAL_TAB)  # the fight ends; it waits for the next monster
    assert bot.see(LOCAL_TAB, PM) == [PM.centre]


def test_no_way_back_to_local_chat_in_a_fight_either() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB, PM) == [PM.centre]
    bot.cavebot.luring.return_value = True  # walking to a lure waypoint
    assert bot.see(PM, private=True) == []
    bot.cavebot.luring.return_value = False
    assert bot.see(PM, private=True) == [LOCAL_TAB.centre]


def test_right_after_a_fight_it_waits_for_the_next_monster() -> None:
    bot = Bot()
    bot.see(LOCAL_TAB)
    bot.loop._fight_ended_at = bot.clock() + GAP * 2
    assert bot.see(LOCAL_TAB, PM) == []
    assert bot.see(LOCAL_TAB, PM, after=AFTER_FIGHT_HOLD_SECONDS) == [PM.centre]


@pytest.mark.parametrize("busy", ["hand_busy", "near_floor_change", "shopping"])
def test_no_click_in_a_talk_a_drag_or_at_the_stairs(busy: str) -> None:
    bot = Bot()
    setattr(bot.cavebot, busy, True)
    assert bot.see(LOCAL_TAB, PM) == []


def test_no_click_while_someone_types() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB, PM, chat_on=True) == []
    assert bot.see(PM, chat_on=True, after=OTHER_TAB_SECONDS * 2) == []


@pytest.mark.parametrize("off", [{"chat_tabs": False}, {"active": False}, {"absolute": False}])
def test_no_click_when_switched_off_without_a_route_or_with_a_slow_mouse(
    off: dict[str, bool],
) -> None:
    assert Bot(**off).see(LOCAL_TAB, PM) == []


def test_no_click_when_paused_or_the_client_is_not_in_front() -> None:
    bot = Bot()
    bot.loop.paused = True
    assert bot.see(LOCAL_TAB, PM) == []
    bot.loop.paused = False
    bot.state.client_focused = False
    assert bot.see(LOCAL_TAB, PM) == []
    bot.state.client_focused = True
    assert bot.see(LOCAL_TAB, PM) == [PM.centre]


def test_a_click_that_could_not_go_out_is_not_left_waiting() -> None:
    bot = Bot()
    bot.clicker._still_until = float("inf")  # the cursor rests after another click
    bot.see(LOCAL_TAB, PM)
    assert not bot.clicker.busy
    assert not [line for line in bot.input.sent_lines if line.startswith("C")]


def test_the_npcs_tab_left_open_by_a_talk_gives_way_to_local_chat_on_the_hunt() -> None:
    bot = Bot()
    bot.cavebot.in_town_part.return_value = True
    assert bot.see(NPCS) == []
    assert bot.see(NPCS, after=OTHER_TAB_SECONDS) == []  # the next talk needs it
    bot.cavebot.in_town_part.return_value = False
    assert bot.see(NPCS) == [LOCAL_TAB.centre]


def test_an_unread_private_message_is_opened_from_the_npcs_tab_in_the_depot() -> None:
    bot = Bot()
    bot.cavebot.in_town_part.return_value = True
    assert bot.see(NPCS, PM) == [PM.centre]
    assert bot.see(PM, private=True) == [LOCAL_TAB.centre]


def test_a_channel_with_any_name_is_opened_once_only() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB, GUILD) == [GUILD.centre]
    assert bot.see(GUILD, private=False) == [LOCAL_TAB.centre]
    assert bot.see(LOCAL_TAB, GUILD) == []


def test_it_looks_again_before_the_next_click_and_never_uses_an_old_look() -> None:
    bot = Bot()
    assert bot.see(LOCAL_TAB, PM) == [PM.centre]
    bot.clock.advance(GAP)
    assert bot.tick() == []  # no new look yet
    old = Bot()
    old.chat.tabs = Tabs(old.clock(), LOCAL_TAB, (PM,), LOCAL_TAB, False)
    old.clock.advance(10)
    assert old.tick() == []


def test_a_tab_that_does_not_open_is_left_alone_for_a_while() -> None:
    bot = Bot()
    for _ in range(TRIES):
        assert bot.see(LOCAL_TAB, PM) == [PM.centre]
    assert bot.see(LOCAL_TAB, PM) == []
    assert bot.see(LOCAL_TAB, PM, after=REST_SECONDS) == [PM.centre]


def in_a_shop() -> Bot:
    bot = Bot()
    bot.cavebot.in_town_part.return_value = True
    bot.cavebot.hand_busy = True  # the talk and the trade
    assert bot.see(NPCS) == []
    assert bot.see(NPCS, after=OTHER_TAB_SECONDS * 2) == []
    bot.cavebot.hand_busy = False
    return bot


def test_local_chat_comes_back_in_town_once_the_potions_are_bought() -> None:
    bot = in_a_shop()
    bot.cavebot.potions_bought_at = bot.clock()
    assert bot.see(NPCS, after=1.0) == [LOCAL_TAB.centre]
    assert bot.see(LOCAL_TAB) == []
    assert bot.see(NPCS) == []  # a later talk in town: that purchase is dealt with


def test_a_failed_purchase_waits_for_the_hunt() -> None:
    bot = in_a_shop()
    assert bot.see(NPCS, after=1.0) == []
    assert bot.see(NPCS, after=OTHER_TAB_SECONDS) == []
    bot.cavebot.in_town_part.return_value = False
    assert bot.see(NPCS) == [LOCAL_TAB.centre]


def test_a_look_from_before_the_purchase_ended_does_not_count() -> None:
    bot = in_a_shop()
    bot.chat.tabs = Tabs(bot.clock(), NPCS, (), LOCAL_TAB, False)
    bot.clock.advance(1.0)
    bot.cavebot.potions_bought_at = bot.clock()
    assert bot.tick() == []
    bot.chat.tabs = Tabs(bot.clock() - 2.0, LOCAL_TAB, (), LOCAL_TAB, False)
    assert bot.tick() == []
    assert bot.see(NPCS, after=1.0) == [LOCAL_TAB.centre]


def test_an_unread_private_message_is_read_before_local_chat_after_the_shop() -> None:
    bot = in_a_shop()
    bot.cavebot.potions_bought_at = bot.clock()
    assert bot.see(NPCS, PM) == [PM.centre]
    assert bot.see(PM, private=True) == [LOCAL_TAB.centre]
    assert bot.see(LOCAL_TAB) == []


def test_the_click_after_the_shop_is_tried_again_when_the_tab_does_not_open() -> None:
    bot = in_a_shop()
    bot.cavebot.potions_bought_at = bot.clock()
    for _ in range(TRIES):
        assert bot.see(NPCS) == [LOCAL_TAB.centre]
    assert bot.see(NPCS) == []
    assert bot.see(NPCS, after=REST_SECONDS) == [LOCAL_TAB.centre]


@pytest.mark.parametrize("chat_on", [True, False])
def test_after_the_shop_the_limits_still_hold(chat_on: bool) -> None:
    bot = in_a_shop()
    bot.cavebot.potions_bought_at = bot.clock()
    if not chat_on:
        bot.state.monsters = [Monster(name="Wolf")]
    assert bot.see(NPCS, chat_on=chat_on) == []


def test_a_flash_during_the_return_after_a_purchase_does_not_cancel_it() -> None:
    bot = in_a_shop()
    bot.cavebot.potions_bought_at = bot.clock()
    assert bot.look(LOCAL_TAB) == []  # the wrong look of 2026-12-29 13:57
    assert bot.look(NPCS) == []
    assert bot.look(LOCAL_TAB) == []
    assert bot.look(NPCS) == []
    assert bot.look(NPCS) == [LOCAL_TAB.centre]


def test_an_unknown_open_tab_neither_clicks_nor_ends_the_return() -> None:
    bot = in_a_shop()
    bot.cavebot.potions_bought_at = bot.clock()
    for _ in range(5):
        assert bot.look(None, PM) == []
    assert bot.see(NPCS) == [LOCAL_TAB.centre]


def test_a_flash_does_not_restart_the_wait_on_the_hunt() -> None:
    bot = Bot()
    seconds = 0
    assert bot.see(NPCS) == []
    while not bot.look(LOCAL_TAB if seconds % 5 == 4 else NPCS) and seconds < 60:
        seconds += 1
    assert OTHER_TAB_SECONDS - 5 <= seconds <= OTHER_TAB_SECONDS + 5


def test_two_looks_far_apart_do_not_agree() -> None:
    bot = Bot()
    assert bot.look(LOCAL_TAB, PM) == []
    assert bot.look(LOCAL_TAB, PM, after=60) == []
    assert bot.look(LOCAL_TAB, PM) == [PM.centre]
