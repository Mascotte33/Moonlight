"""The tutorial popup's Ok button is found in the game view, and only there."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from moonlight.perception.popup import JOURNEY_ON_BUTTON, OK_BUTTON, PopupFinder

GAME_VIEW = (100, 50, 400, 300)


def read_rgb(path: Path) -> np.ndarray:
    image = cv2.imread(str(path))
    assert image is not None, path
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def frame_with_button(x: int, y: int, picture: Path = OK_BUTTON) -> np.ndarray:
    rng = np.random.default_rng(1)
    frame = rng.integers(0, 255, (500, 700, 3), dtype=np.uint8)
    button = read_rgb(picture)
    h, w = button.shape[:2]
    frame[y : y + h, x : x + w] = button
    return frame


def test_the_ok_button_in_the_game_view_is_a_popup() -> None:
    assert PopupFinder(GAME_VIEW).shown(frame_with_button(300, 200))


def test_no_ok_button_is_no_popup() -> None:
    frame = np.random.default_rng(2).integers(0, 255, (500, 700, 3), dtype=np.uint8)
    assert not PopupFinder(GAME_VIEW).shown(frame)


def test_an_ok_button_outside_the_game_view_is_not_a_popup() -> None:
    assert not PopupFinder(GAME_VIEW).shown(frame_with_button(600, 420))


def test_the_journey_on_button_is_a_popup_found_at_its_centre() -> None:
    """Targuna's "Welcome to the Main Continent" window (it ignores Esc)."""
    h, w = read_rgb(JOURNEY_ON_BUTTON).shape[:2]
    found = PopupFinder(GAME_VIEW).find(frame_with_button(200, 150, JOURNEY_ON_BUTTON))
    assert found == (200 + w // 2, 150 + h // 2)


def test_the_real_welcome_window_screenshot() -> None:
    import pytest

    shot = Path("tests/data/popups/welcome_main_continent.png")
    if not shot.exists():
        pytest.skip("no screenshot")
    frame = read_rgb(shot)
    found = PopupFinder((0, 0, 960, 703)).find(frame)
    assert found is not None and abs(found[0] - 261) <= 2 and abs(found[1] - 560) <= 2
