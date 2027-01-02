"""Refill settings: when a ``check`` waypoint sends the bot to town.

The town trip itself is part of the waypoint list (``check``, ``say``,
``key``, ``drag``; see :mod:`moonlight.cavebot.cavebot`).
"""

# doc: docs/prs/refill.md#check-waypoint

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

if TYPE_CHECKING:
    from moonlight.core.potion_tier import PotionTier

__all__ = ["LAST_READ", "RefillConfig", "supplies_low"]

logger = logging.getLogger(__name__)

#: Option field -> (number, picture) from the last ``check`` (None: unknown /
#: not found). The cavebot tab shows it next to each setting.
# ponytail: module global, fine while the bot runs in the GUI's process.
LAST_READ: dict[str, tuple[int | None, np.ndarray | None]] = {}


@dataclass(frozen=True)
class RefillConfig:
    #: A ``check`` waypoint jumps to its label with less free cap than this,
    #: read from the "Cap:" box on the side panel (0 = off).
    cap_below: int = 0
    #: A ``check`` also jumps with fewer health / mana potions than this
    #: on the action bar (0 = off).
    health_potions_below: int = 0
    mana_potions_below: int = 0


# doc: docs/prs/potion-count.md#last-read
#: Potions a count may grow by between two checks with no refill (loot).
LOOT_MARGIN = 10
#: A count this far under the last one minus the potions drunk is looked at again.
DROP_MARGIN = 30
#: A count that does not read is looked at again this often, this many seconds apart.
LOOKS_AGAIN = 3
#: Seconds a count is good for after the bot started again: a timed recalibration
#: forgot it, the next one did not read and he went home with 213 (2026-12-31 14:38).
RECENT_SECONDS = 60.0
#: Potion field -> (count, when), kept while the bot starts again.
_RECENT: dict[str, tuple[int, float]] = {}
LOOK_AGAIN_WAIT = 0.7


