"""Offline tests for the action bar potion counter."""

# doc: docs/prs/potion-count.md#potion-count

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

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
    glyph = "###./#..#/#..#/#..#/#..#/####"  # a 0
    slot = np.zeros((34, 34, 3), dtype=np.uint8)
    for r, row in enumerate(glyph.split("/")):
        for c, v in enumerate(row):
            if v == "#":
                slot[24 + shift + r, 20 + c] = 255
    assert read_count(slot) == 0


# doc: docs/prs/potion-count.md#greyscale-digits
def test_a_digit_a_pixel_off_reads_as_the_closest_shape() -> None:
    pic = slot(1, "7")
    pic[29, 5] = 30  # one pixel off a known 7
    assert read_count(pic) == 7


def test_every_example_reads_with_the_shapes_of_the_other_counts() -> None:
    """Each real slot picture reads right with no picture of its own count known
    (2026-12-16: 321 pictures, 1-377 potions)."""
    import moonlight.perception.potions as potions

    counts = {path.stem.split("_")[0] for path in potions.EXAMPLES_DIR.glob("*.png")}
    assert len(counts) > 200
    for count in sorted(counts):
        shapes = potions.load_shapes(skip_count=count)
        for path in potions.EXAMPLES_DIR.glob(f"{count}_*.png"):
            bgr = cv2.imread(str(path))
            assert bgr is not None
            assert read_count(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), shapes) == int(count), path.name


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

        def __init__(self, grab: object, strong: object = None) -> None:
            pass

        def counts(self) -> dict[str, int | None]:
            return {"health": 50, "mana": counts[0]}

    monkeypatch.setattr(potions, "PotionCounter", _Counter)
    low = supplies_low(RefillConfig(mana_potions_below=60), lambda: np.zeros((9, 9, 3), np.uint8))
    assert low is not None
    caplog.set_level(logging.INFO)
    assert not low(unread_low=False)  # after a fight: hunts on, the next check decides
    assert low()  # unreadable: to town
    assert "check: MP pots ? (does not read) | refill" in caplog.text
    assert not low()  # still unreadable after that trip: no town loop
    counts[0] = 200
    assert not low()
    counts[0] = None
    assert not low()  # it read in between: goes by that count (200, nothing drunk)


def _usage_check(
    monkeypatch: pytest.MonkeyPatch, below: int
) -> tuple[Any, list[int | None], dict[str, int]]:
    import moonlight.perception.potions as potions
    from moonlight.refill.refill import RefillConfig, supplies_low

    counts: list[int | None] = [None]
    presses = {"health": 0, "mana": 0}

    class _Counter:
        crops: dict[str, np.ndarray] = {}

        def __init__(self, grab: object, strong: object = None) -> None:
            pass

        def counts(self) -> dict[str, int | None]:
            return {"health": 50, "mana": counts[0]}

    monkeypatch.setattr(potions, "PotionCounter", _Counter)
    low = supplies_low(
        RefillConfig(mana_potions_below=below),
        lambda: np.zeros((9, 9, 3), np.uint8),
        pressed=lambda: dict(presses),
    )
    return low, counts, presses


