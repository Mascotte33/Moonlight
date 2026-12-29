"""Which equipment slots are empty."""

from __future__ import annotations

import numpy as np

from moonlight.perception.gear import SLOTS, GearReader


def reader(worn: set[str], label: bool = True) -> GearReader:
    r = GearReader(lambda: frame)
    frame = np.full((400, 400, 3), 40, np.uint8)
    x, y = 200, 200
    if label:
        picture = r._cap._label.astype(np.uint8)
        frame[y : y + picture.shape[0], x : x + picture.shape[1]] = picture
    for name, (dx, dy) in SLOTS.items():
        slot = frame[y + dy : y + dy + 34, x + dx : x + dx + 34]
        slot[8:26, 8:26] = (200, 120, 40) if name in worn else (105, 105, 104)
    return r


def test_every_slot_worn() -> None:
    assert reader(set(SLOTS)).empty() == ()


def test_grey_outlines_are_empty_slots() -> None:
    assert reader(set(SLOTS) - {"weapon", "boots"}).empty() == ("weapon", "boots")


def test_no_panel_does_not_read() -> None:
    assert reader(set(SLOTS), label=False).empty() is None
