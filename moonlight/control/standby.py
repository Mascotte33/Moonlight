"""The control socket from GUI start until the first bot loop is built (calibration)."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from typing import Any

import zmq

from moonlight.accounts.reward_request import request_rewards
from moonlight.control.commands import BadCommand, encode_reply, parse
from moonlight.control.endpoints import Endpoints, private_dir
from moonlight.control.sd_notify import sd_notify
from moonlight.control.server import _answering, _version

logger = logging.getLogger("moonlight.control.standby")

CALIBRATING = "the bot is calibrating"


class StandbyServer:
    """Answers command.v1 and publishes state.v1 while no loop exists yet.

    It tells systemd READY=1 once the command socket is bound, so a slow
    calibration never times the unit out. ``bot.state`` is ``starting`` until a
    stop or estop makes it ``stopped``. Every pause, stop and estop calls
    *release*; ``resume`` is refused, so nothing runs before the real server
    takes over. :attr:`stop_command` is the stop or estop that must stick.
    """

    def __init__(
        self,
        endpoints: Endpoints,
        release: Callable[[], None],
        *,
        publish_every: float = 0.2,
    ) -> None:
        self.endpoints = endpoints
        self.release = release
        self.publish_every = publish_every
        self.version = _version()
        self.stop_command: str | None = None
        self._started = time.monotonic()
        self._seq = 0
        self._closing = threading.Event()
        self._ctx: zmq.Context[zmq.Socket[bytes]] | None = None
        self._thread: threading.Thread | None = None

    @property
    def stop_commanded(self) -> bool:
        return self.stop_command is not None

    def snapshot(self) -> dict[str, Any]:
        snap = {
            "schema_version": 1,
            "seq": self._seq,
            "ts": time.time(),
            "bot": {
                "state": "stopped" if self.stop_commanded else "starting",
                "uptime_s": round(time.monotonic() - self._started, 3),
                "live_mode": False,
                "version": self.version,
            },
            "vitals": {"hp_pct": None, "mana_pct": None, "conditions": []},
            "position": None,
            "activity": {"kind": "idle"},
            "safety": {"tripped": []},
        }
        self._seq += 1
        return snap

    def handle(self, raw: bytes) -> bytes:
        """The reply to one raw command."""
        try:
            command = parse(raw)
        except BadCommand as exc:
            return encode_reply(exc.command_id, False, str(exc))
        error = self._run(command.cmd)
        snapshot = self.snapshot() if command.cmd == "get_snapshot" else None
        return encode_reply(command.id, error is None, error, snapshot)

    def _run(self, cmd: str) -> str | None:
        if cmd in ("stop", "estop"):
            self.stop_command = cmd
        if cmd in ("pause", "stop", "estop"):
            try:
                self.release()
            except Exception as exc:  # noqa: BLE001
                logger.exception("%s: releasing inputs failed", cmd)
                return f"releasing inputs failed: {exc}"
        elif cmd in ("resume", "reload_config"):
            return CALIBRATING
        elif cmd == "claim_rewards":
            request_rewards()  # the GUI starts it when Stop holds the bot
        return None

    def step(self) -> dict[str, Any]:
        snap = self.snapshot()
        path = self.endpoints.state_file
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(snap), encoding="utf-8")
        os.replace(tmp, path)
        sd_notify("WATCHDOG=1")
        return snap

    def start(self) -> None:
        """Bind both sockets, serve them on a thread, then tell systemd READY=1."""
        private_dir(self.endpoints.state_file.parent)
        self._ctx = zmq.Context()
        if _answering(self._ctx, self.endpoints.command):
            self._ctx.term()
            self._ctx = None
            raise RuntimeError(f"another bot already answers on {self.endpoints.command}")
        pub = self._ctx.socket(zmq.PUB)
        rep = self._ctx.socket(zmq.REP)
        pub.bind(self.endpoints.telemetry)
        rep.bind(self.endpoints.command)
        self._thread = threading.Thread(
            target=self._serve, args=(pub, rep), name="moonlight-standby", daemon=True
        )
        self._thread.start()
        sd_notify("READY=1")
        logger.info("standby control on %s", self.endpoints.command)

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
            logger.exception("standby control thread crashed")
            self.stop_command = self.stop_command or "stop"
            self.release()
            raise
        finally:
            pub.close(linger=0)
            rep.close(linger=0)

    def close(self) -> None:
        """Stop serving and free both endpoints for the real server; once."""
        if self._closing.is_set():
            return
        self._closing.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
        if self._ctx is not None:
            self._ctx.term()
            self._ctx = None
