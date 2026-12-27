"""command.v1: parse a command off the socket and encode its reply."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

SCHEMA_VERSION = 1
COMMANDS = frozenset(
    {
        "pause",
        "resume",
        "stop",
        "estop",
        "reload_config",
        "get_snapshot",
        "heartbeat",
        "claim_rewards",
    }
)
_FIELDS = frozenset({"schema_version", "id", "cmd", "args"})


class BadCommand(ValueError):
    """A message that is not a valid command.v1; *command_id* is echoed when readable."""

    def __init__(self, message: str, command_id: str = "") -> None:
        super().__init__(message)
        self.command_id = command_id


@dataclass(frozen=True)
class Command:
    id: str
    cmd: str
    args: dict[str, Any] = field(default_factory=dict)


def parse(raw: bytes) -> Command:
    """The command in *raw*; raises :class:`BadCommand` for anything off-contract."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise BadCommand(f"not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise BadCommand("a command is a JSON object")
    command_id = data.get("id")
    echo = command_id if isinstance(command_id, str) else ""
    extra = sorted(set(data) - _FIELDS)
    if extra:
        raise BadCommand(f"unknown fields: {', '.join(extra)}", echo)
    version = data.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise BadCommand(f"schema_version must be {SCHEMA_VERSION}, got {version!r}", echo)
    if not isinstance(command_id, str) or not 1 <= len(command_id) <= 64:
        raise BadCommand("id must be a string of 1 to 64 characters", echo)
    cmd = data.get("cmd")
    if not isinstance(cmd, str) or cmd not in COMMANDS:
        raise BadCommand(f"unknown cmd {cmd!r}", echo)
    args = data.get("args", {})
    if not isinstance(args, dict):
        raise BadCommand("args must be an object", echo)
    return Command(command_id, cmd, args)


def encode_reply(
    command_id: str,
    ok: bool,
    error: str | None = None,
    snapshot: dict[str, Any] | None = None,
) -> bytes:
    """One command.v1 reply."""
    reply: dict[str, Any] = {"schema_version": SCHEMA_VERSION, "id": command_id, "ok": ok}
    if error is not None:
        reply["error"] = error
    if snapshot is not None:
        reply["snapshot"] = snapshot
    return json.dumps(reply).encode()
