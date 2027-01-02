"""Tests for moonlight.calibration.autofind."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.calibration.autofind import (
    FINDERS,
    SEARCH_EVERY,
    PlayerListFollower,
    find_game_grid,
    find_player_list,
    find_regions,
    find_ui_scale,
)
from moonlight.calibration.calibrate import CalibrationProfile, Region
from moonlight.perception.battle import BattleReader


def _broken(_shot: np.ndarray) -> None:
    raise ValueError("boom")


def test_found_and_missing_areas_are_split() -> None:
    shot = np.zeros((10, 10, 3), np.uint8)
    finders = [
        ("hp_bar", lambda _s: (1, 2, 3, 4)),
        ("mp_bar", lambda _s: None),
        ("minimap", _broken),
    ]
    assert find_regions(shot, finders) == ({"hp_bar": (1, 2, 3, 4)}, ["mp_bar", "minimap"])


GOLDEN = Path(__file__).resolve().parents[0] / "golden"
PROFILE = Path(__file__).resolve().parents[0] / "golden_profile" / "moonlight_user.json"
ANCHORS = Path("data/templates/anchors")
IMAGE_FINDERS = {"battle_list", "minimap", "floor_indicator", "status_icons", "chase_buttons"}


@pytest.mark.skipif(not any(GOLDEN.glob("*.png")), reason="golden screenshots not present")
def test_finders_match_the_profile_on_golden_screenshots() -> None:
    # One pass over the screenshots, since reading 200 of them per finder is slow.
    expected = json.loads(PROFILE.read_text(encoding="utf-8"))["regions"]
    labels = json.loads((GOLDEN / "labels.json").read_text(encoding="utf-8"))["frames"]
    # The golden screenshots have no Players window.
    finders = [
        (n, f)
        for n, f in FINDERS
        if n != "player_list" and (ANCHORS.is_dir() or n not in IMAGE_FINDERS)
    ]
    off = []
    battle_lists = 0
    for path in sorted(GOLDEN.glob("*.png")):
        if "layout-mismatch" in str(labels.get(path.name, {}).get("notes", "")):
            continue  # a different window layout than the profile
        shot = cv2.imread(str(path))
        assert shot is not None
        for name, finder in finders:
            box = finder(shot)
            # Two characters keep the battle list at different heights on screen,
            # so its y isn't compared, and frames without the list return None.
            dims = (0, 2, 3) if name == "battle_list" else (0, 1, 2, 3)
            if name == "battle_list" and box is None:
                continue
            battle_lists += name == "battle_list"
            if box is None or max(abs(box[i] - expected[name][i]) for i in dims) > 3:
                off.append((path.name, name, box))
    assert not off
    if ANCHORS.is_dir():
        assert battle_lists == 123  # plus the skipped layout-mismatch frame


@pytest.mark.skipif(not ANCHORS.is_dir(), reason="reference images not present")
def test_battle_list_height_on_a_tall_window() -> None:
    full = cv2.imread(str(GOLDEN / "battle" / "full.png"))
    if full is None:
        pytest.skip("battle list screenshot not present")
    assert dict(FINDERS)["battle_list"](full) == (2212, 22, 156, 484)


@pytest.mark.skipif(not ANCHORS.is_dir(), reason="reference images not present")
def test_battle_list_below_shown_filter_buttons() -> None:
    shot = cv2.imread(str(GOLDEN / "battle" / "filters.png"))
    if shot is None:
        pytest.skip("battle list screenshot not present")
    box = dict(FINDERS)["battle_list"](shot)
    assert box == (2212, 52, 156, 611)
    reader = BattleReader(CalibrationProfile(regions={"battle_list": Region(*box)}))
    assert len(reader.read_battle_list(np.ascontiguousarray(shot[..., ::-1]))) == 4


@pytest.mark.skipif(
    not (ANCHORS / "player_list_header.png").exists(), reason="reference images not present"
)
def test_players_window_is_followed_when_it_moves() -> None:
    shot = cv2.imread(str(GOLDEN / "battle" / "players.png"))
    if shot is None:
        pytest.skip("players window screenshot not present")
    now = [0.0]
    follower = PlayerListFollower(clock=lambda: now[0])
    box = follower.find(shot)
    assert box == find_player_list(shot) == (2212, 719, 156, 207)
    reader = BattleReader(CalibrationProfile())
    assert len(reader.read_battle_list(np.ascontiguousarray(shot[..., ::-1]), box)) == 8
    moved = np.roll(shot, -100, axis=0)
    assert follower.find(moved) == (2212, 619, 156, 207)  # one search when lost
    assert follower.find(moved) == (2212, 619, 156, 207)  # then at its spot
    gone = np.zeros_like(shot)
    assert follower.find(gone) is None  # lost, searched, not found
    assert follower.find(moved) is None  # no new search within SEARCH_EVERY
    now[0] += SEARCH_EVERY
    assert follower.find(moved) == (2212, 619, 156, 207)


@pytest.mark.skipif(
    not (ANCHORS / "stop_button.png").exists(), reason="reference images not present"
)
@pytest.mark.skipif(not any(GOLDEN.glob("*.png")), reason="golden screenshots not present")
def test_ui_scale_from_the_stop_button() -> None:
    shot = cv2.imread(str(sorted(GOLDEN.glob("*.png"))[0]))
    assert shot is not None
    assert find_ui_scale(shot) == (1.0, (2510, 263))
    assert find_ui_scale(cv2.resize(shot, None, fx=1.5, fy=1.5))[0] == 1.5


def test_game_grid_with_text_over_its_left_line() -> None:
    # Windowed client: the lag overlay covers the left line, and the bottom
    # and right edges are a light bevel, not the dark line.
    shot = np.full((815, 1234, 3), 70, np.uint8)
    shot[61:574, 37:737] = 150
    shot[60, 36:738] = 24
    shot[60:575, 36] = 22
    shot[71:88, 36] = (0, 0, 0)
    shot[574, 37:738] = 120
    shot[61:575, 737] = 115
    assert find_game_grid(shot) == (37, 61, 700, 513)


def test_game_grid_of_a_half_screen_client() -> None:
    # A client snapped to half of a 1920x1080 screen: a 562 x 412 game view.
    shot = np.full((1008, 1034, 3), 70, np.uint8)
    shot[61:473, 6:568] = 150
    shot[60, 5:569] = 24
    shot[60:474, 5] = 24
    assert find_game_grid(shot) == (6, 61, 562, 412)


def test_a_picture_cut_on_this_os_wins(tmp_path: Path) -> None:
    import sys

    from moonlight.perception.pictures import for_this_os

    shared = tmp_path / "stop_button.png"
    assert for_this_os(shared) == shared
    (tmp_path / sys.platform).mkdir()
    (tmp_path / sys.platform / "stop_button.png").write_bytes(b"x")
    assert for_this_os(shared) == tmp_path / sys.platform / "stop_button.png"


@pytest.mark.skipif(not ANCHORS.is_dir(), reason="reference images not present")
@pytest.mark.parametrize(
    ("picture", "top"),
    [("filters", 52), ("no_filters", 4), ("covered", None)],
)
def test_a_covered_filter_line_is_no_moved_battle_list(picture: str, top: int | None) -> None:
    """2026-12-31: a grab mid-redraw hid the line, the list read 48 px higher: a pause, dead."""
    shot = cv2.imread(str(Path(__file__).parent / f"battle_list_{picture}.png"))
    assert shot is not None
    box = dict(FINDERS)["battle_list"](shot)
    assert (box and box[1]) == top
