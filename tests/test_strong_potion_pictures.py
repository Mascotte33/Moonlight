"""The strong potion pictures: each finds its own slot, never the other's."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.perception.potions import MATCH_THRESHOLD, POTION_TEMPLATES_DIR

NAMES = (
    "health/strong_health_potion",
    "health/strong_health_potion_empty",
    "mana/strong_mana_potion",
    "mana/strong_mana_potion_empty",
)


def _picture(name: str, folder: Path = POTION_TEMPLATES_DIR) -> np.ndarray:
    pic = cv2.imread(str(folder / f"{name}.png"), cv2.IMREAD_UNCHANGED)
    assert pic is not None and pic.shape == (31, 35, 4)
    return pic.astype(np.float32)


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("other", NAMES)
def test_a_strong_potion_picture_matches_only_its_own_slot(name: str, other: str) -> None:
    """2026-12-29: the faded mana potion was found on the faded health slot."""
    mine, slot = _picture(name), _picture(other)
    weight = mine[:, :, 3] / 255.0
    distance = (((mine[:, :, :3] - slot[:, :, :3]) ** 2).sum(axis=2) * weight).sum() / weight.sum()
    assert (distance < MATCH_THRESHOLD) == (name == other)
