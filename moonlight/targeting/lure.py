"""Luring: walk on with a few monsters behind, fight when enough are near.

Owner 2026-12-30: "luring up to 3 monsters and ignore 1 to 2", and a fight that
started kills them all before the walk goes on, never one of three and off with
two half-dead ones behind.
"""

from __future__ import annotations

import logging

from moonlight.core.state import WorldState
from moonlight.targeting.targeting import TargetingDecision

logger = logging.getLogger(__name__)

#: s with nothing left to kill before the walk goes on: a kill hides the battle
#: list's rows for a moment, and the next monster may be one step off.
CLEAR_SECONDS = 1.5


class Lure:
    """Says each tick whether attacks wait (:meth:`holds`)."""

    def __init__(self) -> None:
        self.fighting = False
        self._clear_since: float | None = None

    def reset(self) -> None:
        """Off the hunt (targeting off by a script): the next monster is lured again."""
        self.fighting, self._clear_since = False, None

    def holds(
        self, targeting: TargetingDecision, snap: WorldState, now: float, *, blocked: bool
    ) -> bool:
        """True while the bot walks on past the monsters. *blocked*: they close the way."""
        config = targeting.config
        near = targeting.monsters_in_reach(snap)
        if self.fighting:
            if near or targeting.wounded_left(snap):
                self._clear_since = None
            elif self._clear_since is None:
                self._clear_since = now
            elif now - self._clear_since >= CLEAR_SECONDS:
                self.reset()
                logger.info("lure: all killed, walking on")
            return not self.fighting
        if not near and not blocked:
            return True
        if near >= config.lure_monsters:
            why = f"{near} monsters near"
        elif blocked:
            why = "monsters block the way"
        elif snap.hp_percent <= config.lure_until_hp_percent:
            why = f"hp {snap.hp_percent:.0f}% with {near} near"
        else:
            return True
        logger.info("lure: %s: fighting until all are dead", why)
        self.fighting, self._clear_since = True, None
        return False
