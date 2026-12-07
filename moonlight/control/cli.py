"""``moonlight-control``: a headless bot behind the control socket, pressing nothing."""

from __future__ import annotations

import argparse
import logging
import signal
import threading
from pathlib import Path
from types import FrameType

from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.core.safety import SafetyRules
from moonlight.core.state import WorldState
from moonlight.hardware.input import FakeInput


def _parser() -> argparse.ArgumentParser:
    default = Endpoints.default()
    parser = argparse.ArgumentParser(prog="moonlight-control", description=__doc__)
    parser.add_argument("--telemetry", default=default.telemetry)
    parser.add_argument("--command", default=default.command)
    parser.add_argument("--state-file", type=Path, default=default.state_file)
    parser.add_argument(
        "--pc-silent-after",
        type=float,
        default=None,
        help="hold the bot when no command arrived for this many seconds",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    endpoints = Endpoints(args.telemetry, args.command, args.state_file)
    backend = FakeInput()
    loop = GameLoop(WorldState(), backend, LoopConfig(enable_f12_monitor=False))
    server = ControlServer(loop, endpoints, SafetyRules(backend, args.pc_silent_after))
    done = threading.Event()

    def _on_signal(_signum: int, _frame: FrameType | None) -> None:
        done.set()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    server.start()
    done.wait()
    server.close()
    return 0
