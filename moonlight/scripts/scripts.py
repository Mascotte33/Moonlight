"""User scripts: one ``.py`` file each in ``scripts/``, run at walk priority.

A script file defines ``run(bot)``, a generator. Each ``yield`` hands the
tick back to the loop::

    def run(bot):
        if bot.hp < 50:
            yield bot.press("f3")
        yield 2                     # wait 2 seconds
        spot = bot.find("rope")     # an item by name, or a picture in scripts/; None when not seen
        if spot:
            yield bot.click(*spot)
        yield bot.say("hi")
        yield bot.goto("town")      # jump the route to label town
        yield bot.only_monsters_within_range(None)  # flip Targeting's range box
        bot.run_again_in(1800)      # ticked: next start 30 min after this run ends

``bot.press`` / ``say`` / ``click`` / ``goto`` return the wire commands to
send; the runner sends one per tick, so the rate limit never drops them. A
yielded number waits that many seconds. ``bot.hp``, ``bot.mana`` and
``bot.cap`` (used capacity %, 0 when unknown) and ``bot.position`` (x, y, z)
read the current tick;
``bot.count("mana")`` the action-bar potion total, ``bot.free_cap`` the
"Cap:" number in oz (None when unread); ``bot.drop_items()`` starts a drop
round of the Cavebot tab's drop items.

The loop runs a script only in MOVE and IDLE, after healing: it pauses
walking (the route holds) and pauses itself during a fight or looting.
Scripts start from a ``script`` waypoint or ticked on the Scripts tab
(``ScriptsConfig``): a ticked one runs again its pause after it ended.
Each start reads the file again, so edits apply without a restart. A
script that does not start or fails stops, is unticked (``failed``) and
the bot goes on.

Scripts are trusted local code (no sandbox).
"""

# doc: docs/prs/scripts.md#script-api

from __future__ import annotations

import ast
import functools
import importlib.util
import logging
import re
import time
import traceback
from collections.abc import Callable, Generator, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from moonlight.core.random_delay import random_delay, typing_gap
from moonlight.core.state import WorldState
from moonlight.hardware.input import ClickSide, InputBackend

if TYPE_CHECKING:
    from moonlight.cavebot.cavebot import Cavebot
    from moonlight.core.config import LiveConfig
    from moonlight.core.death_recovery import DeathRecovery
    from moonlight.core.hand import Hand, Send
    from moonlight.core.loop import DecisionModules
    from moonlight.hardware.clicker import ClickController
    from moonlight.looting.drop_items import DropItems
    from moonlight.scripts.rotation import Rotation
    from moonlight.targeting.targeting import TargetingDecision

__all__ = [
    "BUILT_IN_SCRIPTS",
    "DEFAULT_PAUSE_MS",
    "DEFAULT_SCRIPTS_DIR",
    "MIN_PAUSE_MS",
    "Bot",
    "ScriptReaders",
    "ScriptRunner",
    "ScriptsConfig",
    "parse_timers",
    "script_error",
]

log = logging.getLogger(__name__)

#: Scripts the bot has built in: they run with no file in the scripts folder.
BUILT_IN_SCRIPTS = frozenset({"account_rotate", "cavebot_rotate"})

DEFAULT_SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"

#: How close a picture must match (cv2 normalized correlation).
_FIND_THRESHOLD = 0.9

#: A ticked script's pause after it ended, in ms, when none is set.
DEFAULT_PAUSE_MS = 1000
#: The bot reads the screen every 50 ms: a shorter pause does nothing more.
MIN_PAUSE_MS = 50
#: Seconds a Test now waits for the client to be in front and read.
TEST_WAIT = 5.0
#: A script that has sent nothing this long (s) only waits: a depot break. Shorter
#: waits stand between two of its commands, a hotkey and the click it aims.
IDLE_SECONDS = 3.0

Command = Callable[[], object]


# doc: docs/prs/scripts-page.md#ticked-scripts
#: The profile the character last died on; the script ``blessings_done`` goes back to it.
DIED_ON_FILE = "data/died_on.txt"


@dataclass(frozen=True)
class ScriptsConfig:
    #: Scripts that run on their own, top of the list first.
    ticked: tuple[str, ...] = ()
    #: Script name -> its pause in ms after it ended (none: ``DEFAULT_PAUSE_MS``).
    pause_ms: dict[str, int] = field(default_factory=dict)

    def validate(self) -> None:
        for name in (*self.ticked, *self.pause_ms):
            if not re.fullmatch(r"\w+", name):
                raise ValueError(f"script name {name!r} is letters, digits and _")
        for name, ms in self.pause_ms.items():
            if ms < MIN_PAUSE_MS:
                raise ValueError(f"script {name}: pause {ms} ms is under {MIN_PAUSE_MS} ms")

    def timers(self) -> list[tuple[str, float]]:
        """The ticked scripts with their pause in seconds, in order."""
        return [(n, self.pause_ms.get(n, DEFAULT_PAUSE_MS) / 1000) for n in self.ticked]


