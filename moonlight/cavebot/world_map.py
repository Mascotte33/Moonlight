"""What a floor change is, from the world map: stairs, a ladder or a rope spot.

The client's minimap only marks a floor change yellow. The Canary project's
world map (``data/maps/world``, this computer only) lists the items on every
sqm; ``tools/world_map.py build`` keeps the floor changes of it in
``kinds.npz``. It is a fan-made copy: a spot confirmed in the game
(``data/floor_changes.csv``) always wins, and without the file the route
tools guess as before.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import numpy as np

from moonlight.cavebot.route import Waypoint

__all__ = [
    "KINDS", "KINDS_FILE", "Mismatch", "WorldKinds", "item_kind", "load_world_kinds",
    "mismatches", "pack",
]  # fmt: skip

Spot = tuple[int, int, int]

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


@dataclass(frozen=True)
class Mismatch:
    """A waypoint that uses a floor change the wrong way, and what is right there."""

    index: int
    kind: str
    #: Where and how to change the floor instead; None when the map shows no way there.
    right: tuple[Spot, str] | None


def mismatches(
    waypoints: Sequence[Waypoint], world: WorldKinds, confirmed: Mapping[Spot, str]
) -> list[Mismatch]:
    """The rule for every route: stairs, ladder and rope are what the game or the map says.

    *confirmed* (taken in the game) wins over the map. A ladder or rope spot
    only goes up: a route going down on one means the hole beside it, when there
    is exactly one.
    """

    def kind_at(x: int, y: int, z: int) -> str | None:
        kind = confirmed.get((x, y, z)) or world.get(x, y, z)
        return kind if kind in KINDS else None

    out = []
    for i, wp in enumerate(waypoints):
        spot = (wp.x, wp.y, wp.z)
        kind = kind_at(*spot) if wp.action in KINDS else None
        if kind is None or kind == wp.action:
            continue
        after = next((w for w in waypoints[i + 1 :] if w.z), None)
        if kind == "stairs" or after is None or after.z <= wp.z:
            out.append(Mismatch(i, kind, (spot, kind)))
            continue
        beside = [
            (wp.x + dx, wp.y + dy, wp.z)
            for dx in (-1, 0, 1)
            for dy in (-1, 0, 1)
            if kind_at(wp.x + dx, wp.y + dy, wp.z) == "stairs"
        ]
        out.append(Mismatch(i, kind, (beside[0], "stairs") if len(beside) == 1 else None))
    return out
