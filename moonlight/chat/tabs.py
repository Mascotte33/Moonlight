"""Which chat tab to click: an unread private message, then back to Local Chat.

After a potion purchase Local Chat comes back at once, else after a while on the hunt.
Only decides; the loop clicks, and only outside fights and talks, never with the
chat on (someone writes). Nothing is ever typed.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from moonlight.chat.panel import CHANNELS, LOCAL, Tab, Tabs
from moonlight.core.random_delay import random_delay

__all__ = ["TabClicks"]

logger = logging.getLogger(__name__)

FRESH = 3.0  # s: tabs seen longer ago may have moved
#: Two looks in a row must see the same tab open, at most this far apart (s).
AGREE_WITHIN = 6.0
GAP = 2.0  # s between two clicks
#: Another tab stays open this long on the hunt before Local Chat is opened: the owner may read it.
OTHER_TAB_SECONDS = 30.0
TRIES, REST_SECONDS = 3, 60.0


@dataclass(frozen=True)
class _Click:
    tab: Tab
    at: float


class TabClicks:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._next_at = float("-inf")
        self._last: _Click | None = None
        self._tries = 0
        #: A private tab was opened by a click here: Local Chat comes back once it is read.
        self._opened = False
        self._other_since: float | None = None
        #: The potion purchase after which Local Chat was seen open again.
        self._shop_left: float | None = None
        #: The last look, and since which look the same tab has been open.
        self._look: Tabs | None = None
        self._open_since = float("inf")
        self._before_at = float("-inf")  # when the look before the last one was
        #: Tabs that turned out to hold no private messages (a guild's channel has any name).
        self._no_private = {name.lower() for name in CHANNELS}

    def wanted(
        self, tabs: Tabs | None, in_town: bool, bought_at: float | None = None
    ) -> Tab | None:
        """The tab to click now, or None. *tabs*: the last look at them. *bought_at*:
        when a potion purchase ended, its NPC no longer needed: no wait for Local Chat."""
        now = self._clock()
        if tabs is None or now - tabs.seen_at > FRESH:
            return None
        self._compare(tabs)
        if self._last is not None and tabs.seen_at <= self._last.at:
            return None  # not looked since the click: is it open, is it read?
        if tabs.open is None or self._open_since >= tabs.seen_at:
            return None  # not known, or seen once only: one wrong look must decide nothing
        self._learn(tabs)
        at_local = tabs.open.name == LOCAL
        # Only looks after the purchase tell: Local Chat was open before the talk too.
        shopped = (
            bought_at is not None and bought_at != self._shop_left and self._before_at > bought_at
        )
        if at_local:
            self._opened, self._other_since = False, None
            if shopped:
                self._shop_left = bought_at
        elif self._other_since is None:
            self._other_since = now
        if now < self._next_at:
            return None
        for tab in tabs.unread:
            if tab.name.lower() not in self._no_private:
                return tab
        if at_local or tabs.local is None:
            return None
        waited = self._other_since is not None and now - self._other_since >= OTHER_TAB_SECONDS
        return tabs.local if self._opened or shopped or (waited and not in_town) else None

    def _compare(self, tabs: Tabs) -> None:
        """Note since which look the tab open in *tabs* has been the open one."""
        before = self._look
        if before is not None and before.seen_at == tabs.seen_at:
            return
        self._look = tabs
        self._before_at = before.seen_at if before is not None else float("-inf")
        if (
            before is None
            or before.open is None
            or tabs.open is None
            or before.open.centre != tabs.open.centre
            or tabs.seen_at - before.seen_at > AGREE_WITHIN
        ):
            self._open_since = tabs.seen_at

    def clicked(self, tab: Tab) -> None:
        """The click on *tab* went out."""
        now = self._clock()
        same = self._last is not None and self._last.tab.centre == tab.centre
        self._tries = self._tries + 1 if same else 1
        self._last = _Click(tab, now)
        self._next_at = now + random_delay(GAP, only_longer=True)
        if tab.name != LOCAL:
            self._opened = True
        logger.info("chat log: opening the %s tab", LOCAL if tab.name == LOCAL else "unread")
        if self._tries >= TRIES:
            logger.warning("chat log: the tab does not open, next try in %g s", REST_SECONDS)
            self._tries = 0
            self._next_at = now + REST_SECONDS

    def _learn(self, tabs: Tabs) -> None:
        last = self._last
        if last is None or tabs.open is None or tabs.open.centre != last.tab.centre:
            return
        self._tries = 0  # it opened
        if tabs.open_has_private is False:
            self._no_private |= {last.tab.name.lower(), tabs.open.name.lower()}
