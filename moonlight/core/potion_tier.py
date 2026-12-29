"""Normal or strong potions by the character's level, the same rule for every account.

From :data:`~moonlight.core.config.BotConfig.strong_potion_level` a character buys,
drinks and counts strong health and mana potions, below it normal ones. Both kinds
sit on the action bar on their own keys: the profile's potion rules hold the normal
keys, the machine settings the strong ones. With no strong keys set nothing changes.

The level comes from the open Skills window. Unknown (never read) counts as low:
every level may drink a normal potion.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable

__all__ = ["PotionTier"]

logger = logging.getLogger(__name__)

_NORMAL = {"health": "health potion", "mana": "mana potion"}
_ITEM_KIND = {f"{word}{item}": kind for kind, item in _NORMAL.items() for word in ("", "strong ")}
#: Seconds between tries while the level is unknown (a look at the whole window).
_RETRY = 5.0


class PotionTier:
    """Which potions the character playing now uses; shared by healing, trade and refill."""

    def __init__(
        self,
        level: Callable[[], int | None] | None,
        health_hotkey: str = "",
        mana_hotkey: str = "",
        strong_from: int = 50,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._read_level = level
        self._keys = {"health": health_hotkey, "mana": mana_hotkey}
        self._strong_from = strong_from
        self._clock = clock
        self._level: int | None = None
        self._retry_at = float("-inf")

    @property
    def on(self) -> bool:
        """True when both strong potion keys are set."""
        return self._read_level is not None and all(self._keys.values())

    @property
    def strong(self) -> bool:
        """True when the character uses strong potions."""
        if not self.on:
            return False
        if self._level is None and self._clock() >= self._retry_at:
            self.refresh()
        return self._level is not None and self._level >= self._strong_from

    def refresh(self, forget: bool = False) -> None:
        """Read the level again. Unread keeps the last one, unless *forget*: before
        buying, the last one may be the account played before."""
        if not self.on:
            return
        assert self._read_level is not None
        was = self._level
        level = self._read_level()
        if level is not None or forget:
            self._level = level
        if self._level is None:
            self._retry_at = self._clock() + _RETRY
        if self._level != was:
            logger.info(
                "potions: level %s, %s potions",
                "?" if self._level is None else self._level,
                "strong" if self._level is not None and self._level >= self._strong_from
                else "normal",
            )  # fmt: skip

    def hotkey(self, kind: str, normal: str) -> str:
        """The key of the *kind* (``health`` / ``mana``) potion; *normal* is the rule's own."""
        return self._keys[kind] if self.strong else normal

    def item(self, name: str) -> str:
        """What to buy for buy-list row *name*; anything but a normal or strong potion stays."""
        kind = _ITEM_KIND.get(name.strip().lower())
        if kind is None or not self.on:
            return name
        return ("strong " if self.strong else "") + _NORMAL[kind]
