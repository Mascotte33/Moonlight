"""Account rotation: log the next account in when the stamina is low.

The accounts are lines ``login password`` of a text file the owner picks
(blank lines and ``#`` lines are ignored); the bot assumes the first line is
the account playing at the very first start; after that the account
playing is saved (:data:`PLAYING_FILE`) and the queue goes on from it,
the last account followed by the first again. When the last stamina read is under
:data:`~moonlight.perception.stamina.LOW_STAMINA_MINUTES` the cavebot's
refill flag is set once, so the next ``check`` waypoint goes to town; the
``script`` waypoint ``account_rotate`` at the depot reads the stamina again and, when
it is low, logs out, closes the Tibia client, starts it again and logs the
next account's first character in. Stamina not low (or unread), ``account_rotate``
does nothing. The next account's stamina is read right after its login: low too,
it is logged out again and the one after it gets its turn. With every account
low the bot stays logged out and stops.

The login and password are typed (letters, digits and ``@ . - _``: the
Arduino's keys on a US layout), both kept out of the log. An account that
does not log in within :data:`LOGIN_WAIT` s is logged and skipped; when
every account fails the bot alarms and stops.

# doc: docs/prs/stamina-switch.md#stamina-switch
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from datetime import time as day_time
from pathlib import Path
from typing import TYPE_CHECKING

from moonlight.accounts.stamina_clock import format_stamina
from moonlight.healing.healing import check_hotkey
from moonlight.perception.stamina import LOW_STAMINA_MINUTES
from moonlight.scripts.login_calendar import take_rewards
from moonlight.scripts.scripts import TYPEABLE
from moonlight.window import WINDOWS, focus_window

if TYPE_CHECKING:
    from moonlight.scripts.scripts import Bot

__all__ = [
    "Account",
    "Rotation",
    "RotationConfig",
    "german_now",
    "load_accounts",
    "save_may_run_long",
    "save_wait",
    "stamina_is_low",
]

log = logging.getLogger(__name__)

LOGOUT_WAIT = 10.0  # s for the game to go after the logout key; still there = stay
CLOSE_WAIT = 15.0  # s for the client window to go after alt+f4
#: The account playing (its line number, from 0), kept across restarts so the
#: queue goes on: the one logged out goes to the back (owner 2026-11-26).
PLAYING_FILE = Path("data") / "rotation_playing.json"


def load_playing(n: int) -> int:
    """The saved playing account's index among *n* (0 when none is saved)."""
    try:
        index = json.loads(PLAYING_FILE.read_text(encoding="utf-8"))["playing"]
    except (OSError, ValueError, KeyError, TypeError):
        return 0
    return index % n if isinstance(index, int) and n else 0


def save_playing(index: int) -> None:
    PLAYING_FILE.parent.mkdir(parents=True, exist_ok=True)
    PLAYING_FILE.write_text(json.dumps({"playing": index}), encoding="utf-8")


REFOCUS_CLICK_AFTER = 2  # window manager tries before a click is tried too
REFOCUS_EPISODE_SECONDS = 10.0  # a longer gap starts a new wait
REFOCUS_SECONDS = 2.0  # s between two focus tries while the switch waits unfocused
START_WAIT = 90.0  # s for the client window to show after starting the program
LOGIN_SCREEN_WAIT = 5.0  # s for the login screen to be ready after the window shows
LIST_CLOSE_WAIT = 1.0  # s for Esc to close the character list
STAMINA_WAIT = 10.0  # s for the new character's stamina to read (the Skills window draws)
LOGIN_WAIT = 30.0  # s for the game to show after Enter on the character
GONE_FOR = 2.0  # s the game must stay gone: one bad frame is not a logout
LIST_TOP = 20  # ponytail: "up" presses to reach the list top (= the first character)
#: The official client install: the Windows launcher, or the Linux one in ~/Tibia.
DEFAULT_CLIENT_EXE = WINDOWS.client_exe


@dataclass(frozen=True)
class Account:
    login: str
    password: str


