"""Where the control server listens: ipc, or tcp on loopback or the Tailscale IP only."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path

_TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def runtime_dir() -> Path:
    """``$XDG_RUNTIME_DIR/moonlight``, the directory Moonlight Control looks in."""
    return Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp") / "moonlight"


def private_dir(path: Path) -> Path:
    """*path*, created 0700; refuses a directory another user owns or can reach."""
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if hasattr(os, "getuid"):
        st = path.stat()
        if st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PermissionError(f"refusing {path}: not owned by this user with mode 0700")
    return path


def check_endpoint(endpoint: str) -> str:
    """*endpoint* if it is ipc, or tcp bound to 127.0.0.1 or a Tailscale IP."""
    if endpoint.startswith("ipc://"):
        return endpoint
    host, _, port = endpoint.removeprefix("tcp://").rpartition(":")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if (
        not endpoint.startswith("tcp://")
        or ip is None
        or not (ip == ipaddress.ip_address("127.0.0.1") or ip in _TAILSCALE)
        or not port.isdigit()
    ):
        raise ValueError(f"refusing {endpoint!r}: bind ipc, 127.0.0.1 or the Tailscale IP only")
    return endpoint


@dataclass(frozen=True)
class Endpoints:
    telemetry: str
    command: str
    state_file: Path

    def __post_init__(self) -> None:
        check_endpoint(self.telemetry)
        check_endpoint(self.command)

    @classmethod
    def default(cls) -> Endpoints:
        base = runtime_dir()
        return cls(f"ipc://{base}/telemetry", f"ipc://{base}/command", base / "state.json")
