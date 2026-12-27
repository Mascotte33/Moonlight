"""What the bot knows about each account, kept in :data:`INFO_FILE`.

A record is keyed by a one-way hash of the account's login
(:func:`account_key`), so it follows the account when the rows are
reordered and no login is written outside the accounts file (owner
2026-12-27). The GUI thread (ticks) and the bot loop (stamina every 5 min)
both write: every change reads the file again under one lock and replaces
it in one step, so neither loses the other's.

# doc: docs/prs/accounts-list.md#account-info
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

__all__ = [
    "INFO_FILE",
    "AccountInfo",
    "Character",
    "account_key",
    "load_infos",
    "update_info",
]

log = logging.getLogger(__name__)

INFO_FILE = Path("data") / "accounts_info.json"
_LOCK = threading.Lock()


def account_key(login: str) -> str:
    """The record key of the account *login*: a hash, never the login itself."""
    return hashlib.sha256(f"moonlight-account:{login}".encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Character:
    """One character of an account as the character list shows it."""

    name: str
    level: int | None = None
    world: str = ""


@dataclass(frozen=True)
class AccountInfo:
    """One account's row: its tick and what the bot last saw of it."""

    #: Ticked accounts take part in the daily reward run.
    ticked: bool = True
    #: The character list, the first one (the one logged in) first.
    characters: tuple[Character, ...] = ()
    #: The last stamina read (minutes) and when (UTC).
    stamina_minutes: int | None = None
    stamina_at: datetime | None = None
    #: The day of the last daily reward claimed and the calendar's count then.
    last_reward: date | None = None
    reward_progress: int | None = None
    #: How the last daily reward run went for it ("" when never run).
    last_result: str = ""
    #: When the character list was last read (UTC).
    seen_at: datetime | None = field(default=None, compare=False)


def _to_json(info: AccountInfo) -> dict[str, Any]:
    data = asdict(info)
    data["characters"] = [asdict(c) for c in info.characters]
    for key in ("stamina_at", "seen_at", "last_reward"):
        value = getattr(info, key)
        data[key] = value.isoformat() if value is not None else None
    return data


def _when(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=UTC)


def _from_json(data: object) -> AccountInfo:
    """A record; a field that is missing or of the wrong kind keeps its default."""
    if not isinstance(data, dict):
        return AccountInfo()
    characters = []
    for c in data.get("characters") or ():
        if isinstance(c, dict) and isinstance(c.get("name"), str) and c["name"]:
            level = c.get("level")
            world = c.get("world")
            characters.append(
                Character(
                    c["name"],
                    level if isinstance(level, int) else None,
                    world if isinstance(world, str) else "",
                )
            )
    try:
        last_reward = date.fromisoformat(data["last_reward"]) if data.get("last_reward") else None
    except (TypeError, ValueError):
        last_reward = None
    stamina = data.get("stamina_minutes")
    progress = data.get("reward_progress")
    result = data.get("last_result")
    return AccountInfo(
        ticked=data.get("ticked") is not False,
        characters=tuple(characters),
        stamina_minutes=stamina if isinstance(stamina, int) else None,
        stamina_at=_when(data.get("stamina_at")),
        last_reward=last_reward,
        reward_progress=progress if isinstance(progress, int) else None,
        last_result=result if isinstance(result, str) else "",
        seen_at=_when(data.get("seen_at")),
    )


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("accounts info %s unreadable, starting empty: %s", path, exc)
        return {}
    accounts = data.get("accounts") if isinstance(data, dict) else None
    return accounts if isinstance(accounts, dict) else {}


def load_infos(path: Path = INFO_FILE) -> dict[str, AccountInfo]:
    """Every saved record by :func:`account_key`; none for a missing or broken file."""
    with _LOCK:
        return {key: _from_json(value) for key, value in _read(path).items()}


def update_info(login: str, path: Path = INFO_FILE, **changes: Any) -> AccountInfo:
    """Change the record of the account *login* (fields of :class:`AccountInfo`) and save it.

    Raises:
        TypeError: For a name that is no field of :class:`AccountInfo`.
    """
    key = account_key(login)
    with _LOCK:
        accounts = _read(path)
        info = replace(_from_json(accounts.get(key)), **changes)
        accounts[key] = _to_json(info)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"accounts": accounts}, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    return info
