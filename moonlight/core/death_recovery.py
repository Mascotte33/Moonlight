"""After a death: back into the game, the blessing route, then the hunt again.

The "You are Dead" window's Ok resumes the game at the character's temple
(Cancel would open the character list). The loop clicks Ok (Enter when the
button is not found) every ``OK_EVERY`` s until the HP bar reads again for
``BACK_FOR`` s, then the cavebot runs the blessing route (its ``go_to_city``
finds the temple and walks from it); its ``script route_done`` at the end
switches back to the route the character died on, which starts over at
point 0 in the depot the blessing route ends in.

At most ``MAX_PER_DAY`` recoveries in 24 h: the next death stops the bot
as before. No blessing route set (Rotation tab) is the old death stop.
# doc: docs/prs/death-recovery.md#death-recovery
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from moonlight.cavebot.route import Route, RouteError, RouteFileLoader

log = logging.getLogger(__name__)

#: s between two Ok presses while the "You are Dead" window may still be open.
OK_EVERY = 3.0
#: s the HP bar must read again before the character counts as back.
BACK_FOR = 2.0
#: s without getting back: the recovery gives up and the bot stops.
GIVE_UP_AFTER = 120.0
#: Recoveries in 24 h; the next death stops the bot.
MAX_PER_DAY = 3
DAY = 24 * 3600.0


class DeathRecovery:
    """Runs the blessing route after a death and the dead route after it."""

    def __init__(
        self,
        bless_route: str,
        routes_dir: Path,
        clock: Callable[[], float],
        cavebot: Callable[[], object | None],
    ) -> None:
        self.bless_route = bless_route
        self.routes_dir = routes_dir
        self._clock = clock
        self._cavebot = cavebot
        self._deaths: list[float] = []
        #: The route the character died on; ``route_done`` switches back to it.
        self.route_after: str | None = None
        self._since: float | None = None
        self._ok_at = float("-inf")
        self._back_since: float | None = None

    @property
    def active(self) -> bool:
        """The character is dead or not back yet: the loop only presses Ok."""
        return self._since is not None

    def begin(self) -> str | None:
        """Start a recovery; None when there is none, else why not (the bot stops)."""
        now = self._clock()
        self._deaths = [t for t in self._deaths if now - t < DAY]
        if not self.bless_route:
            return "no blessing route set"
        if len(self._deaths) >= MAX_PER_DAY:
            return f"{MAX_PER_DAY} deaths in 24 h"
        if self._load(self.bless_route) is None:
            return f"blessing route {self.bless_route!r} not loaded"
        cavebot = self._cavebot()
        route = getattr(cavebot, "route", None)
        if route is None:
            return "no cavebot route to go back to"
        self._deaths.append(now)
        if route.name != self.bless_route:  # a death on the blessing route keeps the hunt
            self.route_after = route.name
        self._since, self._ok_at, self._back_since = now, float("-inf"), None
        log.warning(
            "death recovery %d of %d in 24 h: Ok, then %s, then back to %s",
            len(self._deaths),
            MAX_PER_DAY,
            self.bless_route,
            self.route_after,
        )
        return None

    def step(self, hp_read: bool, press_ok: Callable[[], None]) -> str | None:
        """One tick while :attr:`active`; a reason when it gave up (the bot stops)."""
        now = self._clock()
        assert self._since is not None
        if hp_read:
            self._back_since = now if self._back_since is None else self._back_since
            if now - self._back_since >= BACK_FOR:
                self._since = None
                return self._switch(self.bless_route, "back in game after the death")
            return None
        self._back_since = None
        if now - self._since >= GIVE_UP_AFTER:
            self._since = None
            return f"not back in game {GIVE_UP_AFTER:.0f} s after the death"
        if now - self._ok_at >= OK_EVERY:
            self._ok_at = now
            press_ok()
        return None

    def back_to_hunt(self) -> bool:
        """``route_done`` of the blessing route: the route the character died on again."""
        name, self.route_after = self.route_after, None
        if name is None:
            return False
        return self._switch(name, "blessings bought") is None

    def _switch(self, name: str, why: str) -> str | None:
        route = self._load(name)
        cavebot = self._cavebot()
        switch = getattr(cavebot, "switch_route", None)
        if route is None or switch is None:
            return f"route {name!r} could not start"
        try:
            switch(route)
        except ValueError as exc:
            return f"route {name!r} could not start: {exc}"
        log.warning("death recovery: %s, route %s", why, name)
        return None

    def _load(self, name: str) -> Route | None:
        try:
            return RouteFileLoader.load(self.routes_dir / f"{name}.json")
        except (OSError, RouteError) as exc:
            log.error("death recovery: route %s: %s", name, exc)
            return None
