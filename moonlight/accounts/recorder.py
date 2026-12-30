"""Save what the bot reads of the playing account: stamina and the character list.

The playing account is the rotation's (:data:`~moonlight.scripts.rotation.PLAYING_FILE`,
the first when none is saved), looked up in the accounts file the Rotation
tab names, whether the rotation is on or off. Nothing is saved without an
accounts file.

# doc: docs/prs/accounts-list.md#stamina-now
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from moonlight.accounts.store import INFO_FILE, Character, update_info
from moonlight.scripts.rotation import RotationConfig, load_accounts, load_playing

if TYPE_CHECKING:
    from moonlight.core.config import BotConfig

__all__ = [
    "accounts_path",
    "login_watchers",
    "playing_login",
    "record_characters",
    "record_rewards",
    "stamina_recorder",
]

log = logging.getLogger(__name__)


def accounts_path(config: BotConfig) -> Path | None:
    """The accounts file of the Rotation tab, the rotation on or off."""
    kept = config.rotation if config.rotation is not None else config.off.get("rotation")
    return kept.accounts_file if isinstance(kept, RotationConfig) else None


def playing_login(path: Path | None) -> str | None:
    """The login of the rotation's playing account in *path*; None without one."""
    if path is None:
        return None
    try:
        accounts = load_accounts(path.expanduser(), at_least=1)
    except ValueError:
        return None
    return accounts[load_playing(len(accounts))].login


def record_rewards(login: str, claimed: int, info_file: Path = INFO_FILE) -> None:
    """Save that the account *login* took *claimed* calendar rewards today."""
    try:
        update_info(
            login,
            info_file,
            last_reward=date.today(),
            last_result=f"ok, {claimed} claimed",
            seen_at=datetime.now(UTC),
        )
    except OSError as exc:
        log.warning("accounts: the reward was not saved: %s", exc)


def stamina_recorder(
    path: Callable[[], Path | None],
    *,
    info_file: Path = INFO_FILE,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> Callable[[int], None]:
    """Save a stamina read (minutes) for the account playing then, with the time.

    *path* gives the accounts file at each call (the Rotation tab may change it).
    """

    def record(minutes: int) -> None:
        login = playing_login(path())
        if login is None:
            return
        try:
            update_info(login, info_file, stamina_minutes=minutes, stamina_at=now())
        except OSError as exc:
            log.warning("accounts: stamina not saved: %s", exc)

    return record


def record_characters(
    login: str,
    characters: tuple[Character, ...],
    *,
    info_file: Path = INFO_FILE,
    now: datetime | None = None,
) -> None:
    """Save the character list read for the account *login* (nothing when empty)."""
    if not characters:
        return
    try:
        update_info(login, info_file, characters=characters, seen_at=now or datetime.now(UTC))
    except OSError as exc:
        log.warning("accounts: character list not saved: %s", exc)


def login_watchers(
    grab: Callable[[], np.ndarray], *, info_file: Path = INFO_FILE
) -> tuple[Callable[[], bool], Callable[[str], None]]:
    """For a login: (the waiting-list queue shows, save this login's character list).

    *grab* returns the client window as RGB; a grab that fails reads as
    nothing on screen (no queue, no list).
    """
    from moonlight.perception.login_screens import in_waiting_list, read_character_list

    def frame() -> np.ndarray | None:
        try:
            return grab()
        except Exception:  # noqa: BLE001 - no window yet / mid-redraw
            return None

    def waiting() -> bool:
        shown = frame()
        return shown is not None and in_waiting_list(shown)

    def characters(login: str) -> None:
        shown = frame()
        if shown is not None:
            record_characters(login, read_character_list(shown), info_file=info_file)

    return waiting, characters
