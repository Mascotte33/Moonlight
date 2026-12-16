"""Offline tests for the action bar potion counter."""

# doc: docs/prs/potion-count.md#potion-count

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.perception.potions import DIGITS, PotionCounter, read_count

GLYPHS = {d: g for g, d in DIGITS.items()}


def slot(seed: int, count: str) -> np.ndarray:
    """A dark 31x35 slot picture with *count* drawn in the bar font."""
    pic = np.random.default_rng(seed).integers(0, 120, (31, 35, 3), dtype=np.uint8)
    x = 4
    for d in count:
        rows = GLYPHS[d].split("/")
        for dy, row in enumerate(rows):
            for dx, ch in enumerate(row):
                if ch == "#":
                    pic[24 + dy, x + dx] = 223
        x += len(rows[0]) + 1
    return pic


def save(tmp_path: Path, kind: str, pic: np.ndarray) -> None:
    alpha = np.full(pic.shape[:2], 255, np.uint8)
    alpha[22:, 4:] = 0  # the count
    (tmp_path / kind).mkdir(exist_ok=True)
    rgba = np.dstack([cv2.cvtColor(pic, cv2.COLOR_RGB2BGR), alpha])
    cv2.imwrite(str(tmp_path / kind / "p.png"), rgba)


def test_reads_the_bar_digits() -> None:
    assert read_count(slot(0, "105")) == 105
    assert read_count(slot(0, "88")) == 88
    assert read_count(slot(0, "2346")) == 2346
    assert read_count(slot(0, "79")) == 79
    assert read_count(slot(0, "")) is None


def test_counts_spirit_for_both_and_refinds_a_moved_slot(tmp_path: Path) -> None:
    health, spirit = slot(1, "105"), slot(2, "8")
    save(tmp_path, "health", health)
    save(tmp_path, "spirit", spirit)
    frame = np.zeros((300, 400, 3), np.uint8)
    frame[200:231, 50:85] = health
    frame[200:231, 100:135] = spirit
    counter = PotionCounter(lambda: frame, tmp_path)
    assert counter.counts() == {"health": 113, "mana": 8}
    assert (counter.crops["mana"] == spirit).all()
    frame[:] = 0
    frame[100:131, 300:335] = slot(1, "50")
    assert counter.counts() == {"health": 50, "mana": None}


def test_a_slot_seen_once_is_read_when_its_picture_changes(tmp_path: Path) -> None:
    """A few potions are drawn as a smaller stack: the slot is read in place."""
    save(tmp_path, "health", slot(1, "105"))
    frame = np.zeros((300, 400, 3), np.uint8)
    frame[200:231, 50:85] = slot(1, "105")
    counter = PotionCounter(lambda: frame, tmp_path)
    assert counter.counts()["health"] == 105
    frame[200:231, 50:85] = slot(9, "9")  # another picture, same slot
    assert counter.counts()["health"] == 9


def test_an_empty_picture_counts_zero(tmp_path: Path) -> None:
    save(tmp_path, "mana", slot(3, ""))
    (tmp_path / "mana" / "p.png").rename(tmp_path / "mana" / "p_empty.png")
    frame = np.zeros((300, 400, 3), np.uint8)
    frame[10:41, 10:45] = slot(3, "")
    assert PotionCounter(lambda: frame, tmp_path).counts()["mana"] == 0


# doc: docs/prs/potion-count.md#row-shift
@pytest.mark.parametrize("shift", [-2, -1, 1, 2])
def test_a_count_drawn_a_row_off_still_reads(shift: int) -> None:
    from moonlight.perception.potions import COUNT_ROWS, read_count

    glyph = "###./#..#/#..#/#..#/#..#/####"  # a 0
    slot = np.zeros((34, 34, 3), dtype=np.uint8)
    for r, row in enumerate(glyph.split("/")):
        for c, v in enumerate(row):
            if v == "#":
                slot[COUNT_ROWS.start + shift + r, 20 + c] = 255
    assert read_count(slot) == 0


