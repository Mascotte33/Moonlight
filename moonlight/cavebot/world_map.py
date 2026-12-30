"""What a floor change is, from the world map: stairs, a ladder or a rope spot.

The client's minimap only marks a floor change yellow. The Canary project's
world map (``data/maps/world``, this computer only) lists the items on every
sqm; ``tools/world_map.py build`` keeps the floor changes of it in
``kinds.npz``. It is a fan-made copy: a spot confirmed in the game
(``data/floor_changes.csv``) always wins, and without the file the route
tools guess as before.
"""

from __future__ import annotations

from collections.abc import Collection
from functools import cache
from pathlib import Path

import numpy as np

__all__ = ["KINDS", "KINDS_FILE", "WorldKinds", "item_kind", "load_world_kinds", "pack"]

KINDS_FILE = Path("data") / "maps" / "world" / "kinds.npz"
KINDS = ("stairs", "ladder", "rope")
#: Item ids (the client's) used to go up; every other floor change is walked onto.
LADDERS = frozenset({1948, 1968, 5542})
ROPE_SPOTS = frozenset({386, 12202, 17238})


def item_kind(item: int, flags: Collection[str]) -> str | None:
    """The floor change one item may be, or None.

    The client marks what moves whoever walks on it ``avoid``; a fire field has
    that too, so ``stairs`` only counts on a sqm the minimap shows yellow.
    """
    if item in LADDERS:
        return "ladder"
    if item in ROPE_SPOTS:
        return "rope"
    walked_onto = "avoid" in flags and "unmovable" in flags
    if walked_onto and "unpassable" not in flags and "usable" not in flags:
        return "stairs"
    return None


def pack(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> np.ndarray:
    """One sortable number per sqm."""
    wide = np.uint64
    return (z.astype(wide) << wide(32)) | (x.astype(wide) << wide(16)) | y.astype(wide)


class WorldKinds:
    """Sorted sqm (:func:`pack`) and each one's index into :data:`KINDS`."""

    def __init__(self, spots: np.ndarray, kinds: np.ndarray) -> None:
        self.spots = spots
        self.kinds = kinds

    def get(self, x: int, y: int, z: int) -> str | None:
        spot = np.uint64((z << 32) | (x << 16) | y)
        at = int(np.searchsorted(self.spots, spot))
        if at == len(self.spots) or self.spots[at] != spot:
            return None
        return KINDS[int(self.kinds[at])]


@cache
def load_world_kinds(path: Path = KINDS_FILE) -> WorldKinds | None:
    """The kinds in *path*, or None when it was never built."""
    if not path.exists():
        return None
    with np.load(path) as data:
        return WorldKinds(data["spots"], data["kinds"])
