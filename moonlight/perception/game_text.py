"""Read the outlined text the client draws over the game view.

Names, damage numbers and server messages use one bitmap font, the client's
``fonts/Verdana10px`` (copied into ``data/assets/fonts`` by
``tools/extract_client_assets.py``): a light fill inside a black outline. A
glyph matches where its outline pixels are dark and its fill pixels are not,
whatever colour the text is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

__all__ = ["FONT", "Glyph", "load_font", "read_text"]

FONT = Path("data/assets/fonts/Verdana10px")
DIGITS = "0123456789"
DARK = 60  # max channel of an outline pixel
MIN_SCORE = 0.9  # share of a glyph's pixels that must agree


@dataclass(frozen=True)
class Glyph:
    char: str
    fill: np.ndarray  # bool, the light pixels
    outline: np.ndarray  # bool, the black pixels
    y: int  # rows below the line top
    advance: int


def load_font(font: Path = FONT) -> dict[str, Glyph]:
    """The glyphs of an AngelCode ``.fnt`` + ``.png`` bitmap font."""
    sheet = np.array(Image.open(font.with_suffix(".png")).convert("RGBA"))
    glyphs: dict[str, Glyph] = {}
    for line in font.with_suffix(".fnt").read_text(encoding="utf-8").splitlines():
        if not line.startswith("char "):
            continue
        d = {k: int(v) for k, v in re.findall(r"(\w+)=(-?\d+)", line)}
        x, y, w, h = d["x"], d["y"], d["width"], d["height"]
        cell = sheet[y : y + h, x : x + w]
        opaque = cell[:, :, 3] > 0
        light = cell[:, :, :3].max(axis=2) > 100
        ch = chr(d["id"])
        glyphs[ch] = Glyph(ch, opaque & light, opaque & ~light, d["yoffset"], d["xadvance"])
    return glyphs


def _scores(dark: np.ndarray, glyph: Glyph) -> np.ndarray:
    """Share of the glyph's pixels that agree, at every top-left position."""
    h, w = glyph.fill.shape
    rows, cols = dark.shape[0] - h + 1, dark.shape[1] - w + 1
    if rows <= 0 or cols <= 0 or not glyph.fill.any():
        return np.zeros((max(rows, 0), max(cols, 0)))
    total = np.zeros((rows, cols))
    for yy, xx in zip(*np.nonzero(glyph.fill), strict=True):
        total += ~dark[yy : yy + rows, xx : xx + cols]
    for yy, xx in zip(*np.nonzero(glyph.outline), strict=True):
        total += dark[yy : yy + rows, xx : xx + cols]
    out: np.ndarray = total / (glyph.fill.sum() + glyph.outline.sum())
    return out


def read_text(
    image: np.ndarray, glyphs: dict[str, Glyph], chars: str = DIGITS, min_score: float = MIN_SCORE
) -> str:
    """The *chars* written on one line of *image* (RGB), left to right."""
    dark = image[:, :, :3].max(axis=2) < DARK
    found: list[tuple[float, int, int, str]] = []  # score, x, width, char
    for ch in chars:
        g = glyphs.get(ch)
        if g is None:
            continue
        s = _scores(dark, g)
        for yy, xx in zip(*np.nonzero(s >= min_score), strict=True):
            found.append((float(s[yy, xx]), int(xx), g.fill.shape[1], ch))
    found.sort(reverse=True)
    taken: list[tuple[int, int, str]] = []
    for _, x, w, ch in found:
        if all(x + w - 2 <= tx or tx + tw - 2 <= x for tx, tw, _ in taken):
            taken.append((x, w, ch))
    return "".join(ch for _, _, ch in sorted(taken))
