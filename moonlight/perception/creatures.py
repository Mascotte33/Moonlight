"""Creatures on the game screen, found by their health bars.

Every creature on screen (monster, NPC, player) has a health bar above it:
a 31x4 px rectangle with a 1 px black border and a 2 px tall fill. The fill
is one color, with black on the right for the missing HP. The bar does not
scale with the game view, so its size is the same at every tile size.

:func:`find_creatures` returns the game-grid slot ``(col, row)`` under each
bar. The bar's center sits over its creature's tile center, just above the
tile, so the slot is the tile half a tile below the bar. The player's own
slot (7, 5) is left out. :func:`creature_bars` also gives each one's HP from
its bar's fill (docs/prs/near-targeting.md#pick-on-screen).

# doc: docs/prs/keys-walking.md#creature-scan
"""

from __future__ import annotations

import math
from collections.abc import Collection

import cv2
import numpy as np

__all__ = [
    "BAR_W",
    "GRID_COLUMNS",
    "GRID_ROWS",
    "PLAYER_SLOT",
    "CreatureTracker",
    "creature_bars",
    "find_creatures",
]

BAR_W = 31
_BAR_H = 4
_BLACK = 25
_FILL = 80
#: Lowest red of a dark-red fill (the frame is BGR: the third plane is red).
_DARK_RED = 40
GRID_COLUMNS, GRID_ROWS = 15, 11
#: The player's own game-grid slot (col, row).
PLAYER_SLOT = (7, 5)
_RUN_KERNEL = np.ones((1, BAR_W), np.uint8)


