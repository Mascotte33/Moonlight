"""The control server for a bot loop the GUI runs: default endpoints, loop on the GUI's thread."""

from __future__ import annotations

from collections.abc import Callable

from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import GameLoop
from moonlight.core.safety import SafetyRules


def attach(
    loop: GameLoop,
    *,
    pc_silent_after: float | None,
    hp_critical_below: float | None,
    reload: Callable[[], bool] | None,
    endpoints: Endpoints | None = None,
    other_input: Callable[[], bool] = lambda: False,
) -> ControlServer:
    """A server for *loop* that the caller's own thread runs; every rule reads the loop's state."""
    rules = SafetyRules(
        loop.input,
        pc_silent_after,
        world=loop.state.snapshot,
        hp_critical_below=hp_critical_below,
    )
    return ControlServer(
        loop,
        endpoints or Endpoints.default(),
        rules,
        reload=reload,
        run_loop=False,
        other_input=other_input,
    )
