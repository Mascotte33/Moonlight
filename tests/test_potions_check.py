"""The depot's potion check, with a fake depot: stacks leave the backpack when dragged."""

from __future__ import annotations

from typing import Any, cast

import numpy as np
import pytest

import moonlight.scripts.potions as potions
from moonlight.scripts.scripts import Bot

STASH_AT = (900, 500)


class Depot:
    """Stands in for the script's ``Bot``."""

    def __init__(
        self, stacks: dict[str, int], old: list[str], *, at_locker: bool = True, full: bool = False
    ) -> None:
        self.stacks, self.old, self.full = stacks, old, full
        self.at_locker, self.open, self.picked = at_locker, False, False
        self.notices: list[str] = []
        self.drags = 0

    def grab(self) -> np.ndarray:
        return np.zeros((1, 1, 3), np.uint8)

    def locker(self) -> tuple[int, int] | None:
        return (600, 300) if self.at_locker else None

    def pick_potions(self) -> list[str]:
        self.picked = True
        return self.old

    def find_in_backpacks(self, item: str) -> list[tuple[int, int]]:
        return [(1400, 300 + 37 * i) for i in range(self.stacks.get(item, 0))]

    def click(self, x: int, y: int, right: bool = False) -> list[object]:
        assert (x, y) == (600, 300) and right
        self.open = True
        return []

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> list[object]:
        assert end == STASH_AT
        self.drags += 1
        name = next(n for n in self.old if start in self.find_in_backpacks(n))
        if not self.full:
            self.stacks[name] -= 1
        return []

    def notice(self, text: str) -> None:
        self.notices.append(text)


def check(monkeypatch: pytest.MonkeyPatch, depot: Depot) -> None:
    monkeypatch.setattr(
        potions, "find_picture", lambda _frame, _path: STASH_AT if depot.open else None
    )
    list(potions.potions_check(cast(Bot, cast(Any, depot))))


OLD = ["health potion", "mana potion"]


def test_the_old_potions_go_into_the_stash(monkeypatch: pytest.MonkeyPatch) -> None:
    depot = Depot({"health potion": 2, "mana potion": 1, "strong mana potion": 1}, OLD)
    check(monkeypatch, depot)
    assert depot.stacks == {"health potion": 0, "mana potion": 0, "strong mana potion": 1}
    assert depot.drags == 3 and depot.notices == []


def test_nothing_changes_away_from_a_locker(monkeypatch: pytest.MonkeyPatch) -> None:
    depot = Depot({"health potion": 2}, OLD, at_locker=False)
    check(monkeypatch, depot)
    assert not depot.picked and depot.drags == 0


def test_the_locker_stays_closed_with_no_old_potions(monkeypatch: pytest.MonkeyPatch) -> None:
    depot = Depot({"strong mana potion": 2}, OLD)
    check(monkeypatch, depot)
    assert depot.picked and not depot.open and depot.drags == 0


def test_a_stash_that_takes_nothing_is_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    depot = Depot({"health potion": 1}, OLD, full=True)
    check(monkeypatch, depot)
    assert depot.drags == potions.SAME_TRIES
    assert depot.notices == ["health potion not deposited"]
