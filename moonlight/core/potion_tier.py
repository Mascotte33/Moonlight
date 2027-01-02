"""Normal or strong potions by the character's level, the same rule for every account.

From :data:`~moonlight.core.config.BotConfig.strong_potion_level` a character buys,
drinks and counts strong health and mana potions, below it normal ones. Both kinds
sit on the action bar on their own keys: the profile's potion rules hold the normal
keys, the machine settings the strong ones. With no strong keys set nothing changes.

The kind never changes in a hunt or a shop: it is picked when the bot starts, when
another account logs in and in the depot (:mod:`moonlight.scripts.potions`).
2026-12-30 a knight reached level 50 between two fights, the bot went over to strong
mana potions he had none of, and he fought on with no mana and 70 normal ones in the
backpack. Picked outside the depot, a kind he carries more normal than strong
potions of stays normal.

The level comes from the open Skills window. While it does not read, a kind he
carries more strong than normal potions of is strong, else normal: every level may
drink a normal potion. 2026-12-31: the window was scrolled down, a level 50 knight
with only strong potions counted as low, and the bot refused to start.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

__all__ = ["PotionTier"]

logger = logging.getLogger(__name__)

_NORMAL = {"health": "health potion", "mana": "mana potion"}
_ITEM_KIND = {f"{word}{item}": kind for kind, item in _NORMAL.items() for word in ("", "strong ")}
#: Seconds between tries while the level is unknown (a look at the whole window).
_RETRY = 5.0
#: Seconds between counts of what he carries meanwhile (each one holds the tick).
_STOCK_AGAIN = 60.0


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
        stock: Callable[[bool], dict[str, int | None]] | None = None,
    ) -> None:
        """*stock* counts the strong (True) or normal (False) potions per kind."""
        self._read_level = level
        self._keys = {"health": health_hotkey, "mana": mana_hotkey}
        self._strong_from = strong_from
        self._clock = clock
        self._stock = stock
        #: Kinds he drinks normal potions of until the depot, whatever his level.
        self._only_normal: frozenset[str] = frozenset()
        #: Kinds he carries more strong than normal potions of, while the level is unknown.
        self._only_strong: frozenset[str] = frozenset()
        self._stock_at = float("-inf")
        self._level: int | None = None
        self._retry_at = float("-inf")
        self._picking: Future[None] | None = None

    def pick_ahead(self) -> None:
        """Pick on a worker now, so the first potion finds it done.

        Picked in the tick it held the first potion after every start, all healing
        and the walk for 1.5-1.8 s, with a walk key held down (2027-01-02).
        """
        if not self.on or self._level is not None or self._picking is not None:
            return
        pool = ThreadPoolExecutor(1, "potion-pick")
        self._picking = pool.submit(self._pick)
        pool.shutdown(wait=False)

    def _picked_ahead(self) -> None:
        """Wait for :meth:`pick_ahead`'s worker, when one runs."""
        job, self._picking = self._picking, None
        if job is None:
            return
        try:
            job.result()
        except Exception:  # noqa: BLE001 - picked in the tick instead, as before
            logger.exception("potions: the pick ahead failed")

    @property
    def on(self) -> bool:
        """True when both strong potion keys are set."""
        return self._read_level is not None and all(self._keys.values())

    @property
    def strong(self) -> bool:
        """True when the character's level drinks (and buys) strong potions."""
        if not self.on:
            return False
        self._picked_ahead()
        if self._level is None and self._clock() >= self._retry_at:
            self._pick()
        return self._level is not None and self._level >= self._strong_from

    def strong_for(self, kind: str) -> bool:
        """True when the character drinks strong *kind* (``health`` / ``mana``) potions now."""
        strong = self.strong  # reads the level while it is unknown
        if self._level is None:
            return kind in self._only_strong
        return strong and kind not in self._only_normal

    def forget(self) -> None:
        """Another account logged in: pick again at the next look."""
        self._picked_ahead()
        self._level, self._only_normal, self._only_strong = None, frozenset(), frozenset()
        self._retry_at = self._stock_at = float("-inf")

    def pick_in_depot(self) -> list[str]:
        """Pick by the level alone (the shop comes next); the potions he has no use for
        any more, to deposit. An unread level changes nothing and names none."""
        if not self.on:
            return []
        self._picked_ahead()
        assert self._read_level is not None
        level = self._read_level()
        if level is None:
            logger.warning("potions: level not read in the depot, the kind stays")
            return []
        self._level, self._only_normal = level, frozenset()
        strong = level >= self._strong_from
        logger.info(
            "potions: level %d, %s potions from now", level, "strong" if strong else "normal"
        )
        return [("" if strong else "strong ") + name for name in _NORMAL.values()]

    def _pick(self) -> None:
        """Pick by the level and by the potions he carries."""
        self._read()
        if self._level is None:
            self._pick_unread()
            return
        if self._stock is None or self._level < self._strong_from:
            return
        strong, normal = self._stock(True), self._stock(False)
        self._only_normal = frozenset(
            k for k in _NORMAL
            if (s := strong.get(k)) is not None and (n := normal.get(k)) is not None and n > s
        )  # fmt: skip
        if self._only_normal:
            logger.info(
                "potions: more normal than strong %s potions, normal ones until the depot",
                " and ".join(sorted(self._only_normal)),
            )

    def _pick_unread(self) -> None:
        """The level does not read: go by the potions he carries."""
        now = self._clock()
        if self._stock is None or self._only_strong or now - self._stock_at < _STOCK_AGAIN:
            return  # picked once it stays: never another kind in a hunt
        self._stock_at = now
        strong, normal = self._stock(True), self._stock(False)
        self._only_strong = frozenset(
            k for k in _NORMAL if (strong.get(k) or 0) > (normal.get(k) or 0)
        )
        if self._only_strong:
            logger.warning(
                "potions: level not read, strong %s potions as carried",
                " and ".join(sorted(self._only_strong)),
            )

    def _read(self) -> None:
        assert self._read_level is not None
        was, self._level = self._level, self._read_level()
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
        return self._keys[kind] if self.strong_for(kind) else normal

    def item(self, name: str) -> str:
        """What to buy for buy-list row *name*; anything but a normal or strong potion stays."""
        kind = _ITEM_KIND.get(name.strip().lower())
        if kind is None or not self.on:
            return name
        return ("strong " if self.strong_for(kind) else "") + _NORMAL[kind]
