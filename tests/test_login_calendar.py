"""The reward calendar after a login: every reward taken, the calendar closed."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pytest

from moonlight.hardware.input import FakeInput
from moonlight.perception import reward_calendar
from moonlight.scripts import login_calendar
from moonlight.scripts.login_calendar import run_now, take_rewards
from tests.test_rotation import play, setup

FRAME = np.zeros((4, 4, 3), np.uint8)


class Calendar:
    """A fake client: a calendar with open rewards, and the replace question."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, rewards: int = 1) -> None:
        self.now = 0.0
        self.opens_at = 2.0
        self.closed = False
        self.asking = False
        self.asks = False
        self.takes = True
        self.close_works = True
        self.rewards = rewards
        self.clicked: list[tuple[int, int]] = []
        self.keys: list[str] = []
        shows = self.shows
        monkeypatch.setattr(reward_calendar, "calendar_at", lambda f: (1, 1) if shows() else None)
        monkeypatch.setattr(
            reward_calendar,
            "claim_buttons",
            lambda f: [(10 + i, 10) for i in range(self.rewards)] if shows() else [],
        )
        monkeypatch.setattr(
            reward_calendar, "close_button", lambda f: (99, 99) if shows() else None
        )
        monkeypatch.setattr(
            reward_calendar, "yes_button", lambda f: (50, 50) if self.asking else None
        )

    def shows(self) -> bool:
        return self.now >= self.opens_at and not self.closed and not self.asking

    def click(self, x: int, y: int) -> list[Callable[[], object]]:
        return [lambda: self._click(x, y)]

    def _click(self, x: int, y: int) -> None:
        self.clicked.append((x, y))
        if (x, y) == (99, 99):
            self.closed = self.close_works
        elif (x, y) == (50, 50):
            self.asking, self.rewards = False, self.rewards - 1
        elif self.asks:
            self.asking = True
        elif self.takes:
            self.rewards -= 1

    def press(self, key: str) -> list[Callable[[], object]]:
        def send() -> None:
            self.keys.append(key)
            self.closed = True

        return [send]

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def run(self) -> int:
        steps = take_rewards(lambda: FRAME, self.click, self.press, clock=lambda: self.now)
        return run_now(steps, self.sleep)


def test_every_reward_is_taken_and_the_calendar_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Calendar(monkeypatch, rewards=2)
    assert c.run() == 2
    assert c.clicked == [(10, 10), (10, 10), (99, 99)] and c.closed and not c.keys


def test_the_replace_question_is_answered_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Calendar(monkeypatch)
    c.asks = True
    assert c.run() == 1
    assert c.clicked == [(10, 10), (50, 50), (99, 99)] and c.closed


def test_a_calendar_with_nothing_to_take_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Calendar(monkeypatch, rewards=0)
    assert c.run() == 0 and c.clicked == [(99, 99)]


def test_no_calendar_goes_on_after_the_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Calendar(monkeypatch)
    c.opens_at = 1e9
    assert c.run() == 0 and not c.clicked
    assert login_calendar.OPEN_WAIT <= c.now < login_calendar.OPEN_WAIT + 1


def test_a_claim_that_does_not_take_still_closes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Calendar(monkeypatch)
    c.takes = False
    assert c.run() == 0
    assert c.clicked == [(10, 10), (99, 99)] and c.closed


def test_esc_when_close_does_not_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    c = Calendar(monkeypatch, rewards=0)
    c.close_works = False
    c.run()
    assert c.clicked == [(99, 99)] * login_calendar.CLOSE_TRIES and c.keys == ["esc"]


def test_the_switch_takes_the_reward_before_the_route_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 2026-12-29 23:02: the calendar opened after the switch, nothing walked.
    c = Calendar(monkeypatch)
    c.opens_at = 0.0
    r, rot, clock, client = setup(tmp_path, 100, restart=False)
    from moonlight.scripts.scripts import Bot

    monkeypatch.setattr(Bot, "sees_screen", property(lambda self: True))
    monkeypatch.setattr(Bot, "grab", lambda self: FRAME)
    monkeypatch.setattr(Bot, "click", lambda self, x, y: c.click(x, y))
    taken: list[tuple[str, int]] = []
    rot.on_rewards = lambda login, n: taken.append((login, n))
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5)
    play(r, inp, clock, False, 20)
    assert not c.clicked  # nothing on the login screen
    play(r, inp, clock, True, 10)
    assert c.clicked == [(10, 10), (99, 99)] and c.closed
    assert taken == [("d_e-f@x.io", 1)] and r.running is None and r.from_start
