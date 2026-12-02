"""Name a battle-list row by drawing every monster name and comparing.

The battle list writes names in Verdana Bold 11. Each name from the client's
creature list (``data/assets/index.json``) is drawn once in that font; a row's
name pixels go to the drawing they overlap best. A name hash is matched once
and remembered, so each tick only looks it up.
"""

from __future__ import annotations

import json
import logging
from functools import cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from moonlight.perception.battle import name_text_mask

__all__ = ["FONT", "MonsterNames", "title"]

logger = logging.getLogger(__name__)

FONT = Path("/usr/share/fonts/truetype/msttcorefonts/Verdana_Bold.ttf")
INDEX = Path(__file__).resolve().parents[2] / "data" / "assets" / "index.json"
#: Share of pixels a drawing must share with the row (overlap / union).
MIN_SCORE = 0.6
#: Drawings this many pixels wider/taller than the row are not tried.
SIZE_SLACK = (3, 2)
SMALL_WORDS = {"of", "the", "a", "an", "in", "on", "and", "from", "to"}


def title(name: str) -> str:
    """*name* as the client writes it ("demon of the deep" -> "Demon of the Deep")."""
    words = name.split(" ")
    return " ".join(
        w if (i and w in SMALL_WORDS) or not w[:1].islower() else w[:1].upper() + w[1:]
        for i, w in enumerate(words)
    )


def _trim(bits: np.ndarray) -> np.ndarray:
    ys, xs = np.nonzero(bits)
    if not ys.size:
        return bits[:0, :0]
    return bits[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]


def _draw(text: str, font: ImageFont.FreeTypeFont) -> np.ndarray:
    left, top, right, bottom = (int(v) for v in font.getbbox(text))
    image = Image.new("L", (right - left + 2, bottom - top + 2))
    ImageDraw.Draw(image).text((1 - left, 1 - top), text, fill=255, font=font)
    return _trim(np.array(image) > 110)


def _overlap(row: np.ndarray, drawn: np.ndarray) -> float:
    """Best overlap/union of *drawn* slid around *row*."""
    h = max(row.shape[0], drawn.shape[0]) + 2
    w = max(row.shape[1], drawn.shape[1]) + 4
    a = np.zeros((h, w), bool)
    a[1 : 1 + row.shape[0], 2 : 2 + row.shape[1]] = row
    best = 0.0
    for dy in range(h - drawn.shape[0] + 1):
        for dx in range(w - drawn.shape[1] + 1):
            b = np.zeros_like(a)
            b[dy : dy + drawn.shape[0], dx : dx + drawn.shape[1]] = drawn
            union = (a | b).sum()
            best = max(best, float((a & b).sum() / union) if union else 0.0)
    return best


@cache
def _drawings(index: Path, font: Path) -> dict[str, np.ndarray]:
    if not index.exists() or not font.exists():
        logger.warning("monster names off: missing %s or %s", index, font)
        return {}
    names = json.loads(index.read_text(encoding="utf-8"))["creatures"]
    face = ImageFont.truetype(str(font), 11)
    return {title(n): _draw(title(n), face) for n in names}


def best_name(bits: np.ndarray, drawings: dict[str, np.ndarray]) -> tuple[str, float]:
    """The drawing that fits the name pixels *bits* best, and how well."""
    row = _trim(bits)
    best = ("", 0.0)
    if not row.size:
        return best
    for name, drawn in drawings.items():
        if abs(drawn.shape[1] - row.shape[1]) > SIZE_SLACK[0]:
            continue
        if abs(drawn.shape[0] - row.shape[0]) > SIZE_SLACK[1]:
            continue
        score = _overlap(row, drawn)
        if score > best[1]:
            best = (name, score)
    return best


class MonsterNames:
    """Turns a battle-list name crop into a monster name ("" when unsure)."""

    def __init__(self, index: Path = INDEX, font: Path = FONT) -> None:
        self._index, self._font = index, font
        self._known: dict[str, str] = {}

    def name_for(self, name_hash: str, name_crop: np.ndarray, clue_crop: np.ndarray) -> str:
        if name_hash in self._known:
            return self._known[name_hash]
        name, score = best_name(name_text_mask(name_crop), _drawings(self._index, self._font))
        found = name if score >= MIN_SCORE else ""
        logger.info("battle list name %r (score %.2f)", found or name, score)
        self._known[name_hash] = found
        return found
