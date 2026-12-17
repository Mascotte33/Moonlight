"""Echo raid triggers on the game screen, found by their glowing core.

An echo raid trigger is a turning red swirl that stays on one tile until
someone walks into it, which spawns stronger monsters. Its arms turn from
frame to frame, but every frame has the same bright salmon core: light
red, orange and pink pixels with some blue in them. Fire and lava have
almost no blue; health bars and blood are darker; light wood is less red;
pink crystals have more blue than green (the core has less).

:func:`find_echo_raids` returns the game-grid slot ``(col, row)`` of each
core big enough to be a trigger. The sprite is 2x2 tiles drawn up and to
the left of its own tile, so the core's centre lies just inside the
top-left corner of that tile.

A core next to a creature's health bar is the creature itself (the tainted
soul is a red orb of the same salmon), so it is never a trigger.

# doc: docs/prs/echo-raid.md#swirl-scan
"""

from __future__ import annotations

import cv2
import numpy as np

from moonlight.perception.creatures import find_creatures

__all__ = ["CORE_SHARE", "find_echo_raids"]

_COLS, _ROWS = 15, 11
#: Core pixels per tile area that make a trigger (wiki frames 0.12-0.33, the live
#: client 0.065 in tests/echo_raid_live.png; wooden crates stay under 0.005).
CORE_SHARE = 0.04
#: The core's centre sits this far up-left of its tile's middle, in tiles.
_CORE_OFFSET = 0.35
_CLOSE_KERNEL = np.ones((3, 3), np.uint8)


#: RGB bounds of a core pixel: bright red with some blue, not white.
_CORE_LOW, _CORE_HIGH = np.array([230, 60, 30]), np.array([255, 255, 215])
#: Red minus green of a core pixel at least: light wood (crates) is 30-50, the core ~110.
_CORE_RED_OVER_GREEN = 60
# Green minus blue of a core pixel at least: the core's salmon is 16..142 (5th..95th
# percentile), the pink city crystals -100..-25 (tests/echo_raid_crystals.png).
_CORE_GREEN_OVER_BLUE = 0
#: Median green minus blue of a whole core at most: the trigger's salmon is 30-31 (every
#: wiki frame and the live client), a ham on the floor 67-68 (owner 2026-11-29: the bot
#: right-clicked the food it dropped, tests/echo_raid_ham.png; every blob it took for a
#: trigger in logs/echo_raids since 2026-11-21 is 52-68), the orange fire of Venore's
#: fire basins 107..134 (tests/echo_raid_fire_basins.png).
_CORE_MEDIAN_GREEN_OVER_BLUE = 42


def find_echo_raids(frame: np.ndarray, grid: tuple[int, int, int, int]) -> list[tuple[int, int]]:
    """Slots ``(col, row)`` of the echo raid triggers in the game grid, sorted.

    *frame* is an RGB screenshot (as the capture gives it), *grid* the calibrated ``(x, y, w, h)``.
    """
    gx, gy, gw, gh = grid
    crop = frame[gy : gy + gh, gx : gx + gw]
    if crop.size == 0:
        return []
    if crop.shape[2] != 3:
        crop = np.ascontiguousarray(crop[:, :, :3])
    core = cv2.inRange(crop, _CORE_LOW, _CORE_HIGH)
    if not cv2.countNonZero(core):
        return []
    # Few pixels pass the bounds: the colour checks run on those alone.
    pts = cv2.findNonZero(core).reshape(-1, 2).astype(np.intp)
    xs, ys = pts[:, 0], pts[:, 1]
    red, green, blue = (crop[ys, xs, i].astype(np.int16) for i in range(3))
    bad = (red - green < _CORE_RED_OVER_GREEN) | (green - blue < _CORE_GREEN_OVER_BLUE)
    if bad.all():
        return []
    core[ys[bad], xs[bad]] = 0
    xs, ys = xs[~bad], ys[~bad]
    # The blobs are looked for only around the pixels kept (2 px more for the
    # closing): orange around a fight widened it to most of the grid live.
    x0, y0 = max(0, int(xs.min()) - 2), max(0, int(ys.min()) - 2)
    x1, y1 = min(gw, int(xs.max()) + 3), min(gh, int(ys.max()) + 3)
    crop, core = crop[y0:y1, x0:x1], core[y0:y1, x0:x1]
    mask = cv2.morphologyEx(core, cv2.MORPH_CLOSE, _CLOSE_KERNEL)
    count, labels, stats, centres = cv2.connectedComponentsWithStats(mask)
    centres = centres + (x0, y0)
    tw, th = gw / _COLS, gh / _ROWS
    slots: list[tuple[int, int]] = []
    biggest_first = sorted(range(1, count), key=lambda label: -stats[label, cv2.CC_STAT_AREA])
    for label in biggest_first:  # 0 is the background
        if stats[label, cv2.CC_STAT_AREA] < CORE_SHARE * tw * th:
            break
        lx, ly, lw, lh = stats[label, :4]
        box = (slice(ly, ly + lh), slice(lx, lx + lw))
        pixels = (labels[box] == label) & (core[box] > 0)
        patch = crop[box]
        green_over_blue = patch[..., 1][pixels].astype(np.int16) - patch[..., 2][pixels]
        if np.median(green_over_blue) > _CORE_MEDIAN_GREEN_OVER_BLUE:
            continue  # orange: fire, not the salmon core
        cx, cy = centres[label]
        col, row = int(cx / tw + _CORE_OFFSET), int(cy / th + _CORE_OFFSET)
        next_to_a_core = any(max(abs(col - c), abs(row - r)) <= 1 for c, r in slots)
        if 0 <= col < _COLS and 0 <= row < _ROWS and not next_to_a_core:
            slots.append((col, row))  # a smaller blob next to a core is one of its rays
    if not slots:
        return []
    # doc: docs/prs/near-targeting.md#echo-not-creature
    creatures = find_creatures(frame, grid)
    return sorted(
        (col, row)
        for col, row in slots
        if not any(max(abs(col - c), abs(row - r)) <= 1 for c, r in creatures)
    )
