"""Look at the character's blessings: for the scripts around a blessing tour."""

from __future__ import annotations

import logging
from collections.abc import Generator

from moonlight.perception.blessings import close_button, read_blessings
from moonlight.perception.cap import CapReader
from moonlight.scripts.scripts import Bot

__all__ = ["missing_blessings"]

log = logging.getLogger(__name__)

#: The blessings symbol, from the top-left of the "Cap:" label.
_SYMBOL = (-62, -117)
_TRIES = 3
_LOOKS = 4


def missing_blessings(bot: Bot) -> Generator[object, None, list[str] | None]:
    """``yield from`` it: opens the Blessings window, reads and closes it.

    The names of the blessings the character does not have; None: not read.
    """
    if not bot.sees_screen:
        return None
    has: dict[str, bool] | None = None
    for _ in range(_TRIES):
        label = CapReader(bot.grab).spot()
        if label is None:
            yield 1
            continue
        yield bot.click(label[0] + _SYMBOL[0], label[1] + _SYMBOL[1])
        for _ in range(_LOOKS):
            yield 0.7
            frame = bot.grab()
            has = read_blessings(frame)
            if has is not None:
                break
        close = close_button(bot.grab())
        if close is not None:
            yield bot.click(*close)
            yield 0.7
        if has is not None:
            missing = [name for name, got in has.items() if not got]
            log.info("blessings: missing %s", ", ".join(missing) or "none")
            return missing
    log.warning("blessings: the Blessings window did not read")
    return None
