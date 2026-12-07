"""systemd's notify protocol (READY=1, WATCHDOG=1) over ``$NOTIFY_SOCKET``."""

from __future__ import annotations

import os
import socket


def sd_notify(message: str) -> bool:
    """Send *message* to systemd; False when not run under a ``Type=notify`` unit."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return False
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(message.encode(), address)
    return True
