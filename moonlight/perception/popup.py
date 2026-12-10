"""An in-game popup (a tutorial hint) open over the game view.

Tutorial windows like "Combat Basics" sit in the middle of the game view and
take the keys: walking does nothing until they are closed. Most have the
same Ok button; the "Welcome to the Main Continent" window (after the ferry
off Targuna) has a "Journey on" button and ignores Esc. Either button found
in the game view means a popup is open, and clicking it closes it.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np

OK_BUTTON = Path("data") / "templates" / "popups" / "ok_button.png"
JOURNEY_ON_BUTTON = Path("data") / "templates" / "popups" / "journey_on_button.png"
BUTTONS = (OK_BUTTON, JOURNEY_ON_BUTTON)
#: Match score for the Ok button (the next best spot scores ~0.5).
MATCH = 0.9

Rect = tuple[int, int, int, int]


class PopupOpenError(RuntimeError):
    """A popup window is open over the game view; *button* is its button's frame centre."""

    def __init__(self, message: str, button: tuple[int, int] | None = None) -> None:
        super().__init__(message)
        self.button = button


class PopupFinder:
    """Finds a popup's button inside the ``game_grid`` region of a frame."""

    def __init__(self, game_view: Rect, pictures: tuple[Path, ...] = BUTTONS) -> None:
        import cv2

        self.game_view = game_view
        self.buttons = [
            image
            for image in (cv2.imread(str(p), cv2.IMREAD_GRAYSCALE) for p in pictures)
            if image is not None
        ]

    def find(self, frame: np.ndarray) -> tuple[int, int] | None:
        """Frame centre of a popup button in the game view of *frame* (RGB), else None."""
        import cv2

        x, y, w, h = self.game_view
        view = cv2.cvtColor(
            np.ascontiguousarray(frame[y : y + h, x : x + w, :3]), cv2.COLOR_RGB2GRAY
        )
        for button in self.buttons:
            bh, bw = button.shape
            if view.shape[0] < bh or view.shape[1] < bw:
                continue
            _, score, _, (bx, by) = cv2.minMaxLoc(
                cv2.matchTemplate(view, button, cv2.TM_CCOEFF_NORMED)
            )
            if score >= MATCH:
                return (x + bx + bw // 2, y + by + bh // 2)
        return None

    def shown(self, frame: np.ndarray) -> bool:
        """True when a popup button is in the game view of *frame* (RGB)."""
        return self.find(frame) is not None
