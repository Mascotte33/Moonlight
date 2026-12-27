"""Reorder the accounts file: its account lines change places, nothing else.

The row in the Rotation tab is the file's order, so the stamina rotation
follows it too (owner 2026-12-27). Blank and ``#`` lines stay where they
are; the account lines are put back into the same slots in the new order.
The rotation's playing account (a line index in
:data:`~moonlight.scripts.rotation.PLAYING_FILE`) moves with its account, so
a reorder never changes who plays. The file keeps its permissions (it holds
passwords).

# doc: docs/prs/accounts-list.md#reorder
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from moonlight.scripts import rotation

__all__ = ["move_account", "reorder_accounts"]


def _account_slots(lines: list[str]) -> list[int]:
    """The line numbers (from 0) of the account lines."""
    return [i for i, line in enumerate(lines) if line.strip() and not line.strip().startswith("#")]


def reorder_accounts(path: Path, order: list[int]) -> None:
    """Rewrite *path* with its accounts in *order* (old indexes, from 0, each once).

    Raises:
        ValueError: When *order* is not a reordering of all the file's accounts.
        OSError: When the file cannot be read or written.
    """
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    slots = _account_slots(lines)
    if sorted(order) != list(range(len(slots))):
        raise ValueError(f"accounts order {order} is not a reordering of {len(slots)} accounts")
    accounts = [lines[i] for i in slots]
    for slot, old in zip(slots, order, strict=True):
        lines[slot] = accounts[old]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
    os.chmod(tmp, path.stat().st_mode & 0o777)
    os.replace(tmp, path)
    _move_playing(order)


def _move_playing(order: list[int]) -> None:
    """The saved playing index follows its account to its new place (none saved:
    the first account plays, and keeps playing)."""
    try:
        playing = json.loads(rotation.PLAYING_FILE.read_text(encoding="utf-8"))["playing"]
    except FileNotFoundError:
        playing = 0
    except (OSError, ValueError, KeyError, TypeError):
        return
    if isinstance(playing, int) and 0 <= playing < len(order):
        rotation.save_playing(order.index(playing))


def move_account(path: Path, index: int, to: int) -> list[int]:
    """Move the account at *index* to *to* (both from 0, clamped); the order used.

    Raises:
        ValueError, OSError: As :func:`reorder_accounts`.
    """
    count = len(_account_slots(path.read_text(encoding="utf-8").splitlines()))
    order = list(range(count))
    if not 0 <= index < count:
        raise ValueError(f"no account {index + 1} in {count}")
    order.insert(max(0, min(to, count - 1)), order.pop(index))
    if order != list(range(count)):
        reorder_accounts(path, order)
    return order
