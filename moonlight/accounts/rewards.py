"""The daily reward run: every ticked account claims its calendar rewards.

For each ticked account of the accounts file, top to bottom: log in (a
full world's queue is waited out, as every login does), claim every open
reward in the calendar the client opens (Yes when it asks to replace a
running bonus), Close, read the stamina, log out and close Tibia, and wait
until the client is gone before the next account.

An account that fails (no login, no calendar, a button that does not
answer) is logged with the reason, unticked, its screen saved under
:data:`FAILURES`, logged out and Tibia closed; the run goes on with the
next. A stop (the Stop button, F12) ends the run after the current step:
the account in game is logged out and Tibia closed, the rest are skipped.

At the end the first ticked account that worked is logged in again and
becomes the rotation's playing account (owner 2026-12-27).

The run can be asked for without a click: :mod:`moonlight.accounts.reward_request`
leaves a file, which the GUI takes on its next poll and starts the
run as its button would (Claude does it when the owner asks;
``tools/claim_rewards.py`` and the control socket's ``claim_rewards`` too).

Everything that touches the screen, the Arduino or the client comes in
through :class:`RewardIO`, so the run is tested without a client.

# doc: docs/prs/daily-rewards.md#reward-run
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import cv2
import numpy as np

from moonlight.accounts.store import INFO_FILE, AccountInfo, account_key, load_infos, update_info
from moonlight.perception import reward_calendar
from moonlight.scripts.rotation import load_accounts, save_playing

__all__ = ["FAILURES", "RewardIO", "RunResult", "Stopped", "run_rewards"]

log = logging.getLogger(__name__)

#: Where a failed account's screen is saved (no login in the name).
FAILURES = Path("data") / "reward_failures"
#: Seconds the calendar may take to open after the login.
CALENDAR_WAIT = 30.0
#: Seconds a click may take to show its answer.
ANSWER_WAIT = 8.0
#: Seconds the logout and the client's closing may take.
LOGOUT_WAIT = 20.0
CLOSE_WAIT = 30.0
#: More open rewards than this in one calendar is a click that does not take.
MAX_CLAIMS = 12
_STEP = 0.5


class Stopped(Exception):
    """The owner stopped the run."""


class _Failed(Exception):
    """This account failed; the message says why."""


class _ClientStuck(Exception):
    """Tibia does not close: no next account can log in."""


@dataclass
class RewardIO:
    """What the run does to the world. Every frame is RGB in screen pixels."""

    #: Log account *index* (from 0) in; raises RuntimeError or ValueError when it fails.
    log_in: Callable[[int], None]
    grab: Callable[[], np.ndarray]
    #: Click at a screen pixel; raises RuntimeError when the cursor misses it.
    click: Callable[[int, int], None]
    press: Callable[[str], None]
    in_game: Callable[[], bool]
    client_open: Callable[[], bool]
    read_stamina: Callable[[], int | None]
    #: Bring Tibia to the front; False when it is still not in front. No key
    #: or click goes out while another window is over the client.
    front: Callable[[], bool] = lambda: True
    logout_hotkey: str = "ctrl+l"
    stop: Callable[[], bool] = lambda: False
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    today: Callable[[], date] = date.today
    log: Callable[[str], None] = log.info


@dataclass
class RunResult:
    """What one run did, by account line (from 1)."""

    claimed: dict[int, int] = field(default_factory=dict)
    failed: dict[int, str] = field(default_factory=dict)
    stopped: bool = False
    playing: int | None = None  # the account logged in at the end (from 0)


def run_rewards(
    io: RewardIO,
    accounts_file: Path,
    info_file: Path = INFO_FILE,
    failures: Path = FAILURES,
) -> RunResult:
    """Claim the rewards of every ticked account; see the module doc.

    Raises:
        ValueError: For a bad accounts file.
    """
    accounts = load_accounts(accounts_file, at_least=1)
    infos = load_infos(info_file)
    ticked = [
        i
        for i, account in enumerate(accounts)
        if infos.get(account_key(account.login), AccountInfo()).ticked
    ]
    result = RunResult()
    io.log(f"rewards: {len(ticked)} ticked account(s) of {len(accounts)}")
    worked: list[int] = []
    try:
        for index in ticked:
            _check(io)
            login = accounts[index].login
            try:
                claimed = _one(io, index, login, info_file)
            except _Failed as exc:
                result.failed[index + 1] = str(exc)
                io.log(f"rewards: account {index + 1} failed: {exc}")
                _save_failure(io, failures, index)
                update_info(login, info_file, ticked=False, last_result=f"failed: {exc}")
                _leave(io)
                continue
            result.claimed[index + 1] = claimed
            worked.append(index)
        if worked:
            _check(io)
            first = worked[0]
            io.log(f"rewards: logging account {first + 1} in to play")
            try:
                io.log_in(first)
            except (RuntimeError, ValueError) as exc:
                io.log(f"rewards: the last login failed: {exc}")
            else:
                save_playing(first)
                result.playing = first
    except Stopped:
        result.stopped = True
        io.log("rewards: stopped")
        try:
            _leave(io)
        except _ClientStuck as exc:
            io.log(f"rewards: {exc}")
    except _ClientStuck as exc:
        result.stopped = True
        io.log(f"rewards: stopped: {exc}")
    claimed = sum(result.claimed.values())
    io.log(
        f"rewards: done, {claimed} reward(s) claimed on {len(result.claimed)} account(s)"
        + (f", failed: {', '.join(map(str, result.failed))}" if result.failed else "")
    )
    return result


def _check(io: RewardIO) -> None:
    if io.stop():
        raise Stopped


def _wait(io: RewardIO, done: Callable[[], bool], seconds: float) -> bool:
    """Wait until *done*, at most *seconds* (a stop ends it at once)."""
    end = io.clock() + seconds
    while True:
        _check(io)
        io.front()  # a window over the client hides what is waited for
        if done():
            return True
        if io.clock() >= end:
            return False
        io.sleep(_STEP)


def _one(io: RewardIO, index: int, login: str, info_file: Path) -> int:
    """Claim account *index*'s rewards; the number claimed. Leaves Tibia closed."""
    _leave(io)  # a character still in game is logged out before Tibia closes
    io.log(f"rewards: account {index + 1}: logging in")
    try:
        io.log_in(index)
    except (RuntimeError, ValueError) as exc:
        raise _Failed(f"could not log in ({exc})") from exc
    _check(io)
    if not _wait(io, lambda: reward_calendar.calendar_at(io.grab()) is not None, CALENDAR_WAIT):
        raise _Failed("the reward calendar did not open")
    claimed = 0
    while True:
        _check(io)
        buttons = reward_calendar.claim_buttons(io.grab())
        if not buttons:
            break
        if claimed >= MAX_CLAIMS:
            raise _Failed("a Claim click does not take")
        _click(io, *buttons[0])
        _answer_replace(io)
        claimed += 1
        io.log(f"rewards: account {index + 1}: claimed a reward")
    frame = io.grab()
    progress = reward_calendar.progress(frame)
    close = reward_calendar.close_button(frame)
    if close is None:
        raise _Failed("the calendar's Close button was not found")
    _click(io, *close)
    if not _wait(io, lambda: reward_calendar.calendar_at(io.grab()) is None, ANSWER_WAIT):
        raise _Failed("the calendar did not close")
    stamina = io.read_stamina()
    changes: dict[str, object] = {
        "last_result": f"ok, {claimed} claimed",
        "seen_at": io.now(),
    }
    if claimed:
        changes["last_reward"] = io.today()
    if progress is not None:
        changes["reward_progress"] = progress
    if stamina is not None:
        changes["stamina_minutes"] = stamina
        changes["stamina_at"] = io.now()
    update_info(login, info_file, **changes)
    _leave(io)
    return claimed