def _tile_under(x: float, y: float, tw: float, th: float) -> tuple[int, int]:
    """Slot under a bar with its top-left at ``(x, y)``."""
    return int((x + BAR_W / 2) // tw), int((y + th / 2) // th)


def _runs(mask: np.ndarray) -> np.ndarray:
    """True at ``[y, x]`` when ``mask[y, x:x+BAR_W]`` is all True."""
    # An erosion with a 1xBAR_W kernel anchored left is "all True from x on".
    eroded = cv2.erode(mask.view(np.uint8), _RUN_KERNEL, anchor=(0, 0), borderValue=0)
    out: np.ndarray = eroded[:, : mask.shape[1] - BAR_W + 1].view(bool)
    return out


#: Part of a step the view has slid at least when the minimap shows the new tile ...
_SLID_LEAST = 0.05
#: ... and the most a late look finds a creature that stood still off by: the next step
#: slides the view on before the minimap shows it.
_SLID_KNOWN = (-0.1, 1.35)


def find_creatures(
    frame: np.ndarray,
    grid: tuple[int, int, int, int],
    step: tuple[int, int] = (0, 0),
    known: Collection[tuple[int, int]] = (),
) -> list[tuple[int, int]]:
    """Slots ``(col, row)`` of the creatures in the game grid, sorted.

    *frame* is a BGR screenshot, *grid* the calibrated ``(x, y, w, h)``. *step* is the
    step the player is on: the slots returned are those of the view before it, and a
    bar the slide explains stays on its *known* slot.

    Measured from the player's own bar, which stays where it is. The view has slid a
    third to three quarters of the step when the minimap shows it, all of it 60-150 ms
    later. Read by the tile under the bar, a creature standing still was a tile off in
    10 of 13 looks (2027-01-02): it "moved", and the way flipped between two rows.
    """
    tops = _bar_tops(frame, grid)
    tw, th = grid[2] / GRID_COLUMNS, grid[3] / GRID_ROWS
    own = [(x, y) for x, y, _ in tops if _tile_under(x, y, tw, th) == PLAYER_SLOT]
    if not own:
        return sorted(_slots(tops, grid, []))
    # A creature sliding into the player's slot comes from ahead: the own bar is behind it.
    ox, oy = min(own, key=lambda top: top[0] * step[0] + top[1] * step[1])
    slots = {
        _slot_before(PLAYER_SLOT[0] + (x - ox) / tw, PLAYER_SLOT[1] + (y - oy) / th, step, known)
        for x, y, _ in tops
        if (x, y) != (ox, oy)
    }
    return sorted(
        (c, r) for c, r in slots - {PLAYER_SLOT} if 0 <= c < GRID_COLUMNS and 0 <= r < GRID_ROWS
    )


def _slot_before(
    col: float, row: float, step: tuple[int, int], known: Collection[tuple[int, int]]
) -> tuple[int, int]:
    """Slot before *step* of a creature seen at ``(col, row)`` somewhere in it."""

    def explains(slot: int, at: float, way: int) -> bool:
        if way == 0:
            return abs(slot - at) < 0.5
        return _SLID_KNOWN[0] <= (slot - at) * way <= _SLID_KNOWN[1]

    def tile(at: float, way: int) -> int:
        return math.floor(at + {0: 0.5, 1: 1 + _SLID_LEAST, -1: -_SLID_LEAST}[way])

    if step != (0, 0):
        stood = [k for k in known if explains(k[0], col, step[0]) and explains(k[1], row, step[1])]
        if stood:
            return min(stood, key=lambda k: abs(k[0] - col) + abs(k[1] - row))
    return tile(col, step[0]), tile(row, step[1])


def creature_bars(
    frame: np.ndarray, grid: tuple[int, int, int, int]
) -> dict[tuple[int, int], float]:
    """HP percent of each creature slot ``(col, row)``, read off its bar's fill."""
    return _slots(_bar_tops(frame, grid), grid, [])


class CreatureTracker:
    """:func:`creature_bars` that puts a walking creature on the tile it walks into.

    The client moves a creature to its next tile when the step starts, but
    draws it sliding over from the old one. The tile under the bar is the
    old tile for the first half of the step, so a click there misses
    (docs/prs/near-targeting.md#walking-creatures). The tracker compares each
    bar with the last frame's and, for a bar that moved, takes the tile ahead
    in the direction it moves. While the player walks the whole view slides,
    so no bar is moved ahead then.
    """

    def __init__(self) -> None:
        self._last_tops: list[tuple[int, int, float]] = []
        self._last_view: np.ndarray | None = None
        #: The bars the last read compared its own with, for :meth:`target_slot`.
        self._compared_tops: list[tuple[int, int, float]] = []
        #: True when the last :meth:`read` saw the whole view slide (player walking).
        self.view_sliding = False

    def read(
        self, frame: np.ndarray, grid: tuple[int, int, int, int]
    ) -> dict[tuple[int, int], float]:
        """HP percent of each creature slot ``(col, row)``."""
        tops = _bar_tops(frame, grid)
        view = _view_sample(frame, grid)
        last_tops, last_view = self._last_tops, self._last_view
        self._last_tops, self._last_view = tops, view
        if last_view is None or last_view.shape != view.shape:
            self.view_sliding, last_tops = False, []
        else:
            self.view_sliding = not _view_still(last_view, view)
            if self.view_sliding:
                last_tops = []
        self._compared_tops = last_tops
        return _slots(tops, grid, last_tops)

    def target_slot(
        self, frame: np.ndarray, grid: tuple[int, int, int, int]
    ) -> tuple[int, int] | None:
        """Slot of the creature in the red attack square, as the last :meth:`read` placed it.

        A walking target is on the tile it walks into, like in the read's slots.
        Call it right after :meth:`read`, with the same *frame*.
        """
        bar = _bar_in_square(frame, grid, self._last_tops)
        if bar is None:
            return target_square(frame, grid)
        return next(iter(_slots([bar], grid, self._compared_tops)), None)


#: Pixels a bar must move between frames to count as walking.
_WALK_PX = 2
#: The camera check samples every _VIEW_STEP-th pixel of the game view.
_VIEW_STEP = 4


def _view_sample(frame: np.ndarray, grid: tuple[int, int, int, int]) -> np.ndarray:
    gx, gy, gw, gh = grid
    green = frame[gy : gy + gh : _VIEW_STEP, gx : gx + gw : _VIEW_STEP, 1]
    out: np.ndarray = green.astype(np.float32)
    return out


_WINDOWS: dict[tuple[int, ...], np.ndarray] = {}


def _view_still(last_view: np.ndarray, view: np.ndarray) -> bool:
    """True when the game view did not slide between the two samples (player standing)."""
    window = _WINDOWS.get(view.shape)
    if window is None:
        window = _WINDOWS[view.shape] = cv2.createHanningWindow(view.shape[::-1], cv2.CV_32F)
    (dx, dy), _ = cv2.phaseCorrelate(last_view, view, window)
    return max(abs(dx), abs(dy)) * _VIEW_STEP < _WALK_PX


def _slots(
    tops: list[tuple[int, int, float]],
    grid: tuple[int, int, int, int],
    last_tops: list[tuple[int, int, float]],
) -> dict[tuple[int, int], float]:
    """Slot -> HP of each bar top-left ``(x, y, hp)``; a bar that moved since
    *last_tops* goes on the tile ahead of it."""
    tw, th = grid[2] / GRID_COLUMNS, grid[3] / GRID_ROWS
    bars: dict[tuple[int, int], float] = {}
    for x, y, hp in tops:
        ahead_x = ahead_y = 0
        near = [
            (lx, ly) for lx, ly, _ in last_tops if abs(lx - x) < tw / 2 and abs(ly - y) < th / 2
        ]
        if near:
            lx, ly = min(near, key=lambda top: abs(top[0] - x) + abs(top[1] - y))
            ahead_x = int(np.sign(x - lx)) if abs(x - lx) >= _WALK_PX else 0
            ahead_y = int(np.sign(y - ly)) if abs(y - ly) >= _WALK_PX else 0
        # Half a tile ahead (less a pixel, for a bar that just arrived) is the
        # tile the creature walks into; standing, the tile under the bar.
        col = int((x + BAR_W / 2 + ahead_x * (tw / 2 - 1)) // tw)
        row = int((y + th / 2 + ahead_y * (th / 2 - 1)) // th)
        if 0 <= col < GRID_COLUMNS and 0 <= row < GRID_ROWS:
            bars[(col, row)] = hp
    bars.pop(PLAYER_SLOT, None)
    return bars


def _bar_tops(frame: np.ndarray, grid: tuple[int, int, int, int]) -> list[tuple[int, int, float]]:
    """Top-left ``(x, y)`` in the game grid and HP percent of every health bar."""
    gx, gy, gw, gh = grid
    crop = frame[gy : gy + gh, gx : gx + gw]
    if crop.shape[0] < _BAR_H or crop.shape[1] < BAR_W:
        return []
    # cv2.max on split planes is ~10x faster than crop.max(axis=2) on a full game grid.
    blue, green, red = cv2.split(np.ascontiguousarray(crop[:, :, :3]))
    bright = cv2.max(cv2.max(blue, green), red)
    black = bright < _BLACK
    run = _runs(black).view(np.uint8)
    # Black top and bottom rows are rare: check the rest only at those spots.
    spots = cv2.findNonZero(cv2.bitwise_and(run[:-3], run[3:]))
    if spots is None:
        return []
    pts = spots.reshape(-1, 2).astype(np.intp)
    xs, ys = pts[:, 0], pts[:, 1]
    right = xs + BAR_W - 1
    # The fill of a nearly dead creature is dark red, darker than _FILL
    # (owner 2026-12-15: "deep red/black" targets were left): red alone counts.
    filled = (bright >= _FILL) | ((red >= _DARK_RED) & (red >= 2 * cv2.max(blue, green)))
    keep = (
        black[ys + 1, xs]
        & black[ys + 2, xs]
        & black[ys + 1, right]
        & black[ys + 2, right]
        # A creature at 0 HP has no bar, so the first fill pixel has color.
        & filled[ys + 1, xs + 1]
    )
    ys, xs = ys[keep], xs[keep]
    return [
        (x, y, 100.0 * int(filled[y + 1, x + 1 : x + BAR_W - 1].sum()) / (BAR_W - 2))
        for y, x in zip(ys.tolist(), xs.tolist(), strict=True)
    ]


# doc: docs/prs/targeting.md#target-square
#: The client's attack square around the selected creature: a hollow red
#: square about a tile wide (measured live 2026-11-29: (193, 0, 0); fire and
#: blood are never that pure).
_SQUARE_MIN_RED = 150
_SQUARE_MAX_GREEN_BLUE = 10
#: Its side in tiles, with slack for the offset drawing of a raised creature.
_SQUARE_MIN_TILES, _SQUARE_MAX_TILES = 0.8, 1.15
#: Shortest straight red run, in tiles, that counts as an edge of it.
_SQUARE_MIN_EDGE_TILES = 0.6


def target_square(frame: np.ndarray, grid: tuple[int, int, int, int]) -> tuple[int, int] | None:
    """Slot ``(col, row)`` of the creature in the client's red attack square, or None.

    The battle list tells which row is attacked but not where it stands; the
    square on the game view does (owner 2026-11-29). *frame* is RGB.
    """
    gx, gy, gw, gh = grid
    view = frame[gy : gy + gh, gx : gx + gw, :3]
    # One OpenCV pass, the same pixels as three numpy compares at 1/5 the cost.
    red = cv2.inRange(
        view,
        (_SQUARE_MIN_RED, 0, 0),
        (255, _SQUARE_MAX_GREEN_BLUE, _SQUARE_MAX_GREEN_BLUE),
    )
    tw, th = gw / GRID_COLUMNS, gh / GRID_ROWS
    # Blood is the same pure red, in blobs: only long straight runs (the
    # square's edges) are kept. The creature drawn over the square cuts some
    # edges short; the edges left still meet in a corner, one tile wide.
    run = round(_SQUARE_MIN_EDGE_TILES * min(tw, th))
    # Only around the red, *run* px more: the erosion there sees the real
    # black around it, so the edges come out the same as over the whole grid
    # (which took ~3 ms a tick live, mostly on black).
    rx, ry, rw, rh = cv2.boundingRect(red)
    if rw == 0:
        return None
    ox, oy = max(0, rx - run), max(0, ry - run)
    red = red[oy : min(gh, ry + rh + run), ox : min(gw, rx + rw + run)]
    flat, upright = np.ones((1, run), np.uint8), np.ones((run, 1), np.uint8)
    edges = cv2.bitwise_or(
        cv2.dilate(cv2.erode(red, flat), flat), cv2.dilate(cv2.erode(red, upright), upright)
    )
    count, _labels, stats, _ = cv2.connectedComponentsWithStats(edges, connectivity=8)
    pieces = [
        (int(sx) + ox, int(sy) + oy, int(sw), int(sh)) for sx, sy, sw, sh, _ in stats[1:count]
    ]
    most_w, most_h = _SQUARE_MAX_TILES * tw, _SQUARE_MAX_TILES * th
    for px, py, pw, ph in pieces:
        # Edges cut apart by the creature: every piece that fits in one
        # square with this one belongs to it.
        x0, y0, x1, y1 = px, py, px + pw, py + ph
        for qx, qy, qw, qh in pieces:
            nx0, ny0 = min(x0, qx), min(y0, qy)
            nx1, ny1 = max(x1, qx + qw), max(y1, qy + qh)
            if nx1 - nx0 <= most_w and ny1 - ny0 <= most_h:
                x0, y0, x1, y1 = nx0, ny0, nx1, ny1
        w, h = x1 - x0, y1 - y0
        if w >= _SQUARE_MIN_TILES * tw and h >= _SQUARE_MIN_TILES * th:
            col, row = int((x0 + w / 2) // tw), int((y0 + h / 2) // th)
            if 0 <= col < GRID_COLUMNS and 0 <= row < GRID_ROWS:
                return (col, row)
    return None


#: The square's own red, (191-195, 0, 0) live 2026-12-29: blood is brighter or paler.
_OUTLINE_LOW, _OUTLINE_HIGH = (186, 0, 0), (199, 3, 3)
#: From a bar's top-left to its creature's square, on 64 px tiles: always the same,
#: walking and raised creatures too.
_OUTLINE_TILE = 64
_OUTLINE_X, _OUTLINE_Y, _OUTLINE_SIDE = -16, 6, 63
#: Part of the outline that must be red. Live the target had 0.3-0.8 (its picture,
#: texts and effects cover the rest), every other creature under 0.2.
_OUTLINE_MIN = 0.25


# doc: docs/prs/targeting.md#target-square
def _bar_in_square(
    frame: np.ndarray, grid: tuple[int, int, int, int], tops: list[tuple[int, int, float]]
) -> tuple[int, int, float] | None:
    """The bar of the creature with the red outline around it, or None. *frame* is RGB.

    :func:`target_square` needs most of the outline: with a big creature drawn
    over it, it saw 1 in 3 squares, and the chase stood still or went to
    another creature (owner 2026-12-29: a mutated tiger ran away).
    """
    gx, gy, gw, gh = grid
    if abs(gw / GRID_COLUMNS - _OUTLINE_TILE) > 1 or abs(gh / GRID_ROWS - _OUTLINE_TILE) > 1:
        return None
    best, best_part = None, _OUTLINE_MIN
    for bar in tops:
        part = _outline_part(frame[gy : gy + gh, gx : gx + gw, :3], bar[0], bar[1])
        if part >= best_part:
            best, best_part = bar, part
    return best


def _outline_part(view: np.ndarray, bar_x: int, bar_y: int) -> float:
    """How much (0-1) of the outline under the bar at *bar_x*, *bar_y* is the square's red."""
    slack, line = 1, 3  # px: the outline sits up to a pixel off and is 2-3 px thick
    x, y, side = bar_x + _OUTLINE_X, bar_y + _OUTLINE_Y, _OUTLINE_SIDE
    x0, y0 = max(0, x - slack), max(0, y - slack)
    box = view[y0 : y + side + 2, x0 : x + side + 2]
    if box.size == 0:
        return 0.0
    red = cv2.inRange(np.ascontiguousarray(box), _OUTLINE_LOW, _OUTLINE_HIGH) > 0
    left, top = x - x0, y - y0  # negative when the square starts outside the view
    right, bottom = left + side, top + side
    inner_x = slice(max(0, left), max(0, right))
    inner_y = slice(max(0, top), max(0, bottom))
    edges = (
        red[max(0, top - slack) : max(0, top + line), inner_x].any(axis=0),
        red[max(0, bottom - line) : max(0, bottom + 2), inner_x].any(axis=0),
        red[inner_y, max(0, left - slack) : max(0, left + line)].any(axis=1),
        red[inner_y, max(0, right - line) : max(0, right + 2)].any(axis=1),
    )
    return sum(int(edge.sum()) for edge in edges) / (4 * side)
