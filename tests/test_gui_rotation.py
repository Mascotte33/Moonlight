"""Rotation tab: every profile's level range and Cavebot Rotate tick."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from moonlight.core.config import BotConfig, ConfigError
from moonlight.gui.rotation_tab import (
    ProfileRotation,
    _level,
    profile_rotations,
    set_profile_rotation,
)


def _profiles(tmp_path: Path) -> Path:
    replace(BotConfig.default(), min_level=35, max_level=60, rotate=True).save(
        tmp_path / "Yalahar Elves.json"
    )
    BotConfig.default().save(tmp_path / "Venore Swamp Trolls.json")
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")
    return tmp_path


def test_every_profile_gets_a_row_sorted_broken_left_out(tmp_path: Path) -> None:
    rows = profile_rotations(_profiles(tmp_path))
    assert rows == [
        ProfileRotation("Venore Swamp Trolls", 0, 0, False),
        ProfileRotation("Yalahar Elves", 35, 60, True),
    ]


def test_a_row_saves_into_its_own_profile_only(tmp_path: Path) -> None:
    folder = _profiles(tmp_path)
    set_profile_rotation(ProfileRotation("Venore Swamp Trolls", 8, 25, True), folder)
    trolls = BotConfig.load(folder / "Venore Swamp Trolls.json")
    assert (trolls.min_level, trolls.max_level, trolls.rotate) == (8, 25, True)
    elves = BotConfig.load(folder / "Yalahar Elves.json")
    assert (elves.min_level, elves.max_level, elves.rotate) == (35, 60, True)


def test_min_over_max_is_refused_and_nothing_saved(tmp_path: Path) -> None:
    folder = _profiles(tmp_path)
    with pytest.raises(ConfigError):
        set_profile_rotation(ProfileRotation("Yalahar Elves", 70, 60, True), folder)
    assert BotConfig.load(folder / "Yalahar Elves.json").min_level == 35


@pytest.mark.parametrize(("text", "value"), [("40", 40), (" 7 ", 7), ("", 0)])
def test_level_text(text: str, value: int) -> None:
    assert _level(text) == value


@pytest.mark.parametrize("text", ["-3", "4.5", "abc"])
def test_level_text_not_a_whole_number_is_refused(text: str) -> None:
    with pytest.raises(ConfigError):
        _level(text)
