"""Which equipment slots of the inventory panel are empty.

An empty slot is a plain grey outline on dark grey; every worn item has
coloured or very bright pixels (measured 2026-12-29: 0 coloured pixels in the
empty shield and arrow slots, 44-523 in the worn ones). The slots are found
from the "Cap:" label under them.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import numpy as np

from moonlight.perception.cap import CapReader

__all__ = ["MUST_WEAR", "SHOULD_WEAR", "GearReader", "hide_worn"]

#: No hunt without these / only a warning without these.
MUST_WEAR = ("weapon", "armor", "backpack")
SHOULD_WEAR = ("helmet", "legs", "boots")
#: Slot -> its top-left from the "Cap:" label's, in px (34 x 34 with the frame).
SLOTS = {
    "helmet": (-44, -123),
    "backpack": (-7, -109),
    "weapon": (-81, -73),
    "armor": (-44, -87),
    "legs": (-44, -51),
    "boots": (-44, -15),
}
SIZE, FRAME = 34, 2
#: A pixel is coloured with this much between its channels, bright above this.
COLOUR, BRIGHT = 12, 170
#: So many coloured or bright pixels are an item.
ITEM_PIXELS = 10
#: All the worn slots (amulet, ring, shield and arrows too) from the "Cap:" label's
#: top-left: left, top, right, bottom, with a few px to spare.
WORN_BOX = (-86, -128, 32, 24)
#: Painted over them: no item looks like it.
HIDDEN = (255, 0, 255)

#: Per thread: the label's reader (it remembers where the label was).
_LABEL = threading.local()


def hide_worn(frame: np.ndarray) -> np.ndarray | None:
    """A copy of *frame* (RGB) with the worn items painted over, None when the
    inventory panel is not found: then nothing on it may be moved.

    Every search for an item to drag goes through this. The deposit list held the
    weapons the hunt drops, and the one in his hand went into the depot (2026-12-31).
    """
    reader: CapReader | None = getattr(_LABEL, "reader", None)
    if reader is None:
        reader = _LABEL.reader = CapReader(lambda: _LABEL.frame)
    _LABEL.frame = frame
    try:
        spot = reader.spot()
    finally:
        del _LABEL.frame
    if spot is None:
        return None
    left, top, right, bottom = WORN_BOX
    hidden = frame.copy()
    hidden[
        max(0, spot[1] + top) : max(0, spot[1] + bottom),
        max(0, spot[0] + left) : max(0, spot[0] + right),
    ] = HIDDEN
    return hidden


class GearReader:
    """Reads the empty slots from a full client-window grab (RGB)."""

    def __init__(self, grab: Callable[[], np.ndarray]) -> None:
        self._frame: np.ndarray | None = None
        self._grab = grab
        self._cap = CapReader(self._last)

    def _last(self) -> np.ndarray:
        assert self._frame is not None
        return self._frame

    def empty(self) -> tuple[str, ...] | None:
        """The empty slots of :data:`SLOTS`, or None when the panel is not found."""
        self._frame = self._grab()
        spot = self._cap.spot()
        if spot is None:
            return None
        found = []
        for name, (dx, dy) in SLOTS.items():
            x, y = spot[0] + dx + FRAME, spot[1] + dy + FRAME
            inner = SIZE - 2 * FRAME
            if x < 0 or y < 0:
                return None
            slot = self._frame[y : y + inner, x : x + inner, :3].astype(np.int16)
            if slot.shape[:2] != (inner, inner):
                return None
            high, low = slot.max(axis=2), slot.min(axis=2)
            if np.count_nonzero((high - low > COLOUR) | (high > BRIGHT)) < ITEM_PIXELS:
                found.append(name)
        return tuple(found)