@dataclass(frozen=True)
class RotationConfig:
    #: Text file, one ``login password`` per line; None = rotation is off.
    accounts_file: Path | None = None
    client_exe: Path = DEFAULT_CLIENT_EXE
    logout_hotkey: str = "ctrl+l"

    def validate(self) -> RotationConfig:
        check_hotkey(self.logout_hotkey, "rotation.logout_hotkey")
        return self


def stamina_is_low(minutes: int | None) -> bool:
    """Under 39:30; an unread stamina (None) is never low."""
    return minutes is not None and minutes < LOW_STAMINA_MINUTES


def load_accounts(path: Path, at_least: int = 2) -> tuple[Account, ...]:
    """The accounts in *path*; the password is never put into an error.

    Raises:
        ValueError: For a missing file, a bad line, a login or password that
            :meth:`Bot.type` can't type, or fewer than 2 accounts.
    """
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ValueError(f"rotation accounts file {path}: {exc.strerror or exc}") from exc
    accounts = []
    for number, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        words = line.split()
        if len(words) != 2:
            raise ValueError(f"rotation accounts file line {number}: expected 'login password'")
        for name, word in zip(("login", "password"), words, strict=True):
            if not word or not re.fullmatch(TYPEABLE, word):
                raise ValueError(
                    f"rotation accounts file line {number}: "
                    f"{name} must be letters, digits and symbols (no spaces)"
                )
        accounts.append(Account(*words))
    if len(accounts) < at_least:
        raise ValueError(f"the accounts file needs at least {at_least} account(s)")
    return tuple(accounts)


#: Tibia's daily server save is at 10:00 German time (CET/CEST): no login
#: tries from SAVE_FROM to SAVE_UNTIL (the servers are down; owner 2026-12-19).
SAVE_FROM = day_time(9, 58)
SAVE_UNTIL = day_time(10, 15)
#: A login that fails before this is the save running long: tried again.
SAVE_RETRY_UNTIL = day_time(10, 45)
SAVE_RETRY_WAIT = 60.0  # s between two logins while the save runs long
#: s the game must stay unread in the save hours before the bot logs back in.
KICK_SECONDS = 20.0
#: s the focused client gets to show the game before the relogin types.
RELOGIN_LOOK_WAIT = 2.0


def _last_sunday(year: int, month: int) -> datetime:
    """01:00 UTC on the last Sunday of *month*: when the EU clocks change."""
    day = datetime(year, month + 1, 1, 1, tzinfo=UTC) - timedelta(days=1)
    return day - timedelta(days=(day.weekday() + 1) % 7)


def german_now(utc: datetime | None = None) -> datetime:
    """German wall time (CET, CEST in summer), without a time zone database."""
    utc = utc or datetime.now(UTC)
    summer = _last_sunday(utc.year, 3) <= utc < _last_sunday(utc.year, 10)
    return (utc + timedelta(hours=2 if summer else 1)).replace(tzinfo=None)


def save_wait(now: datetime) -> float:
    """Seconds until the server save is over; 0 outside it (*now*: German time)."""
    if not SAVE_FROM <= now.time() < SAVE_UNTIL:
        return 0.0
    return (datetime.combine(now.date(), SAVE_UNTIL) - now).total_seconds()


def save_may_run_long(now: datetime) -> bool:
    """A failed login at *now* (German time) may be the server save still running."""
    return SAVE_FROM <= now.time() < SAVE_RETRY_UNTIL


