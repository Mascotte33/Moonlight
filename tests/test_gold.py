"""The gold in the trade window."""

from __future__ import annotations

import numpy as np
import pytest

from moonlight.perception.gold import COLS, COMMA, DIGITS, PRICE_ABOVE, ROWS, read_gold, read_price

SHAPE = {digit: shape for shape, digit in DIGITS.items()} | {",": COMMA}
AT = (60, 20)


def window(text: str) -> np.ndarray:
    frame = np.full((400, 200, 3), 70, np.uint8)
    x, y = AT[0] + COLS[1] - 1, AT[1] + ROWS[0]
    for char in reversed(text):  # right-aligned
        lit = np.array([[c == "#" for c in row] for row in SHAPE[char].split("/")])
        x -= lit.shape[1] + 1
        frame[y : y + lit.shape[0], x : x + lit.shape[1]][lit] = 192
    return frame


@pytest.mark.parametrize("text", ["0", "731,617", "12,345,678", "90"])
def test_the_gold_is_read(text: str) -> None:
    assert read_gold(window(text), AT) == int(text.replace(",", ""))


def test_an_unknown_shape_or_no_window_does_not_read() -> None:
    frame = window("731,617")
    frame[AT[1] + ROWS[0] + 2, AT[0] + COLS[1] - 9 : AT[0] + COLS[1]] = 192
    assert read_gold(frame, AT) is None
    assert read_gold(np.zeros((10, 10, 3), np.uint8), (700, 400)) is None


def test_the_price_reads_with_its_longer_label_beside_it() -> None:
    frame = np.roll(window("11,340"), -PRICE_ABOVE, axis=0)
    y, x = AT[1] + ROWS[0] - PRICE_ABOVE, AT[0] + COLS[0]
    frame[y + 1 : y + 3, x + 1 : x + 3] = 192  # the colon of "Price:"
    assert read_price(frame, AT) == 11340
