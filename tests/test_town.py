"""find_lockers: every locker picture in the anchors folder is looked for."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.town import find_lockers


def _pattern(seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(0, 255, (40, 72), dtype=np.uint8)


def test_each_locker_look_found(tmp_path: Path) -> None:
    stone, wood = _pattern(1), _pattern(2)
    cv2.imwrite(str(tmp_path / "depot_locker.png"), stone)
    cv2.imwrite(str(tmp_path / "depot_locker_wood_west.png"), wood)
    frame = np.zeros((11 * 96, 15 * 96), np.uint8)
    frame[96 + 12 : 96 + 52, 96 + 12 : 96 + 84] = stone  # slot (1, 1)
    frame[3 * 96 + 12 : 3 * 96 + 52, 12 * 96 + 12 : 12 * 96 + 84] = wood  # slot (12, 3)
    assert find_lockers(frame, (0, 0, 15 * 96, 11 * 96), anchors=tmp_path) == {(1, 1), (12, 3)}


def test_targuna_lockers_found() -> None:
    """The shipped pictures find Targuna's brown lockers at 64 px tiles."""
    frame = np.zeros((11 * 64, 15 * 64, 3), np.uint8)
    for name, slot in (
        ("depot_locker_wood_west.png", (1, 1)),
        ("depot_locker_wood_east.png", (12, 3)),
    ):
        pic = cv2.imread(str(Path("data/templates/anchors") / name))
        assert pic is not None
        small = cv2.resize(pic, (48, 27), interpolation=cv2.INTER_AREA)
        x, y = slot[0] * 64 + 8, slot[1] * 64 + 8
        frame[y : y + 27, x : x + 48] = small
    assert find_lockers(frame, (0, 0, 15 * 64, 11 * 64)) >= {(1, 1), (12, 3)}
