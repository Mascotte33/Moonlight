"""Stamina now, from the last one read and the time offline since.

Tibia regenerates stamina only while logged out, starting
:data:`OFFLINE_DELAY` after the logout: one minute of stamina per 3 minutes
offline up to 39:00, then one per 6 minutes up to the 42:00 full bar
(tibia.com support; owner 2026-12-27). The last read is taken as the logout
time: the bot reads the stamina before every logout it does and every 5 min
in game.

# doc: docs/prs/accounts-list.md#stamina-now
"""

from __future__ import annotations

from datetime import datetime, timedelta

__all__ = ["FULL_MINUTES", "GREEN_MINUTES", "OFFLINE_DELAY", "format_stamina", "stamina_now"]

#: A full stamina bar: 42:00.
FULL_MINUTES = 42 * 60
#: Green (bonus) stamina from here up; it regenerates half as fast.
GREEN_MINUTES = 39 * 60
#: Offline time before any stamina comes back.
OFFLINE_DELAY = timedelta(minutes=10)
_MINUTES_PER = 3  # offline minutes per stamina minute under GREEN_MINUTES
_GREEN_MINUTES_PER = 6  # ... and from GREEN_MINUTES to FULL_MINUTES


def stamina_now(minutes: int, at: datetime, now: datetime) -> int:
    """The stamina *minutes* read at *at* after offline regeneration until *now*.

    Both times must be timezone-aware. A read in the future (a clock change)
    or within :data:`OFFLINE_DELAY` gives the read itself.
    """
    stamina = min(max(minutes, 0), FULL_MINUTES)
    offline = (now - at - OFFLINE_DELAY).total_seconds() / 60
    if offline <= 0:
        return stamina
    if stamina < GREEN_MINUTES:
        to_green = (GREEN_MINUTES - stamina) * _MINUTES_PER
        if offline < to_green:
            return stamina + int(offline // _MINUTES_PER)
        stamina, offline = GREEN_MINUTES, offline - to_green
    return min(stamina + int(offline // _GREEN_MINUTES_PER), FULL_MINUTES)


def format_stamina(minutes: int) -> str:
    """``HH:MM`` as the client shows it (``39:30``)."""
    return f"{minutes // 60:02d}:{minutes % 60:02d}"
