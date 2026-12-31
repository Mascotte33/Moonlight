"""Potion counts from the action bar (refill trigger).

Finds each saved potion picture on the action bar and reads the count in
the slot's bottom-right corner from the bar's digit font. Pictures are
``data/templates/potions/<health|mana|spirit>/*.png``: a whole action bar
slot (RGBA, the hotkey label and count masked out). Spirit potions count for
both. A slot is searched for on the whole window once and then checked in
place; it is searched again when the potion there changed.

The game draws a stack by its size (a few potions are one small flask), so a
slot found once keeps being read in place when its picture stops matching
and it is not found elsewhere. A picture named ``*_empty.png`` (the faded,
checkered slot of a potion you have none of) counts 0.

# doc: docs/prs/potion-count.md#potion-sprites

A count that cannot be read is unknown: the refill check goes to town on it
(once, until a count reads again). The digit that did not read is logged as
its picture (to add to ``DIGITS``) and the slot is saved in
``logs/potion_unknown``.

# doc: docs/prs/potion-count.md#potion-count
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path

import cv2
import numpy as np

from moonlight.perception.pictures import for_this_os

__all__ = ["DIGITS", "POTION_TEMPLATES_DIR", "PotionCounter", "load_shapes", "read_count"]

logger = logging.getLogger(__name__)

POTION_TEMPLATES_DIR = Path("data/templates/potions")
#: Slot pictures whose count did not read, to add their digits to ``DIGITS``.
UNKNOWN_SHOTS_DIR = Path("logs") / "potion_unknown"
#: At most this many of them are kept, the newest (the folder was full from
#: 2026-12-10 on and no new shape was kept).
UNKNOWN_SHOTS_MAX = 50
TYPES = ("health", "mana", "spirit")
#: Largest mean squared colour difference per mask pixel that counts as a match.
MATCH_THRESHOLD = 200.0
#: Action bar count digits: pixels with an RGB sum of 400 or more, row by row.
#: The game's count text is white with coloured edges, the potions are darker.
DIGITS = {
    # Linux client 2026-12-01, 261 mana potions: a 5 wide 2, and the same a row lower
    ".###./...#./...#./..##./.##../#####": "2",
    "...#./...#./..##./.##../#####/.....": "2",
    "###./..##/...#/..#./.#../####": "2",  # Linux client, 21 health potions 2026-11-21
    "###./.##./.##./.##./.##./####": "1",  # Linux client, 21 health potions
    ".##./.##./.##./.##./####/....": "1",  # Linux client (a row higher)
    "###./..#./..#./..#./..#./####": "1",  # Linux client
    "####/...#/.###/...#/...#/###.": "3",  # Linux client
    ".###./#.##./#####/..##./..##./.....": "4",  # Linux client 2026-11-21
    "..##./.###./#.##./#####/..##./..##.": "4",  # Linux client 2026-11-22
    "#..#/###./#.##/#..#/###./....": "8",  # cut off at the slot edge, 2026-11-25
    # Linux client 2026-11-25: digits a row higher or cut at the slot edge
    "####/...#/..##/..#./.##./.#..": "7",  # slanted, 77 health potions
    "...#./..##./.#.#./#####/...##/...#.": "4",  # 114 mana potions
    "..##/..#./.##./.#../##../....": "7",
    "###./#..#/###./#.##/#..#/###.": "8",
    "##./.#./.#./.#./.#./###": "1",
    ".#./.#./.#./.#./###/...": "1",
    "..##/..##/..#./##../####/....": "2",  # Linux client 2026-11-21
    ".##./###./.##./.##./.##./####": "1",
    "###./#..#/#..#/#..#/#..#/####": "0",
    "####/#.../###./..##/...#/###.": "5",
    ".####/.#..#/.####/.#.##/##..#/.####": "8",
    ".##./.##./.##./.##./.##./####": "1",
    "###./..##/..##/..#./.#../####": "2",
    "###./...#/.##./..##/...#/####": "3",
    "...#./..##./.#.#./#..#./#####/...#.": "4",
    "..###./.#.##./#..##./######/...##./...##.": "4",
    ".###/#.../####/#..#/#..#/####": "6",
    "####/...#/..#./.##./.#../##..": "7",
    "###./#..#/#..#/####/..##/###.": "9",
    # Linux client 2026-12-10, 303-335 mana potions: every 3xx count was unknown
    ".###/...#/..##/...#/...#/####": "3",
    ".###/#..#/####/#.##/#..#/####": "8",
}


# doc: docs/prs/potion-count.md#greyscale-digits
#: Real slot pictures named by their count (``322_1.png``): each digit in them
#: is a shape the reader knows. The client draws the count digits in many
#: shapes (blurred, a pixel wider, a row off); a picture whose count did not
#: read, saved with its count as its name, teaches the reader that shape.
EXAMPLES_DIR = Path("data/templates/potion_counts")
#: Rows of a slot picture the count digits are drawn in (they move a row or two).
COUNT_BAND = slice(22, None)
#: RGB sum of a pixel of the count text (white); the potions are darker.
LIT = 400
#: RGB sums from this one up are a share of a text pixel (the blurred edges).
SOFT_FROM = 250
#: A glyph is the digit of the closest shape when the shapes differ in at most
#: this share of their ink...
MAX_DIFF = 0.3
#: ...and the closest shape of any other digit differs by this share more.
MIN_MARGIN = 0.04
#: Glyphs with fewer lit pixels are specks of the potion picture, not digits.
MIN_GLYPH_PIXELS = 4
#: The narrowest digit (a 1) and the widest (a 4) in lit columns: a wider
#: glyph is digits that touch.
MIN_DIGIT_WIDTH = 3
MAX_DIGIT_WIDTH = 6

Shape = tuple[np.ndarray, str]


def _soft(slot: np.ndarray) -> np.ndarray:
    """How much each pixel of the count band is text, 0..1."""
    total = slot[COUNT_BAND].astype(np.float32).sum(axis=2)
    out: np.ndarray = np.clip((total - SOFT_FROM) / (LIT - SOFT_FROM), 0.0, 1.0)
    return out


def _spans(soft: np.ndarray) -> list[tuple[int, int]]:
    """Column ranges of the glyphs: runs of columns with a fully lit pixel."""
    lit = soft >= 1.0
    cols = lit.any(axis=0)
    spans, x = [], 0
    while x < len(cols):
        if not cols[x]:
            x += 1
            continue
        end = x
        while end < len(cols) and cols[end]:
            end += 1
        if lit[:, x:end].sum() >= MIN_GLYPH_PIXELS:
            spans.append((x, end))
        x = end
    return spans


def _tight(part: np.ndarray) -> np.ndarray:
    rows = np.nonzero(part.max(axis=1) > 0)[0]
    cols = np.nonzero(part.max(axis=0) > 0)[0]
    return part[rows[0] : rows[-1] + 1, cols[0] : cols[-1] + 1]


def _strip(soft: np.ndarray, x0: int, x1: int) -> np.ndarray:
    """The glyph's columns of the band, one column of its blur on each side."""
    return soft[:, max(0, x0 - 1) : x1 + 1]


