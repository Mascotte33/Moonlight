"""The "Gold:" number of the NPC trade window: the gold carried and in the bank.

The client draws it in one plain font, so each digit must match its shape
exactly (Linux client, 2026-12-29); anything else is unread.
"""

from __future__ import annotations

import numpy as np

__all__ = ["DIGITS", "read_gold", "read_price"]

#: The number from the centre of ``npc_trade.png``: rows, then columns.
ROWS, COLS = (325, 334), (-5, 94)
#: The darkest channel of a digit's pixels: 183-192, the window under it far less.
LIT = 165
COMMA = "../../../../../../##/##/##"
DIGITS = {
    ".####./##..##/##..##/##..##/##..##/##..##/##..##/.####./......": "0",
    ".##./###./.##./.##./.##./.##./.##./####/....": "1",
    ".####./##..##/....##/...##./..##../.##.../##..../######/......": "2",
    ".####./##..##/....##/..###./....##/....##/##..##/.####./......": "3",
    "....#./...##./..###./.#.##./#..##./######/...##./...##./......": "4",
    ".#####/.##.../.##.../.####./....##/....##/##..##/.####./......": "5",
    "..###./.##.../##..../#####./##..##/##..##/##..##/.####./......": "6",
    "######/....##/...##./...##./..##../..##../.##.../.##.../......": "7",
    ".####./##..##/##..##/.####./##..##/##..##/##..##/.####./......": "8",
    ".####./##..##/##..##/##..##/.#####/....##/...##./.###../......": "9",
}


#: The "Price:" line is this far above the gold, in the same digits and columns.
PRICE_ABOVE = 16
#: Its label is longer: this many columns more belong to it.
PRICE_LABEL = 6


def read_price(frame: np.ndarray, trade_at: tuple[int, int]) -> int | None:
    """The price of the amount the slider stands at (0: nothing to buy)."""
    return _number(frame, (trade_at[0], trade_at[1] - PRICE_ABOVE), COLS[0] + PRICE_LABEL)


def read_gold(frame: np.ndarray, trade_at: tuple[int, int]) -> int | None:
    """The gold in *frame* (RGB) with the trade window's picture centred at *trade_at*."""
    return _number(frame, trade_at, COLS[0])


def _number(frame: np.ndarray, trade_at: tuple[int, int], left: int) -> int | None:
    (top, bottom), right = ROWS, COLS[1]
    x, y = trade_at
    if x + left < 0:
        return None
    box = frame[y + top : y + bottom, x + left : x + right, :3]
    if box.shape[:2] != (bottom - top, right - left):
        return None
    lit = box.min(axis=2) >= LIT
    columns = lit.any(axis=0)
    text, start = "", None
    for i in range(len(columns) + 1):
        if i < len(columns) and columns[i]:
            start = i if start is None else start
        elif start is not None:
            shape = "/".join("".join("#" if v else "." for v in row) for row in lit[:, start:i])
            start = None
            if shape == COMMA:
                continue
            if shape not in DIGITS:
                return None
            text += DIGITS[shape]
    return int(text) if text else None
