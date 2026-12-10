"""Thread stacks to ``logs/stacks.txt`` when the bot freezes or crashes hard.

The launcher throws stderr away, so a frozen or crashed bot left no trace.
:func:`enable` (``python -m moonlight`` only, never tests) writes every
thread's stack there on a hard crash (segfault), on ``kill -USR1 <pid>``, and
when the loop has not ticked for :data:`FREEZE_SECONDS` (:func:`tick`).
"""

from __future__ import annotations

import faulthandler
import signal
import sys
from pathlib import Path
from typing import TextIO

STACKS_FILE = Path("logs") / "stacks.txt"
#: s without a loop tick before the stacks are written (a tick is ~50 ms).
FREEZE_SECONDS = 30.0

_file: TextIO | None = None


def enable(path: Path = STACKS_FILE) -> None:
    """Write stacks to *path* on a hard crash and on SIGUSR1."""
    global _file
    path.parent.mkdir(parents=True, exist_ok=True)
    _file = path.open("a", encoding="utf-8")  # noqa: SIM115 - open for the process' life
    faulthandler.enable(file=_file, all_threads=True)
    if sys.platform != "win32":
        faulthandler.register(signal.SIGUSR1, file=_file, all_threads=True)


def tick() -> None:
    """The loop ticked: write the stacks only if the next tick is :data:`FREEZE_SECONDS` late."""
    if _file is not None:
        faulthandler.dump_traceback_later(FREEZE_SECONDS, file=_file)


def loop_ended() -> None:
    """The loop stopped on purpose: no freeze to report."""
    if _file is not None:
        faulthandler.cancel_dump_traceback_later()
