"""tools/daily_rewards.py: finds the lit buttons and claims every open day."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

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
