"""The world map's drawing: big pictures reach up and left, later items lie on top."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import cv2
import numpy as np

_spec = importlib.util.spec_from_file_location(
    "world_picture", Path(__file__).parents[1] / "tools" / "world_picture.py"
)
assert _spec is not None and _spec.loader is not None
world_picture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(world_picture)


def test_items_are_drawn_in_order_and_big_ones_reach_up_and_left(tmp_path: Path) -> None:
    ground = np.full((32, 32, 4), (10, 20, 30, 255), np.uint8)
    tree = np.zeros((64, 64, 4), np.uint8)
    tree[:32] = (0, 200, 0, 255)  # only its upper half shows
    cv2.imwrite(str(tmp_path / "1.png"), ground)
    cv2.imwrite(str(tmp_path / "2.png"), tree)
    atlas = world_picture.make_atlas(np.array([1, 2, 3]), tmp_path, 8)  # 3 has no picture
    x, y = np.array([0, 1, 0, 1, 1]), np.array([0, 0, 1, 1, 1])
    picture = world_picture.draw(x, y, np.array([1, 1, 1, 1, 2]), atlas, size=2)
    assert picture.shape == (16, 16, 3)
    assert (picture[:8] == (0, 200, 0)).all()
    assert (picture[8:] == (10, 20, 30)).all()
