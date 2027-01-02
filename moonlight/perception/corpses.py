"""Lootable corpses on the game grid, found by their turning loot ring.

The OTS marks a corpse with loot by a ring of small light-blue dots and
X sparkles that turns over the corpse. The dots are a pale blue (blue
20-60 over red, green close to red: RGB about 160, 178, 205), which fire,
skin, white text, skulls and gravel are not, and neither are the river
(blue far over red) or a blue orb (green far over red). They are small
specks; a "puff" cloud has the same color but is one big blob, so blobs
over ``DOT_PIXELS``, and specks next to one, are dropped.

Blue specks are not enough: a live amazon's outfit and the smoke of a
spell sparkle the same blue (loot shots 2026-11-04). The ring is one known
32 px animation of 16 frames, a circle of dots around the tile's middle
(the owner's Loot_Effect.gif, kept in ``loot_ring.png``), so a tile counts
only when its specks match one of those frames (:func:`ring_shape`). The
shape alone is enough, so a ring is seen while the view scrolls too (the
character walks on right after a kill, bot.log 2026-11-04).

# doc: docs/prs/corpse-loot.md#ring-check
# doc: docs/prs/client-hotkeys.md#ring-anywhere
# doc: docs/prs/client-hotkeys.md#ring-color
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np

from moonlight.perception.creatures import PLAYER_SLOT

__all__ = [
    "DOT_PIXELS",
    "FARTHEST",
    "GAP",
    "RING_SHAPE",
    "Ring",
    "RingWatch",
    "ring_shape",
    "slot_ring",
]

_COLS, _ROWS = 15, 11
#: Most tiles from the player to the grid's edge (its columns are 7 to each side).
FARTHEST = 7
#: Least seconds between two looks (a look costs about 45 ms).
GAP = 0.1
#: Largest blob of ring color that is a dot (dots measured <= 47, puffs >= 250).
DOT_PIXELS = 60
#: Least match of a tile's specks with a ring frame (rings 0.52-0.63, fire,
#: grass and spell smoke 0.0-0.44, loot shots 2026-11-04).
RING_SHAPE = 0.48
#: The ring's 16 animation frames, 32 px each, side by side.
_RING_STRIP = cv2.imread(str(Path(__file__).with_name("loot_ring.png")), cv2.IMREAD_GRAYSCALE)
if _RING_STRIP is None:
    raise FileNotFoundError("moonlight/perception/loot_ring.png is missing")
_RING_FRAMES = [
    (_RING_STRIP[:, x : x + 32] > 0).astype(np.float32) for x in range(0, _RING_STRIP.shape[1], 32)
]
#: Ones of the ring frame with the fewest (the bound in :func:`ring_shape`).
_RING_ONES = min(int(ring.sum()) for ring in _RING_FRAMES)
#: Margin on that bound for the search's float rounding.
_ROUNDING = 0.01


def _bright(block: np.ndarray) -> np.ndarray:
    """Loot-ring dots in an RGB ``uint8`` *block*: pale blue specks, big blobs dropped."""
    r, g, b = cv2.split(block if block.shape[2] == 3 else np.ascontiguousarray(block[..., :3]))
    # Linux draws the dots a little darker and bluer (r 89..108, b - r 61..62, 2026-11-21).
    # uint8 OpenCV ops, 4x faster than int16 numpy: b >= g >= r, so b - r and g - r
    # never saturate where it matters.
    color = cv2.bitwise_and(cv2.inRange(r, 85, 255), cv2.compare(g, r, cv2.CMP_GE))
    color = cv2.bitwise_and(color, cv2.compare(b, g, cv2.CMP_GE))
    color = cv2.bitwise_and(color, cv2.inRange(cv2.subtract(b, r), 20, 70))
    color = cv2.bitwise_and(color, cv2.inRange(cv2.subtract(g, r), 0, 35))
    if not cv2.countNonZero(color):
        return np.zeros(color.shape, bool)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(color)
    blobs = np.flatnonzero(stats[1:, cv2.CC_STAT_AREA] > DOT_PIXELS) + 1
    if not len(blobs):  # most frames: every speck is a dot
        dots: np.ndarray = color != 0
        return dots
    blob = np.zeros(color.shape, np.uint8)
    for i in blobs:
        x, y, w, h = stats[i, :4]
        blob[y : y + h, x : x + w] |= (labels[y : y + h, x : x + w] == i).view(np.uint8)
    # a puff's shading cuts dot-sized bits off its edge: drop what sits by a blob
    # (a blob's own pixels are in its dilation, so what is left are the dots)
    near_blob = cv2.dilate(blob, np.ones((15, 15), np.uint8))
    out: np.ndarray = (color != 0) & (near_blob == 0)
    return out


def ring_shape(specks: np.ndarray, least: float = 0.0) -> float:
    """How well *specks* (a 2x2-tile mask centred on a tile) match a ring frame, up to 1.

    A tile that cannot score *least* scores 0 unmatched. A frame's score is
    sum(W.T) / (|W| |T|) over a window W; T has k ones and W n lit pixels, so it
    is at most sqrt(n / k): a tile lit less than ``least ** 2 * k`` pixels never
    gets there (3 tiles in 4 live, the best of them scored 0.33; 24 -> 13 ms a look).
    """
    small = cv2.resize(specks.astype(np.float32), (64, 64), interpolation=cv2.INTER_AREA)
    fewest = math.ceil((least - _ROUNDING) ** 2 * _RING_ONES) if least > _ROUNDING else 1
    if cv2.countNonZero(small) < max(1, fewest):
        return 0.0
    # Plain correlation: the mean-removed kind scored fire and bare grass 1.0
    # where a spot had no specks at all (loot shots 2026-11-04).
    return max(
        float(cv2.matchTemplate(small, ring, cv2.TM_CCORR_NORMED).max()) for ring in _RING_FRAMES
    )


class Ring(NamedTuple):
    """A turning loot ring: the middle of its tile and how far it is."""

    point: tuple[int, int]  # frame pixel
    tiles_away: int  # 0 = the player's own tile, 1 = the 8 around it


def slot_ring(grid: tuple[int, int, int, int], slot: tuple[int, int]) -> Ring:
    """The middle of game-grid *slot* ``(col, row)`` and its distance from the player."""
    gx, gy, gw, gh = grid
    tw, th = gw / _COLS, gh / _ROWS
    (col, row), (pc, pr) = slot, PLAYER_SLOT
    point = (round(gx + (col + 0.5) * tw), round(gy + (row + 0.5) * th))
    return Ring(point, max(abs(col - pc), abs(row - pr)))


class RingWatch:
    """Finds loot rings on the game grid, up to *farthest* tiles from the player.

    Icy ground is full of ring-blue specks: a look at the whole grid took over
    0.1 s in Svargrond, so every tick did, and the walk overshot its turns (2027-01-02).
    """

    def __init__(self, grid: tuple[int, int, int, int], farthest: int = FARTHEST) -> None:
        gx, gy, gw, gh = grid
        self._grid, self._tile_size = grid, (gw / _COLS, gh / _ROWS)
        self._box = (slice(gy, gy + gh), slice(gx, gx + gw))
        self._looked_at = float("-inf")
        self._farthest = farthest
        # One tile more is scored: a ring between two tiles belongs to the better one.
        pc, pr = PLAYER_SLOT
        near = farthest + 1
        self._cols = range(max(0, pc - near), min(_COLS, pc + near + 1))
        self._rows = range(max(0, pr - near), min(_ROWS, pr + near + 1))

    def rings(self, frame: np.ndarray, now: float) -> list[Ring]:
        """Loot rings in reach of the watch, nearest first (*frame* is RGB)."""
        if now - self._looked_at < GAP:
            return []
        self._looked_at = now
        tw, th = self._tile_size
        # half a tile of blank around the grid: a ring at its edge is matched whole
        pad_x, pad_y = round(tw / 2), round(th / 2)
        specks = np.pad(_bright(frame[self._box]), ((pad_y,), (pad_x,)))
        # A tile with no speck scores 0: summed-area table, so only tiles with
        # specks are matched (16 templates each; 165 tiles took ~30 ms a look).
        sums = cv2.integral(specks.view(np.uint8))
        scores = np.zeros((_ROWS, _COLS))
        for row in self._rows:
            top, bottom = round(row * th), round(row * th + 2 * th)
            bottom = min(bottom, specks.shape[0])
            for col in self._cols:
                left, right = round(col * tw), round(col * tw + 2 * tw)
                right = min(right, specks.shape[1])
                if (
                    sums[bottom, right] - sums[top, right] - sums[bottom, left] + sums[top, left]
                ) > 0:
                    scores[row, col] = ring_shape(specks[top:bottom, left:right], RING_SHAPE)
        # A ring between two tiles (mid-step) matches on both; it belongs to the better one.
        padded = np.pad(scores, 1)
        around = [padded[r : r + _ROWS, c : c + _COLS] for r in range(3) for c in range(3)]
        is_ring = (scores >= RING_SHAPE) & (scores == np.maximum.reduce(around))
        # ponytail: the player's own tile counts (owner 2026-11-04: a corpse
        # under the character), though their outfit may sparkle the same
        # blue; mask the outfit if it is clicked with no corpse there.
        found = [
            slot_ring(self._grid, (int(col), int(row)))
            for row, col in zip(*np.nonzero(is_ring), strict=True)
        ]
        return sorted(
            (ring for ring in found if ring.tiles_away <= self._farthest),
            key=lambda ring: ring.tiles_away,
        )
