"""Draw the world map with the client's own item pictures, for ``tools/world_map.py``.

Every 256x256 piece becomes a picture at 8 px a sqm (``game/``) and one at 2 px
(``game/s/``) for looking from far, plus its item list (``game/i/``): the page
draws those itself, full size, when zoomed in.
"""

from __future__ import annotations

import base64
from multiprocessing import get_context
from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.world_map import pack

PIECE = 256
PX = 8
FAR_PX = 2
_SPRITE = 32
_WORKERS = 5

_items: tuple[np.ndarray, np.ndarray] | None = None
_atlas: tuple[np.ndarray, np.ndarray] | None = None
_out = Path()


def make_atlas(ids: np.ndarray, pictures: Path, px: int) -> tuple[np.ndarray, np.ndarray]:
    """The pictures cut into sqm, colour times alpha: ``cells`` and ``index[id, up, left]``.

    A picture bigger than one sqm reaches up and left from the sqm it stands on.
    ``index`` is -1 where nothing is drawn.
    """
    index = np.full((65536, 2, 2), -1, np.int32)
    cells: list[np.ndarray] = []
    for i in ids.tolist():
        path = pictures / f"{i}.png"
        image = cv2.imread(str(path), cv2.IMREAD_UNCHANGED) if path.exists() else None
        if image is None:
            continue
        image = image.astype(np.float32)
        image[..., :3] *= image[..., 3:] / 255
        high, wide = image.shape[0] // _SPRITE, image.shape[1] // _SPRITE
        if px != _SPRITE:
            image = cv2.resize(image, (wide * px, high * px), interpolation=cv2.INTER_AREA)
        for up in range(high):
            for left in range(wide):
                y, x = (high - 1 - up) * px, (wide - 1 - left) * px
                cell = image[y : y + px, x : x + px]
                if cell[..., 3].any():
                    index[i, up, left] = len(cells)
                    cells.append(np.rint(cell).astype(np.uint16))
    return np.stack(cells), index


def draw(
    x: np.ndarray, y: np.ndarray, item: np.ndarray, atlas: tuple[np.ndarray, np.ndarray],
    size: int = PIECE,
) -> np.ndarray:  # fmt: skip
    """The BGR picture of items in drawing order; x and y count from the picture's corner."""
    cells, index = atlas
    order = np.arange(len(x))
    parts = []
    for up in (0, 1):
        for left in (0, 1):
            cell = index[item, up, left]
            at_x, at_y = x - left, y - up
            ok = (cell >= 0) & (at_x >= 0) & (at_y >= 0) & (at_x < size) & (at_y < size)
            parts.append((at_y[ok] * size + at_x[ok], order[ok], cell[ok]))
    place, turn, cell = (np.concatenate(p) for p in zip(*parts, strict=True))
    by = np.lexsort((turn, place))
    place, cell = place[by], cell[by]
    # The n-th thing on each sqm is drawn in round n: rounds never touch a sqm twice.
    first = np.searchsorted(place, place)
    rounds = np.arange(len(place)) - first
    px = cells.shape[1]
    out = np.zeros((size * size, px, px, 3), np.uint16)
    for n in range(int(rounds.max(initial=-1)) + 1):
        now = rounds == n
        paint, at = cells[cell[now]], place[now]
        out[at] = paint[..., :3] + out[at] * (255 - paint[..., 3:]) // 255
    grid = out.reshape(size, size, px, px, 3).swapaxes(1, 2)
    return np.minimum(grid, 255).astype(np.uint8).reshape(size * px, size * px, 3)


def piece_items(px: int, py: int, z: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """x, y (from the piece's corner) and id in drawing order, with the row and
    column next to it, whose big pictures reach in."""
    assert _items is not None
    spots, item = _items
    found = []
    for x0, x1 in ((px, px + PIECE), (px + PIECE, px + PIECE + 1)):
        lo = np.searchsorted(spots, np.uint64((z << 32) | (x0 << 16)))
        hi = np.searchsorted(spots, np.uint64((z << 32) | (x1 << 16)))
        near, ids = spots[lo:hi], item[lo:hi]
        y = (near & np.uint64(0xFFFF)).astype(np.int64) - py
        ok = (y >= 0) & (y <= PIECE)
        x = ((near[ok] >> np.uint64(16)) & np.uint64(0xFFFF)).astype(np.int64) - px
        found.append((x, y[ok], ids[ok]))
    x, y, ids = (np.concatenate(f) for f in zip(*found, strict=True))
    by = np.lexsort((np.arange(len(x)), x, y))
    return x[by], y[by], ids[by]


def item_list(x: np.ndarray, y: np.ndarray, item: np.ndarray) -> str:
    """The piece's items as base64 of 16-bit numbers: sqm (y*256+x), how many, their ids."""
    own = (x < PIECE) & (y < PIECE)
    sqm = (y[own] * PIECE + x[own]).astype("<u2")
    item = item[own].astype("<u2")
    starts = np.flatnonzero(np.r_[True, sqm[1:] != sqm[:-1]]) if len(sqm) else np.zeros(0, int)
    counts = np.diff(np.r_[starts, len(sqm)])
    heads = np.stack([sqm[starts], counts.astype("<u2")], axis=1).ravel()
    out = np.insert(item, np.repeat(starts, 2), heads)
    return base64.b64encode(out.astype("<u2").tobytes()).decode()


def _write_piece(piece: tuple[int, int, int]) -> None:
    assert _atlas is not None
    x, y, item = piece_items(*piece)
    name = "{}_{}_{}".format(*piece)
    picture = draw(x, y, item, _atlas)
    cv2.imwrite(str(_out / f"{name}.jpg"), picture, [cv2.IMWRITE_JPEG_QUALITY, 82])
    far = cv2.resize(picture, (PIECE * FAR_PX,) * 2, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(_out / "s" / f"{name}.jpg"), far, [cv2.IMWRITE_JPEG_QUALITY, 85])
    (_out / "i" / f"{name}.js").write_text(f'G("{name}","{item_list(x, y, item)}")')


def write_world(
    x: np.ndarray, y: np.ndarray, z: np.ndarray, item: np.ndarray, pictures: Path, out: Path,
    only: list[tuple[int, int, int]] | None = None,
) -> int:  # fmt: skip
    """Draw every piece of the world (or *only* some) into *out*; how many."""
    global _items, _atlas, _out
    spots = pack(x, y, z)
    by = np.argsort(spots, kind="stable")  # the order on a sqm is the drawing order
    _items = spots[by], item[by]
    _atlas = make_atlas(np.unique(item), pictures, PX)
    _out = out
    for folder in (out, out / "s", out / "i"):
        folder.mkdir(parents=True, exist_ok=True)
    corners = np.unique(pack(x - x % PIECE, y - y % PIECE, z)).tolist()
    pieces = only or [((c >> 16) & 0xFFFF, c & 0xFFFF, c >> 32) for c in corners]
    cv2.setNumThreads(1)
    with get_context("fork").Pool(_WORKERS) as pool:
        for _ in pool.imap_unordered(_write_piece, pieces, chunksize=4):
            pass
    return len(pieces)
