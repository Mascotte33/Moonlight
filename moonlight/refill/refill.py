"""Refill settings: when a ``check`` waypoint sends the bot to town.

The town trip itself is part of the waypoint list (``check``, ``say``,
``key``, ``drag``; see :mod:`moonlight.cavebot.cavebot`).
"""

# doc: docs/prs/refill.md#check-waypoint

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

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
def supplies_low(
    config: RefillConfig | None, grab: Callable[[], np.ndarray] | None
) -> Callable[..., bool] | None:
    """The cavebot's cap and potion refill trigger, or None when all are off.

    Each call reads every number that is on, logs one ``check:`` line per
    number ending with what that number says, and fills :data:`LAST_READ`.
    Called with a frame it reads that frame instead of grabbing one (the
    cavebot reads on a worker: the potion search held the tick ~1 s live).
    """
    if config is None or grab is None:
        return None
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

    def frame() -> np.ndarray:
        shot: np.ndarray | None = getattr(given, "frame", None)
        return grab() if shot is None else shot

    reader = CapReader(frame) if config.cap_below > 0 else None
    counter = PotionCounter(frame) if len(checks) > (reader is not None) else None

    def low(shot: np.ndarray | None = None) -> bool:
        with one_at_a_time:
            given.frame = shot
            try:
                return read()
            finally:
                given.frame = None

    def read() -> bool:
        got: dict[str, tuple[int | None, np.ndarray | None]] = {}
        if reader is not None:
            got["refill.cap_below"] = (reader.cap(), reader.crop)
        if counter is not None:
            counts = counter.counts()
            for kind in ("health", "mana"):
                got[f"refill.{kind}_potions_below"] = (counts[kind], counter.crops.get(kind))
        due = False
        for field, name, below in checks:
            LAST_READ[field] = got[field]
            n = got[field][0]
            if n is None and field == "refill.cap_below":
                logger.info("check: %s ? | continue", name)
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
        return due

    return low
