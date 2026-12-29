"""Saves the chat messages on screen, one JSON line each, in a file per day.

Cast spells are skipped, and the character's own lines outside a private tab. In
town only private messages are saved: the depot's spam is not sent to us.
Nothing here clicks or types (tabs.py picks the tab).
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from moonlight.chat.panel import CHANNELS, Message, PanelReader, Tabs, View
from moonlight.chat.spells import SpellFilter, load_spells, same_name

__all__ = ["CHAT_DIR", "HOLD_SECONDS", "KEEP_DAYS", "ChatLog"]

logger = logging.getLogger(__name__)

CHAT_DIR = Path("logs") / "chat"
KEEP_DAYS = 30
#: A public message waits this long: the depot is noticed a few seconds after entering.
HOLD_SECONDS = 15.0
#: (when, private, sender, text): the same message read again.
Key = tuple[str, bool, str, str]
Record = dict[str, str | int | bool | None]


class ChatLog:
    def __init__(
        self,
        reader: PanelReader | None = None,
        *,
        directory: Path = CHAT_DIR,
        spells: SpellFilter | None = None,
        now: Callable[[], datetime] = datetime.now,
        clock: Callable[[], float] = time.monotonic,
        character: Callable[[], str] = lambda: "",
        background: bool = True,
    ) -> None:
        self._reader = reader or PanelReader()
        self._spells = spells or SpellFilter(load_spells())
        self._dir = directory
        self._now = now
        self._clock = clock
        self._character = character
        #: Set by the loop: a depot, a protection zone or the route's town part.
        self.in_town = False
        #: The chat tabs at the last look, for :class:`~moonlight.chat.tabs.TabClicks`.
        self.tabs: Tabs | None = None
        #: Public messages up to this minute may be from town (at the start: unknown).
        self._town_until = now()
        self._seen: Counter[Key] = Counter()
        #: Open tab -> the messages in it at the last look and when each was written.
        self._shown: dict[str, dict[bytes, datetime]] = {}
        self._waiting: list[tuple[float, Record]] = []
        self._day = ""
        self._pool = ThreadPoolExecutor(1, "chat-log") if background else None
        self._job: Future[None] | None = None

    def look(self, frame: np.ndarray) -> None:
        """Read *frame* (RGB) off the tick; skipped while the last one is being read."""
        if self._pool is None:
            self._safely(lambda: self._take(frame, self.in_town, self._clock()))
        elif self._job is None or self._job.done():
            in_town, at = self.in_town, self._clock()
            self._job = self._pool.submit(self._safely, lambda: self._take(frame, in_town, at))

    def close(self) -> None:
        """Save what still waits (the bot stops)."""
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=True)
        if not self.in_town:
            self._safely(lambda: self._save_waiting(float("inf")))
        self._waiting.clear()

    @staticmethod
    def _safely(step: Callable[[], None]) -> None:
        try:
            step()
        except Exception:  # noqa: BLE001 - the chat log never stops the bot
            logger.exception("chat log: a read failed")

    def _take(self, frame: np.ndarray, in_town: bool, at: float) -> None:
        now = self._now()
        if now.strftime("%Y-%m-%d") != self._day:
            self._new_day(now)
        if in_town:
            self._town_until = now
            self._waiting.clear()
        view = self._reader.read(frame)
        if view is not None:
            self._collect(view, now, in_town)
        # Last: a tab counts as read once its messages are collected.
        tabs = self._reader.tabs(frame, at)
        if tabs is not None and view is not None and view.messages:
            tabs = replace(tabs, open_has_private=any(m.private for m in view.messages))
        self.tabs = tabs
        self._save_waiting(self._clock() - HOLD_SECONDS)

    def _collect(self, view: View, now: datetime, in_town: bool) -> None:
        shown = self._shown.get(view.tab, {})
        on_screen: Counter[Key] = Counter()
        private_tab = view.tab not in CHANNELS and any(m.private for m in view.messages)
        self._shown[view.tab] = {}
        for message in view.messages:
            written = shown.get(message.key) or _written(message, now)
            self._shown[view.tab][message.key] = written
            when = written.isoformat(timespec="minutes")
            key = (when, message.private, message.sender, message.text)
            on_screen[key] += 1
            if on_screen[key] <= self._seen[key]:
                continue
            self._seen[key] = on_screen[key]
            if self._spells.is_spell(message.text):
                continue
            character = self._character()
            if not private_tab and (message.own or same_name(message.sender, character)):
                continue
            record: Record = {
                "time": when,
                "character": character,
                "tab": view.tab,
                "private": message.private,
                "sender": message.sender,
                "level": message.level,
                "text": message.text,
            }
            if message.private:
                self._save(record)
            elif not in_town and written > self._town_until.replace(second=0, microsecond=0):
                self._waiting.append((self._clock(), record))

    def _save_waiting(self, until: float) -> None:
        while self._waiting and self._waiting[0][0] <= until:
            self._save(self._waiting[0][1])
            self._waiting.pop(0)

    def _save(self, record: Record) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._dir / f"{str(record['time'])[:10]}.jsonl"
        # Other people's messages: only the owner's account reads the file.
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _new_day(self, now: datetime) -> None:
        """Delete the old files and recall what the last two days' files hold."""
        self._day = now.strftime("%Y-%m-%d")
        yesterday = (now - timedelta(days=1)).strftime("%Y-%m-%d")
        oldest = (now - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
        for path in self._dir.glob("????-??-??.jsonl"):
            if path.stem < oldest:
                path.unlink()
        shown = {
            t.isoformat(timespec="minutes") for tab in self._shown.values() for t in tab.values()
        }
        kept = Counter(
            {k: n for k, n in self._seen.items() if k[0][:10] >= yesterday or k[0] in shown}
        )
        saved: Counter[Key] = Counter()
        for day in (yesterday, self._day):
            path = self._dir / f"{day}.jsonl"
            if path.exists():
                saved.update(_keys(path))
        self._seen = kept | saved


def _keys(path: Path) -> list[Key]:
    keys = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            r = json.loads(line)
            keys.append((str(r["time"]), bool(r["private"]), str(r["sender"]), str(r["text"])))
        except (ValueError, KeyError, TypeError):
            continue  # a line cut by a power loss
    return keys


def _written(message: Message, now: datetime) -> datetime:
    """The message's time of day as a date: today's, or yesterday's when still ahead."""
    at = now.replace(hour=message.hour, minute=message.minute, second=0, microsecond=0)
    return at - timedelta(days=1) if at > now + timedelta(minutes=1) else at
