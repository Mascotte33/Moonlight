"""Reads the open chat tab: its name and the messages on screen.

The "Local Chat" tab's name and the chat button give the panel's corners. Lines
sit on a fixed pitch above the button, so each is cut out on its own; a line's
picture never changes, so Tesseract reads it once.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.town import find_chat
from moonlight.perception.pictures import for_this_os

__all__ = ["LOCAL", "LOCAL_TAB", "Message", "PanelReader", "View", "ocr_line"]

LOCAL = "Local Chat"
#: The black outline of the "Local Chat" tab's name (the same in any name colour).
LOCAL_TAB = Path("data/templates/local_chat_tab.png")
#: Tabs that hold no chat between players: the bot's own NPC talks and the logs.
SKIPPED = ("npcs", "server log", "loot")
OUTLINE, MATCH = 16, 0.9
LINE, SLOTS = 14, 60  # px a line; most lines looked at
TAB = 96  # px a tab
#: Tabs' white name (the open one), of which at least this many pixels show.
WHITE, WHITE_PIXELS = 185, 20
BUTTON = (60, 16)  # px around the chat button's centre searched first
INK = 130  # the stone behind the text stays under 85
#: A private message's sender is light blue, one's own lines in its tab are lilac.
PM_IN, PM_OUT = (96, 248, 248), (160, 160, 255)
COLOUR_OFF = 24
CACHE = 2000
HEAD = re.compile(
    r"^(\d\d)[:.](\d\d)(?:[:.]\d\d)?\s+(.{2,40}?)\s*(?:[\[(](\d{1,4})[\])])?\s*:\s*(.*)$"
)
STAMP = re.compile(r"^\d\d[:.]\d\d\b")


@dataclass(frozen=True)
class Message:
    hour: int
    minute: int
    sender: str
    level: int | None  # None: an NPC, or levels are off in the client
    text: str
    private: bool
    #: The message's picture: the same for as long as it is on screen.
    key: bytes


@dataclass(frozen=True)
class View:
    tab: str
    messages: tuple[Message, ...]


def ocr_line(ink: np.ndarray) -> str:
    """One line of text (white on black) as Tesseract reads it."""
    import pytesseract

    big = cv2.resize(255 - ink, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    big = cv2.copyMakeBorder(big, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    text = str(pytesseract.image_to_string(big, config="--psm 7 -c tessedit_char_blacklist=€£|"))
    return re.sub("¥[YV]?", "V", text)  # the client's V has a bar through it


class PanelReader:
    def __init__(
        self, tab_picture: np.ndarray | None = None, ocr: Callable[[np.ndarray], str] = ocr_line
    ) -> None:
        if tab_picture is None:
            path = for_this_os(LOCAL_TAB)
            tab_picture = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
            if tab_picture is None:
                raise FileNotFoundError(f"missing picture: {path}")
        self._picture = tab_picture
        self._ocr = ocr
        self._texts: dict[bytes, str] = {}
        #: Where the tab and the button were last seen: looked at first.
        self._tab_at: tuple[int, int] | None = None
        self._button_at: tuple[int, int] | None = None

    def read(self, frame: np.ndarray) -> View | None:
        """The open tab in *frame* (RGB), or None: no chat, or no chat tab open."""
        corner = self._local_tab(frame)
        if corner is None:
            return None
        x, y = corner
        if x < 24:
            return None
        button = self._button(frame, x, y)
        if button is None:
            return None
        right, bottom = button
        tab = self._open_tab(frame, x, y, right - 150)
        if tab is None or tab.lower() in SKIPPED:
            return None
        return View(tab, self._messages(frame[: bottom - 12, x - 24 : right + 13], y + 22))

    def _local_tab(self, frame: np.ndarray) -> tuple[int, int] | None:
        h, w = self._picture.shape
        if self._tab_at is not None:
            x, y = self._tab_at
            if self._match(frame[y : y + h, x : x + w]) is not None:
                return self._tab_at
        self._tab_at = self._match(frame)
        return self._tab_at

    def _button(self, frame: np.ndarray, x: int, y: int) -> tuple[int, int] | None:
        """Centre of the chat button, right of and below the tab at *x*, *y*."""
        if self._button_at is not None:
            left, top = self._button_at[0] - BUTTON[0], self._button_at[1] - BUTTON[1]
            if left >= x and top >= y:
                near = find_chat(frame[top : top + 2 * BUTTON[1], left : left + 2 * BUTTON[0]])
                if near is not None:
                    return left + near[1][0], top + near[1][1]
        found = find_chat(frame[y:, x:])
        self._button_at = None if found is None else (x + found[1][0], y + found[1][1])
        return self._button_at

    def _match(self, frame: np.ndarray) -> tuple[int, int] | None:
        outline = ((frame.max(axis=2) < OUTLINE) * 255).astype(np.uint8)
        h, w = self._picture.shape
        if outline.shape[0] < h or outline.shape[1] < w:
            return None
        _, best, _, spot = cv2.minMaxLoc(
            cv2.matchTemplate(outline, self._picture, cv2.TM_CCOEFF_NORMED)
        )
        return (int(spot[0]), int(spot[1])) if best >= MATCH else None

    def _open_tab(self, frame: np.ndarray, x: int, y: int, end: int) -> str | None:
        for left in range(x - 12, end - TAB, TAB):
            name = frame[y - 1 : y + 13, left : left + TAB - 6]
            if int((name.min(axis=2) >= WHITE).sum()) >= WHITE_PIXELS:
                return LOCAL if left == x - 12 else self._text(name) or None
        return None

    def _text(self, line: np.ndarray) -> str:
        """The text of *line* (RGB), from memory when its picture was read before."""
        light = line.max(axis=2)
        key = np.packbits(light > INK).tobytes()
        if key not in self._texts:
            columns = np.flatnonzero((light > INK).any(axis=0))
            if not len(columns):
                return ""
            if len(self._texts) >= CACHE:
                self._texts.pop(next(iter(self._texts)))
            stretched = np.clip((light.astype(np.int16) - 85) * 2, 0, 255).astype(np.uint8)
            self._texts[key] = " ".join(self._ocr(stretched[:, : columns[-1] + 4]).split())
        return self._texts[key]

    def _messages(self, panel: np.ndarray, top: int) -> tuple[Message, ...]:
        """Messages in *panel*, whose bottom line ends at its bottom edge."""
        rows: list[tuple[str, np.ndarray]] = []
        for slot in range(1, SLOTS):
            y = panel.shape[0] - slot * LINE
            if y < top + 2:
                break  # a line cut by the panel's top edge
            line = panel[y : y + LINE]
            text = self._text(line)
            if not text:
                break  # nothing above the first line
            rows.append((text, line))
        out: list[Message] = []
        part: list[tuple[str, np.ndarray]] = []
        for text, line in rows:  # bottom to top: a long message's later lines come first
            part.insert(0, (text, line))
            if STAMP.match(text):
                message = _message(part)
                if message is not None:
                    out.insert(0, message)
                part = []
        return tuple(out)


def _message(part: list[tuple[str, np.ndarray]]) -> Message | None:
    match = HEAD.match(" ".join(text for text, _ in part))
    if match is None:
        return None  # a client notice ("Talking to ...")
    hour, minute, sender, level, text = match.groups()
    # Names have no digits: a round capital is read with one in front ("2Znozel")
    sender = re.sub(r"[^A-Za-zÀ-ÿ' .-]", "", sender).strip()
    if int(hour) > 23 or int(minute) > 59 or not sender or not text:
        return None
    first = part[0][1]
    private = any(_has(first, colour) for colour in (PM_IN, PM_OUT)) and level is not None
    key = b"".join(np.packbits(line.max(axis=2) > INK).tobytes() for _, line in part)
    return Message(int(hour), int(minute), sender, int(level or 0) or None, text, private, key)


def _has(line: np.ndarray, rgb: tuple[int, int, int]) -> bool:
    off = np.abs(line.astype(np.int16) - np.array(rgb, np.int16)).max(axis=2)
    return int((off <= COLOUR_OFF).sum()) >= WHITE_PIXELS
