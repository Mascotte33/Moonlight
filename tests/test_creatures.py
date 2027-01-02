"""Health bar finder: synthetic bars and hand-marked golden frames."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.perception.creatures import (
    BAR_W,
    CreatureTracker,
    creature_bars,
    find_creatures,
    target_square,
)

GOLDEN = Path(__file__).resolve().parents[0] / "golden"
GRID = (0, 0, 15 * 96, 11 * 96)


def _bar(
    frame: np.ndarray,
    x: int,
    y: int,
    fill: int = BAR_W - 2,
    bgr: tuple[int, int, int] = (0, 192, 0),
) -> None:
    frame[y : y + 4, x : x + BAR_W] = 0
    frame[y + 1 : y + 3, x + 1 : x + 1 + fill] = bgr


def _frame() -> np.ndarray:
    return np.full((GRID[3], GRID[2], 3), 90, np.uint8)


def test_bar_maps_to_the_tile_below_it() -> None:
    frame = _frame()
    _bar(frame, 3 * 96 + 33, 2 * 96 - 9)  # over tile (3, 2), like the client
    _bar(frame, 10 * 96 + 33, 8 * 96 - 9, fill=5)
    assert find_creatures(frame, GRID) == [(3, 2), (10, 8)]


def test_bar_fill_is_the_creatures_hp() -> None:
    frame = _frame()
    _bar(frame, 3 * 96 + 33, 2 * 96 - 9)
    _bar(frame, 10 * 96 + 33, 8 * 96 - 9, fill=(BAR_W - 2) // 2 + 1)
    bars = creature_bars(frame, GRID)
    assert bars[(3, 2)] == 100.0
    assert 50 < bars[(10, 8)] < 55


def test_a_dark_red_bar_of_a_nearly_dead_creature_is_found() -> None:
    """2026-12-15: targets at deep red HP had no bar on screen and were left."""
    frame = _frame()
    _bar(frame, 3 * 96 + 33, 2 * 96 - 9, fill=2, bgr=(0, 0, 60))
    bars = creature_bars(frame, GRID)
    assert list(bars) == [(3, 2)] and 5 < bars[(3, 2)] < 8


def test_player_slot_and_black_boxes_are_ignored() -> None:
    frame = _frame()
    _bar(frame, 7 * 96 + 33, 5 * 96 - 9)
    frame[100:120, 100:200] = 0  # a black area is no bar
    assert find_creatures(frame, GRID) == []


GOLDEN_SLOTS = {
    "2026-07-06_004730924_Old Wrath_LevelUp_2.png": [
        (3, 1), (6, 9), (9, 9), (10, 6), (10, 7), (11, 4), (11, 6),
    ],
    "2026-07-05_234619094_Secco Cio_LevelUp_4.png": [(8, 3)],
    "2026-07-06_005659257_Old Wrath_LevelUp_6.png": [],
}  # fmt: skip


@pytest.mark.skipif(not any(GOLDEN.glob("*.png")), reason="golden screenshots not present")
@pytest.mark.parametrize(("name", "slots"), GOLDEN_SLOTS.items())
def test_golden_frames(name: str, slots: list[tuple[int, int]]) -> None:
    frame = cv2.imread(str(GOLDEN / name))
    assert frame is not None
    assert find_creatures(frame, (418, 61, 1440, 1056)) == slots


def _textured_frame(shift: tuple[int, int] = (0, 0)) -> np.ndarray:
    """A game view with ground texture, slid by *shift* px like a walking player's view."""
    noise = np.random.default_rng(7).integers(60, 200, (GRID[3] + 40, GRID[2] + 40), np.uint8)
    dx, dy = shift
    ground = noise[20 - dy : 20 - dy + GRID[3], 20 - dx : 20 - dx + GRID[2]]
    return np.repeat(ground[:, :, None], 3, axis=2).copy()


