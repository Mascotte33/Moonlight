"""The daily reward run in the GUI: its thread, its stop and its request file.

The run needs the Arduino the bot holds, so the app stops the bot (it is
held by Stop already; the button is off while it hunts) and starts the bot
again, still stopped, once the run ends. Stop and F12 end the run.

The run can also be asked for without a click: see
:func:`moonlight.accounts.rewards.request_rewards`.

# doc: docs/prs/daily-rewards.md#button
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

__all__ = ["RewardsRunner"]

log = logging.getLogger(__name__)


class RewardsRunner:
    """One reward run at a time, on its own thread.

    *work* does the run: it gets the stop check and the log, and owns the
    Arduino while it runs.
    """

    def __init__(self, work: Callable[[Callable[[], bool], Callable[[str], None]], Any]) -> None:
        self._work = work
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, log_line: Callable[[str], None]) -> None:
        if self.running:
            return
        self._stop.clear()

        def run() -> None:
            try:
                self._work(self._stop.is_set, log_line)
            except Exception as exc:  # noqa: BLE001 - the thread must report, not vanish
                log.exception("rewards: the run failed")
                log_line(f"rewards: the run failed: {exc!r}")

        self._thread = threading.Thread(target=run, name="rewards", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """End the run after its current step (it logs out and closes Tibia)."""
        if self.running:
            self._stop.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)