class Rotation:
    """Which account plays and the switch to the next one (which restarts Tibia)."""

    def __init__(
        self,
        config: RotationConfig,
        clock: Callable[[], float] = time.monotonic,
        *,
        window_title: str = "Tibia",
        start_client: Callable[[Path], object] | None = None,
        window_open: Callable[[], bool] | None = None,
        focus_client: Callable[[], bool] | None = None,
        restart_client: bool | None = None,
        client_in_front: Callable[[], bool] | None = None,
        wall: Callable[[], datetime] | None = None,
        title_in_game: Callable[[], bool | None] | None = None,
    ) -> None:
        if config.accounts_file is None:
            raise ValueError("rotation needs an accounts file")
        self.config = config
        self.accounts = load_accounts(config.accounts_file)
        self._clock = clock
        self._wall = wall or (lambda: german_now())  # looked up per call (tests pin it)
        self._title_in_game = title_in_game or (lambda: WINDOWS.in_game(window_title))
        self._unread_since: float | None = None
        self._start_client = start_client or (lambda exe: subprocess.Popen([str(exe)]))
        self._window_open = window_open or (lambda: WINDOWS.find(window_title) is not None)
        self._focus_client = focus_client or (lambda: focus_window(window_title))
        #: The client window is in front. The loop's own focus check also fails
        #: when the layout does not fit, which it never does on the login and
        #: character screens: the switch clicked a focused client for minutes
        #: and never logged in (owner 2026-11-29).
        self.client_in_front = client_in_front or (
            lambda: WINDOWS.focused(window_title, lambda: WINDOWS.find(window_title))
        )
        #: Close and restart the client between accounts (Windows); on Linux
        #: the next account logs in on the login screen the logout leaves.
        self._restart_client = (
            restart_client if restart_client is not None else WINDOWS.restarts_client
        )
        self.index = load_playing(len(self.accounts))
        self._refocused_at = float("-inf")
        self._refocus_tries = 0
        self._asked = False
        #: The last stamina read is the account before's: read it again before
        #: asking for the depot (the next character went to the depot on the
        #: old one's 2366 min, owner 2026-11-29).
        self.stamina_stale = False
        #: No client window while the switch restarts Tibia: the loop steps the
        #: script without the focus gate then (nothing is typed meanwhile).
        self.client_closed = False
        #: No account logged in or the client would not restart: the loop alarms and stops.
        self.failed = False
        #: With :attr:`failed`: every account is low on stamina, do not log in again.
        self.all_low = False
        # doc: docs/prs/accounts-list.md#waiting-list
        #: A full world's queue box shows: the login waits, it has not failed.
        self.waiting_list: Callable[[], bool] = lambda: False
        # doc: docs/prs/accounts-list.md#character-list
        #: Called with the login while its character list shows (read and save it).
        self.on_character_list: Callable[[str], None] | None = None
        #: Called with the login and the number of rewards its calendar gave.
        self.on_rewards: Callable[[str, int], None] | None = None
        #: The last switch logged another character in (it may stand in any town):
        #: the route starts over at point 0. The script runner reads and clears it.
        self.switched = False

    # doc: docs/prs/accounts-list.md#reorder
    def reload_accounts(self) -> None:
        """Read the accounts file again: the Rotation tab may have reordered it
        (the playing index moved with its account). A bad file keeps the old list."""
        assert self.config.accounts_file is not None
        try:
            accounts = load_accounts(self.config.accounts_file)
        except ValueError as exc:
            log.warning("rotation: %s; keeping the accounts read before", exc)
            return
        self.accounts, self.index = accounts, load_playing(len(accounts))

    def refill_due(self, last_stamina_minutes: int | None) -> bool:
        """True once per account when the last stamina read is low: send the character to town."""
        if self._asked or not stamina_is_low(last_stamina_minutes):
            return False
        self._asked = True
        log.info("rotation: stamina %s min is low, going to the depot", last_stamina_minutes)
        return True

    def run(self, bot: Bot) -> Generator[object, None, None]:
        """The ``account_rotate`` script: log out, restart Tibia, log the next in."""
        stamina = bot.stamina()
        if not stamina_is_low(stamina):
            return
        if stamina is not None:
            bot.record_stamina(stamina)  # the offline regeneration counts from here
        self.reload_accounts()
        if not (yield from self._log_out(bot)):
            return
        wait = save_wait(self._wall())
        if wait:
            log.info("rotation: server save, waiting %.0f min", wait / 60)
            yield wait
        n = len(self.accounts)
        first, low = self.index, 0
        step = 1
        while step <= n:
            nxt = (first + step) % n
            if step == n and low == n - 1:
                self.all_low = True
                self._fail("every account is low on stamina, staying logged out")
                return
            yield from self._login(bot, self.accounts[nxt])
            if (yield from self._wait(bot, in_game=True, limit=LOGIN_WAIT)):
                # doc: docs/prs/profiles.md#level-pick
                # cavebot_rotate (next in the route) picks the profile by level.
                self._logged_in(nxt)
                yield from self._calendar(bot)
                # Back on the first one, as the others did not log in: it plays on.
                if step < n and (yield from self._low_after_login(bot)):
                    low += 1
                    step += 1
                    if (yield from self._log_out(bot)):
                        continue
                    if self.failed:
                        return
                self.switched = True
                return
            yield bot.press("esc")  # close the error message
            if save_may_run_long(self._wall()):  # the save runs long: same account again
                log.warning("rotation: server save still running, trying again")
                yield SAVE_RETRY_WAIT
                continue
            log.warning("rotation: account %d did not log in, skipped", nxt + 1)
            yield 1
            step += 1
        self._fail("no account logged in")

    def _log_out(self, bot: Bot) -> Generator[object, None, bool]:
        """Log out to the login screen; False when still in game (or :attr:`failed`)."""
        yield bot.press(self.config.logout_hotkey)
        if not (yield from self._wait(bot, in_game=False, limit=LOGOUT_WAIT)):
            log.warning("rotation: still in game after logout, staying on this account")
            self._logged_in(self.index)
            return False
        if self._restart_client:
            yield from self._restart(bot)
            return not self.failed
        # Linux: the logout leaves the client on its login screen and Alt+F4
        # does not close it (2026-11-26: the switch waited on it forever).
        self._focus_client()
        yield LOGIN_SCREEN_WAIT
        return True

    def _calendar(self, bot: Bot) -> Generator[object, None, None]:
        """Take the reward of the calendar a login opens, and close it: it covers the game."""
        if not bot.sees_screen:
            return
        claimed = yield from take_rewards(bot.grab, bot.click, bot.press, clock=self._clock)
        if claimed and self.on_rewards is not None:
            self.on_rewards(self.accounts[self.index].login, claimed)

    def _low_after_login(self, bot: Bot) -> Generator[object, None, bool]:
        """The character just logged in has too little stamina to hunt (unread: it plays)."""
        end = self._clock() + STAMINA_WAIT
        while (stamina := bot.stamina()) is None and self._clock() < end:
            yield 0.5
        if stamina is None:
            log.warning("rotation: stamina not read after the login, playing on")
            return False
        bot.record_stamina(stamina)
        low = stamina_is_low(stamina)
        log.info(
            "rotation: account %d has %s stamina: %s",
            self.index + 1, format_stamina(stamina), "too low, next account" if low else "hunting",
        )  # fmt: skip
        return low

    # doc: docs/prs/stamina-switch.md#server-save
    def kicked_by_save(self, screen_ok: bool) -> bool:
        """The server save logged the character out: the game unread for
        :data:`KICK_SECONDS` in the save hours, and the client's title says
        logged out, or cannot tell while the client is in front. A window over
        the client is no kick: on Windows the title never tells, and a covered
        game must not get the login typed into it."""
        title = self._title_in_game() if not screen_ok else True
        if (
            screen_ok
            or not save_may_run_long(self._wall())
            or title is True
            or (title is None and not self.client_in_front())
        ):
            self._unread_since = None
            return False
        now = self._clock()
        if self._unread_since is None:
            self._unread_since = now
        return now - self._unread_since >= KICK_SECONDS

    def relogin(self, bot: Bot) -> Generator[object, None, None]:
        """The ``relogin`` script: log the playing account back in after the server
        save (waits for it to end; retried while it runs long)."""
        self._unread_since = None
        self.reload_accounts()
        log.warning(
            "rotation: logged out by the server save, account %d logs in again", self.index + 1
        )
        wait = save_wait(self._wall())
        if wait:
            log.info("rotation: server save, waiting %.0f min", wait / 60)
            yield wait
        self._focus_client()
        yield RELOGIN_LOOK_WAIT  # the focused client draws
        if bot.in_game:  # it was only hidden: typing would go into the game
            log.info("rotation: the game shows, no login after the server save")
            return
        while True:
            yield from self._login(bot, self.accounts[self.index])
            if (yield from self._wait(bot, in_game=True, limit=LOGIN_WAIT)):
                log.info("rotation: back in game after the server save")
                yield from self._calendar(bot)
                return
            yield bot.press("esc")  # close the error message
            if not save_may_run_long(self._wall()):
                self._fail("the login after the server save failed")
                return
            log.warning("rotation: server save still running, trying again")
            yield SAVE_RETRY_WAIT

    def refocus(self, click: Callable[[], object] | None = None) -> None:
        """Focus the client, at most every :data:`REFOCUS_SECONDS` (the loop calls it
        while the switch waits unfocused: the Linux client's login window takes
        no focus after the logout, 2026-11-27).

        Every other try after :data:`REFOCUS_CLICK_AFTER` uses *click* (a mouse
        click on the client): Cinnamon ignored the focus requests after a
        real logout and the switch hung for minutes (2026-11-27, 2026-11-28)."""
        now = self._clock()
        if now - self._refocused_at >= REFOCUS_SECONDS and self._window_open():
            if now - self._refocused_at > REFOCUS_EPISODE_SECONDS:
                self._refocus_tries = 0  # a new wait: the window manager first
            self._refocused_at = now
            self._refocus_tries += 1
            tries = self._refocus_tries
            if click is not None and tries > REFOCUS_CLICK_AFTER and tries % 2 == 1:
                log.info("rotation: focusing the client with a click")
                click()
                return
            log.info("rotation: focusing the client")
            self._focus_client()

    def _restart(self, bot: Bot) -> Generator[object, None, None]:
        """Windows: close the client and start it again (sets :attr:`failed` when it won't)."""
        yield bot.press("alt+f4")
        self.client_closed = True
        if not (yield from self._wait_for_window(present=False, limit=CLOSE_WAIT)):
            self._fail("the client did not close after alt+f4")
            return
        self._start_client(self.config.client_exe)
        if not (yield from self._wait_for_window(present=True, limit=START_WAIT)):
            self._fail("the client window did not show after starting it")
            return
        self._focus_client()
        self.client_closed = False
        yield LOGIN_SCREEN_WAIT

    def _fail(self, reason: str) -> None:
        log.error("rotation: %s", reason)
        self.client_closed = False
        self.failed = True

    def _logged_in(self, index: int) -> None:
        self.index, self._asked = index, False
        self.stamina_stale = True
        save_playing(index)
        log.info("rotation: account %d playing", index + 1)

    def _login(self, bot: Bot, acc: Account) -> Generator[object, None, None]:
        # A logout can leave the character list open; Esc goes back to the
        # login screen and does nothing there (measured live 2026-11-29).
        yield bot.press("esc")
        yield LIST_CLOSE_WAIT
        yield [*bot.press("ctrl+a"), *bot.type(acc.login, secret=True), *bot.press("tab")]
        yield [*bot.press("ctrl+a"), *bot.type(acc.password, secret=True), *bot.press("enter")]
        yield 3  # the character list opens
        if self.on_character_list is not None:
            self.on_character_list(acc.login)
        yield [c for k in ["up"] * LIST_TOP + ["enter"] for c in bot.press(k)]  # the first one

    def _wait_for_window(self, *, present: bool, limit: float) -> Generator[object, None, bool]:
        """Wait until the client window shows (or is gone); False after *limit*."""
        end = self._clock() + limit
        while self._clock() < end:
            if self._window_open() == present:
                return True
            yield 0.5
        return False

    def _wait(self, bot: Bot, *, in_game: bool, limit: float) -> Generator[object, None, bool]:
        """Wait until the game shows (or is gone for :data:`GONE_FOR` s); False after *limit*."""
        end = self._clock() + limit
        since: float | None = None
        queued = False
        while self._clock() < end:
            if bot.in_game == in_game:
                if in_game:
                    return True
                since = self._clock() if since is None else since
                if self._clock() - since >= GONE_FOR:
                    return True
            else:
                since = None
                if in_game and self.waiting_list():
                    # doc: docs/prs/accounts-list.md#waiting-list
                    if not queued:
                        log.info("rotation: the world is full, waiting in its queue")
                        queued = True
                    end = self._clock() + limit  # a queue is no failure: wait it out
            yield 0.2
        return False