# doc: docs/prs/potion-count.md#usage
def test_an_unreadable_count_goes_by_the_last_read_minus_the_potions_drunk(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    low, counts, presses = _usage_check(monkeypatch, below=90)
    caplog.set_level(logging.INFO)
    counts[0] = 120
    assert not low()
    presses["mana"] = 20
    counts[0] = None
    assert not low()  # 100 left
    assert "going by 100 (120 read, 20 drunk since)" in caplog.text
    presses["mana"] = 35
    assert low()  # 85 < 90: to town


def test_a_count_that_grew_with_no_refill_is_a_misread(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    low, counts, presses = _usage_check(monkeypatch, below=60)
    caplog.set_level(logging.INFO)
    counts[0] = 70
    assert not low()
    presses["mana"] = 15
    counts[0] = 370  # 50 drawn so that it reads as 370
    assert low()  # 55 left, not 370
    assert "read 370, but 70 were read and 15 drunk since: a misread, going by 55" in caplog.text
    counts[0] = 300  # bought in town
    assert not low()
    presses["mana"] = 30
    counts[0] = 270
    assert not low()


def test_a_count_from_before_a_recalibration_stands_in_for_one_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2026-12-31 14:38: restarted by the clock, one unread count, home with 213 potions."""
    from moonlight.refill.refill import RefillConfig, supplies_low

    counts: list[dict[str, int | None]] = [{"health": 0, "mana": 213}]
    now = [1000.0]
    monkeypatch.setattr(PotionCounter, "counts", lambda _self: counts[0])
    monkeypatch.setattr("moonlight.refill.refill.time.monotonic", lambda: now[0])

    def started(drunk: int) -> Callable[..., bool]:
        low = supplies_low(
            RefillConfig(mana_potions_below=180),
            lambda: np.zeros((9, 9, 3), np.uint8),
            lambda: {"mana": drunk},
        )
        assert low is not None
        return low

    assert not started(50)()
    counts[0] = {"health": 0, "mana": None}
    now[0] += 8
    assert not started(3)()  # 210 left
    assert started(40)()  # 173 left
    now[0] += 61
    assert started(3)()  # too old to go by


def test_a_slot_two_pictures_know_counts_once(tmp_path: Path) -> None:
    # 2026-12-29 23:30: no mana potions, 180 bought, "mana 360": the slot's
    # "empty" picture, found before the shop, read the new count a second time.
    empty, full = slot(1, ""), slot(2, "105")
    for name, pic in (("p", full), ("p_empty", empty)):
        save(tmp_path, "mana", pic)
        (tmp_path / "mana" / "p.png").rename(tmp_path / "mana" / f"{name}.tmp")
    for name in ("p", "p_empty"):
        (tmp_path / "mana" / f"{name}.tmp").rename(tmp_path / "mana" / f"{name}.png")
    frame = np.zeros((300, 400, 3), np.uint8)
    h, w = empty.shape[:2]
    frame[200 : 200 + h, 50 : 50 + w] = empty
    counter = PotionCounter(lambda: frame, tmp_path)
    assert counter.counts()["mana"] == 0
    frame[200 : 200 + h, 50 : 50 + w] = full
    assert counter.counts()["mana"] == 105
    frame[200 : 200 + h, 50 : 50 + w] = empty
    assert counter.counts()["mana"] == 0


def test_a_check_on_the_worker_looks_again_before_it_goes_to_town(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-30 03:03: one unreadable look, "MP pots ? | refill".
    from moonlight.perception import potions
    from moonlight.refill.refill import LOOKS_AGAIN, RefillConfig, supplies_low

    reads: list[int | None] = [None, None, 80]
    monkeypatch.setattr(
        potions.PotionCounter, "counts", lambda self: {"health": None, "mana": reads.pop(0)}
    )
    waits: list[float] = []
    shot = np.zeros((10, 10, 3), np.uint8)
    low = supplies_low(RefillConfig(mana_potions_below=60), lambda: shot, dict, sleep=waits.append)
    assert low is not None
    assert not low(shot) and len(waits) == 2
    monkeypatch.setattr("moonlight.refill.refill._RECENT", {})  # another day
    reads[:] = [None] * (1 + LOOKS_AGAIN)
    low = supplies_low(RefillConfig(mana_potions_below=60), lambda: shot, dict, sleep=waits.append)
    assert low is not None and low(shot) and not reads


def test_a_count_that_dropped_by_more_than_was_drunk_is_looked_at_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-30 22:13: 322 mana potions, 15 s later "MP pots 18 < 180 | refill".
    from moonlight.perception import potions
    from moonlight.refill.refill import LOOKS_AGAIN, RefillConfig, supplies_low

    reads: list[int | None] = [322, 18, 318]
    monkeypatch.setattr(
        potions.PotionCounter, "counts", lambda self: {"health": None, "mana": reads.pop(0)}
    )
    presses = {"mana": 0}
    shot = np.zeros((10, 10, 3), np.uint8)
    low = supplies_low(
        RefillConfig(mana_potions_below=180),
        lambda: shot,
        lambda: dict(presses),
        sleep=lambda _s: None,
    )
    assert low is not None
    assert not low(shot)
    presses["mana"] = 4
    assert not low(shot) and not reads  # looked again: 318
    presses["mana"] = 100
    reads[:] = [215]
    assert not low(shot) and not reads  # drunk: one look is enough
    reads[:] = [18] * (1 + LOOKS_AGAIN)
    assert low(shot) and not reads  # stays that low: to town
