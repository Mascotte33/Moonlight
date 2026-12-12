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
#: The search runs on a half-size view first (4x fewer pixels); spots scoring
#: this much there are checked at full size. A real button scores >= 0.8 there.
COARSE = 0.55
#: Full-size pixels around a half-size spot that are checked.
SLACK = 3
#: More half-size patches than this: search the whole view at full size instead.
MAX_SPOTS = 64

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
        self.halves = [
            cv2.resize(b, (b.shape[1] // 2, b.shape[0] // 2), interpolation=cv2.INTER_AREA)
            if min(b.shape) >= 8
            else None
            for b in self.buttons
        ]

    def find(self, frame: np.ndarray) -> tuple[int, int] | None:
        """Frame centre of a popup button in the game view of *frame* (RGB), else None."""
        import cv2

        x, y, w, h = self.game_view
        view = cv2.cvtColor(
            np.ascontiguousarray(frame[y : y + h, x : x + w, :3]), cv2.COLOR_RGB2GRAY
        )
        small: np.ndarray | None = None
        for button, half in zip(self.buttons, self.halves, strict=True):
            bh, bw = button.shape
            if view.shape[0] < bh or view.shape[1] < bw:
                continue
            spots = None
            if half is not None and view.shape[0] >= 2 * bh and view.shape[1] >= 2 * bw:
                if small is None:
                    small = cv2.resize(
                        view, (view.shape[1] // 2, view.shape[0] // 2), interpolation=cv2.INTER_AREA
                    )
                spots = _spots(cv2.matchTemplate(small, half, cv2.TM_CCOEFF_NORMED))
            if spots is None:  # too many or no half-size search: the whole view
                found = _best(view, button, 0, 0)
            else:
                near = (
                    _best(view, button, 2 * sx - SLACK, 2 * sy - SLACK, 2 * (sw - 1) + 2 * SLACK)
                    for sx, sy, sw in spots
                )
                found = max((f for f in near if f is not None), default=None)
            if found is not None and found[0] >= MATCH:
                _, bx, by = found
                return (x + bx + bw // 2, y + by + bh // 2)
        return None

    def shown(self, frame: np.ndarray) -> bool:
        """True when a popup button is in the game view of *frame* (RGB)."""
        return self.find(frame) is not None


def _spots(scores: np.ndarray) -> list[tuple[int, int, int]] | None:
    """Half-size patches ``(x, y, side)`` holding the spots scoring ``COARSE``; None if too many."""
    import cv2

    count, _, stats, _ = cv2.connectedComponentsWithStats((scores >= COARSE).view(np.uint8))
    if count - 1 > MAX_SPOTS:
        return None
    return [(int(sx), int(sy), int(max(sw, sh))) for sx, sy, sw, sh, _ in stats[1:].tolist()]


def _best(
    view: np.ndarray, button: np.ndarray, x0: int, y0: int, span: int | None = None
) -> tuple[float, int, int] | None:
    """Best ``(score, x, y)`` of *button* in *view*, its top-left at most *span* px right of
    and below x0, y0 (the whole view without *span*)."""
    import cv2

    bh, bw = button.shape
    if span is None:
        x0, y0, x1, y1 = 0, 0, view.shape[1] - bw, view.shape[0] - bh
    else:
        x1 = min(x0 + span, view.shape[1] - bw)
        y1 = min(y0 + span, view.shape[0] - bh)
        x0, y0 = max(0, x0), max(0, y0)
    if x1 < x0 or y1 < y0:
        return None
    window = view[y0 : y1 + bh, x0 : x1 + bw]
    _, score, _, (bx, by) = cv2.minMaxLoc(cv2.matchTemplate(window, button, cv2.TM_CCOEFF_NORMED))
    return (float(score), x0 + bx, y0 + by)
