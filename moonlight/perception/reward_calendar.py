"""The daily reward calendar ("Anniversary Calendar") the client opens after a login.

It is found by its title (:data:`TITLE`, grey on grey: matched in greyscale).
Its buttons are found by their light text only (:func:`_lit`): an open
reward's "Claim" is light, a locked or claimed one's is dark grey, so only
the open ones match :data:`CLAIM`. "Close" is searched for in the calendar's
own box, so another window's Close never counts.

Claiming a reward that ends a running temporary bonus first asks "Replace
Active Bonus?" (the calendar closes meanwhile, and opens again after the
answer). That box has no template: its "Yes" is read by Tesseract.

Every frame is RGB, in screen pixels; every spot returned is a button's centre.

# doc: docs/prs/daily-rewards.md#calendar
"""

from __future__ import annotations

import functools
import logging
import re
from pathlib import Path

import cv2
import numpy as np

__all__ = [
    "CLAIM",
    "CLOSE",
    "TITLE",
    "calendar_at",
    "claim_buttons",
    "close_button",
    "progress",
    "yes_button",
]

log = logging.getLogger(__name__)

_DIR = Path("data") / "templates" / "rewards"
#: "Anniversary Calendar", the window's title (greyscale).
TITLE = _DIR / "calendar_title.png"
#: An open reward's "Claim" text (light text mask).
CLAIM = _DIR / "claim.png"
#: The calendar's "Close" text (light text mask).
CLOSE = _DIR / "close.png"
_MATCH = 0.85
_LIT = 450  # light text: an RGB sum of 450 or more ...
_GREY = 60  # ... and its channels within this of each other
#: The calendar's box from its title's top-left (measured at 1680x1050):
#: x from, x to, y from, y to.
_BOX = (-400, 520, -10, 560)
#: The progress number in its circle, from the title's top-left.
_PROGRESS = (248, 300, 62, 102)
#: Below this the progress badge's disc is dark (its digits and ring are light).
_DISC = 70
#: Where the "Replace Active Bonus?" box may stand: the middle of the screen.
_DIALOG = (0.25, 0.75, 0.25, 0.75)
_SCALE = 4
_DIGIT = 120  # the progress digits: grey 120 or brighter


@functools.cache
def _template(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise FileNotFoundError(f"template {path} missing")
    return image


def _lit(frame: np.ndarray) -> np.ndarray:
    """255 on the light grey text pixels of an RGB *frame*, else 0."""
    rgb = frame.astype(np.int32)
    on = (rgb.sum(axis=2) >= _LIT) & (rgb.max(axis=2) - rgb.min(axis=2) <= _GREY)
    return (on * 255).astype(np.uint8)


def _matches(image: np.ndarray, template: np.ndarray) -> list[tuple[int, int]]:
    """Top-left of every match of *template* in *image*, best first (no overlaps)."""
    th, tw = template.shape[:2]
    if image.shape[0] < th or image.shape[1] < tw:
        return []
    scores = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
    found: list[tuple[int, int]] = []
    ys, xs = np.nonzero(scores >= _MATCH)
    for i in np.argsort(-scores[ys, xs]):
        x, y = int(xs[i]), int(ys[i])
        if all(abs(x - fx) >= tw or abs(y - fy) >= th for fx, fy in found):
            found.append((x, y))
    return found


def calendar_at(frame: np.ndarray) -> tuple[int, int] | None:
    """Top-left of the calendar's title in the RGB *frame*; None when it is closed."""
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    found = _matches(gray, _template(TITLE))
    return found[0] if found else None


def _in_box(frame: np.ndarray, template: Path) -> list[tuple[int, int]]:
    """Centres of *template*'s light text inside the open calendar, top row first."""
    title = calendar_at(frame)
    if title is None:
        return []
    height, width = frame.shape[:2]
    x0, y0 = max(0, title[0] + _BOX[0]), max(0, title[1] + _BOX[2])
    x1, y1 = min(width, title[0] + _BOX[1]), min(height, title[1] + _BOX[3])
    image = _template(template)
    th, tw = image.shape[:2]
    spots = [
        (x0 + x + tw // 2, y0 + y + th // 2) for x, y in _matches(_lit(frame[y0:y1, x0:x1]), image)
    ]
    return sorted(spots, key=lambda s: (s[1], s[0]))


def claim_buttons(frame: np.ndarray) -> list[tuple[int, int]]:
    """Every open reward's Claim button in the calendar, top left first."""
    return _in_box(frame, CLAIM)


def close_button(frame: np.ndarray) -> tuple[int, int] | None:
    """The calendar's Close button; None when the calendar is closed."""
    spots = _in_box(frame, CLOSE)
    return spots[-1] if spots else None  # the window's own Close is its lowest


def progress(frame: np.ndarray) -> int | None:
    """The calendar's progress (rewards claimed so far), read by Tesseract."""
    title = calendar_at(frame)
    if title is None:
        return None
    x0, x1, y0, y1 = _PROGRESS
    crop = frame[title[1] + y0 : title[1] + y1, title[0] + x0 : title[0] + x1]
    # Its digits are thin: a plain brightness cut keeps them whole (the light-text
    # mask drops their dimmer edge pixels, and "18" read as "16").
    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    # Only the digits inside the dark disc: the light ring around it read as a
    # third digit ("20" as "203", 2026-12-28).
    contours, _ = cv2.findContours(
        ((gray < _DISC) * 255).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    if not contours:
        return None
    disc = np.zeros_like(gray)
    cv2.drawContours(disc, [max(contours, key=cv2.contourArea)], -1, 255, cv2.FILLED)
    digits = (gray >= _DIGIT) & (disc > 0)
    text = _ocr((digits * 255).astype(np.uint8), "--psm 7 -c tessedit_char_whitelist=0123456789")
    return int(text) if text.isdigit() and len(text) <= 2 else None  # "203": a stray glyph


def yes_button(frame: np.ndarray) -> tuple[int, int] | None:
    """The "Yes" button of the "Replace Active Bonus?" box, read by Tesseract."""
    import pytesseract

    height, width = frame.shape[:2]
    left, right, top, bottom = _DIALOG
    x0, x1 = int(width * left), int(width * right)
    y0, y1 = int(height * top), int(height * bottom)
    mask = _lit(frame[y0:y1, x0:x1])
    if not mask.any():
        return None
    big = cv2.resize(255 - mask, None, fx=_SCALE, fy=_SCALE, interpolation=cv2.INTER_CUBIC)
    words = pytesseract.image_to_data(big, config="--psm 11", output_type=pytesseract.Output.DICT)
    for i, word in enumerate(words["text"]):
        if re.fullmatch(r"\W*yes\W*", word, re.IGNORECASE):
            cx = words["left"][i] + words["width"][i] // 2
            cy = words["top"][i] + words["height"][i] // 2
            return (x0 + cx // _SCALE, y0 + cy // _SCALE)
    return None


def _ocr(mask: np.ndarray, config: str) -> str:
    import pytesseract

    if not mask.any():
        return ""
    big = cv2.resize(255 - mask, None, fx=_SCALE, fy=_SCALE, interpolation=cv2.INTER_CUBIC)
    big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    return str(pytesseract.image_to_string(big, config=config)).strip()