# doc: docs/prs/potion-count.md#nearest-shape
def test_a_digit_a_pixel_off_reads_as_the_closest_shape() -> None:
    from moonlight.perception.potions import _bitmap, _nearest

    seven = _bitmap("####/...#/..#./.##./.#../##..")
    seven[5, 1] = False  # one pixel off a known 7
    assert _nearest(seven)[0] == "7"


def test_without_its_own_shape_no_digit_reads_as_another() -> None:
    import moonlight.perception.potions as potions

    shapes = list(potions._SHAPES)
    try:
        for i, (shape, digit) in enumerate(shapes):
            potions._SHAPES = shapes[:i] + shapes[i + 1 :]
            # The only 6 is two pixels from an 8 (".###/#..#/####/#.##/#..#/####").
            wrong_ok = ("8",) if digit == "6" else ()
            assert potions._nearest(shape)[0] in (digit, None, *wrong_ok)  # right, or unsure
    finally:
        potions._SHAPES = shapes


def test_a_five_wide_two_reads() -> None:
    """2026-12-01, 261 mana potions: the bot logged 'MP pots ?' and never refilled."""
    pic = np.random.default_rng(3).integers(0, 120, (31, 35, 3), dtype=np.uint8)
    x = 4
    for glyph in (".###./...#./...#./..##./.##../#####", ".###/##../####/#..#/#..#/.###",
                  "###./.##./.##./.##./.##./####"):  # fmt: skip
        rows = glyph.split("/")
        for dy, row in enumerate(rows):
            for dx, ch in enumerate(row):
                if ch == "#":
                    pic[23 + dy, x + dx] = 223  # a row up
        x += len(rows[0]) + 1
    assert read_count(pic) == 261


def test_digits_that_touch_are_split() -> None:
    """2026-12-10: the bars of 44 touched and the count was unknown."""
    pic = np.zeros((31, 35, 3), np.uint8)
    rows = ["..##....#.", ".###...##.", "#.##..#.#.", "##########", "..##....##", "..##....#."]
    for dy, row in enumerate(rows):
        for dx, ch in enumerate(row):
            if ch == "#":
                pic[24 + dy, 9 + dx] = 223
    assert read_count(pic) == 44


def test_a_new_shape_one_pixel_closer_to_one_digit_still_reads() -> None:
    """2026-12-01, 252 mana potions: a 5 with the margin of one pixel to the 3."""
    from moonlight.perception.potions import _bitmap, _nearest

    five = _bitmap("####/##../####/...#/...#/###.")
    assert _nearest(five)[0] is None  # the strict first try
    assert _nearest(five, share=0.2, margin=1)[0] == "5"


def test_an_unread_count_keeps_its_slot_picture(tmp_path: Path) -> None:
    import moonlight.perception.potions as potions

    pic = slot(3, "5")
    pic[26, 20:30] = 223  # a line no digit looks like
    save(tmp_path, "mana", pic)
    frame = np.zeros((300, 400, 3), np.uint8)
    frame[200:231, 50:85] = pic
    assert PotionCounter(lambda: frame, tmp_path).counts()["mana"] is None
    assert len(list(potions.UNKNOWN_SHOTS_DIR.glob("*.png"))) == 1


def test_an_unreadable_potion_count_refills_once_until_it_reads(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """2026-12-16 02:59: 'MP pots ? | continue' twice, then no potions and a death."""
    import logging

    import moonlight.perception.potions as potions
    from moonlight.refill.refill import RefillConfig, supplies_low

    counts: list[int | None] = [None]

    class _Counter:
        crops: dict[str, np.ndarray] = {}

        def __init__(self, grab: object) -> None:
            pass

        def counts(self) -> dict[str, int | None]:
            return {"health": 50, "mana": counts[0]}

    monkeypatch.setattr(potions, "PotionCounter", _Counter)
    low = supplies_low(RefillConfig(mana_potions_below=60), lambda: np.zeros((9, 9, 3), np.uint8))
    assert low is not None
    caplog.set_level(logging.INFO)
    assert low()  # unreadable: to town
    assert "check: MP pots ? (does not read) | refill" in caplog.text
    assert not low()  # still unreadable after that trip: no town loop
    counts[0] = 200
    assert not low()
    counts[0] = None
    assert low()  # it read in between: unreadable sends it again
