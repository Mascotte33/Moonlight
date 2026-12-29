"""The yellow square Tibia draws around a player (or a player's summon) who attacked you.

Two pure yellow (255, 255, 0) lines side by side, 64 px long at the 960 px
game view, partly covered by whatever stands in front. Speech and spell text
has the same yellow, but never two such lines over more than a few pixels.
Measured on the client's own pictures (2026-12-29): the longest run was 17-126
px in 18 of 19 deaths by a player and at most 4 px in 734 other pictures.
"""

from __future__ import annotations

import numpy as np

__all__ = ["attacked_by_player"]

#: Yellow pixels in a row on both lines, as a share of a tile (12 px of 64).
MIN_RUN = 12 / 64
GRID_COLUMNS = 15


def _longest(mask: np.ndarray) -> int:
    """The longest run of True along the rows of *mask*."""
    count = np.cumsum(mask, axis=1, dtype=np.int32)
    before = np.maximum.accumulate(np.where(mask, 0, count), axis=1)
    return int((count - before).max(initial=0))


def attacked_by_player(frame: np.ndarray, box: tuple[int, int, int, int]) -> bool:
    """An attacker's yellow square shows in the game view *box* (x, y, w, h) of *frame* (RGB)."""
    x, y, w, h = box
    view = frame[y : y + h, x : x + w]
    yellow = (view[..., 0] == 255) & (view[..., 1] == 255) & (view[..., 2] == 0)
    run = max(4, round(w / GRID_COLUMNS * MIN_RUN))
    if np.count_nonzero(yellow) < 2 * run:
        return False
    # Only the rows and columns that hold enough of it: the rest cannot have a run.
    rows = yellow[:-1] & yellow[1:]
    columns = (yellow[:, :-1] & yellow[:, 1:]).T
    return any(_longest(m[m.sum(axis=1) >= run]) >= run for m in (rows, columns))