def test_a_creature_walking_right_is_on_the_tile_it_walks_into() -> None:
    tracker = CreatureTracker()
    before, after = _textured_frame(), _textured_frame()
    # Two frames into a step from tile (3, 2) to (4, 2): drawn 80 then 70 px left of (4, 2).
    _bar(before, 4 * 96 + 33 - 80, 2 * 96 - 9)
    _bar(after, 4 * 96 + 33 - 70, 2 * 96 - 9)
    assert list(tracker.read(before, GRID)) == [(3, 2)]  # first frame: no motion seen yet
    assert list(tracker.read(after, GRID)) == [(4, 2)]


def test_a_creature_walking_up_is_on_the_tile_it_walks_into() -> None:
    tracker = CreatureTracker()
    before, after = _textured_frame(), _textured_frame()
    _bar(before, 3 * 96 + 33, 2 * 96 - 9 + 80)  # from (3, 3) to (3, 2)
    _bar(after, 3 * 96 + 33, 2 * 96 - 9 + 70)
    tracker.read(before, GRID)
    assert list(tracker.read(after, GRID)) == [(3, 2)]


def test_a_standing_creature_stays_on_its_tile() -> None:
    tracker = CreatureTracker()
    frame = _textured_frame()
    _bar(frame, 4 * 96 + 33 - 10, 2 * 96 - 9)
    tracker.read(frame, GRID)
    assert list(tracker.read(frame, GRID)) == [(4, 2)]


def test_no_creature_is_moved_ahead_while_the_player_walks() -> None:
    tracker = CreatureTracker()
    before, after = _textured_frame(), _textured_frame(shift=(10, 0))  # the view slides right
    _bar(before, 4 * 96 + 33 - 80, 2 * 96 - 9)
    _bar(after, 4 * 96 + 33 - 70, 2 * 96 - 9)
    tracker.read(before, GRID)
    assert list(tracker.read(after, GRID)) == [(3, 2)]
    assert tracker.view_sliding


def test_the_red_attack_square_gives_the_target_slot() -> None:
    # 2026-11-29 live frame: an elf scout behind a fence in the client's red
    # square, its sprite drawn over parts of it; red fire on the floor.
    picture = cv2.imread(str(Path(__file__).parent / "target_square.png"))
    assert picture is not None
    frame = cv2.cvtColor(picture, cv2.COLOR_BGR2RGB)
    assert target_square(frame, (0, 0, 880, 645)) == (3, 3)


def test_no_square_without_a_target() -> None:
    picture = cv2.imread(str(Path(__file__).parent / "target_square.png"))
    assert picture is not None
    frame = cv2.cvtColor(picture, cv2.COLOR_BGR2RGB)
    frame[150:230, 150:230] = 70  # the square painted over
    assert target_square(frame, (0, 0, 880, 645)) is None


def test_blood_is_not_the_square() -> None:
    # 2026-11-29 live frame: pure red blood all over the floor, the elf at 10 %
    # in the square on slot (7, 4).
    picture = cv2.imread(str(Path(__file__).parent / "target_square_blood.png"))
    assert picture is not None
    frame = cv2.cvtColor(picture, cv2.COLOR_BGR2RGB)
    assert target_square(frame, (0, 0, 880, 645)) == (7, 4)


VIEW = (0, 0, 960, 704)  # 64 px tiles


def _covered_square(view: np.ndarray, bar_x: int, bar_y: int) -> None:
    """Live picture (2026-12-29): a bat, a text and blood cover much of its red square."""
    picture = cv2.imread(str(Path(__file__).parent / "target_square_covered.png"))
    assert picture is not None
    y, x = bar_y - 1, bar_x - 20
    view[y : y + picture.shape[0], x : x + picture.shape[1]] = picture[:, :, ::-1]


def test_a_square_covered_by_its_creature_still_tells_the_target() -> None:
    frame = np.full((VIEW[3], VIEW[2], 3), 90, np.uint8)
    _covered_square(frame, 528, 314)
    _bar(frame, 6 * 64 + 17, 5 * 64 - 6)  # another creature, nearer, without a square
    tracker = CreatureTracker()
    assert sorted(tracker.read(frame, VIEW)) == [(6, 5), (8, 5)]
    assert target_square(frame, VIEW) is None  # too little of it shows
    assert tracker.target_slot(frame, VIEW) == (8, 5)


