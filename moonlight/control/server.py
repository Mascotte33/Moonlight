"""The control server: publishes state.v1 and answers command.v1 for one GameLoop."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import TYPE_CHECKING, Any

import zmq

from moonlight.control.commands import BadCommand, Command, encode_reply, parse
from moonlight.control.endpoints import Endpoints, private_dir
from moonlight.control.sd_notify import sd_notify
from moonlight.control.snapshot import build_snapshot
from moonlight.core.safety import SafetyRules

if TYPE_CHECKING:
    from moonlight.core.loop import GameLoop

logger = logging.getLogger("moonlight.control.server")


def _version() -> str:
    try:
        return version("moonlight")
    except PackageNotFoundError:
        return "unknown"


def _answering(ctx: zmq.Context[zmq.Socket[bytes]], endpoint: str) -> bool:
    if endpoint.startswith("ipc://") and not Path(endpoint.removeprefix("ipc://")).exists():
        return False
    req = ctx.socket(zmq.REQ)
    try:
        req.connect(endpoint)
        req.send(json.dumps({"schema_version": 1, "id": "probe", "cmd": "heartbeat"}).encode())
        return bool(req.poll(500, zmq.POLLIN))
    finally:
        req.close(linger=0)


class ControlServer:
    """Runs *loop* on its own thread and exposes it to Moonlight Control.

    Every pause, stop, estop and new safety trip calls :meth:`GameLoop.hold`,
    which releases all inputs. The server keeps publishing after the loop ends.
    """

    def __init__(
        self,
        loop: GameLoop,
        endpoints: Endpoints,
        rules: SafetyRules,
        *,
        publish_every: float = 0.2,
    ) -> None:
        self.loop = loop
        self.endpoints = endpoints
        self.rules = rules
        self.publish_every = publish_every
        self.version = _version()
        self._started = time.monotonic()
        self._seq = 0
        self._tripped: set[str] = set()
        self._ticks: object = -1
        self._stop_commanded = False
        self._closing = threading.Event()
        self._ctx: zmq.Context[zmq.Socket[bytes]] | None = None
        self._threads: list[threading.Thread] = []

    def state(self, tripped: list[str]) -> str:
        if self.loop.ended.is_set():
            return "stopped"
        if self.loop.stop_requested or self.loop.kill_switch_active:
            return "stopping"
        if self.loop.stopped or tripped:
            return "paused"
        return "running"

    def snapshot(self, tripped: list[str] | None = None) -> dict[str, Any]:
        rules = self.rules.tripped() if tripped is None else tripped
        snap = build_snapshot(
            self.loop,
            seq=self._seq,
            state=self.state(rules),
            uptime_s=time.monotonic() - self._started,
            tripped=rules,
            arduino_connected=self.rules.arduino_connected,
            version=self.version,
        )
        self._seq += 1
        return snap

    def handle(self, raw: bytes) -> bytes:
        """The reply to one raw command."""
        try:
            command = parse(raw)
        except BadCommand as exc:
            return encode_reply(exc.command_id, False, str(exc))
        self.rules.heard()
        error = self._run(command)
        snapshot = self.snapshot() if command.cmd == "get_snapshot" else None
        return encode_reply(command.id, error is None, error, snapshot)

    def _run(self, command: Command) -> str | None:
        loop = self.loop
        if command.cmd == "pause":
            loop.hold("remote pause")
        elif command.cmd == "stop":
            self._stop_commanded = True
            loop.hold("remote stop")
            loop.stop("remote stop")
        elif command.cmd == "estop":
            self._stop_commanded = True
            loop.kill()
            loop.hold("remote estop")
        elif command.cmd == "resume":
            if loop.ended.is_set() or loop.stop_requested or loop.kill_switch_active:
                return "the bot is stopped"
            tripped = self.rules.tripped()
            if tripped:
                return f"safety rules tripped: {', '.join(tripped)}"
            loop.stopped = False
        elif command.cmd == "reload_config":
            return "reload_config is not supported"
        return None

    def step(self) -> dict[str, Any]:
        """Apply the safety rules, then publish one snapshot."""
        tripped = self.rules.tripped()
        new = set(tripped) - self._tripped
        self._tripped = set(tripped)
        if new and not self.loop.ended.is_set():
            self.loop.hold(f"safety rule tripped: {', '.join(sorted(new))}")
        snap = self.snapshot(tripped)
        self._write_state_file(snap)
        ticks = self.loop.get_stats()["tick_count"]
        if self._stop_commanded or (not self.loop.ended.is_set() and ticks != self._ticks):
            sd_notify("WATCHDOG=1")
        self._ticks = ticks
        return snap

    def _write_state_file(self, snap: dict[str, Any]) -> None:
        path = self.endpoints.state_file
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(snap), encoding="utf-8")
        os.replace(tmp, path)

    def start(self) -> None:
        """Bind, start the loop and the server threads, and tell systemd we are ready."""
        private_dir(self.endpoints.state_file.parent)
        self._ctx = zmq.Context()
        if _answering(self._ctx, self.endpoints.command):
            self._ctx.term()
            raise RuntimeError(f"another bot already answers on {self.endpoints.command}")
        pub = self._ctx.socket(zmq.PUB)
        rep = self._ctx.socket(zmq.REP)
        self.loop.hold("started held until a resume command")
        pub.bind(self.endpoints.telemetry)
        rep.bind(self.endpoints.command)
        self._threads = [
            threading.Thread(target=self.loop.run, name="moonlight-loop", daemon=True),
            threading.Thread(target=self._serve, args=(pub, rep), name="moonlight-control"),
        ]
        for thread in self._threads:
            thread.start()
        sd_notify("READY=1")
        logger.info("control server on %s and %s", self.endpoints.telemetry, self.endpoints.command)

    def _serve(self, pub: zmq.Socket[bytes], rep: zmq.Socket[bytes]) -> None:
        next_publish = 0.0
        try:
            while not self._closing.is_set():
                now = time.monotonic()
                if now >= next_publish:
                    pub.send(json.dumps(self.step()).encode())
                    next_publish = now + self.publish_every
                wait_ms = max(0, int((next_publish - time.monotonic()) * 1000))
                if rep.poll(wait_ms, zmq.POLLIN):
                    rep.send(self.handle(rep.recv()))
        except BaseException:
            logger.exception("control thread crashed")
            self.loop.hold("control thread crashed")
            self.loop.stop("control thread crashed")
            raise
        finally:
            pub.close(linger=0)
            rep.close(linger=0)

    def close(self) -> None:
        """Stop the loop (inputs released) and the server."""
        self.loop.hold("control server closing")
        self.loop.stop("control server closing")
        self._closing.set()
        for thread in self._threads:
            thread.join(timeout=5.0)
        if self._ctx is not None:
            self._ctx.term()
