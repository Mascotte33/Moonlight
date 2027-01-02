"""Shortest walk over the client's walk-cost map, for arrow-key walking.

``data/maps/<map>/cost/{x}_{y}_{z}.png`` are renamed copies of the client's
``Minimap_WaypointCost`` tiles: 256x256 px, 1 px = 1 sqm. Yellow pixels
(BGR 0, 255, 255) are blocked or unexplored; every other pixel is walkable.
A missing tile counts as blocked. The colour tiles one folder up
(``data/maps/<map>/{x}_{y}_{z}.png``) draw holes, stairs, ladders and other floor
changes yellow too: :meth:`CostMap.floor_change`. A tile black on the colour
map is blocked whatever its cost colour (the cost map gives some of them a
walk cost; owner 2026-11-05: the bot walked into the black tiles).

:func:`next_step` runs a shortest-path search in a window around the
player and the goal and returns the first step and the path cost. A
straight step costs 1, a diagonal step ``DIAGONAL_STEP_COST`` (Tibia walks
a diagonal about three times slower), so a diagonal is taken only where it
saves time, such as past a monster in a one-tile corridor.

# doc: docs/prs/keys-walking.md#walk-cost-map
# doc: docs/prs/keys-walking.md#pathfinder
"""

from __future__ import annotations

import heapq
import re
import threading
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.floor_changes import load_confirmed

__all__ = ["DIAGONAL_STEP_COST", "WALK_STEPS", "CostMap", "next_step", "while_searching"]

_TILE = 256
_NAME = re.compile(r"^(\d+)_(\d+)_(\d+)$")
_YELLOW = (0, 255, 255)
#: Kinds in ``data/floor_changes.csv`` that move the player just by walking onto the tile.
_WALK_FLOOR_KINDS = ("hole", "stairs", "step")
DIAGONAL_STEP_COST = 3
WALK_STEPS = (
    ((0, -1), 1), ((0, 1), 1), ((-1, 0), 1), ((1, 0), 1),
    ((-1, -1), DIAGONAL_STEP_COST), ((1, -1), DIAGONAL_STEP_COST),
    ((-1, 1), DIAGONAL_STEP_COST), ((1, 1), DIAGONAL_STEP_COST),
)  # fmt: skip


#: Tiles looked at between two calls of the ``while_searching`` callback (a few ms).
_CALL_EVERY = 64
_meanwhile = threading.local()


def while_searching(call: Callable[[], None] | None) -> None:
    """Have this thread's searches call *call* every few ms.

    Looking for a way past creatures took up to 22 s (2026-12-29), and the loop that
    waits for it heals nobody.
    """
    _meanwhile.call = call


