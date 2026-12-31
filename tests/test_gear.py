"""Which equipment slots are empty."""

from __future__ import annotations

import numpy as np

from moonlight.perception.gear import SLOTS, GearReader, hide_worn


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


def test_worn_items_are_painted_over_and_the_rest_stays() -> None:
    frame = reader(set(SLOTS))._grab()
    before = frame.copy()
    hidden = hide_worn(frame)
    assert hidden is not None
    for dx, dy in SLOTS.values():
        assert (hidden[200 + dy : 234 + dy, 200 + dx : 234 + dx] == (255, 0, 255)).all()
    assert (hidden[:70] == before[:70]).all() and (hidden[230:] == before[230:]).all()
    assert (hidden[:, 240:] == before[:, 240:]).all()
    assert (frame == before).all()  # the bot's own frame is untouched


def test_with_no_panel_nothing_may_be_moved() -> None:
    assert hide_worn(reader(set(SLOTS), label=False)._grab()) is None
