"""The yellow square around a player who attacked the character."""

from __future__ import annotations

import numpy as np

from moonlight.perception.attack_square import attacked_by_player

BOX = (20, 10, 960, 704)
YELLOW = (255, 255, 0)


def view() -> np.ndarray:
    return np.full((730, 1000, 3), 90, np.uint8)


def square(frame: np.ndarray, x: int, y: int) -> None:
    frame[y : y + 64, x : x + 64][:2] = YELLOW
    frame[y + 62 : y + 64, x : x + 64] = YELLOW
    frame[y : y + 64, x : x + 2] = YELLOW
    frame[y : y + 64, x + 62 : x + 64] = YELLOW


def test_nothing_yellow_is_no_attack() -> None:
    assert not attacked_by_player(view(), BOX)


def test_an_attackers_square_is_seen_also_when_mostly_covered() -> None:
    frame = view()
    square(frame, 340, 330)
    assert attacked_by_player(frame, BOX)
    frame[330:378, 330:420] = 40  # only 16 px of its sides and the bottom are left
    frame[390:394, 330:420] = 40
    assert attacked_by_player(frame, BOX)


def test_yellow_text_and_thin_lines_are_no_attack() -> None:
    frame = view()
    for i in range(60):  # letters: strokes of 2 x 8 px
        frame[200:208, 100 + 10 * i : 102 + 10 * i] = YELLOW
    frame[300, 100:400] = YELLOW  # one line only
    assert not attacked_by_player(frame, BOX)


def test_a_square_outside_the_game_view_does_not_count() -> None:
    frame = np.full((900, 1000, 3), 90, np.uint8)
    square(frame, 340, 800)
    assert not attacked_by_player(frame, BOX)