def _answer_replace(io: RewardIO) -> None:
    """After a Claim: Yes when the client asks to replace a running bonus."""
    io.sleep(1.0)
    if reward_calendar.calendar_at(io.grab()) is not None:
        return  # no question: the calendar stayed
    spot: list[tuple[int, int]] = []

    def asked() -> bool:
        found = reward_calendar.yes_button(io.grab())
        if found is not None:
            spot.append(found)
        return found is not None

    if not _wait(io, asked, ANSWER_WAIT):
        raise _Failed("the calendar closed after Claim and no Yes was found")
    io.log("rewards: replacing the running bonus (Yes)")
    _click(io, *spot[0])
    if not _wait(io, lambda: reward_calendar.calendar_at(io.grab()) is not None, ANSWER_WAIT):
        raise _Failed("the calendar did not come back after Yes")


def _in_front(io: RewardIO) -> None:
    if not io.front():
        raise _Failed("Tibia is not in front, another window covers it")


def _click(io: RewardIO, x: int, y: int) -> None:
    _in_front(io)
    try:
        io.click(x, y)
    except RuntimeError as exc:
        raise _Failed(str(exc)) from exc


def _leave(io: RewardIO) -> None:
    """Log out when in game, then close Tibia and wait until it is gone."""
    try:
        if io.client_open() and io.in_game():
            _in_front(io)
            io.press("esc")
            io.press(io.logout_hotkey)
            if not _wait_plain(io, lambda: not io.in_game(), LOGOUT_WAIT):
                io.log("rewards: the logout did not show; closing Tibia anyway")
    except Exception as exc:  # noqa: BLE001 - a stop or a failure must still end here
        io.log(f"rewards: the logout failed: {exc!r}")
    _close_client(io)


def _close_client(io: RewardIO) -> None:
    if not io.client_open():
        return
    if not io.front():  # Alt+F4 would close whatever window is in front
        raise _ClientStuck("Tibia is not in front, so it was left open")
    io.press("alt+f4")
    if not _wait_plain(io, lambda: not io.client_open(), CLOSE_WAIT):
        raise _ClientStuck("Tibia did not close")


def _wait_plain(io: RewardIO, done: Callable[[], bool], seconds: float) -> bool:
    """:func:`_wait` that a stop does not cut short (leaving must finish)."""
    end = io.clock() + seconds
    while not done():
        if io.clock() >= end:
            return False
        io.sleep(_STEP)
    return True


def _save_failure(io: RewardIO, folder: Path, index: int) -> None:
    """Save the screen as it was when account *index* failed."""
    try:
        frame = io.grab()
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{io.now().astimezone():%Y-%m-%d_%H%M%S}_account-{index + 1}.png"
        cv2.imwrite(str(folder / name), cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
        io.log(f"rewards: screen saved as {folder / name}")
    except Exception as exc:  # noqa: BLE001 - the failure itself is what matters
        io.log(f"rewards: the screen could not be saved: {exc!r}")
