"""systemd stops the GUI bot with SIGTERM; the window must close and the bot release every input."""

from __future__ import annotations

import signal
import sys
from collections.abc import Callable
from typing import Any

import pytest

from moonlight.gui.app import close_on_sigterm


class Root:
    def __init__(self) -> None:
        self.scheduled: list[Callable[[], None]] = []

    def after(self, _ms: int, fn: Callable[[], None]) -> None:
        self.scheduled.append(fn)


class App:
    def __init__(self) -> None:
        self.root = Root()
        self.closed = 0

    def on_close(self) -> None:
        self.closed += 1


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM cannot be caught on Windows")
def test_sigterm_closes_the_window_on_the_gui_thread() -> None:
    app: Any = App()
    old = signal.getsignal(signal.SIGTERM)
    try:
        close_on_sigterm(app)
        signal.raise_signal(signal.SIGTERM)
        assert app.closed == 0
        for fn in app.root.scheduled:
            fn()
        assert app.closed == 1
    finally:
        signal.signal(signal.SIGTERM, old)