# doc: docs/prs/stamina-switch.md#login-on-start
def login_on_start(
    config: RotationConfig,
    *,
    window_open: Callable[[], bool],
    start_client: Callable[[Path], object],
    focus_client: Callable[[], bool],
    in_game: Callable[[], bool],
    press: Callable[[str], None],
    quiet: Callable[[bool], None],
    log_info: Callable[[str], None],
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    account: int | None = None,
    wall: Callable[[], datetime] | None = None,
    waiting_list: Callable[[], bool] = lambda: False,
    on_character_list: Callable[[str], None] | None = None,
    front: Callable[[], bool] = lambda: True,
) -> None:
    """Before Start calibrates: open Tibia and log the playing account in.

    Does nothing while the game already shows. Without a client window it
    starts ``client_exe``; on the login screen it types the first account's
    login and password (the command log muted; the account the rotation
    left playing, the first at the very start) and enters its first
    character, then waits for the game. *account* (a line index from 0)
    picks the account instead (``tools/login.py``). During the server save
    it waits until :data:`SAVE_UNTIL` first, and a login that fails before
    :data:`SAVE_RETRY_UNTIL` is tried again every :data:`SAVE_RETRY_WAIT` s.
    While *waiting_list* (a full world's queue) shows, the login waits and
    has not failed; *on_character_list* gets the login while its character
    list shows. *front* tells whether the client is in front: no key goes
    out while another window covers it (a password typed there would land
    in that window), and a covered queue box is waited on, not a failure.

    Raises:
        RuntimeError: When the client does not start or the game does not show.
        ValueError: For a bad accounts file or an *account* it does not hold.
    """
    from moonlight.core.random_delay import typing_gap
    from moonlight.scripts.scripts import type_keys

    if window_open() and in_game():
        return
    if config.accounts_file is None:
        return
    accounts = load_accounts(config.accounts_file, at_least=1)
    if account is not None and not 0 <= account < len(accounts):
        raise ValueError(
            f"login: the accounts file has {len(accounts)} account(s), not {account + 1}"
        )
    playing = load_playing(len(accounts)) if account is None else account
    chosen = accounts[playing]
    wall = wall or german_now
    wait = save_wait(wall())
    if wait:
        log_info(f"login: server save, waiting {wait / 60:.0f} min")
        sleep(wait)
    if not window_open():
        log_info("login: starting Tibia")
        start_client(config.client_exe)
        end = clock() + START_WAIT
        while not window_open():
            if clock() > end:
                raise RuntimeError("login: the Tibia window did not show")
            sleep(0.5)
        sleep(LOGIN_SCREEN_WAIT)
    focus_client()
    sleep(1.0)
    if in_game():
        return
    log_info(f"login: logging account {playing + 1} in")

    def keys(combos: list[str]) -> None:
        if not front():
            focus_client()
            sleep(1.0)
            if not front():
                raise RuntimeError("login: Tibia is not in front, another window covers it")
        for combo in combos:
            press(combo)
            sleep(typing_gap())

    while True:
        keys(["esc"])  # the character list a logout left open -> the login screen
        sleep(LIST_CLOSE_WAIT)
        quiet(True)
        try:
            keys(["ctrl+a", *type_keys(chosen.login), "tab"])
            keys(["ctrl+a", *type_keys(chosen.password), "enter"])
        finally:
            quiet(False)
        sleep(3.0)  # the character list opens
        if on_character_list is not None:
            on_character_list(chosen.login)
        keys(["up"] * LIST_TOP + ["enter"])  # the first character
        end = clock() + LOGIN_WAIT
        queued = False
        while not in_game() and clock() <= end:
            if not front():  # covered: the queue box cannot be seen, refocus
                if focus_client():
                    end = clock() + LOGIN_WAIT
            elif waiting_list():  # doc: docs/prs/accounts-list.md#waiting-list
                if not queued:
                    log_info("login: the world is full, waiting in its queue")
                    queued = True
                end = clock() + LOGIN_WAIT  # a queue is no failure: wait it out
            sleep(0.5)
        if in_game():
            break
        if not save_may_run_long(wall()):
            raise RuntimeError("login: the game did not show after logging in")
        log_info(f"login: server save still running, trying again in {SAVE_RETRY_WAIT:.0f} s")
        keys(["esc"])  # close the error message
        sleep(SAVE_RETRY_WAIT)
    log_info("login: in game")
    sleep(2.0)  # the side panel draws
