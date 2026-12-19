"""Owner 2026-12-13: the bot froze for 20 min in the Venore depot. The bot thread's
garbage collection freed a Tk font (Font.__del__ waits for the GUI thread) while the
GUI thread waited for the state lock the bot thread held. Collection now runs only
on the GUI thread."""

from __future__ import annotations

import gc
from collections.abc import Callable, Iterator

import pytest

from moonlight.gui.app import GC_EVERY_MS, collect_on_gui_thread


class Root:
    def __init__(self) -> None:
        self.scheduled: list[tuple[int, Callable[[], None]]] = []

    def after(self, ms: int, fn: Callable[[], None]) -> None:
        self.scheduled.append((ms, fn))


@pytest.fixture(autouse=True)
def _gc_back_on() -> Iterator[None]:
    yield
    gc.enable()


def test_automatic_collection_is_off_and_the_gui_collects() -> None:
    root = Root()
    collect_on_gui_thread(root)
    assert not gc.isenabled()
    assert [ms for ms, _ in root.scheduled] == [GC_EVERY_MS]

    class Cycle:
        def __init__(self) -> None:
            self.me = self

    freed: list[str] = []
    cycle = Cycle()
    gc.collect()
    import weakref

    weakref.finalize(cycle, freed.append, "cycle")
    del cycle
    assert freed == []  # no collection outside the GUI's turn
    root.scheduled[0][1]()
    assert freed == ["cycle"] and len(root.scheduled) == 2  # it runs and schedules the next
