"""tools/daily_rewards.py: finds the lit buttons and claims every open day."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

import tools.daily_rewards as daily
from tools.daily_rewards import TEMPLATES, claim_all, find


def _screen(*parts: tuple[str, int, int, float]) -> np.ndarray:
    rng = np.random.default_rng(1)
    image = rng.integers(60, 75, (400, 900, 3), np.uint8)
    for name, x, y, light in parts:
        picture = cv2.imread(str(TEMPLATES / f"{name}.png"))
        assert picture is not None
        h, w = picture.shape[:2]
        image[y : y + h, x : x + w] = np.multiply(picture, light).astype(np.uint8)
    return image


CALENDAR = ("calendar", 300, 10, 1.0)


def test_a_greyed_out_claim_is_not_open() -> None:
    image = _screen(CALENDAR, ("claim", 100, 200, 1.0), ("claim", 400, 200, 0.55))
    assert find(image, "claim") == [(136, 209)]
    assert len(find(image, "calendar")) == 1 and not find(image, "bonus_yes")


def test_every_open_day_is_claimed() -> None:
    two, one = ("claim", 100, 200, 1.0), ("claim", 400, 200, 1.0)
    now = [_screen(CALENDAR, two, one)]
    clicks: list[tuple[int, int]] = []

    def click(at: tuple[int, int]) -> None:
        clicks.append(at)
        now[0] = _screen(CALENDAR, one) if len(clicks) == 1 else _screen(CALENDAR)

    done = claim_all(lambda: now[0], click, replace_bonus=False, sleep=lambda _s: None)
    assert done == 2 and clicks == [(136, 209), (436, 209)]


@pytest.mark.parametrize("replace", [False, True])
def test_the_bonus_box_is_answered_only_when_asked_to(replace: bool) -> None:
    now = [_screen(CALENDAR, ("claim", 100, 200, 1.0))]
    clicks: list[tuple[int, int]] = []

    def click(at: tuple[int, int]) -> None:
        clicks.append(at)
        now[0] = _screen(("bonus_yes", 500, 300, 1.0)) if len(clicks) == 1 else _screen(CALENDAR)

    if replace:
        assert claim_all(lambda: now[0], click, replace_bonus=True, sleep=lambda _s: None) == 1
    else:
        with pytest.raises(RuntimeError, match="Replace Active Bonus"):
            claim_all(lambda: now[0], click, replace_bonus=False, sleep=lambda _s: None)
        assert len(clicks) == 1


def test_a_claim_that_does_nothing_stops() -> None:
    image = _screen(CALENDAR, ("claim", 100, 200, 1.0))
    with pytest.raises(RuntimeError, match="did not claim"):
        claim_all(lambda: image, lambda _at: None, replace_bonus=False, sleep=lambda _s: None)


def test_a_failed_login_is_tried_once_and_the_next_account_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    logins: list[int] = []
    claimed: list[int] = []

    def log_in(*_a: Any, account: int) -> None:
        logins.append(account)
        if account == 0:
            raise RuntimeError("login: the game did not show")

    def claim(_client: Any, number: int, *_a: Any) -> str:
        claimed.append(number)
        return f"{number} ok"

    hardware = SimpleNamespace(disconnect=lambda: None)
    backend = SimpleNamespace(release_all=lambda: None)
    rotation = SimpleNamespace(accounts_file="x", logout_hotkey="ctrl+l")
    monkeypatch.setattr(daily, "load_real_config", lambda: SimpleNamespace(window_title="Tibia"))
    monkeypatch.setattr(daily, "rotation_for", lambda *_a: rotation)
    monkeypatch.setattr(daily, "load_accounts", lambda *_a, **_k: [1, 2])
    monkeypatch.setattr("moonlight.x11.find_window", lambda _t: None)
    monkeypatch.setattr(daily, "HardwareController", lambda: hardware)
    monkeypatch.setattr(daily, "make_backend", lambda *_a: backend)
    monkeypatch.setattr(
        "moonlight.perception.capture.ScreenCapture",
        lambda **_k: SimpleNamespace(close=lambda: None),
    )
    monkeypatch.setattr(daily, "log_in", log_in)
    monkeypatch.setattr(daily, "one_account", claim)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    with pytest.raises(SystemExit, match="NOT claimed on account 1"):
        daily.main([])
    assert logins == [0, 1] and claimed == [2]
    assert "2 ok" in capsys.readouterr().out