class CostMap:
    """Walkable tiles of each floor, loaded on first use."""

    def __init__(self, directory: Path) -> None:
        self._paths: dict[tuple[int, int, int], Path] = {}
        for path in sorted(directory.glob("*.png")) if directory.is_dir() else []:
            m = _NAME.match(path.stem)
            if m:
                x, y, z = (int(v) for v in m.groups())
                self._paths[(x, y, z)] = path
        self._tiles: dict[tuple[int, int, int], np.ndarray | None] = {}
        self._colour_dir = directory.parent
        self._colours: dict[tuple[int, int, int], np.ndarray | None] = {}
        #: Per colour tile: (floor change, explored) masks, so a lookup is no numpy call
        #: per tile (the off-floor exit search asked 3700 tiles a tick, 21% of it).
        self._marks: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray] | None] = {}
        #: Tiles that change the floor when walked on (holes, stairs, steps), recorded in
        #: ``data/floor_changes.csv``: the map does not always show them yellow (the
        #: Ab'Dendriel depot's step up at 32333,31781,8 took the bot upstairs, 2026-12-12).
        self._holes = {spot for spot, kind in load_confirmed() if kind in _WALK_FLOOR_KINDS}

    @property
    def empty(self) -> bool:
        """True when the directory held no cost tiles."""
        return not self._paths

    def walkable(self, x: int, y: int, z: int) -> bool:
        key = (x - x % _TILE, y - y % _TILE, z)
        if key not in self._tiles:
            path = self._paths.get(key)
            image = cv2.imread(str(path), cv2.IMREAD_COLOR) if path else None
            self._tiles[key] = None if image is None else np.any(image != _YELLOW, axis=2)
        tile = self._tiles[key]
        if tile is None or not tile[y % _TILE, x % _TILE]:
            return False
        marks = self._marks_at(key)
        return marks is None or bool(marks[1][y % _TILE, x % _TILE])

    # doc: docs/prs/avoid-holes.md#floor-change-tiles
    def floor_change(self, x: int, y: int, z: int) -> bool:
        """True on a hole, stairs, ladder or other floor change (yellow on the
        colour map), or a hole, stairs or step listed in ``data/floor_changes.csv``."""
        if (x, y, z) in self._holes:
            return True
        marks = self._marks_at((x - x % _TILE, y - y % _TILE, z))
        return marks is not None and bool(marks[0][y % _TILE, x % _TILE])

    # doc: docs/prs/near-targeting.md#unreachable
    def known_wall(self, x: int, y: int, z: int) -> bool:
        """True on a tile the map knows nobody walks on: a wall, water or floor
        change. Unexplored (black or missing) tiles are not known walls."""
        colour = self._colour(x, y, z)
        if colour is None or not np.any(colour != 0):
            return False
        return not self.walkable(x, y, z) or self.floor_change(x, y, z)

    def _marks_at(self, key: tuple[int, int, int]) -> tuple[np.ndarray, np.ndarray] | None:
        """The colour tile *key*'s (floor change, explored) masks, None without one."""
        if key not in self._marks:
            self._colour(*key)  # loads the tile
            image = self._colours[key]
            self._marks[key] = (
                None
                if image is None
                else (cv2.inRange(image, _YELLOW, _YELLOW) > 0, image.any(axis=2))
            )
        return self._marks[key]

    def _colour(self, x: int, y: int, z: int) -> np.ndarray | None:
        """The colour map's BGR pixel at the tile, or None without a colour tile."""
        key = (x - x % _TILE, y - y % _TILE, z)
        if key not in self._colours:
            path = self._colour_dir / f"{key[0]}_{key[1]}_{z}.png"
            self._colours[key] = cv2.imread(str(path), cv2.IMREAD_COLOR) if path.exists() else None
        image = self._colours[key]
        return None if image is None else image[y % _TILE, x % _TILE]


def next_step(
    start: tuple[int, int, int],
    goal: tuple[int, int, int],
    walkable: Callable[[int, int, int], bool],
    *,
    margin: int = 30,
) -> tuple[tuple[int, int], int, list[tuple[int, int]]] | None:
    """``((dx, dy), cost, tiles)`` of a cheapest path on *start*'s floor, or ``None``.

    *tiles* are the path's (x, y) from the first step to the goal.

    The goal tile counts as walkable (a waypoint may sit on an unexplored
    tile). ``None`` when there is no path inside the search window.
    """
    (sx, sy, z), (gx, gy, _) = start, goal
    if (sx, sy) == (gx, gy):
        return None
    m = margin
    x0, x1 = min(sx, gx) - m, max(sx, gx) + m
    y0, y1 = min(sy, gy) - m, max(sy, gy) + m
    best_cost = {(sx, sy): 0}
    came_from: dict[tuple[int, int], tuple[int, int] | None] = {(sx, sy): None}
    queue: list[tuple[int, int, int]] = [(0, sx, sy)]
    meanwhile, looked = getattr(_meanwhile, "call", None), 0
    while queue:
        looked += 1
        if meanwhile is not None and looked % _CALL_EVERY == 0:
            meanwhile()
        cost, x, y = heapq.heappop(queue)
        if (x, y) == (gx, gy):
            tiles: list[tuple[int, int]] = []
            tile: tuple[int, int] | None = (x, y)
            while tile is not None and tile != (sx, sy):
                tiles.append(tile)
                tile = came_from[tile]
            tiles.reverse()
            return (tiles[0][0] - sx, tiles[0][1] - sy), cost, tiles
        if cost > best_cost[(x, y)]:
            continue  # a cheaper way here was already expanded
        for (dx, dy), step_cost in WALK_STEPS:
            nx, ny = x + dx, y + dy
            new_cost = cost + step_cost
            if new_cost >= best_cost.get((nx, ny), new_cost + 1):
                continue
            if not (x0 <= nx <= x1 and y0 <= ny <= y1):
                continue
            if (nx, ny) != (gx, gy) and not walkable(nx, ny, z):
                continue
            best_cost[(nx, ny)] = new_cost
            came_from[(nx, ny)] = (x, y)
            heapq.heappush(queue, (new_cost, nx, ny))
    return None
