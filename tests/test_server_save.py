"""Logins wait out Tibia's 10:00 server save and retry while it runs long."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from moonlight.scripts.rotation import (
    RotationConfig,
    german_now,
    login_on_start,
    save_may_run_long,
    save_wait,
)


@pytest.mark.parametrize(
    ("utc", "german"),
    [
        (datetime(2026, 12, 19, 9, 0, tzinfo=UTC), datetime(2026, 12, 19, 10, 0)),  # CET
        (datetime(2026, 7, 1, 8, 0, tzinfo=UTC), datetime(2026, 7, 1, 10, 0)),  # CEST
        (datetime(2026, 3, 29, 0, 59, tzinfo=UTC), datetime(2026, 3, 29, 1, 59)),  # before
        (datetime(2026, 3, 29, 1, 0, tzinfo=UTC), datetime(2026, 3, 29, 3, 0)),  # spring
        (datetime(2026, 10, 25, 0, 59, tzinfo=UTC), datetime(2026, 10, 25, 2, 59)),
        (datetime(2026, 10, 25, 1, 0, tzinfo=UTC), datetime(2026, 10, 25, 2, 0)),  # autumn
    ],
)
def test_german_time_follows_the_eu_clock_change(utc: datetime, german: datetime) -> None:
    assert german_now(utc) == german


def test_the_save_window() -> None:
    day = datetime(2026, 12, 19)
    assert save_wait(day.replace(hour=9, minute=57)) == 0
    assert save_wait(day.replace(hour=9, minute=58)) == 17 * 60
    assert save_wait(day.replace(hour=10, minute=6)) == 9 * 60
    assert save_wait(day.replace(hour=10, minute=15)) == 0
    assert save_may_run_long(day.replace(hour=10, minute=30))
    assert not save_may_run_long(day.replace(hour=10, minute=45))
    assert not save_may_run_long(day.replace(hour=12))


class _World:
    """A fake client and clocks: the game shows once *up_at* (German time) has passed."""

    def __init__(self, start: datetime, up_at: datetime) -> None:
        self.now = 0.0
        self.start, self.up_at = start, up_at
        self.pressed: list[str] = []
        self.logs: list[str] = []

    def wall(self) -> datetime:
        return self.start + timedelta(seconds=self.now)

    def sleep(self, s: float) -> None:
        self.now += s

    def login(self, tmp_path: Path) -> None:
        accounts = tmp_path / "accounts.txt"
        accounts.write_text("aa pw1\n", encoding="utf-8")
        login_on_start(
            RotationConfig(accounts_file=accounts),
            window_open=lambda: True,
            start_client=lambda _exe: None,
            focus_client=lambda: True,
            in_game=lambda: self.wall() >= self.up_at and "enter" in self.pressed,
            press=self.pressed.append,
            quiet=lambda _on: None,
            log_info=self.logs.append,
            sleep=self.sleep,
            clock=lambda: self.now,
            wall=self.wall,
        )


def test_a_start_inside_the_save_waits_for_it_before_typing(tmp_path: Path) -> None:
    w = _World(datetime(2026, 12, 19, 10, 6), up_at=datetime(2026, 12, 19, 10, 12))
    w.login(tmp_path)
    assert w.logs[0] == "login: server save, waiting 9 min"
    assert w.pressed.count("enter") == 2  # one login and one character, after 10:15
    assert w.logs[-1] == "login: in game"


def test_a_save_that_runs_long_is_retried_until_the_game_shows(tmp_path: Path) -> None:
    w = _World(datetime(2026, 12, 19, 10, 16), up_at=datetime(2026, 12, 19, 10, 19))
    w.login(tmp_path)
    assert sum("trying again" in line for line in w.logs) >= 1
    assert w.logs[-1] == "login: in game" and w.wall() >= w.up_at


def test_retries_stop_once_the_save_cannot_be_the_reason(tmp_path: Path) -> None:
    w = _World(datetime(2026, 12, 19, 10, 40), up_at=datetime(2026, 12, 20))
    with pytest.raises(RuntimeError, match="did not show"):
        w.login(tmp_path)
    assert w.wall() < datetime(2026, 12, 19, 10, 47)  # gave up soon after 10:45


def test_a_failed_login_outside_the_save_is_not_retried(tmp_path: Path) -> None:
    w = _World(datetime(2026, 12, 19, 14, 0), up_at=datetime(2026, 12, 20))
    with pytest.raises(RuntimeError, match="did not show"):
        w.login(tmp_path)
    assert not any("server save" in line for line in w.logs)
    assert w.pressed.count("enter") == 2  # tried once
