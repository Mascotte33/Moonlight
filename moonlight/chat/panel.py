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

__all__ = [
    "CHANNELS",
    "LOCAL",
    "LOCAL_TAB",
    "Message",
    "PanelReader",
    "Tab",
    "Tabs",
    "View",
    "ocr_line",
]

LOCAL = "Local Chat"
#: The black outline of the "Local Chat" tab's name (the same in any name colour).
LOCAL_TAB = Path("data/templates/local_chat_tab.png")
#: Tabs that hold no chat between players: the bot's own NPC talks and the logs.
SKIPPED = ("npcs", "server log", "loot")
#: The client's own tabs, never a private message's.
CHANNELS = (
    LOCAL, *SKIPPED, "World Chat", "English Chat", "Advertising", "Advertisin...", "Trade", "Help",
    "Party", "Party Chat", "Guild", "Tutor", "Team Finder", "Read-Only",
)  # fmt: skip
OUTLINE, MATCH = 16, 0.9
LINE, SLOTS = 14, 60  # px a line; most lines looked at
TAB = 96  # px a tab
#: The panel's light border runs over a tab (px from its name's top) and, but for the
#: open tab, under it: 116 there, 71 under the open one and 57 over no tab (2026-12-29).
#: The name's colour does not tell: a closed tab's flashes white at a new message.
BORDER_OVER, BORDER_UNDER, BORDER = (-3, -1), (13, 15), 93
#: A name flashing white, and how many pixels of a colour count.
WHITE, WHITE_PIXELS = 185, 20
BUTTON = (60, 16)  # px around the chat button's centre searched first
#: An unread tab's name.
UNREAD = (247, 95, 95)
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
    own: bool  # sent by the character, in the colour of a private tab or an NPC talk
    #: The message's picture: the same for as long as it is on screen.
    key: bytes


@dataclass(frozen=True)
class View:
    tab: str
    messages: tuple[Message, ...]


@dataclass(frozen=True)
class Tab:
    name: str
    centre: tuple[int, int]  # px in the frame, where to click


@dataclass(frozen=True)
class Tabs:
    seen_at: float
    open: Tab | None  # None: not known
    unread: tuple[Tab, ...]
    local: Tab | None
    chat_on: bool  # someone types
    #: The open tab holds private messages; None: it is empty or not read.
    open_has_private: bool | None = None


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
        self._chat_on = False

    def read(self, frame: np.ndarray) -> View | None:
        """The open tab in *frame* (RGB), or None: no chat, or no chat tab open."""
        corners = self._corners(frame)
        if corners is None:
            return None
        (x, y), (right, bottom) = corners
        tab = _the_open(self._cells(frame, x, y, right - 150))
        if tab is None or tab.name.lower() in SKIPPED:
            return None
        return View(tab.name, self._messages(frame[: bottom - 12, x - 24 : right + 13], y + 22))

    def tabs(self, frame: np.ndarray, seen_at: float) -> Tabs | None:
        """The open and the unread tabs in *frame* (RGB), or None: no chat."""
        corners = self._corners(frame)
        if corners is None:
            return None
        (x, y), (right, _) = corners
        cells = self._cells(frame, x, y, right - 150)
        return Tabs(
            seen_at,
            _the_open(cells),
            tuple(tab for tab, _, unread in cells if unread),
            _tab(LOCAL, x - 12, y),
            self._chat_on,
        )

    def _corners(self, frame: np.ndarray) -> tuple[tuple[int, int], tuple[int, int]] | None:
        """The "Local Chat" name's corner and the chat button's centre."""
        corner = self._local_tab(frame)
        if corner is None or corner[0] < 24:
            return None
        button = self._button(frame, *corner)
        return None if button is None else (corner, button)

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
            inside = (
                top + 2 * BUTTON[1] <= frame.shape[0] and left + 2 * BUTTON[0] <= frame.shape[1]
            )
            if left >= x and top >= y and inside:  # not once the window got smaller
                near = find_chat(frame[top : top + 2 * BUTTON[1], left : left + 2 * BUTTON[0]])
                if near is not None:
                    self._chat_on = near[0]
                    return left + near[1][0], top + near[1][1]
        found = find_chat(frame[y:, x:])
        self._chat_on = found is not None and found[0]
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

    def _cells(self, frame: np.ndarray, x: int, y: int, end: int) -> list[tuple[Tab, bool, bool]]:
        """The open and unread tabs, left to right: ``(tab, open, unread)``."""
        out = []
        for left in range(x - 12, end - TAB, TAB):
            name = frame[y - 1 : y + 13, left : left + TAB - 6]
            over, under = (
                float(frame[y + a : y + b, left + 4 : left + TAB - 8].max(axis=2).mean())
                for a, b in (BORDER_OVER, BORDER_UNDER)
            )
            if over < BORDER:
                break  # no tab here, nor right of here
            is_open = under < BORDER
            white = int((name.min(axis=2) >= WHITE).sum()) >= WHITE_PIXELS
            unread = not is_open and (white or _has(name, UNREAD))
            if is_open or unread:
                text = LOCAL if left == x - 12 else self._text(name)
                if text:
                    out.append((_tab(text, left, y), is_open, unread))
        return out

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


def _the_open(cells: list[tuple[Tab, bool, bool]]) -> Tab | None:
    """The open tab; None when none or several look open: not known."""
    found = [tab for tab, is_open, _ in cells if is_open]
    return found[0] if len(found) == 1 else None


def _tab(name: str, left: int, y: int) -> Tab:
    return Tab(name, (left + TAB - 10, y + 5))  # right of the name: the pointer covers none of it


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
    own = _has(first, PM_OUT)
    private = (own or _has(first, PM_IN)) and level is not None
    key = b"".join(np.packbits(line.max(axis=2) > INK).tobytes() for _, line in part)
    return Message(int(hour), int(minute), sender, int(level or 0) or None, text, private, own, key)


def _has(line: np.ndarray, rgb: tuple[int, int, int]) -> bool:
    off = np.abs(line.astype(np.int16) - np.array(rgb, np.int16)).max(axis=2)
    return int((off <= COLOUR_OFF).sum()) >= WHITE_PIXELS