def script_error(source: str) -> str | None:
    """Why *source* cannot run as a script (``line 3: invalid syntax``), or None."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return f"line {exc.lineno}: {exc.msg}"
    if not any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body):
        return "no def run(bot)"
    return None


def parse_timers(text: str) -> list[tuple[str, float]]:
    """``"eat 60, rope 5"`` -> ``[("eat", 60.0), ("rope", 5.0)]`` (the old timer box).

    Raises:
        ValueError: For an entry that is not a name and a number of seconds > 0.
    """
    timers = []
    for item in filter(None, (part.strip() for part in text.split(","))):
        m = re.fullmatch(r"(\w+)\s+(\d+(?:\.\d+)?)", item)
        if m is None or float(m[2]) <= 0:
            raise ValueError(f"timed script {item!r} is not 'name seconds'")
        timers.append((m[1], float(m[2])))
    return timers


#: Game-grid (column, row) step to the tile next to the player per screen side.
_SCREEN_STEPS = {
    "up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0),
    "up_left": (-1, -1), "up_right": (1, -1), "down_left": (-1, 1), "down_right": (1, 1),
}  # fmt: skip


class Bot:
    """What a script sees: readings of this tick and commands to yield."""

    def __init__(self, runner: ScriptRunner) -> None:
        self._runner = runner

    @property
    def _snap(self) -> WorldState:
        return self._runner.snap

    @property
    def hp(self) -> float:
        return self._snap.hp_percent

    @property
    def mana(self) -> float:
        return self._snap.mp_percent

    @property
    def cap(self) -> float:
        cap = self._snap.capacity
        return cap.percent if cap.max_weight > 0 else 0.0

    @property
    def position(self) -> tuple[int, int, int]:
        """(x, y, z) of the character; (0, 0, 0) while it is not known."""
        pos = self._snap.position
        return pos.x, pos.y, pos.z

    @property
    def free_cap(self) -> int | None:
        """Free capacity in oz (the "Cap:" number), None when it does not read."""
        read = self._runner.free_cap
        return None if read is None else read()

    def drop_items(self) -> list[Command]:
        """Start throwing away the Cavebot tab's drop items now (once no monster is listed)."""
        return [self._runner.start_drop_round]

    def ring(self, on: bool) -> list[Command]:
        """Turn Extras' ring on or off; off also presses the ring hotkey (takes the ring off)."""
        return [functools.partial(self._runner.set_ring, on)]

    @property
    def in_game(self) -> bool:
        """The game screen reads (False on the login screen)."""
        return self._snap.screen_ok and self._snap.hp_percent > 0

    def type(self, text: str, *, secret: bool = False) -> list[Command]:
        """Type *text* (an email or a name, no Enter); *secret* keeps it out of the command log."""
        keys = type_keys(text)
        press = _secret_press if secret else _press
        return [functools.partial(press, self._runner, k) for k in keys]

    def press(self, key: str) -> list[Command]:
        return [functools.partial(self._runner.input.press_combo, key)]

    def say(self, text: str) -> list[Command]:
        from moonlight.cavebot.cavebot import say_keys
        from moonlight.cavebot.route import label_error

        if bad := label_error("say", text):
            raise ValueError(bad)
        return [functools.partial(_press, self._runner, k) for k in say_keys(text)]

    def click(self, x: int, y: int, right: bool = False) -> list[Command]:
        """Click client-window pixel *x*, *y* (what the Route cursor readout shows)."""
        clicker = self._runner.clicker
        if clicker is None or not clicker.absolute:
            raise RuntimeError("bot.click needs the absolute clicker")
        point = clicker.to_wire((x, y))
        side = ClickSide.RIGHT if right else ClickSide.LEFT
        send = self._runner.input
        return [functools.partial(send.mouse_to, *point), functools.partial(send.click, side)]

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> list[Command]:
        """Drag from client-window pixel *start* to *end* with the left button."""
        clicker = self._runner.clicker
        if clicker is None or not clicker.absolute:
            raise RuntimeError("bot.drag needs the absolute clicker")
        send = self._runner.input
        return [
            functools.partial(send.mouse_to, *clicker.to_wire(start)),
            functools.partial(send.mouse_down, ClickSide.LEFT),
            functools.partial(send.mouse_to, *clicker.to_wire(end)),
            functools.partial(send.mouse_up, ClickSide.LEFT),
        ]

    def locker(self) -> tuple[int, int] | None:
        """Client-window pixel of the depot locker he stands at; None anywhere else."""
        cavebot = self._runner.cavebot
        return None if cavebot is None else cavebot.locker_pixel()

    def pick_potions(self) -> list[str]:
        """Change to the potions of his level; the item names of the kind he left behind."""
        modules = self._runner.modules
        tier = None if modules is None else modules().potion_tier
        return [] if tier is None else tier.pick_in_depot()

    def find_in_backpacks(self, item: str) -> list[tuple[int, int]]:
        """Client-window pixels of every slot in the side panels that holds *item*,
        never a worn one; none when the inventory panel is not on screen."""
        from moonlight.looting.drop_items import find_items, one_look
        from moonlight.looting.item_catalogue import item_pictures
        from moonlight.perception import gear

        grid = self._runner.game_grid
        if grid is None:
            raise RuntimeError("bot.find_in_backpacks needs the game_grid region")
        frame, right = gear.hide_worn(self.grab()), grid[0] + grid[2]
        if frame is None:
            log.warning("script: the inventory panel is not on screen, no item looked for")
            return []
        sides = [(right, np.ascontiguousarray(frame[:, right:]))]
        if grid[0] > 0:
            sides.append((0, np.ascontiguousarray(frame[:, : grid[0]])))
        with one_look():
            return [
                (x + x0, y)
                for path in item_pictures(item)
                for x0, side in sides
                for x, y in find_items(side, path)
            ]

    @property
    def sees_screen(self) -> bool:
        """The bot can capture the client and click in it (:meth:`grab`, :meth:`click`)."""
        clicker = self._runner.clicker
        return self._runner.grab is not None and clicker is not None and clicker.absolute

    def grab(self) -> np.ndarray:
        """The client window now, RGB."""
        if self._runner.grab is None:
            raise RuntimeError("bot.grab needs a screen capture")
        return np.ascontiguousarray(self._runner.grab())

    # doc: docs/prs/near-targeting.md#door-scripts
    def use_tile_next_to_player(self, direction: str, right: bool = True) -> list[Command]:
        """Right-click (use) the tile next to the player: "up", "down", "left", "right"
        or a corner ("up_left", "down_right", ...).
        ``right=False`` left-clicks it: the target of a "use with crosshair" hotkey."""
        from moonlight.perception.corpses import slot_ring
        from moonlight.perception.creatures import PLAYER_SLOT

        if direction not in _SCREEN_STEPS:
            raise ValueError(f"direction {direction!r} is not one of {', '.join(_SCREEN_STEPS)}")
        grid = self._runner.game_grid
        if grid is None:
            raise RuntimeError("bot.use_tile_next_to_player needs the game_grid region")
        (dx, dy), (column, row) = _SCREEN_STEPS[direction], PLAYER_SLOT
        x, y = slot_ring(grid, (column + dx, row + dy)).point
        return self.click(x, y, right=right)

    def goto(self, label: str) -> list[Command]:
        return [functools.partial(self._runner.goto, label)]

    # doc: docs/prs/city-travel.md#depot-floor
    # doc: docs/prs/death-recovery.md#death-recovery
    def back_to_hunt(self) -> bool:
        """The blessing route after a death is done: run the route the character
        died on again (from point 0). False when no death sent it here."""
        recovery = self._runner.death_recovery
        return recovery is not None and recovery.back_to_hunt()

    def notice(self, text: str) -> None:
        """Alert the owner once; the bot goes on."""
        cavebot = self._runner.cavebot
        if cavebot is not None:
            cavebot.notice = text

    @property
    def memory(self) -> dict[str, int]:
        """Small numbers a script keeps from one run to the next, until the bot restarts."""
        return self._runner.memory

    def back_to_died_profile(self) -> str | None:
        """Run the whole profile the character last died on again; its name, or None
        when no death is noted. The note is used up."""
        return self._runner.back_to_died_profile()

    def has_label(self, label: str) -> bool:
        """True when the running route has ``label`` *label* (a script can pick a block)."""
        cavebot = self._runner.cavebot
        return cavebot is not None and any(
            wp.action == "label" and wp.label == label for wp in cavebot.route.waypoints
        )

    # doc: docs/prs/near-targeting.md#range-script
    def only_monsters_within_range(self, on: bool | None) -> list[Command]:
        """Turn Targeting's "Ignore monsters more than N tiles away" on, off, or (None) flip it."""
        return [functools.partial(self._runner.set_only_monsters_within_range, on)]

    # doc: docs/prs/near-targeting.md#targeting-script
    def targeting(self, on: bool) -> list[Command]:
        """Turn targeting on or off until a script turns it back (or the bot restarts)."""
        return [functools.partial(self._runner.set_targeting, on)]

    # doc: docs/prs/break-scripts.md#run-again-in
    def run_again_in(self, seconds: float) -> None:
        """A ticked script: start again *seconds* after this run ends, not after its pause."""
        if seconds <= 0:
            raise ValueError("run_again_in takes seconds > 0")
        self._runner.run_again_in_seconds = seconds

    def record_stamina(self, minutes: int) -> None:
        """Save *minutes* as the playing account's stamina now (before a logout)."""
        record = self._runner.record_stamina
        if record is not None:
            record(minutes)

    def count(self, potion: str) -> int | None:
        """The action-bar total of ``"health"`` or ``"mana"`` potions; None when unknown."""
        if potion not in ("health", "mana"):
            raise ValueError("count reads 'health' or 'mana'")
        counts = self._runner.potion_counts
        if counts is None:
            raise RuntimeError("bot.count needs a screen capture")
        return counts()[potion]

    # doc: docs/prs/client-hotkeys.md#stamina
    def stamina(self) -> int | None:
        """Stamina in minutes from the open Skills window (39:30 is 2370); None when unread."""
        reader = self._runner.stamina
        if reader is None:
            raise RuntimeError("bot.stamina needs a screen capture")
        return reader()

    # doc: docs/prs/cavebot-rotate.md#level-read
    def level(self) -> int | None:
        """The character level from the open Skills window; None when unread."""
        reader = self._runner.level
        if reader is None:
            raise RuntimeError("bot.level needs a screen capture")
        return reader()

    # doc: docs/prs/scripts.md#find-picture
    def find(self, image: str) -> tuple[int, int] | None:
        """Centre of *image* on screen, or None: an item name ("rope", any of its
        looks, from the client's own pictures) or a picture file in ``scripts/``."""
        import cv2

        from moonlight.looting.drop_items import find_item
        from moonlight.looting.item_catalogue import item_pictures

        grab = self._runner.grab
        if grab is None:
            raise RuntimeError("bot.find needs a screen capture")
        path = self._runner.scripts_dir / image
        if not path.exists():
            looks = item_pictures(image)
            if not looks:
                raise FileNotFoundError(f"no item named {image!r} and no file {path}")
            rgb = np.ascontiguousarray(grab())
            return next((spot for look in looks if (spot := find_item(rgb, look))), None)
        needle = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if needle is None:
            raise FileNotFoundError(path)
        frame = cv2.cvtColor(np.ascontiguousarray(grab()), cv2.COLOR_RGB2BGR)
        scores = cv2.matchTemplate(frame, needle, cv2.TM_CCOEFF_NORMED)
        _, best, _, (x, y) = cv2.minMaxLoc(scores)
        if best < _FIND_THRESHOLD:
            return None
        h, w = needle.shape[:2]
        return (x + w // 2, y + h // 2)


# doc: docs/prs/human-timing.md#typing
def _press(runner: ScriptRunner, key: str) -> None:
    """Press a typed key, then wait a typing gap."""
    runner.input.press_combo(key)
    runner.wait_typing_gap()


# doc: docs/prs/stamina-switch.md#symbols
#: Each printable symbol -> the Arduino key (US layout) that types it.
_SYMBOL_KEYS = {
    ".": "period", "-": "minus", "/": "slash", ";": "semicolon", "=": "equals",
    ",": "comma", "'": "quote", "`": "backtick", "\\": "backslash",
    "[": "lbracket", "]": "rbracket",
    "!": "shift+1", "@": "shift+2", "#": "shift+3", "$": "shift+4", "%": "shift+5",
    "^": "shift+6", "&": "shift+7", "*": "shift+8", "(": "shift+9", ")": "shift+0",
    "_": "shift+minus", "+": "shift+equals", "?": "shift+slash", ":": "shift+semicolon",
    "<": "shift+comma", ">": "shift+period", '"': "shift+quote", "~": "shift+backtick",
    "|": "shift+backslash", "{": "shift+lbracket", "}": "shift+rbracket",
}  # fmt: skip
TYPEABLE = "[A-Za-z0-9" + re.escape("".join(_SYMBOL_KEYS)) + "]*"
"""What :meth:`Bot.type` can type: letters, digits and every US-layout symbol."""


def type_keys(text: str) -> list[str]:
    """The Arduino key presses that type *text* on a US layout.

    Raises:
        ValueError: For a space or a letter the keyboard has no key for.
    """
    if not re.fullmatch(TYPEABLE, text):
        raise ValueError("type text is letters, digits and symbols, no spaces")
    return [_SYMBOL_KEYS.get(ch) or (f"shift+{ch.lower()}" if ch.isupper() else ch) for ch in text]


def _secret_press(runner: ScriptRunner, key: str) -> None:
    """Press *key* with the command log (``LoggedInput.quiet``) muted."""
    logged = []
    backend: Any = runner.input
    while backend is not None:  # the wire wrappers keep the next one in .backend / .inner
        if "quiet" in vars(type(backend)):
            logged.append(backend)
        backend = vars(backend).get("backend") or vars(backend).get("inner")
    for b in logged:
        b.quiet = True
    try:
        runner.input.press_combo(key)
    finally:
        for b in logged:
            b.quiet = False
    runner.wait_typing_gap()


@dataclass(frozen=True)
class ScriptReaders:
    """Screen readers and regions scripts use, built once with the bot."""

    #: The action-bar potion totals for ``bot.count``.
    potion_counts: Callable[[], dict[str, int | None]] | None = None
    #: Stamina minutes from the Skills window for ``bot.stamina`` and the log.
    stamina: Callable[[], int | None] | None = None
    #: The character level from the Skills window for ``bot.level``.
    level: Callable[[], int | None] | None = None
    #: The "Cap:" number (free oz) for ``bot.free_cap``.
    free_cap: Callable[[], int | None] | None = None
    #: The ``game_grid`` region ``(x, y, w, h)`` for ``bot.use_tile_next_to_player``.
    game_grid: tuple[int, int, int, int] | None = None


class ScriptRunner:
    """Runs one user script at a time, one wire command per tick."""

    def __init__(
        self,
        scripts_dir: Path | str | None = None,
        *,
        clicker: ClickController | None = None,
        grab: Callable[[], np.ndarray] | None = None,
        timers: list[tuple[str, float]] | None = None,
        clock: Callable[[], float] = time.monotonic,
        readers: ScriptReaders | None = None,
    ) -> None:
        self.scripts_dir = Path(scripts_dir) if scripts_dir else DEFAULT_SCRIPTS_DIR
        self._clicker = clicker
        readers = readers or ScriptReaders()
        self.grab = grab
        #: The ``game_grid`` region ``(x, y, w, h)`` for ``bot.use_tile_next_to_player``.
        self.game_grid = readers.game_grid
        #: The action-bar potion totals for ``bot.count``.
        self.potion_counts = readers.potion_counts
        #: Stamina minutes from the Skills window for ``bot.stamina`` and the log.
        self.stamina = readers.stamina
        #: The character level from the Skills window for ``bot.level``.
        self.level = readers.level
        # doc: docs/prs/profiles.md#level-pick
        #: Where ``cavebot_rotate`` looks for profiles.
        from moonlight.core.config import PROFILES_DIR  # config imports the scripts

        self.profiles_dir = PROFILES_DIR
        #: The running settings (the Scripts tab's switches); None: defaults.
        self.settings: LiveConfig | None = None
        #: The running profile's name; set by the GUI.
        self.profile_name: Callable[[], str] | None = None
        #: Switch the whole bot to profile *name*; set by the GUI.
        self.switch_profile: Callable[[str], None] | None = None
        #: After a death: the route to go back to (``bot.back_to_hunt``); set by ``build_loop``.
        self.death_recovery: DeathRecovery | None = None
        #: ``bot.memory``.
        self.memory: dict[str, int] = {}
        #: The profile the character last died on (:meth:`note_death`).
        self.died_on_file = Path(DIED_ON_FILE)
        self._stamina_logged_at: float | None = None
        #: The last stamina read (minutes) for the dashboard; None when unread.
        self.last_stamina_minutes: int | None = None
        # doc: docs/prs/accounts-list.md#stamina-now
        #: Saves a stamina read for the playing account (the Rotation tab's list).
        self.record_stamina: Callable[[int], None] | None = None
        #: Ticked scripts: (name, pause in seconds after it ended), in order.
        self.timers = timers or []
        self._clock = clock
        self._next_run: dict[str, float] = {}
        #: Script name -> why it stopped (``line 3: ZeroDivisionError: ...``);
        #: the Scripts tab unticks it and shows the error.
        self.failed: dict[str, str] = {}
        #: A script the Scripts tab's Test now asked for, and until when it may
        #: wait for the client; it starts first. See :meth:`request_test`.
        self.test_request: str | None = None
        self._test_until = 0.0
        self._testing = False
        #: Why the last Test now did not run (the tab shows and clears it).
        self.test_missed: str | None = None
        #: The client window is in front (the keys go to the window in front).
        self.client_is_foreground: Callable[[], bool] = lambda: True
        #: The loop's hand (resumes the cavebot after a script); None: no cavebot.
        self.hand: Hand | None = None
        self.running: str | None = None
        self._script: Generator[Any, Any, None] | None = None
        self._commands: Iterator[Command] = iter(())
        self._pending: Command | None = None
        self._wait_until = 0.0
        self._sent_at = 0.0  # when the running script started or last sent a command
        #: Set by ``bot.run_again_in``: the running ticked script's next pause.
        self.run_again_in_seconds: float | None = None
        self.snap = WorldState()
        self.input: InputBackend
        #: The "Cap:" number (free oz), for ``bot.free_cap``.
        self.free_cap = readers.free_cap
        #: The loop's modules this tick, and all of them (targeting turned off by
        #: a script is missing from the first); set by the loop, so a module a
        #: settings change rebuilt is the one scripts use.
        self.modules: Callable[[], DecisionModules] | None = None
        self.all_modules: Callable[[], DecisionModules] | None = None
        #: ``bot.targeting(False)`` ran: the loop picks no target until ``(True)``.
        self.targeting_turned_off = False
        #: Account rotation: the ``account_rotate`` script is its switch (docs/prs/rotation.md).
        self.rotation: Rotation | None = None
        #: An account switch logged another character in: the route starts over
        #: at point 0 (``cavebot_rotate`` first picks the profile; a new profile's
        #: cavebot starts at 0 too). The YalaharElves route went on at its
        #: Yalahar bank from a character in Venore (owner 2026-11-29).
        self.from_start = False

    @property
    def idle(self) -> bool:
        """The running script has sent nothing for ``IDLE_SECONDS``: it only waits."""
        if self.running is None or self._pending is not None:
            return False
        return self._clock() - self._sent_at >= IDLE_SECONDS

    def start(self, name: str) -> bool:
        """Start script *name* (read fresh from disk); False when it cannot run."""
        path = self.scripts_dir / f"{name}.py"
        try:
            if name == "account_rotate":
                if self.rotation is None:  # switched off (Rotation tab): the waypoint does nothing
                    log.info("script account_rotate: account rotation is off, skipped")
                    return False
                self._script = self.rotation.run(Bot(self))  # built in, no file
            elif name == "relogin":
                if self.rotation is None:
                    return False
                self._script = self.rotation.relogin(Bot(self))  # built in, no file
            elif name == "cavebot_rotate":
                if not self.cavebot_rotate_on:  # switched off (Rotation tab)
                    log.info("script cavebot_rotate: cavebot rotation is off, skipped")
                    return False
                from moonlight.scripts import cavebot_rotate

                self._script = cavebot_rotate.run(self)  # built in, no file
            else:
                spec = importlib.util.spec_from_file_location(f"moonlight_user_script_{name}", path)
                if spec is None or spec.loader is None:
                    raise ImportError(f"cannot load {path}")
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                self._script = module.run(Bot(self))
        except (Exception, SystemExit) as exc:  # user code must not crash the bot
            self._fail(name, exc, "is broken, skipped")
            return False
        log.info("script %s started", name)
        self.running = name
        self._commands, self._pending, self._wait_until = iter(()), None, 0.0
        self._sent_at = self._clock()
        self.run_again_in_seconds = None
        return True

    def wait_typing_gap(self) -> None:
        self._wait_until = self._clock() + typing_gap()

    def set_only_monsters_within_range(self, on: bool | None) -> None:
        """Set (None: flip) ``only_attack_within_range`` on the running targeting."""
        live = [t for t in self.targetings if t is not None]
        if not live:
            raise RuntimeError("bot.only_monsters_within_range needs targeting on")
        if on is None:
            on = not live[0].config.only_attack_within_range
        for targeting in live:
            targeting.config = replace(targeting.config, only_attack_within_range=on)
        log.info(
            "script: ignore monsters more than %d tiles away: %s",
            live[0].config.attack_range_tiles,
            "on" if on else "off",
        )

    def set_ring(self, on: bool) -> None:
        extras = self.extras
        if extras is None or not extras.config.ring_hotkey:
            raise RuntimeError("bot.ring needs Extras on and a ring hotkey set")
        extras.config = replace(extras.config, ring=on)
        from moonlight.extras.extras import remember_ring

        remember_ring(on)
        if not on:
            extras.take_ring_off(extras.config.ring_hotkey)  # pressed until the slot shows empty
        log.info("script: ring %s", "on" if on else "off (taken off)")

    def set_targeting(self, on: bool) -> None:
        if not self.targetings or self.targetings[0] is None:
            raise RuntimeError("bot.targeting needs Targeting switched on in Settings")
        self.targeting_turned_off = not on
        log.info("script: targeting %s", "on" if on else "off")

    def stop(self) -> None:
        rotation = self.rotation
        if self.running == "account_rotate" and rotation is not None and rotation.switched:
            rotation.switched = False
            self.from_start = True
            if not self.cavebot_rotate_on:  # no profile pick follows: start over now
                self.start_route_over()
        if self.running is not None:
            log.info("script %s ended", self.running)
            pause = dict(self.timers).get(self.running)
            if pause is not None and self.run_again_in_seconds is not None:
                self._next_run[self.running] = self._clock() + self.run_again_in_seconds
            elif pause is not None:
                # doc: docs/prs/random-delays.md#spread
                self._next_run[self.running] = self._clock() + random_delay(pause)
        self.running = self._script = None
        self._pending = None
        self._testing = False

    @property
    def testing(self) -> bool:
        """A Test now script is asked for or runs (it runs while paused too)."""
        return self.test_request is not None or self._testing

    # doc: docs/prs/scripts-page.md#test-now
    def request_test(self, name: str) -> None:
        """Run *name* once as soon as the client is in front and read, within ``TEST_WAIT``."""
        self.test_request, self.test_missed = name, None
        self._test_until = self._clock() + TEST_WAIT

    def drop_late_test(self) -> None:
        """Drop the asked-for test when ``TEST_WAIT`` passed (the loop may be
        paused all that time, so the Scripts tab calls this too)."""
        name = self.test_request
        if name is not None and self._clock() >= self._test_until:
            self.test_request = None
            self.test_missed = f"{name} not tested: Tibia was not in front and readable"
            log.warning("script %s", self.test_missed)

    def _start_test(self) -> None:
        """Start the asked-for test once the client is in front."""
        self.drop_late_test()
        name = self.test_request
        if name is not None and self.client_is_foreground():
            self.test_request = None
            self._testing = self.start(name)

    # doc: docs/prs/scripts-page.md#ticked-scripts
    def poll(self) -> str | None:
        """Start the asked-for test, else a ticked script that is due, when none
        runs; the running script's name. A pending test holds the ticked ones."""
        if self.running is None and self.test_request is not None:
            self._start_test()
        elif self.running is None:
            now = self._clock()
            for name, _pause in self.timers:
                if now >= self._next_run.get(name, 0.0) and self.start(name):
                    break
        return self.running

    def _fail(self, name: str, exc: BaseException, what: str) -> None:
        """Log why script *name* stopped, keep it in ``failed`` and untick it."""
        lines = [
            f.lineno for f in traceback.extract_tb(exc.__traceback__)
            if Path(f.filename).stem == name
        ]  # fmt: skip
        if isinstance(exc, SyntaxError) and exc.lineno is not None:
            lines.append(exc.lineno)
        where = f"line {lines[-1]}: " if lines else ""
        self.failed[name] = f"{where}{type(exc).__name__}: {exc}"
        log.warning("script %s %s: %s", name, what, self.failed[name])
        self.timers = [(n, p) for n, p in self.timers if n != name]

    def start_drop_round(self) -> None:
        if self.drop_items is None:
            log.warning("script: bot.drop_items needs Drop the items ticked (Cavebot tab)")
            return
        log.info("script: drop items now")
        self.drop_items.start_now()

    def start_route_over(self) -> None:
        """Walk the route from waypoint 0 (point 0) after an account switch."""
        self.from_start = False
        if self.cavebot is None:
            log.warning("script: no cavebot to start over")
            return
        log.info("script: new character, the route starts over at point 0")
        self.cavebot.go_to(0)

    def goto(self, label: str) -> None:
        if self.cavebot is None:
            log.warning("script %s: goto %r without a cavebot", self.running, label)
        else:
            self.cavebot.goto(label)

    @property
    def cavebot(self) -> Cavebot | None:
        """For ``bot.goto``."""
        return self.modules().cavebot if self.modules is not None else None

    @property
    def drop_items(self) -> DropItems | None:
        """For ``bot.drop_items``."""
        return self.modules().drop_items if self.modules is not None else None

    @property
    def extras(self) -> Any:
        """For ``bot.ring``."""
        return self.modules().extras if self.modules is not None else None

    @property
    def clicker(self) -> ClickController | None:
        """The one mouse, for clicks."""
        return self.modules().clicker if self.modules is not None else self._clicker

    @property
    def targetings(self) -> tuple[TargetingDecision | None, ...]:
        """The loop's targeting and stuck targeting, for ``bot.only_monsters_within_range``."""
        if self.modules is None or self.all_modules is None:
            return ()
        return (self.all_modules().targeting, self.modules().stuck_targeting)

    @property
    def cavebot_rotate_on(self) -> bool:
        """The Rotation tab's Cavebot rotation switch."""
        return self.settings is None or self.settings.current.cavebot_rotate

    # doc: docs/prs/scripts.md#script-priority
    def wants(self, snap: WorldState) -> bool:  # noqa: ARG002 - the claim's shape
        """The loop's claim: a script runs (this starts a due one, as :meth:`poll`)."""
        return self.poll() is not None

    def act(self, snap: WorldState, send: Send, input: InputBackend) -> None:  # noqa: A002
        """One script step instead of walking."""
        send(lambda: self.step(snap, input))
        if self.running is None and self.hand is not None:
            self.hand.resume()  # script time is not "stuck"

    def note_death(self) -> None:
        """The character died: keep the running profile's name for ``blessings_done``.

        A death on the blessing tour itself keeps the hunt noted before.
        """
        cavebot = self.cavebot
        on_tour = cavebot is not None and any(
            wp.action == "script" and wp.label == "blessings_done" for wp in cavebot.route.waypoints
        )
        if self.profile_name is None or on_tour:
            return
        name = self.profile_name()
        self.died_on_file.write_text(name, encoding="utf-8")
        log.info("death: noted profile %s, to go back to after the blessings", name)

    def back_to_died_profile(self) -> str | None:
        """Switch to the noted profile and forget it; None when there is none."""
        if self.switch_profile is None or not self.died_on_file.exists():
            return None
        name = self.died_on_file.read_text(encoding="utf-8").strip()
        self.died_on_file.unlink()
        if not (self.profiles_dir / f"{name}.json").exists():
            log.warning("blessings done: profile %r is gone, staying here", name)
            return None
        log.info("blessings done: back to profile %s", name)
        self.switch_profile(name)
        return name

    def refill_due(self) -> bool:
        """The stamina is low: the account rotation wants the depot."""
        rotation = self.rotation
        if rotation is None:
            return False
        if rotation.stamina_stale:
            rotation.stamina_stale = False
            self._stamina_logged_at = None  # read the new character's now
            self.last_stamina_minutes = None
            tier = self.modules().potion_tier if self.modules is not None else None
            if tier is not None:
                tier.forget()  # the potions of the new character
            self.log_stamina()
        return rotation.refill_due(self.last_stamina_minutes)

    # doc: docs/prs/stamina-switch.md#stamina-switch
    @property
    def switching_account(self) -> bool:
        """The account switch runs (it runs alone: the login screen is not a pause)."""
        return self.rotation is not None and self.running in ("account_rotate", "relogin")

    # doc: docs/prs/stamina-switch.md#server-save
    def start_relogin(self) -> bool:
        """Log back in after the server save; the script running is ended."""
        if self.rotation is None or self.running == "relogin":
            return False
        if self.running is not None:
            self.stop()
        return self.start("relogin")

    def switch_account(
        self,
        snap: WorldState,
        send_login: Send,
        input: InputBackend,  # noqa: A002
        *,
        in_front: bool | None = None,
    ) -> bool:
        """One tick of the account switch; False when it failed.

        *in_front*: the client window is in front (default: ``snap.client_focused``).
        """
        rotation = self.rotation
        assert rotation is not None
        if rotation.client_closed:
            self.step(snap, input)  # no window to focus: only waits, nothing is typed
        elif not (snap.client_focused if in_front is None else in_front):
            clicker = self.clicker
            if clicker is not None and clicker.busy:
                clicker.step()  # the focus click
            else:
                rotation.refocus(self._focus_click())  # nothing typed until focused
        else:
            send_login(lambda: self.step(snap, input))
        if rotation.failed:
            rotation.failed = False
            return False
        if self.running is None and self.hand is not None:
            self.hand.resume()  # the switch is not "stuck"
        return True

    def _focus_click(self) -> Callable[[], object] | None:
        """A click on the top of the game view: empty background on the login
        screen, so it only gives the client the focus."""
        clicker, grid = self.clicker, self.game_grid
        if clicker is None or grid is None:
            return None
        gx, gy, gw, _ = grid
        return lambda: clicker.request((gx + gw // 2, gy + 10))

    def log_stamina(self) -> None:
        """Read the stamina every 5 minutes (the reader logs each change)."""
        now = self._clock()
        if self.stamina is None or (
            self._stamina_logged_at is not None and now - self._stamina_logged_at < 300.0
        ):
            return
        self._stamina_logged_at = now
        self.last_stamina_minutes = self.stamina()
        if self.last_stamina_minutes is not None and self.record_stamina is not None:
            self.record_stamina(self.last_stamina_minutes)

    def step(self, snap: WorldState, input: InputBackend) -> bool:  # noqa: A002
        """One tick of the running script: one command, a wait, or the script's next yield.

        True when a command went out (the loop counts it as an action).
        """
        if self._script is None:
            return False
        self.snap, self.input = snap, input
        if self._clock() < self._wait_until:
            return False  # a yielded wait, or the gap after a typed key
        try:
            if self._pending is None:
                self._pending = next(self._commands, None)
            if self._pending is not None:
                dropped = getattr(input, "dropped", 0)
                self._pending()
                if getattr(input, "dropped", 0) != dropped:
                    return False  # the wire limiter dropped it: send it again
                self._pending = None
                self._sent_at = self._clock()
                return True
            got = next(self._script)
            if isinstance(got, int | float):
                self._wait_until = self._clock() + got
            elif got is not None:
                self._commands = iter(got)
        except StopIteration:
            self.stop()
        except Exception as exc:
            assert self.running is not None
            self._fail(self.running, exc, "failed")
            self.stop()
        return False