def test_a_walking_target_is_on_the_tile_it_walks_into() -> None:
    tracker = CreatureTracker()
    floor = np.random.default_rng(1).integers(40, 140, (VIEW[3], VIEW[2], 3), np.uint8)
    for bar_x in (528, 536):  # 8 px on: the first half of a step to the right
        frame = floor.copy()
        _covered_square(frame, bar_x, 314)
        slots = tracker.read(frame, VIEW)
    assert list(slots) == [(9, 5)] and tracker.target_slot(frame, VIEW) == (9, 5)


def test_no_target_slot_without_a_square() -> None:
    frame = np.full((VIEW[3], VIEW[2], 3), 90, np.uint8)
    _bar(frame, 6 * 64 + 17, 5 * 64 - 6)
    for y, x in ((330, 385), (350, 420), (368, 395)):
        frame[y : y + 16, x : x + 22] = (212, 0, 0)  # blood under it
    tracker = CreatureTracker()
    tracker.read(frame, VIEW)
    assert tracker.target_slot(frame, VIEW) is None


@pytest.mark.parametrize("bar", [(0, 0), (928, 698), (5, 690), (925, 2)])
def test_a_bar_at_the_edge_of_the_view_is_no_target(bar: tuple[int, int]) -> None:
    frame = np.full((VIEW[3], VIEW[2], 3), 90, np.uint8)
    _bar(frame, *bar)
    tracker = CreatureTracker()
    tracker.read(frame, VIEW)
    assert tracker.target_slot(frame, VIEW) is None


@pytest.mark.parametrize("step", [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1)])
@pytest.mark.parametrize("bar", [(33, -9), (8, -34)])  # bars sit differently per client size
def test_a_standing_creature_stays_on_its_tile_through_a_step(
    step: tuple[int, int], bar: tuple[int, int]
) -> None:
    """2027-01-02: it read a tile off in 10 of 13 looks, "moved", and the way flipped
    between two rows."""
    still = [(4, 3), (8, 7), (9, 5)]
    for slid in range(8, 124, 8):  # px of 96 the view has moved: on into the next step
        frame = _frame()
        _bar(frame, 7 * 96 + bar[0], 5 * 96 + bar[1])  # the player's own
        for col, row in ((9, 5), (4, 3), (8, 7)):
            x, y = col * 96 - slid * step[0], row * 96 - slid * step[1]
            _bar(frame, x + bar[0], y + bar[1])
        assert find_creatures(frame, GRID, step, still) == still, slid
        if slid <= 96:  # first seen in this step
            assert find_creatures(frame, GRID, step) == still, slid


def test_a_creature_that_walked_is_not_kept_on_its_known_tile() -> None:
    frame = _frame()
    _bar(frame, 7 * 96 + 33, 5 * 96 - 9)
    _bar(frame, 10 * 96 + 33 - 48, 3 * 96 - 9)  # half a step right done
    assert find_creatures(frame, GRID, (1, 0), [(10, 4)]) == [(10, 3)]


def test_a_walk_just_begun_leaves_a_creature_on_its_tile() -> None:
    """The view slides before the minimap shows the step: still "standing" then."""
    frame = _frame()
    _bar(frame, 7 * 96 + 8, 5 * 96 - 34)
    _bar(frame, 9 * 96 + 8 - 34, 5 * 96 - 34)
    assert find_creatures(frame, GRID) == [(9, 5)]


def test_a_creature_sliding_into_the_players_tile_is_not_the_player() -> None:
    frame = _frame()
    _bar(frame, 7 * 96 + 8, 5 * 96 - 34)
    _bar(frame, 8 * 96 + 8 - 60, 5 * 96 - 34)  # the next tile, most of a step right done
    assert find_creatures(frame, GRID, (1, 0)) == [(8, 5)]


def test_without_the_own_bar_a_step_reads_the_tiles_under_the_bars() -> None:
    frame = _frame()
    _bar(frame, 3 * 96 + 33, 2 * 96 - 9)
    assert find_creatures(frame, GRID, (1, 0)) == [(3, 2)]
