"""Which blessings the character has, from Tibia's own Blessings window.

A click on the small symbol above the amulet slot opens the window. It shows
eight pictures with ``bought (from the Store)`` under each, as ``1 (0)``.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from moonlight.perception.pictures import for_this_os

__all__ = ["BLESSINGS", "TWIST", "close_button", "read_blessings"]

TITLE = Path("data/templates/blessings/title.png")  # "Record of Blessings"
TWIST = "Twist of Fate"
#: In the window's order (the names its tooltips gave, 2026-12-30).
BLESSINGS = (
    TWIST,
    "Wisdom of Solitude",
    "Spark of the Phoenix",
    "Fire of the Suns",
    "Spiritual Shielding",
    "Embrace of Tibia",
    "Heart of the Mountain",
    "Blood of the Mountain",
)
_MATCH_MIN = 0.9
#: From the title's top-left: the first count, the next one, the Close button's centre.
_COUNT = (-214, 94, 58, 17)
_NEXT = 71
_CLOSE = (333, 360)
_LIT = 150
#: A digit is a 0 when at most this share of its pixels differs from the 0 shape.
_ZERO_DIFFERS = 0.15
_ZERO = np.array(
    [[c == "#" for c in row] for row in (".####.", *["##..##"] * 6, ".####.")], dtype=bool
)


def _title(frame: np.ndarray) -> tuple[int, int] | None:
    pic = cv2.imread(str(for_this_os(TITLE)), cv2.IMREAD_GRAYSCALE)
    if pic is None:
        return None
    grey = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    _, best, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(grey, pic, cv2.TM_CCOEFF_NORMED))
    return (int(x), int(y)) if best >= _MATCH_MIN else None


def close_button(frame: np.ndarray) -> tuple[int, int] | None:
    """The open window's Close button, or None when the window is not open."""
    at = _title(frame)
    return None if at is None else (at[0] + _CLOSE[0], at[1] + _CLOSE[1])


def _glyphs(lit: np.ndarray) -> list[np.ndarray]:
    """The shapes between empty columns, each cut to its own rows."""
    edges = np.flatnonzero(np.diff(np.pad(lit.any(axis=0).astype(int), 1)))
    shapes = []
    for left, right in zip(edges[::2], edges[1::2], strict=True):
        shape = lit[:, left:right]
        rows = np.flatnonzero(shape.any(axis=1))
        shapes.append(shape[rows[0] : rows[-1] + 1])
    return shapes


def _is_zero(shape: np.ndarray) -> bool:
    return shape.shape == _ZERO.shape and float((shape != _ZERO).mean()) <= _ZERO_DIFFERS


def read_blessings(frame: np.ndarray) -> dict[str, bool] | None:
    """Blessing -> has it, or None when the window is not open or does not read."""
    at = _title(frame)
    if at is None:
        return None
    dx, dy, w, h = _COUNT
    has: dict[str, bool] = {}
    for i, name in enumerate(BLESSINGS):
        x, y = at[0] + dx + i * _NEXT, at[1] + dy
        if x < 0:
            return None
        shapes = _glyphs(frame[y : y + h, x : x + w].max(axis=2) > _LIT)
        # "1 (0)": a digit, a taller bracket, a digit, a bracket.
        if len(shapes) != 4 or min(len(shapes[1]), len(shapes[3])) <= len(shapes[0]):
            return None
        has[name] = not (_is_zero(shapes[0]) and _is_zero(shapes[2]))
    return has