def supplies_low(
    config: RefillConfig | None,
    grab: Callable[[], np.ndarray] | None,
    pressed: Callable[[], dict[str, int]] | None = None,
    tier: PotionTier | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Callable[..., bool] | None:
    """The cavebot's cap and potion refill trigger, or None when all are off.

    Each call reads every number that is on, logs one ``check:`` line per
    number ending with what that number says, and fills :data:`LAST_READ`.
    Called with a frame it reads that frame instead of grabbing one (the
    cavebot reads on a worker: the potion search held the tick ~1 s live).

    Potion counts are checked against the potion keys pressed since the last
    read (*pressed*, the healer's count by default): the last count minus them
    is the estimate. A count that does not read goes by the estimate; one that
    grew more than ``LOOT_MARGIN`` with no refill between is a misread and the
    estimate stands. One more than ``DROP_MARGIN`` under the estimate is looked
    at again on the worker, and believed when it stays that low. With no
    estimate yet, an unreadable count refills once.
    *tier* says whether the strong or the normal potions count; a check never
    changes that, only the shop does.
    """
    if config is None or grab is None:
        return None
    if pressed is None:
        from moonlight.healing.healing import potions_pressed

        pressed = potions_pressed
    from moonlight.perception.cap import CapReader
    from moonlight.perception.potions import PotionCounter

    checks = [
        ("refill.cap_below", "cap", config.cap_below),
        ("refill.health_potions_below", "HP pots", config.health_potions_below),
        ("refill.mana_potions_below", "MP pots", config.mana_potions_below),
    ]
    checks = [c for c in checks if c[2] > 0]
    if not checks:
        return None
    given = threading.local()
    one_at_a_time = threading.Lock()
    #: Numbers an unreadable read already sent to town: a second unreadable read
    #: goes on hunting (no town loop), until the number reads again.
    refilled_unread: set[str] = set()
    #: Potion field -> (last trusted count, keys pressed then).
    known: dict[str, tuple[int, int]] = {}
    #: The last check sent the bot to town: the next counts are new (bought).
    refilling = [False]

    def frame() -> np.ndarray:
        shot: np.ndarray | None = getattr(given, "frame", None)
        return grab() if shot is None else shot

    reader = CapReader(frame) if config.cap_below > 0 else None
    strong = None if tier is None else tier.strong_for
    counter = PotionCounter(frame, strong=strong) if len(checks) > (reader is not None) else None

    def low(shot: np.ndarray | None = None, unread_low: bool = True) -> bool:
        with one_at_a_time:
            given.frame = shot
            try:
                return read(unread_low)
            finally:
                given.frame = None

    def odd(kind: str, n: int | None) -> bool:
        """True for a count that does not read, or dropped by more than was drunk."""
        if n is None:
            return True
        last = known.get(f"refill.{kind}_potions_below")
        if last is None or refilling[0]:
            return False
        drunk = max(0, pressed().get(kind, 0) - last[1])
        if n >= last[0] - drunk - DROP_MARGIN:
            return False
        logger.warning(
            "check: %s potions read %d, but %d were read and %d drunk since: looking again",
            kind, n, last[0], drunk,
        )  # fmt: skip
        return True

    def read(unread_low: bool) -> bool:
        got: dict[str, tuple[int | None, np.ndarray | None]] = {}
        if reader is not None:
            got["refill.cap_below"] = (reader.cap(), reader.crop)
        if counter is not None:
            counts = counter.counts()
            needed = [_kind(field) for field, name, _ in checks if name != "cap"]
            # On the cavebot's worker only (a frame was given): one look that
            # did not read sent the bot to town in the middle of a hunt
            # (2026-12-30 03:03). So did one that read 18 with 322 counted 15 s
            # before (2026-12-30 22:13).
            for _ in range(LOOKS_AGAIN if getattr(given, "frame", None) is not None else 0):
                if not any(odd(kind, counts[kind]) for kind in needed):
                    break
                sleep(LOOK_AGAIN_WAIT)
                given.frame = grab()
                counts = counter.counts()
            for kind in ("health", "mana"):
                got[f"refill.{kind}_potions_below"] = (counts[kind], counter.crops.get(kind))
        presses = pressed()
        due = False
        for field, name, below in checks:
            LAST_READ[field] = got[field]
            n = got[field][0]
            if field != "refill.cap_below":
                n = _cross_check(field, name, n, presses, known, refilling[0])
                if n is None:
                    n = _recent(field, name, presses)
                else:
                    _RECENT[field] = (n, time.monotonic())
            if n is None and field == "refill.cap_below":
                logger.info("check: %s ? | continue", name)
            elif n is None and not unread_low:
                # The count after a fight: 332 potions did not read once and he
                # turned back (2026-12-30 21:08). The next ``check`` decides.
                logger.warning("check: %s ? (does not read) | counted again later", name)
            elif n is None and field in refilled_unread:
                logger.warning("check: %s ? (does not read, refilled once) | continue", name)
            elif n is None:
                # 2026-12-16 02:59: two "MP pots ? | continue" and the bot hunted
                # until it had no potions left, and died.
                refilled_unread.add(field)
                due = True
                logger.warning("check: %s ? (does not read) | refill", name)
            elif n < below:
                due = True
                logger.info("check: %s %d < %d | refill", name, n, below)
            else:
                logger.info("check: %s %d >= %d | continue", name, n, below)
            if n is not None:
                refilled_unread.discard(field)
        refilling[0] = due
        return due

    return low


def _kind(field: str) -> str:
    return "health" if "health" in field else "mana"


def _recent(field: str, name: str, presses: dict[str, int]) -> int | None:
    """The count of a moment ago minus the potions drunk since the start, or None."""
    count, at = _RECENT.get(field, (0, float("-inf")))
    if time.monotonic() - at > RECENT_SECONDS:
        return None
    n = max(0, count - presses.get(_kind(field), 0))
    logger.warning("check: %s does not read: going by %d, read before the restart", name, n)
    return n


def _cross_check(
    field: str,
    name: str,
    n: int | None,
    presses: dict[str, int],
    known: dict[str, tuple[int, int]],
    refilled: bool,
) -> int | None:
    """The potion count to go by: *n* checked against the last trusted count
    minus the potion keys pressed since (*known*, updated)."""
    now = presses.get(_kind(field), 0)
    last = known.get(field)
    estimate = None
    if last is not None and now >= last[1]:  # fewer presses: the healer restarted
        estimate = max(0, last[0] - (now - last[1]))
    if n is None:
        if last is not None and estimate is not None:
            logger.warning(
                "check: %s does not read: going by %d (%d read, %d drunk since)",
                name, estimate, last[0], now - last[1],
            )  # fmt: skip
            known[field] = (estimate, now)
        return estimate
    if last is not None and estimate is not None and not refilled and n > last[0] + LOOT_MARGIN:
        logger.warning(
            "check: %s read %d, but %d were read and %d drunk since: a misread,"
            " going by %d",
            name, n, last[0], now - last[1], estimate,
        )  # fmt: skip
        known[field] = (estimate, now)
        return estimate
    known[field] = (n, now)
    return n
