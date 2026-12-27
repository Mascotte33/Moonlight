"""The login screens: the character list and the waiting-list queue.

The character list ("Select Character") is found by its column header row
(:data:`HEADER`); every name line in its Character column is one character,
and its Level and World are read on the same line (Tesseract on the light
grey text, upscaled; the green icon after a name is not grey and is left
out). Only the characters the list shows without scrolling are read.

A full world puts a free account in a queue: a "Please wait" box with the
place on the waiting list that reconnects by itself. It is found by its title
(:data:`WAITING_TITLE`); a login waits while it shows, it is no failure
(owner 2026-12-27).

# doc: docs/prs/accounts-list.md#character-list
# doc: docs/prs/accounts-list.md#waiting-list
"""

from __future__ import annotations

import functools
import logging
import re
from pathlib import Path

import cv2
import numpy as np

from moonlight.accounts.store import Character

__all__ = ["HEADER", "WAITING_TITLE", "in_waiting_list", "read_character_list"]

log = logging.getLogger(__name__)

_DIR = Path("data") / "templates" / "login"
#: The list's column header, from "Character" to "World".
HEADER = _DIR / "character_list_header.png"
#: The queue box's "Please wait" title.
WAITING_TITLE = _DIR / "waiting_list_title.png"
_MATCH = 0.9
#: Columns (x from, x to) from the header's left edge, measured at 1680x1050.
_NAME = (10, 220)
_LEVEL = (278, 326)
_WORLD = (444, 640)
#: The list rows: from under the header to the list's bottom edge.
_ROWS = (16, 140)
_LIT = 450  # text: an RGB sum of 450 or more ...
_GREY = 60  # ... and its channels within this of each other (the icons are coloured)
_MIN_LINE = 6  # px: a shorter lit run is no text line
#: px without text that end a cell's text (a space in a name is 3-4 px; the
#: list draws small grey icons further right in the Character column)
_GAP = 10
_SCALE = 4


@functools.cache
def _template(path: Path) -> np.ndarray:
    image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise FileNotFoundError(f"template {path} missing")
    return image


def _find(frame: np.ndarray, path: Path) -> tuple[int, int] | None:
    """Top-left of *path* in the RGB *frame*; None under :data:`_MATCH`."""
    template = _template(path)
    if frame.shape[0] < template.shape[0] or frame.shape[1] < template.shape[1]:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
    _, best, _, at = cv2.minMaxLoc(cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED))
    return (int(at[0]), int(at[1])) if best >= _MATCH else None


def in_waiting_list(frame: np.ndarray) -> bool:
    """The "Please wait" queue box of a full world shows in the RGB *frame*."""
    return _find(frame, WAITING_TITLE) is not None


def _text_mask(crop: np.ndarray) -> np.ndarray:
    """True on the light grey text pixels of an RGB *crop*."""
    rgb = crop.astype(np.int32)
    lit = rgb.sum(axis=2) >= _LIT
    grey = rgb.max(axis=2) - rgb.min(axis=2) <= _GREY
    return np.asarray(lit & grey)


def _lines(mask: np.ndarray) -> list[tuple[int, int]]:
    """(top, bottom) of each run of rows holding text in *mask*."""
    rows = mask.any(axis=1)
    lines, start = [], None
    for y, on in enumerate([*rows, False]):
        if on and start is None:
            start = y
        elif not on and start is not None:
            if y - start >= _MIN_LINE:
                lines.append((start, y))
            start = None
    return lines


def _first_word_run(mask: np.ndarray) -> np.ndarray:
    """*mask* cut after its first text up to a :data:`_GAP` px wide gap."""
    cols = np.flatnonzero(mask.any(axis=0))
    if cols.size == 0:
        return mask
    gaps = np.flatnonzero(np.diff(cols) > _GAP)
    end = cols[gaps[0]] + 1 if gaps.size else cols[-1] + 1
    return mask[:, : int(end)]


def _ocr(mask: np.ndarray, digits: bool = False) -> str:
    mask = _first_word_run(mask)
    if not mask.any():
        return ""
    import pytesseract

    image = np.where(mask, 0, 255).astype(np.uint8)
    big = cv2.resize(image, None, fx=_SCALE, fy=_SCALE, interpolation=cv2.INTER_NEAREST)
    big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    config = "--psm 7" + (" -c tessedit_char_whitelist=0123456789" if digits else "")
    return str(pytesseract.image_to_string(big, config=config)).strip()


def read_character_list(frame: np.ndarray) -> tuple[Character, ...]:
    """The characters the "Select Character" list shows in the RGB *frame*.

    Empty when the list is not on screen; a name Tesseract cannot read is
    left out (a level it cannot read is None).
    """
    at = _find(frame, HEADER)
    if at is None:
        return ()
    x, y = at
    top, bottom = y + _ROWS[0], min(y + _ROWS[1], frame.shape[0])

    def column(span: tuple[int, int], line: tuple[int, int]) -> np.ndarray:
        x0, x1 = x + span[0], min(x + span[1], frame.shape[1])
        return _text_mask(frame[top + line[0] - 1 : top + line[1] + 1, x0:x1])

    characters = []
    for line in _lines(_text_mask(frame[top:bottom, x + _NAME[0] : x + _NAME[1]])):
        name = re.sub(r"[^A-Za-z' -]", "", _ocr(column(_NAME, line))).strip()
        if len(name) < 2:
            continue
        level = _ocr(column(_LEVEL, line), digits=True)
        world = re.sub(r"[^A-Za-z]", "", _ocr(column(_WORLD, line)))
        characters.append(Character(name, int(level) if level.isdigit() else None, world))
    if not characters:
        log.warning("character list: found, but no name read")
    return tuple(characters)