def load_shapes(examples: Path = EXAMPLES_DIR, skip_count: str | None = None) -> list[Shape]:
    """The digit shapes: the old bitmaps in ``DIGITS`` and every digit of the
    example pictures in *examples* (but those of the count *skip_count*)."""
    shapes: list[Shape] = [
        (np.array([[c == "#" for c in r] for r in g.split("/")], np.float32), d)
        for g, d in DIGITS.items()
        if d.isdigit()
    ]
    for path in sorted(examples.glob("*.png")):
        label = path.stem.split("_")[0]
        if label == skip_count or not label.isdigit():
            continue
        bgr = cv2.imread(str(path))
        if bgr is None:
            continue
        soft = _soft(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        spans = _spans(soft)
        if len(spans) != len(label):
            continue  # digits that touch: not a shape of one digit
        for (x0, x1), digit in zip(spans, label, strict=True):
            shapes.append((_tight(_strip(soft, x0, x1)), digit))
    unique: dict[tuple[bytes, tuple[int, ...], str], Shape] = {}
    for shape, digit in shapes:  # most pictures repeat a shape: each is compared once
        key = (np.round(shape, 2).tobytes(), shape.shape, digit)
        unique.setdefault(key, (shape, digit))
    return list(unique.values())


def _differs(strip: np.ndarray, shape: np.ndarray) -> float:
    """Share of ink that differs between *strip* and *shape* at its best spot."""
    pad = 2
    h, w = shape.shape
    big = np.zeros((max(strip.shape[0], h) + 2 * pad, max(strip.shape[1], w) + 2 * pad), np.float32)
    big[pad : pad + strip.shape[0], pad : pad + strip.shape[1]] = strip
    sq = big * big
    diff = cv2.matchTemplate(big, shape, cv2.TM_SQDIFF)
    inside = cv2.matchTemplate(sq, np.ones_like(shape), cv2.TM_CCORR)
    total = float(sq.sum())
    # the shape against its spot, plus the strip's ink left outside the spot
    cost = diff + (total - inside)
    return float(cost.min()) / (total + float((shape * shape).sum()) + 1e-6)


def _digit(strip: np.ndarray, shapes: list[Shape]) -> tuple[str | None, float]:
    """The digit of the closest shape and how far (None: too far or unsure)."""
    best: dict[str, float] = {}
    for shape, digit in shapes:
        d = _differs(strip, shape)
        if d < best.get(digit, 2.0):
            best[digit] = d
    if not best:
        return None, 2.0
    ranked = sorted(best.items(), key=lambda kv: kv[1])
    digit, dist = ranked[0]
    runner_up = ranked[1][1] if len(ranked) > 1 else 2.0
    if dist > MAX_DIFF or runner_up - dist < MIN_MARGIN:
        return None, dist
    return digit, dist


def _touching(strip: np.ndarray, shapes: list[Shape]) -> tuple[str | None, float]:
    """Two digits drawn touching (the bars of 44, 2026-12-10): the split
    column where both halves read closest."""
    best: tuple[float, str] | None = None
    for cut in range(MIN_DIGIT_WIDTH + 1, strip.shape[1] - MIN_DIGIT_WIDTH):
        a, da = _digit(strip[:, : cut + 1], shapes)
        b, db = _digit(strip[:, cut - 1 :], shapes)
        if a is not None and b is not None and (best is None or da + db < best[0]):
            best = (da + db, a + b)
    return (None, 2.0) if best is None else (best[1], best[0])


_SHAPES: list[Shape] | None = None


def _shapes() -> list[Shape]:
    global _SHAPES
    if _SHAPES is None:
        _SHAPES = load_shapes()
    return _SHAPES


def read_count(slot: np.ndarray, shapes: list[Shape] | None = None) -> int | None:
    """The count in the bottom right of an action bar *slot* (RGB), or None.

    Each glyph is compared in greyscale, blur included, with every known
    shape at its best spot (a row or a column off), and takes the digit of
    the closest one.
    """
    shapes = _shapes() if shapes is None else shapes
    soft = _soft(slot)
    text = ""
    for x0, x1 in _spans(soft):
        strip = _strip(soft, x0, x1)
        digit = None
        if x1 - x0 <= MAX_DIGIT_WIDTH:
            digit, _ = _digit(strip, shapes)
        if digit is None and x1 - x0 >= 2 * MIN_DIGIT_WIDTH:
            digit, _ = _touching(strip, shapes)
        if digit is None:
            glyph = "/".join("".join("#" if v >= 1.0 else "." for v in r) for r in soft[:, x0:x1])
            logger.warning("potions: count does not read, unknown digit %s", glyph)
            return None
        text += digit
    return int(text) if text else None


def _save_unknown(pic: np.ndarray) -> None:
    """Keep the picture of a slot whose count did not read (2026-12-09: the
    logged glyph alone was the last row shift tried, not enough to add it)."""
    try:
        UNKNOWN_SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        kept = sorted(UNKNOWN_SHOTS_DIR.glob("*.png"), key=lambda p: p.stat().st_mtime)
        for old in kept[: max(0, len(kept) - UNKNOWN_SHOTS_MAX + 1)]:
            old.unlink()
        path = UNKNOWN_SHOTS_DIR / time.strftime("%Y%m%d-%H%M%S.png")
        cv2.imwrite(str(path), cv2.cvtColor(pic, cv2.COLOR_RGB2BGR))
        logger.warning("potions: slot picture kept in %s", path)
    except (OSError, cv2.error) as exc:
        logger.debug("potions: could not keep the slot picture: %s", exc)


class PotionCounter:
    """Health and mana potion totals read from a full client-window grab."""

    def __init__(
        self,
        grab: Callable[[], np.ndarray],
        templates_dir: Path = POTION_TEMPLATES_DIR,
        strong: Callable[[str], bool] | None = None,
    ) -> None:
        """*strong* tells per kind (``health`` / ``mana``) whether to count the strong
        potions (``strong_*.png``); False or None: the normal ones; spirit potions always count."""
        self._grab = grab
        self._strong = strong
        #: (type, name, rgb, mask, weight sum)
        self._kinds: list[tuple[str, str, np.ndarray, np.ndarray, float]] = []
        for kind in TYPES:
            for shared in sorted((templates_dir / kind).glob("*.png")):
                path = for_this_os(shared)
                bgra = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
                if bgra is None or bgra.ndim != 3 or bgra.shape[2] != 4:
                    raise FileNotFoundError(f"missing or non-RGBA potion picture: {path}")
                rgb = np.ascontiguousarray(bgra[:, :, 2::-1]).astype(np.float32)
                weight = bgra[:, :, 3].astype(np.float32) / 255.0
                mask = np.repeat(weight[:, :, None], 3, axis=2)
                self._kinds.append((kind, f"{kind}/{path.stem}", rgb, mask, float(weight.sum())))
        self._slots: dict[str, tuple[int, int]] = {}  # name -> slot top-left
        #: ``"health"`` / ``"mana"`` -> the slot picture the last
        #: :meth:`counts` read for it (the first found; a spirit slot counts
        #: for both).
        self.crops: dict[str, np.ndarray] = {}

    def counts(self) -> dict[str, int | None]:
        """``{"health": n, "mana": n}``; None when unknown (no potion found
        on the bar, or a count that does not read)."""
        frame = self._grab()
        totals: dict[str, int | None] = {"health": None, "mana": None}
        unknown: set[str] = set()
        self.crops = {}
        strong = {
            kind: self._strong is not None and self._strong(kind) for kind in ("health", "mana")
        }
        #: (kind, name, slot picture, matched)
        found: list[tuple[str, str, tuple[int, int], np.ndarray, bool]] = []
        for kind, name, rgb, mask, weight in self._kinds:
            if kind != "spirit" and name.startswith(f"{kind}/strong_") != strong[kind]:
                continue
            h, w = rgb.shape[:2]
            spot = self._find(frame, name, rgb, mask, weight)
            matched = spot is not None
            if spot is None:  # seen before: the stack changed its picture
                # ponytail: trusts the slot still holds this potion; an item
                # moved into it is read as the potion until the bot restarts.
                spot = self._slots.get(name)
            if spot is not None:
                x, y = spot
                found.append((kind, name, spot, frame[y : y + h, x : x + w].copy(), matched))
        # A slot counts once: with no potions before the shop its "empty" picture
        # was found there, and after it both pictures read the new count (180
        # bought read 360, 2026-12-29). The picture that matches now goes first.
        found.sort(key=lambda f: (not f[4], f[1].endswith("_empty")))
        read: list[tuple[int, int]] = []
        for kind, name, (x, y), pic, matched in found:
            h, w = pic.shape[:2]
            if any(abs(x - rx) < w // 2 and abs(y - ry) < h // 2 for rx, ry in read):
                continue
            n = 0 if matched and name.endswith("_empty") else read_count(pic)
            if n is None and not matched:
                continue
            read.append((x, y))
            if n is None:
                _save_unknown(pic)
            for t in ("health", "mana") if kind == "spirit" else (kind,):
                self.crops.setdefault(t, pic)
                if n is None:
                    unknown.add(t)
                else:
                    totals[t] = (totals[t] or 0) + n
        return {t: None if t in unknown else n for t, n in totals.items()}

    def _find(
        self, frame: np.ndarray, name: str, rgb: np.ndarray, mask: np.ndarray, weight: float
    ) -> tuple[int, int] | None:
        h, w = rgb.shape[:2]
        spot = self._slots.get(name)
        if spot is not None:
            x, y = spot
            here = frame[y : y + h, x : x + w].astype(np.float32)
            if here.shape == rgb.shape:
                score = cv2.matchTemplate(here, rgb, cv2.TM_SQDIFF, mask=mask)[0, 0]
                if score / weight < MATCH_THRESHOLD:
                    return spot
        scores = cv2.matchTemplate(frame.astype(np.float32), rgb, cv2.TM_SQDIFF, mask=mask)
        _, _, (x, y), _ = cv2.minMaxLoc(scores)
        if scores[y, x] / weight >= MATCH_THRESHOLD:
            return None  # the last spot stays in _slots, read in place by counts()
        self._slots[name] = (x, y)
        return x, y
