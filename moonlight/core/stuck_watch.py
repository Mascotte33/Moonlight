"""The stuck stop: how long the character has stood in one place with the route on.

The cavebot's own "stuck" alarm restarts with every step and every fight, so a
character held at a guard for 48 minutes, killing what came by, never counted
as stuck for long (2026-12-29). This one only asks where the character is.
"""

from __future__ import annotations

#: Seconds in one place, with the route on, before the bot pauses itself.
STUCK_SECONDS = 300.0
#: Tiles around where the count began that still are "one place".
STUCK_TILES = 5
#: The most one tick adds: a stop of the loop (a restart) is not standing still.
MAX_TICK_SECONDS = 60.0


class StuckWatch:
    """Adds up the seconds stood in one place; outlives a timed recalibration."""

    def __init__(self) -> None:
        self._anchor: tuple[int, int, int] | None = None
        self._stood = 0.0
        self._seen_at: float | None = None

    def reset(self) -> None:
        self._anchor, self._stood, self._seen_at = None, 0.0, None

    def stuck(self, now: float, tile: tuple[int, int, int], *, waiting: bool) -> bool:
        """True once *tile* has been in one place for ``STUCK_SECONDS``.

        *waiting*: standing here is meant (a break script), this time is not counted.
        """
        passed = 0.0 if self._seen_at is None else min(now - self._seen_at, MAX_TICK_SECONDS)
        self._seen_at = now
        if tile == (0, 0, 0):
            return False  # position unknown
        a = self._anchor
        if (
            a is None
            or a[2] != tile[2]
            or max(abs(a[0] - tile[0]), abs(a[1] - tile[1])) > STUCK_TILES
        ):
            self._anchor, self._stood = tile, 0.0
            return False
        if not waiting:
            self._stood += passed
        return self._stood >= STUCK_SECONDS
