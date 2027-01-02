"""Main game loop and priority state machine (T13).

Runs the bot at 20 Hz (50 ms per tick) and decides on every tick which
state the bot is in, using a strict priority order (highest wins):

1. KILL            F12 pressed or the kill switch activated: release all
                   inputs and stop.
2. PAUSED          screen_ok is False (client unfocused / perception
                   failed) or the last tick raised: inputs released, the
                   loop keeps ticking (perceive only) and resumes on its own
                   once perception is healthy again.
3. ATTACK          A target is selected (or, with targeting wired, the
                   targeting module chose one).
4. LOOT            A loot ring's corpse is looted (looting wired).
5. MOVE            A waypoint route is active (cavebot / move_provider);
                   the town trip is part of the route (refill).
6. IDLE            Nothing to do.

Healing is not a state: the healing module runs first in every non-KILL
tick (see below). When healing is off, nothing heals.

Decision modules (T40): an optional :class:`DecisionModules` bundle wires
the feature packages engines into the tick. Each one is optional;
without it the loop keeps its built-in behaviour.

* **alarms** -- ``AlarmDecision.decide`` (HP) or ``Extras.alarm`` (player,
  PM) every tick; a new alarm is alerted once with a screenshot. An alarm
  never stops walking, attacking or looting.
  # doc: docs/prs/extras.md#alarms
* **targeting** -- ``TargetingDecision.decide`` every tick; a ``select``
  (or a selected target) -> ATTACK, which clicks the battle-list row
  through the shared ``clicker``, one click in flight at a time.
  # doc: docs/prs/targeting.md#target-choice
  While the cavebot is stuck on creatures, ``stuck_targeting`` (the same
  rows, "all others" attacking) decides instead, also with targeting off;
  a kill clears the cavebot's flag so it looks for a way again.
  # doc: docs/prs/targeting.md#stuck-targeting
* **attack_hotkeys** -- ``AttackHotkeys.decide`` in ATTACK while the
  selection matches targeting's choice and no click is in flight.
  # doc: docs/prs/targeting.md#area-rules
* **healing** -- ``HealingDecision.decide`` + ``send`` of each action
  first in every non-KILL state; a heal
  sent this tick skips the rest of the dispatch.
  # doc: docs/prs/healing.md#healing-rules
* **looting** -- ``Looting.ring_due`` every tick loots a ringed corpse
  (``press_ring``); ``should_loot`` -> LOOT, which runs ``Looting.step``.
* **cavebot** -- default ``move_provider``/``move_action``
  (``is_active`` / ``step``).

An optional ``perceive`` callback runs at the start of every tick (before
the snapshot) so one thread does capture -> perception -> decision.

Safety invariants (re-checked on every tick, never just at startup):

* **Pause on !screen_ok** -- ``screen_ok == False`` (or a tick that
  raised) pauses the loop: inputs are released once on entry, nothing is
  sent, and the loop resumes automatically when perception is healthy.
  After ``pause_timeout`` seconds paused it alerts once and keeps waiting
  (the Arduino stays open); it stops for good after
  ``max_consecutive_errors`` consecutive tick exceptions (operator alert).
* **Stopped** -- ``stopped`` (the GUI's Stop): the loop keeps reading the
  screen, presses nothing and raises no alarm; keys are released once.
  The account switch (``account_rotate``) is no pause: it alone runs on the
  login screen, needing only ``client_focused``.
  The server save's logout (the game unread for 20 s between 9:58 and
  10:45 German time, the title logged out) starts ``relogin``, which runs
  the same way. # doc: docs/prs/stamina-switch.md#server-save
* **Death stop** -- an empty HP bar on a readable screen for
  ``DEATH_SECONDS`` stops the loop for good: keys released, alert (beep),
  a screenshot. # doc: docs/prs/death-stop.md#death-stop
  With a blessing route set (``death_recovery``) it is no stop: the loop
  only clicks the "You are Dead" window's Ok until the character is back,
  then the cavebot runs the blessing route and after it the hunt again.
  # doc: docs/prs/death-recovery.md#death-recovery
* **No input unless focused** -- no action is sent unless the snapshot
  has both ``client_focused`` and ``screen_ok`` True. The one exception is
  ``release_all``: kill, pause, tick exceptions and shutdown call it
  directly (ungated, errors logged and swallowed), so a stop can never
  leave a key held. ``run()`` closes the backend on exit (stops the
  Arduino heartbeat so the firmware watchdog can fire).
* **Rate limit** -- at most ``max_actions_per_second`` serial commands
  (default 10/s sustained), counted at the wire by
  :class:`~moonlight.core.safety.RateLimitedInput`, so multi-command actions (clicker moves,
  rope hotkey + click, MOVE steps) cannot exceed it. Heals have
  priority: non-heal commands leave one token in reserve, so a heal never
  waits behind an attack (worst case 13 commands in the first second,
  10/s after). Releases are never rate-limited.
* **F12 kill switch** -- a daemon thread polls the keyboard (10 ms,
  GetAsyncKeyState, no hook) and triggers the kill switch on a rising
  edge; :meth:`GameLoop.kill` does the same programmatically (UI button,
  Arduino kill pin, watchdog).

The loop only reads :class:`moonlight.core.state.WorldState` via
``snapshot()`` (perception is the single writer) and is the only
component that talks to the :class:`moonlight.hardware.input.InputBackend`.

Everything timing-related (clock, sleep) and environment-related (PM
check, move route, F12 key probe) is injectable, so the loop is fully
unit-testable without hardware, Windows, or a running client.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from functools import partial
from typing import TYPE_CHECKING, Any

from moonlight.cavebot.pathing import while_searching
from moonlight.cavebot.route import WALK_KEYS
from moonlight.chat.panel import LOCAL
from moonlight.chat.tabs import TabClicks
from moonlight.core import freeze
from moonlight.core.death_recovery import DeathRecovery
from moonlight.core.hand import Claim, Hand, Send
from moonlight.core.random_delay import random_delay, random_reaction
from moonlight.core.safety import F12Monitor, RateLimitedInput
from moonlight.core.state import Monster, WorldState
from moonlight.core.stuck_watch import STUCK_SECONDS, StuckWatch
from moonlight.hardware.input import ClickSide, InputBackend
from moonlight.targeting.lure import Lure
from moonlight.targeting.targeting import PAUSE_SECONDS, RUNNING_HP

if TYPE_CHECKING:
    from moonlight.alarms.alarms import AlarmDecision
    from moonlight.cavebot.cavebot import Cavebot
    from moonlight.chat.log import ChatLog
    from moonlight.chat.panel import Tab
    from moonlight.core.potion_tier import PotionTier
    from moonlight.extras.extras import Extras
    from moonlight.hardware.clicker import ClickController
    from moonlight.healing.healing import HealingDecision
    from moonlight.looting.drop_items import DropItems
    from moonlight.looting.looting import Looting
    from moonlight.scripts.scripts import ScriptRunner
    from moonlight.targeting.attack_hotkeys import AttackHotkeys
    from moonlight.targeting.targeting import TargetingAction, TargetingDecision

__all__ = [
    "BotState",
    "DecisionModules",
    "GameLoop",
    "LoopConfig",
]

logger = logging.getLogger("moonlight.core.loop")

#: How long a pressed chase toggle takes to show on the side panel.
CHASE_TOGGLE_SETTLE_SECONDS = 0.5

#: A tick at least this long is logged on its own line.
SLOW_TICK_SECONDS = 0.3

#: How often the tick timing line goes to the log.
TIMING_LOG_SECONDS = 10.0

#: With no input sent for this long the log says why, again every this long.
IDLE_LOG_SECONDS = 30.0

#: s a popup (a tutorial hint) stays open before an Esc closes it.
POPUP_ESC_SECONDS = 2.0

# Seconds a sent select click waits for the row's red outline before a
# retry (clicking the attacked row again would stop the attack).
_SELECT_OUTLINE_WAIT = 1.0
# doc: docs/prs/near-targeting.md#missed-click
# The same wait after an on-screen right-click: a miss (the creature walked
# off the tile) is noticed fast and aimed again from a fresh frame.
_SCREEN_OUTLINE_WAIT = 0.3

# doc: docs/prs/targeting.md#next-target-key
# Seconds an "Attack Next Target" press waits for the outline before the
# next press, and the presses tried (beyond the battle list's length)
# before falling back to a click.
_NEXT_TARGET_WAIT = 0.4
#: s between looks at HP in the middle of a long tick.
HEAL_MEANWHILE_SECONDS = 0.15
_NEXT_TARGET_EXTRA_PRESSES = 1
# Owner 2026-12-07 ("fighting 2 walking scripts"): after a fight the route
# walked off toward its waypoint while the next monster was still coming,
# then the chase turned back for it. Back from a fight, the route waits this
# long while a monster to attack is on the battle list.
AFTER_FIGHT_HOLD_SECONDS = 2.5
#: No junk is dragged this long after a step to a running target: a drag takes up
#: to a second, and the target got away meanwhile (owner 2026-12-29).
CHASE_HOLDS_DROP_SECONDS = 1.5
#: A chat tab click held back longer than this (s) is told in the log, once.
CHAT_TAB_HELD_SECONDS = 10.0
# doc: docs/prs/pause-stop.md#stop-reads-only
#: While stopped only every 4th tick reads the screen (5 a second at 20 Hz).
STOPPED_READ_EVERY_TICKS = 4


# doc: docs/prs/death-stop.md#death-stop
#: Seconds the HP bar must read empty before the bot calls it a death
#: (a living character at 0 pixels of HP is healed back within this time).
DEATH_SECONDS = 3.0
#: A popup clicked away with HP this low, then the character this many tiles
#: off within so many seconds: that popup was "You are dead".
DEATH_POPUP_HP = 50.0
DEATH_JUMP_TILES = 10
DEATH_JUMP_SECONDS = 60.0
#: Leaving the game: s between two logout keys, s the game must be gone, s to give up.
LOGOUT_KEY_SECONDS = 4.0
LOGOUT_SHOWS_SECONDS = 2.0
LEAVE_SECONDS = 30.0
#: After a player's attack: s without fighting monsters, s unseen until it is a new attack.
FLEE_SECONDS = 15.0
ATTACK_OVER_SECONDS = 60.0


def _tile(snap: WorldState) -> tuple[int, int, int]:
    return snap.position.x, snap.position.y, snap.position.z


#: The tiles the loot hotkey loots, at any time: the 3x3 around and under the
#: character (owner 2026-11-04: back to the hotkey; a ring one tile farther
#: is walked to when no fight is on).
# doc: docs/prs/client-hotkeys.md#hotkey-loot
RING_REACH = range(0, 2)


@dataclass(frozen=True)
class LoopConfig:
    """Tunable parameters of the main loop (defaults are the T13 spec values)."""

    tick_rate: float = 20.0
    """Ticks per second (20 Hz = 50 ms per tick)."""

    max_actions_per_second: float = 10.0
    """Hard cap on input actions per second."""

    f12_poll_interval: float = 0.01
    """Seconds between F12 keyboard polls."""

    enable_f12_monitor: bool = True
    """Whether :meth:`GameLoop.run` starts the F12 polling thread."""

    pause_timeout: float = 30.0
    """Seconds PAUSED (unfocused / bad frames) before the one operator alert.
    30 s covers an alt-tab or a loading screen; longer means a human took over."""

    max_consecutive_errors: int = 5
    """Consecutive tick exceptions (each one pauses) before the loop stops.
    5 ticks = 250 ms: rides out a one-off glitch, not a dead device."""


class BotState(StrEnum):
    """Priority states, declared from highest to lowest priority."""

    KILL = "kill"
    PAUSED = "paused"
    ATTACK = "attack"
    LOOT = "loot"
    MOVE = "move"
    IDLE = "idle"

    @property
    def priority(self) -> int:
        """Priority rank: 0 = highest. Derived from declaration order."""
        return list(BotState).index(self)


# What get_stats()["current_task"] says for each state; MOVE names the waypoint.
_TASKS = {
    BotState.ATTACK: "Attacking",
    BotState.LOOT: "Looting",
}


@dataclass
class DecisionModules:
    """Decision engines the loop calls every tick; ``None`` = not wired."""

    healing: HealingDecision | None = None
    targeting: TargetingDecision | None = None
    #: Decides while the cavebot is stuck on creatures: "all others" attack.
    stuck_targeting: TargetingDecision | None = None
    attack_hotkeys: AttackHotkeys | None = None
    alarms: AlarmDecision | None = None
    cavebot: Cavebot | None = None
    looting: Looting | None = None
    drop_items: DropItems | None = None
    #: The one mouse: targeting, cavebot and looting share it.
    clicker: ClickController | None = None
    scripts: ScriptRunner | None = None
    extras: Extras | None = None
    chat: ChatLog | None = None
    #: Normal or strong potions by level: healing, trade and refill share it.
    potion_tier: PotionTier | None = None


class GameLoop:
    """The 20 Hz main game loop with the priority state machine.

    Typical usage (wired up by ``wiring.build_loop``)::

        loop = GameLoop(world_state, input_backend)
        loop.run()  # blocks until kill / stop() / screen_ok goes false
        print(loop.get_stats())

    The loop never writes to ``WorldState`` (perception is the single
    writer); it only reads through ``snapshot()``.
    """

    def __init__(
        self,
        state: WorldState,
        input_backend: InputBackend,
        config: LoopConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        move_provider: Callable[[WorldState], bool] | None = None,
        move_action: Callable[[], None] | None = None,
        f12_monitor: F12Monitor | None = None,
        modules: DecisionModules | None = None,
        perceive: Callable[[], None] | None = None,
        alert: Callable[[str], None] | None = None,
    ) -> None:
        """Create the loop.

        Args:
            state: Shared world state (read-only for this class).
            input_backend: The only output path to the game.
            config: Loop parameters; defaults to :class:`LoopConfig`.
            clock: Monotonic-clock override (tests).
            sleep_fn: Sleep override (tests).
            move_provider: True while a waypoint route is active (T22).
            move_action: Called (gated, wire rate-limited) in the MOVE state:
                once per tick while the route is active (continuous motion).
            f12_monitor: Monitor override; when ``None``, the default is
                built unless the config disables it.
            modules: Decision engines to call each tick (see the module
                docstring); a wired cavebot is the default move provider.
            perceive: Called at the start of every tick, before the
                snapshot (capture -> perception -> WorldState).
            alert: Operator alert sink (e.g. :func:`beep_alert`), called on
                a new alarm and on a failure stop; alerts are always logged.
        """
        cfg = config if config is not None else LoopConfig()
        self._validate_config(cfg)

        self.state = state
        # Every serial command goes through the wire limiter (F-20); build_loop
        # passes one in so the modules it builds share the same budget.
        self.input = RateLimitedInput.wrap(input_backend, cfg.max_actions_per_second, clock)
        self.config = cfg
        self._clock = clock if clock is not None else time.monotonic
        self._sleep_fn = sleep_fn if sleep_fn is not None else time.sleep
        #: Who holds the mouse and the walk; the claims read it, the cavebot
        #: reads its per-tick inputs from it.
        self.hand = Hand(lambda: self.modules)
        self.hand.walk = self._act_move
        self.all_modules = DecisionModules()
        self.modules = modules if modules is not None else DecisionModules()
        #: GUI Pause: cavebot and targeting sit out, the rest keeps running.
        self.paused = False
        self._perceive = perceive
        self._alert_sink = alert
        #: Takes a new BotConfig while running; False when it needs a rebuild
        #: (set by ``wiring.build_loop``).
        self.reconfigure: Callable[[Any], bool] | None = None
        #: Called once when the loop ends (the screen capture's X connection).
        self.on_shutdown: list[Callable[[], object]] = []
        #: s the client layout has not fit the calibration (the GUI recalibrates)
        self.layout_lost_for: Callable[[], float] = lambda: 0.0
        self._in_place = False  # attacking by keys alone in a layout pause
        self._next_pick_at = float("-inf")
        self._picks_in_place = 0  # next-target presses since a selection was last seen
        self._healed_meanwhile_at = float("-inf")
        #: Grabs the client window for the death screenshot (set by ``build_loop``).
        self.screen_grab: Callable[[], Any] | None = None
        self._hp_empty_since: float | None = None
        self._hp_was_read = False
        #: True after a death stop: the GUI restarts the bot on Stop, not hunting.
        self.died = False
        #: After a death: Ok, the blessing route, the hunt again (set by ``build_loop``).
        self.death_recovery: DeathRecovery | None = None
        if move_provider is None and move_action is None:
            # Looked up every tick, so a cavebot swapped in by reconfigure is used.
            move_provider = self._cavebot_active
            move_action = self._cavebot_step
        self._move_provider = move_provider
        self._move_action = move_action
        # Per-tick module decisions (refreshed by _observe each tick).
        self._target: TargetingAction | None = None
        self._targeting_paused_until = 0.0  # a lone unreachable target: walk on
        self._lure = Lure()
        self._last_target: Monster | None = None
        self._last_names: Counter[str] = Counter()
        self._had_selection = False
        self._fight_ended_at = float("-inf")
        self._chase_step_at = float("-inf")
        self._chase_steps_sent = 0
        self.tab_clicks = TabClicks(self._clock)
        #: The chat tab to click this tick, and what held it back since it was first wanted.
        self._chat_tab_wanted: Tab | None = None
        self._chat_tab_holds: Counter[str] = Counter()
        self._chat_tab_since = self._chat_tab_wanted_at = float("-inf")
        self._chat_tab_reported = False
        # The select click: (battle-list row, when to click again if no outline
        # shows; None while in flight).
        self._select_click: tuple[int, float | None] | None = None
        self._tick_started = 0.0
        self._click_frame_at = 0.0  # tick start of the frame a pending click aims from
        #: "Attack Next Target" presses since the last pick showed its outline.
        self._next_target_presses = 0
        # The world tile an on-screen select click right-clicked (row -1 above).
        self._screen_click_tile: tuple[int, int, int] | None = None
        # Until when a pressed chase toggle may not show on screen yet (no second press).
        self._chase_toggle_settles_at = 0.0
        self._warned_no_chase_toggle_key = False
        # Pause bookkeeping (reset by every healthy, exception-free tick).
        self._paused_since: float | None = None
        self._covered_since: float | None = None
        #: A popup-button click is in flight on the clicker.
        self._popup_clicking = False
        #: Where the character stood, and when, as a popup was closed at low HP.
        self._popup_closed: tuple[tuple[int, int, int], float] | None = None
        self._attack_seen_at = float("-inf")
        #: Leaving the game (why, since when, the last logout key).
        self._leaving: tuple[str, float, float] | None = None
        self._game_gone_since: float | None = None
        self.logout_hotkey = "ctrl+l"
        #: The client's window title says in game (None: it does not tell).
        self.title_in_game: Callable[[], bool | None] = lambda: None
        #: Seconds in one place; the GUI hands it on to the next loop.
        self.stuck_watch = StuckWatch()
        self._pause_alerted = False
        # doc: docs/prs/pause-stop.md#stop-reads-only
        #: The GUI's Stop: read the screen, press nothing, no alarms.
        self.stopped = False
        self.healing_only = False
        self._stop_released = False
        self._consecutive_errors = 0
        self._f12_monitor = f12_monitor
        if self._f12_monitor is None and cfg.enable_f12_monitor:
            self._f12_monitor = F12Monitor(
                on_press=self.kill,
                poll_interval=cfg.f12_poll_interval,
            )

        # Capacity 2 with one token reserved for heals: non-heal commands
        # still pace at exactly 10/s, and a heal never waits behind them.
        self._rate_limiter = self.input.limiter
        self._kill_event = threading.Event()
        self._stop_event = threading.Event()
        self.ended = threading.Event()
        self._state = BotState.IDLE
        self._task = "Idle"

        # Stats (written by the tick thread; read via get_stats()).
        self._tick_count = 0
        self._actions_sent = 0
        self._actions_dropped_rate = 0
        self._actions_dropped_unfocused = 0
        self._tick_time_total = 0.0
        self._tick_time_max = 0.0
        # (start, ticks, total s, perceive s, max s) of the current timing-log window.
        self._timing_window = (0.0, 0, 0.0, 0.0, 0.0)
        self._perceive_time = 0.0
        self._state_transitions: dict[BotState, int] = {}
        self._start_time: float | None = None
        # (when the idle check last saw an input go out, actions sent then)
        self._idle_mark: tuple[float, int] | None = None

        self._reported_alarm: str | None = None
        self._reported_module_alarm: str | None = None

    @property
    def modules(self) -> DecisionModules:
        """The modules that run this tick (``all_modules`` minus the paused ones).

        Looting runs only with the cavebot on and not paused (owner 2026-11-04).
        """
        scripts = self.all_modules.scripts
        if not (self.paused or self.healing_only):
            modules = self.all_modules
            if modules.cavebot is None and modules.looting is not None:
                modules = replace(modules, looting=None, drop_items=None)
            if scripts is not None and scripts.targeting_turned_off:
                # doc: docs/prs/near-targeting.md#targeting-script
                modules = replace(modules, targeting=None)  # stuck targeting stays
            return modules
        return replace(
            self.all_modules,
            cavebot=None,
            targeting=None,
            attack_hotkeys=None,
            looting=None,
            drop_items=None,
            # doc: docs/prs/scripts-page.md#test-now
            scripts=scripts if scripts is not None and scripts.testing else None,
        )

    @modules.setter
    def modules(self, value: DecisionModules) -> None:
        old = self.all_modules.cavebot
        if old is not None and old is not value.cavebot:
            old.release_walk_key()  # nothing ticks a replaced cavebot again
        self.all_modules = value
        if value.cavebot is not None:
            value.cavebot.inputs = self.hand.inputs
            value.cavebot.drop_items = value.drop_items
        if value.drop_items is not None:
            value.drop_items.hand = self.hand
        if value.scripts is not None:
            value.scripts.hand = self.hand
            value.scripts.modules = lambda: self.modules
            value.scripts.all_modules = lambda: self.all_modules

    def _cavebot_active(self, _snap: WorldState) -> bool:
        return self.modules.cavebot is not None and self.modules.cavebot.is_active()

    def _cavebot_step(self) -> None:
        if self.modules.cavebot is not None:
            self.modules.cavebot.step()

    # -- public control ----------------------------------------------------

    @property
    def current_state(self) -> BotState:
        """The state the loop is currently in."""
        return self._state

    @property
    def live_mode(self) -> bool:
        """False while no input reaches the game, heals included.

        True without a control server. A control server starts it False, and
        only Start in the bot's own window turns it on.
        """
        return self.input.live

    @live_mode.setter
    def live_mode(self, on: bool) -> None:
        self.input.live = on

    @property
    def kill_switch_active(self) -> bool:
        """True once the kill switch has been activated."""
        return self._kill_event.is_set()

    @property
    def stop_requested(self) -> bool:
        """True once a stop has been requested."""
        return self._stop_event.is_set()

    def kill(self) -> None:
        """Activate the kill switch (F12, UI button, Arduino kill pin).

        Thread-safe: sets an event the loop thread picks up on its next
        tick, which releases all inputs (ungated) and stops the loop.
        """
        if not self._kill_event.is_set():
            logger.warning("KILL SWITCH ACTIVATED")
        self.live_mode = False
        self._kill_event.set()

    def stop(self, reason: str = "") -> None:
        """Request a clean stop; ``run()`` returns after the current tick."""
        if reason:
            logger.info("stop requested: %s", reason)
        self._stop_event.set()

    def hold(self, reason: str) -> None:
        """Press nothing from now on and release every input right away.

        Thread-safe: the remote pause, stop and estop and every safety trip
        come here. The tick thread releases once more on its next tick, so a
        press racing this call is let go too.
        """
        logger.warning("hold: %s", reason)
        self.stopped = True
        self.end_live_mode(reason)

    def end_live_mode(self, reason: str) -> None:
        """Turn live mode off and release every input right away (thread-safe)."""
        self.live_mode = False
        self._stop_released = False
        self._release(reason)

    def hold_all_but_heals(self, reason: str) -> None:
        """Release every input and send only heals from now on (thread-safe)."""
        logger.warning("healing only: %s", reason)
        self.healing_only = True
        self._release(reason)

    # -- main loop ---------------------------------------------------------

    def run(self) -> None:
        """Run the 20 Hz loop until kill, ``stop()``, or a pause/error limit.

        Blocks the calling thread. Returns cleanly on every exit path; a
        tick exception is logged and pauses the loop (see
        ``max_consecutive_errors``). On exit the F12 monitor is stopped,
        inputs are released and the backend is closed.
        """
        if self._kill_event.is_set() or self._stop_event.is_set():
            self.ended.set()
            return
        self._start_time = self._clock()
        if self._f12_monitor is not None:
            self._f12_monitor.start()
        period = 1.0 / self.config.tick_rate
        next_tick = self._clock()
        try:
            while not self._stop_event.is_set():
                freeze.tick()
                try:
                    self.tick()
                except Exception:
                    logger.exception("tick raised")
                    self._on_tick_error()
                if self._stop_event.is_set():
                    break
                # doc: docs/prs/human-timing.md#tick-spread
                next_tick += random_delay(period)
                delay = next_tick - self._clock()
                if delay > 0:
                    self._sleep_fn(delay)
                else:
                    # Fell behind schedule (slow tick / OS scheduling):
                    # resync instead of firing a burst of catch-up ticks.
                    next_tick = self._clock()
        finally:
            freeze.loop_ended()
            self._shutdown()
            self.ended.set()

    def tick(self) -> None:
        """One iteration: safety gates -> state decision -> action.

        Safe to call directly (tests, HIL harnesses); ``run()`` simply
        calls this in a 20 Hz loop.
        """
        t0 = self._clock()
        self._tick_started = t0  # the frame read this tick is about this old
        self._tick_count += 1
        self._perceive_time = 0.0  # a tick that skips reading must not count the last read

        # Priority 1: KILL beats everything, even a bad screen_ok.
        if self._kill_event.is_set():
            self._enter_state(BotState.KILL, "kill switch active")
            self._act_kill()
            self._record_tick_time(t0)
            return

        cavebot = self.all_modules.cavebot
        if (self.paused or self.healing_only) and cavebot is not None:
            cavebot.release_walk_key()  # Pause hides the cavebot, so let go here

        if self.stopped and self._tick_count % STOPPED_READ_EVERY_TICKS:
            self._record_tick_time(t0)
            return  # stopped: the screen is read 5 times a second, enough to watch

        if self._perceive is not None:
            self._perceive()
            self._perceive_time = self._clock() - t0
        self._healed_meanwhile_at = self._clock()
        while_searching(self._heal_meanwhile)
        snap = self.state.snapshot()

        recovery = self.death_recovery
        if recovery is not None and recovery.active:
            if self.live_mode:
                self._recover(snap, recovery)
            else:
                self._stand_stopped()
            self._record_tick_time(t0)
            return
        # Stopped too: a death is always reported.
        if (snap.screen_ok or snap.popup_button is not None) and self._died(snap):
            self._death_stop()
            self._record_tick_time(t0)
            return

        if self.stopped or not self.live_mode:
            self._stand_stopped()
            self._record_tick_time(t0)
            return
        self._stop_released = False

        if self._leave_game(snap):
            self._record_tick_time(t0)
            return
        if self._switching_account(snap):
            self._record_tick_time(t0)
            return
        self._relogin_after_save(snap)

        # Pause gate: !screen_ok (unfocused / bad frame) pauses, fail-closed.
        if not snap.screen_ok:
            self._pause("screen not ok (client unfocused or perception failed)")
            self._close_covering_popup(snap)
            if snap.bars_ok and self.modules.healing is not None:
                self._heal(snap)
            if snap.battle_ok:
                self._fight_in_place(snap)
            self._record_tick_time(t0)
            return

        self._picks_in_place = 0
        self._observe(snap)
        new_state = self._decide_state(snap)
        if new_state is not self._state:
            self._enter_state(new_state, self._transition_reason(snap, new_state))
        steps_sent = self._chase_steps_sent
        self._dispatch(snap)
        if (
            self._target is not None
            and self._target.kind == "step_closer"
            and self._chase_steps_sent == steps_sent
            and (targeting := self._targeting()) is not None
        ):
            targeting.step_not_sent()
        self._report_held_chat_tab(snap)
        self._paused_since = None
        self._covered_since = None  # a later popup waits its own 2 s
        self._consecutive_errors = 0
        self._record_tick_time(t0)

    def _leave_game(self, snap: WorldState) -> bool:
        """The cavebot asked to leave (no potions): log out, then stop; True meanwhile.

        Logged out, not stopped where it stands: outside a depot a stopped
        character is not healed. Still in game after ``LEAVE_SECONDS`` (a fight
        blocks the logout), it pauses instead: healing goes on.
        """
        now = self._clock()
        if self._leaving is None:
            cavebot = self.modules.cavebot
            reason = getattr(cavebot, "leave_game", None)
            if cavebot is None or not isinstance(reason, str):
                return False
            cavebot.leave_game = None
            self._release("leaving the game")
            self._alert(f"{reason}: logging out")
            self._leaving, self._game_gone_since = (reason, now, float("-inf")), None
        reason, since, pressed = self._leaving
        # Not by the focus: the Linux client's login window takes none.
        if snap.screen_ok or pressed < since or self.title_in_game():
            self._game_gone_since = None
        else:
            if self._game_gone_since is None:
                self._game_gone_since = now
            if now - self._game_gone_since >= LOGOUT_SHOWS_SECONDS:
                self._leaving = None
                self.died = True  # on Stop: a restart would log it in again
                self._fail_stop(f"{reason}: logged out")
            return True
        if now - since >= LEAVE_SECONDS:
            self._leaving = None
            self.paused = True
            self._alert(f"{reason}: could not log out, paused, only healing goes on")
            return False
        if snap.screen_ok and now - pressed >= LOGOUT_KEY_SECONDS:
            self._leaving = (reason, since, now)
            self.input.press_combo(self.logout_hotkey)
        return False  # healing goes on until it is out

    # doc: docs/prs/stamina-switch.md#stamina-switch
    def _switching_account(self, snap: WorldState) -> bool:
        """The account switch, alone: True while it runs (the login screen is not a pause)."""
        scripts = self.modules.scripts
        if scripts is None or not scripts.switching_account:
            return False
        self._task = "Switching account"
        rotation = scripts.rotation
        # The layout check never fits the login and character screens: the
        # window in front is enough there (owner 2026-11-29).
        in_front = snap.client_focused or (rotation is not None and rotation.client_in_front())
        if not scripts.switch_account(
            snap,
            lambda action: self._send(snap, action, login_screen=True, in_front=in_front),
            self.input,
            in_front=in_front,
        ):
            if rotation is not None and rotation.all_low:
                rotation.all_low = False
                self.died = True  # on Stop: a restart would log the tired one in again
                self._fail_stop("every account is low on stamina: logged out")
            else:
                self._fail_stop("the account switch failed")
        self._paused_since = None
        return True

    # doc: docs/prs/stamina-switch.md#server-save
    def _relogin_after_save(self, snap: WorldState) -> None:
        """The server save logged the character out: the next ticks log it back in."""
        scripts = self.modules.scripts
        rotation = scripts.rotation if scripts is not None else None
        if scripts is None or rotation is None or not rotation.kicked_by_save(snap.screen_ok):
            return
        if scripts.start_relogin():
            self._release("server save")

    # -- pause / release / alert ---------------------------------------------

    # doc: docs/prs/pause-stop.md#stop-reads-only
    def _stand_stopped(self) -> None:
        """Stopped: let go of every key once, then only read the screen."""
        self._task = "Stopped"
        if not self._stop_released:
            self._stop_released = True
            cavebot = self.all_modules.cavebot
            if cavebot is not None:
                cavebot.release_walk_key()
            self._release("stop")
        self._paused_since = None

    # doc: docs/prs/pause-stop.md#pause-keeps-running
    def _pause(self, reason: str) -> None:
        """Enter (or stay in) PAUSED; alert once after ``pause_timeout``, never stop."""
        now = self._clock()
        if self._state is not BotState.PAUSED:
            self._enter_state(BotState.PAUSED, reason)
            self._release("pause")
        if self._paused_since is None:
            self._paused_since = now
            self._pause_alerted = False
        elif now - self._paused_since > self.config.pause_timeout and not self._pause_alerted:
            self._pause_alerted = True
            self._alert(
                f"paused for more than {self.config.pause_timeout:.0f}s ({reason}), still waiting"
            )

    def _close_covering_popup(self, snap: WorldState) -> None:
        """Close a popup once it has been open ``POPUP_ESC_SECONDS`` (a tutorial hint).

        Its button found (Ok / Journey on), the absolute clicker clicks it: the
        Targuna "Welcome to the Main Continent" window ignores Esc. Else Esc.
        Repeats every ``POPUP_ESC_SECONDS`` while it stays covered. Sent
        straight to the wire: the pause gate blocks :meth:`_send`.
        """
        now = self._clock()
        clicker = self.modules.clicker
        if not snap.popup_open:
            self._covered_since = None
            return
        if self._popup_clicking and clicker is not None:
            if clicker.step() is not None or not clicker.busy:
                self._popup_clicking = False
            return
        if self._covered_since is None:
            self._covered_since = now
        elif now - self._covered_since >= POPUP_ESC_SECONDS:
            covered_for, self._covered_since = now - self._covered_since, now
            if snap.hp_percent <= DEATH_POPUP_HP:
                self._popup_closed = (_tile(snap), now)
            if snap.popup_button is not None and clicker is not None and clicker.absolute:
                logger.info("popup open: click its button at %s", snap.popup_button)
                clicker.cancel()
                clicker.request(snap.popup_button, side=ClickSide.LEFT)
                self._popup_clicking = True
                clicker.step()
                return
            logger.info("popup open %.0fs: Esc to close it", covered_for)
            self.input.press_combo("esc")

    def _on_tick_error(self) -> None:
        """A tick raised: release + pause; stop after too many in a row."""
        self._consecutive_errors += 1
        self._pause("tick raised an exception")
        if self._consecutive_errors >= self.config.max_consecutive_errors:
            self._fail_stop(f"{self._consecutive_errors} consecutive tick exceptions")

    # doc: docs/prs/death-stop.md#death-stop
    def _died(self, snap: WorldState) -> bool:
        """True once the HP bar has read empty for ``DEATH_SECONDS`` in a row.

        Only after HP has read above 0 once: an uncalibrated bar reads 0 forever.
        At once when a popup is open too: that is "You are dead", and its Ok
        clicked away hid the death (2026-12-29). The same when the character is
        somewhere else after a popup was closed at low HP.
        """
        if self._popup_closed is not None and snap.screen_ok:
            (x, y, z), closed_at = self._popup_closed
            here = _tile(snap)
            if self._clock() - closed_at > DEATH_JUMP_SECONDS:
                self._popup_closed = None
            elif (0, 0, 0) not in (here, (x, y, z)) and (
                max(abs(here[0] - x), abs(here[1] - y)) > DEATH_JUMP_TILES
            ):
                self._popup_closed = None
                return True
        if snap.hp_percent > 0.0:
            self._hp_was_read = True
            self._hp_empty_since = None
            return False
        if not self._hp_was_read:
            return False
        if snap.popup_button is not None:
            return True
        now = self._clock()
        if self._hp_empty_since is None:
            self._hp_empty_since = now
        return now - self._hp_empty_since >= DEATH_SECONDS

    def _death_stop(self) -> None:
        """A death: release, screenshot; recover when set (and not stopped), else stop."""
        self._release("death")
        cavebot = self.all_modules.cavebot
        if cavebot is not None:
            cavebot.release_walk_key()
        if self.screen_grab is not None:
            from moonlight.extras.extras import save_screenshot

            try:
                logger.warning("screenshot saved: %s", save_screenshot(self.screen_grab()))
            except Exception:  # noqa: BLE001 - the stop matters more than the picture
                logger.exception("death screenshot failed")
        scripts = self.all_modules.scripts
        if scripts is not None:
            try:
                scripts.note_death()
            except OSError:
                logger.exception("the profile died on was not noted")
        died = "character died"
        recovery = self.death_recovery
        held = self.stopped or not self.live_mode
        why_not = "the bot is stopped" if held else "no blessing route set"
        if recovery is not None and not held:
            why_not = recovery.begin() or ""
        if not why_not:
            self._hp_empty_since = None
            self._alert(f"{died}: Ok, then the blessing route, then the hunt again")
            return
        self.died = True
        self._fail_stop(died if recovery is None else f"{died}, no recovery: {why_not}")

    # doc: docs/prs/death-recovery.md#death-recovery
    def _recover(self, snap: WorldState, recovery: DeathRecovery) -> None:
        """Dead: click Ok (Enter without the button) until the HP bar reads again."""
        self._task = "Dead: back to the temple"
        self._paused_since = None
        hp_read = snap.screen_ok and snap.hp_percent > 0.0
        clicker = self.modules.clicker

        def press_ok() -> None:
            if not snap.client_focused:
                return  # keys to another window: wait for the focus
            if snap.popup_button is not None and clicker is not None and clicker.absolute:
                logger.info("dead: click Ok at %s", snap.popup_button)
                clicker.cancel()
                clicker.request(snap.popup_button, side=ClickSide.LEFT)
                clicker.step()
            else:
                logger.info("dead: Enter (Ok)")
                self.input.press_combo("enter")

        if clicker is not None and clicker.busy:
            clicker.step()
        gave_up = recovery.step(hp_read, press_ok)
        if gave_up is not None:
            self.died = True
            self._fail_stop(gave_up)

    def _fail_stop(self, reason: str) -> None:
        self._release("failure stop")
        self._alert(f"loop stopping: {reason}")
        self._stop_event.set()

    def _release(self, why: str) -> None:
        """``release_all`` directly: ungated, never raises (safety path)."""
        try:
            self.input.release_all()
        except Exception:  # noqa: BLE001 - a failed release must not mask the stop
            logger.exception("release_all failed (%s)", why)

    def _alert(self, message: str) -> None:
        """Operator alert: always a log line, plus the sink (never raises)."""
        logger.warning("OPERATOR ALERT: %s", message)
        if self._alert_sink is not None:
            try:
                self._alert_sink(message)
            except Exception:  # noqa: BLE001
                logger.exception("alert sink failed")

    # -- state machine -----------------------------------------------------

    def _observe(self, snap: WorldState) -> None:
        """Run the per-tick decision modules (alarms, targeting, kill check)."""
        m = self.modules
        self._report_alarm(snap)
        self._report_module_alarm()
        self._pause_when_stuck(snap)
        self._flee_from_player(snap)
        if m.scripts is not None:
            m.scripts.log_stamina()
        selected = snap.selected_target
        if self._had_selection and selected is None and m.cavebot is not None:
            m.cavebot.on_target_killed()
        self._had_selection = selected is not None
        targeting = self._targeting()
        now = self._clock()
        self._target = None
        clicked_creature_in_the_way = (
            targeting is not None
            and targeting is m.stuck_targeting  # stuck: the cavebot right-clicks the one in the way
            and selected is None
            and self.hand.creature_click_pending(now)
        )
        if targeting is not None and not self._targeting_paused(now):
            if not clicked_creature_in_the_way:  # else its click may still select it
                self._target = targeting.decide(snap, now)
        if self._target is not None and self._target.kind == "pause":
            logger.info("%s: targeting paused %g s", self._target.reason, PAUSE_SECONDS)
            self._targeting_paused_until = now + PAUSE_SECONDS
            self._target = None
        if m.cavebot is not None:
            inputs = self.hand.inputs  # the cavebot walks by these
            inputs.targeting_paused = self._targeting_paused(now)
            # doc: docs/prs/near-targeting.md#targeting-script
            scripts = self.all_modules.scripts
            if self._state in (BotState.ATTACK, BotState.LOOT):
                m.cavebot.count_in_fight()
            off = scripts is not None and scripts.targeting_turned_off
            inputs.walk_past_monsters = off or m.cavebot.leaving
            # doc: docs/prs/near-targeting.md#fight-in-range
            judge = targeting or m.stuck_targeting
            inputs.fight_in_range = (
                judge.fight_in_range(snap, now) if judge is not None else bool(snap.monsters)
            )
            lures = targeting is not None and targeting.config.lure_monsters > 1
            if targeting is None or not lures or inputs.walk_past_monsters:
                self._lure.reset()
                inputs.luring_monsters = False
            else:
                inputs.luring_monsters = self._lure.holds(
                    targeting, snap, now, blocked=self.hand.stuck_on_creatures
                )
        names = Counter(mon.name for mon in snap.monsters)
        if m.attack_hotkeys is not None:
            # ponytail: one fewer monster named like the target while the
            # selection went, changed name or jumped to more HP (the client
            # may select the next one at once) = kill. A monster leaving the
            # battle list while the target stays selected is none. Use the
            # server-log OCR (perception/logocr.py) if it misfires.
            prev = self._last_target
            cur = snap.selected_target
            self._last_target = cur
            target_changed = (
                cur is None
                or prev is None
                or cur.name != prev.name
                or cur.hp_percent > prev.hp_percent
            )
            if prev is not None and (
                (names[prev.name] < self._last_names[prev.name] and target_changed)
                or (cur is None and not names[prev.name])
            ):
                m.attack_hotkeys.new_target()  # the client may select the next at once
        self._last_names = names
        if m.extras is not None:
            if m.chat is not None:
                cavebot = self.all_modules.cavebot
                m.chat.in_town = "pz" in m.extras.icons or (
                    cavebot is not None and cavebot.in_town_part()
                )
            m.extras.observe(snap)
            if m.extras.refill_due:
                self.hand.request_refill()  # a player stays: the next check goes to refill
        self._chat_tab_wanted = self._wanted_chat_tab()
        scripts = m.scripts
        if scripts is not None and scripts.refill_due():
            self.hand.request_refill()  # the stamina is low: to the depot's rotate

    def _flee_from_player(self, snap: WorldState) -> None:
        """A player attacks: alert, stop fighting monsters and walk on to the depot."""
        alarms = self.modules.alarms
        if not snap.attacked_by_player or alarms is None or not alarms.config.player_attack_alarm:
            return
        now = self._clock()
        new = now - self._attack_seen_at >= ATTACK_OVER_SECONDS
        self._attack_seen_at = now
        cavebot = self.modules.cavebot
        walks = cavebot is not None and cavebot.is_active()
        if walks:
            until = max(self._targeting_paused_until, now + FLEE_SECONDS)
            self._targeting_paused_until = until
        if not new:
            return
        self._alert("ALARM: a player attacks you" + (", going to the depot" if walks else ""))
        if self.modules.extras is not None:
            self.modules.extras.screenshot()
        if walks and cavebot is not None and cavebot.check_ahead():
            self.hand.request_refill()

    def _pause_when_stuck(self, snap: WorldState) -> None:
        """Five minutes in one place with the route on: Pause (healing goes on)."""
        cavebot = self.modules.cavebot
        if cavebot is None or not cavebot.is_active():
            self.stuck_watch.reset()
            return
        scripts = self.modules.scripts
        waiting = cavebot.standing_is_meant() or (
            scripts is not None and scripts.running is not None
        )
        if self.stuck_watch.stuck(self._clock(), _tile(snap), waiting=waiting):
            self.stuck_watch.reset()
            self.paused = True  # the GUI follows
            cavebot.release_walk_key()
            self._release("stuck")
            self._alert(
                f"stuck in one place for {STUCK_SECONDS / 60:g} minutes "
                f"({cavebot.describe()}): paused, only healing goes on. Start hunts again"
            )
            if self.all_modules.extras is not None:
                self.all_modules.extras.screenshot()

    def _targeting_paused(self, now: float) -> bool:
        return now < self._targeting_paused_until

    def _targeting(self) -> TargetingDecision | None:
        """``stuck_targeting`` while the cavebot is stuck on creatures, else ``targeting``."""
        m = self.modules
        if m.stuck_targeting and self.hand.stuck_on_creatures:
            return m.stuck_targeting
        return m.targeting

    # doc: docs/prs/pause-stop.md#action-order
    def _claims(self) -> list[Claim]:
        """Who may have the tick, highest first: the first that wants it wins.

        Kill, pause and the account switch are decided before these (they win
        over a stale state); healing and the loot ring ride along every tick.
        The claims without a state are the walking tier (MOVE or IDLE).
        """
        m = self.modules
        claims: list[Claim] = []
        if m.looting is not None:
            # each ringed corpse before the next target
            claims.append(Claim("loot first", m.looting.loot_first, self._loot, BotState.LOOT))
        claims.append(Claim("attack", self._wants_attack, self._attack, BotState.ATTACK))
        if m.looting is not None:
            claims.append(Claim("loot", m.looting.should_loot, self._loot, BotState.LOOT))
        if m.scripts is not None:
            claims.append(Claim("script", m.scripts.wants, self._script))
        if m.drop_items is not None:
            claims.append(Claim("drop", m.drop_items.wants, self._drop))
        if m.extras is not None:
            claims.append(Claim("extras", lambda _snap: True, self._extras))
        if m.chat is not None:
            claims.append(Claim("chat tab", self._chat_tab_free, self._chat_tab))
        claims.append(Claim("move", lambda _snap: self._state is BotState.MOVE, self._move))
        return claims

    def _decide_state(self, snap: WorldState) -> BotState:
        """The first claim with a state that wants the tick, else MOVE or IDLE.

        KILL is never returned here -- it is handled in :meth:`tick`
        before the snapshot, since it must win even over a stale state.
        """
        for claim in self._claims():
            if claim.state is not None and claim.wants(snap):
                return claim.state
        if self._move_provider is not None and self._move_provider(snap):
            return BotState.MOVE
        return BotState.IDLE

    def _wants_attack(self, snap: WorldState) -> bool:
        if self.hand.holds_attacks():
            return False  # a lure waypoint, or targeting off by a script: walk past monsters
        if self._targeting_paused(self._clock()):
            return False  # a lone unreachable target: walk on
        targeting = self._targeting()
        if targeting is not None:
            selected = snap.selected_target
            # doc: docs/prs/near-targeting.md#pick-on-screen
            return (
                self._target is not None
                or self._screen_click_tile is not None  # stand still until the click answers
                # a battle-list click too: the route walked off before its outline
                # showed and the monster was left (owner 2026-11-28)
                or self._select_click is not None
                or (selected is not None and not targeting.is_unreachable(selected))
            )
        # Perception only selects targets that are in range and attackable;
        # a nameless (unresolved) selection may be a player (F-01).
        return snap.selected_target is not None and bool(snap.selected_target.name)

    def _module_alarm(self) -> str | None:
        """A cavebot alarm (``"stuck"``, ``"lost"``, ...), or None."""
        alarm = getattr(self.modules.cavebot, "alarm", None)
        return f"cavebot alarm: {alarm}" if alarm else None

    def _report_module_alarm(self) -> None:
        """Alert once when the cavebot stops itself (stuck, lost).

        The stopped module only stops walking; healing and targeting go on.
        """
        alarm = self._module_alarm()
        if alarm is not None and alarm != self._reported_module_alarm:
            self._alert(alarm)
        self._reported_module_alarm = alarm
        cavebot = self.modules.cavebot
        if cavebot is not None and isinstance(notice := getattr(cavebot, "notice", None), str):
            cavebot.notice = None
            self._alert(notice)

    def _report_alarm(self, snap: WorldState) -> None:
        """Alert once per new alarm (HP, player, PM) and save a screenshot.

        An alarm only reports: walking, attacking and looting go on.
        # doc: docs/prs/extras.md#alarms
        """
        m = self.modules
        reason = (m.alarms.decide(snap) if m.alarms is not None else None) or (
            m.extras.alarm() if m.extras is not None else None
        )
        if reason is not None and reason != self._reported_alarm:
            self._alert(f"ALARM: {reason}")
            if m.extras is not None:
                m.extras.screenshot()
        self._reported_alarm = reason

    def _transition_reason(self, snap: WorldState, new_state: BotState) -> str:
        """Short human-readable reason for a transition (for logs)."""
        match new_state:
            case BotState.ATTACK:
                if self._target is not None and self._target.kind == "select_on_screen":
                    return f"click {self._target.reason}"
                if self._target is not None:
                    return f"select row {self._target.battle_list_row} ({self._target.reason})"
                name = snap.selected_target.name if snap.selected_target is not None else "?"
                return f"target: {name}"
            case BotState.LOOT:
                return "loot pending"
            case BotState.MOVE:
                return "waypoint route active"
            case BotState.IDLE:
                return "no action needed"
            case _:
                return "n/a"

    def _enter_state(self, new_state: BotState, reason: str) -> None:
        old = self._state
        self._state = new_state
        self._state_transitions[new_state] = self._state_transitions.get(new_state, 0) + 1
        logger.info("state %s -> %s (%s)", old.value, new_state.value, reason)
        if old is BotState.PAUSED:
            logger.info("resumed after pause")
        if new_state is BotState.ATTACK and self.modules.clicker is not None:
            self.modules.clicker.cancel()  # drop a walk click; the select click goes first
        if self.all_modules.cavebot is not None:
            self.all_modules.cavebot.release_walk_key()  # only MOVE walks
        if new_state is BotState.MOVE and old in (BotState.ATTACK, BotState.LOOT):
            self._fight_ended_at = self._clock()
        if new_state is BotState.MOVE and self.modules.cavebot is not None:
            # fight/loot time is not "stuck" (F-06)
            self.modules.cavebot.resume(after_fight=old in (BotState.ATTACK, BotState.LOOT))

    # -- actions -------------------------------------------------------------

    def _dispatch(self, snap: WorldState) -> None:
        self._task = _TASKS.get(self._state, "Idle")
        if self._state is BotState.KILL:
            self._act_kill()
            return
        # Healing continues through every state.
        healing = self.modules.healing
        healed = healing is not None and self._heal(snap)
        if healed:
            self._task = "Healing"
            if self._state is not BotState.ATTACK:
                return
        looting = self.modules.looting
        if not healed and looting is not None and looting.ring_due(RING_REACH, snap):
            self._send(snap, looting.press_ring)  # then carry on with this tick
        # doc: docs/prs/pause-stop.md#action-order
        # Healing, then the fight and loot, then scripts, extras and walking.
        self.hand.moving = self._state is BotState.MOVE
        if self._state in (BotState.ATTACK, BotState.LOOT) and self.modules.cavebot is not None:
            self.modules.cavebot.note_fight_tile()  # waypoints the fight came near
        match self._state:
            case BotState.ATTACK:
                # doc: docs/prs/near-targeting.md#same-tick
                self._act_attack(snap)  # on a heal tick too: each has its own cooldown
                # Not on a tick that sent a heal. "Never while a heal is due" kept the
                # ring off for a whole fight on low mana: a mana potion was due every
                # tick (owner 2026-12-02); the potion's own cooldown leaves gaps.
                if self.modules.extras is not None and not healed:
                    self._extra(snap, only_haste=True)
            case BotState.LOOT:
                self._act_loot(snap)
            case BotState.MOVE | BotState.IDLE:
                send: Send = lambda action: self._send(snap, action)  # noqa: E731
                for claim in self._claims():
                    if claim.state is None and claim.wants(snap):
                        if claim.act(snap, send) is not False:
                            return

    def _send(
        self,
        snap: WorldState,
        action: Callable[[], object],
        *,
        heal: bool = False,
        login_screen: bool = False,
        in_front: bool | None = None,
    ) -> bool:
        """Gate one input action; the wire limiter paces its commands.

        Never sends input unless the snapshot has both ``client_focused``
        and ``screen_ok`` True. The action only runs when its first wire
        command can be paid for (so a module never records a cast that
        was not sent); every command it issues pays one token at the wire
        (:class:`~moonlight.core.safety.RateLimitedInput`), surplus commands are dropped.
        Non-*heal* actions leave one token in reserve so heals never wait
        behind them. A *login_screen* action (the account switch) needs only
        ``client_focused``: the login screen never reads as ``screen_ok``.
        A *heal* needs only ``bars_ok``, :meth:`_fight_in_place` only ``battle_ok``:
        they go on while the layout does not fit.
        *in_front* (the client window in front) replaces ``client_focused``
        when given.
        An *action* returning ``False`` (a module declined to send) or
        losing a command to the limit is not counted as sent.
        """
        if self._kill_event.is_set() or self._held_back(heal):
            return False
        focused = snap.client_focused if in_front is None else in_front
        off_layout = (heal and snap.bars_ok) or (self._in_place and snap.battle_ok)
        if not (focused and (snap.screen_ok or login_screen)) and not off_layout:
            self._actions_dropped_unfocused += 1
            return False
        wire = self.input
        wire.reserve = 0.0 if heal else 1.0
        # Peek (acquire 0): is one token free above the reserve?
        if not self._rate_limiter.try_acquire(0.0, reserve=wire.reserve + 1.0):
            self._actions_dropped_rate += 1
            return False
        dropped = wire.dropped
        try:
            result = action()
        finally:
            wire.reserve = 1.0
            if self._held_back(heal):
                self._release("a hold came in during the action")
        if wire.dropped > dropped:
            self._actions_dropped_rate += 1
            return False
        if result is False:
            return False
        self._actions_sent += 1
        return True

    def _held_back(self, heal: bool) -> bool:
        return self.stopped or not self.live_mode or (self.healing_only and not heal)

    def _act_kill(self) -> None:
        """KILL: release all inputs (ungated, even when unfocused) and stop."""
        self._release("kill switch")
        self._stop_event.set()

    def _heal(self, snap: WorldState) -> bool:
        """Healing module: send each decided key; True when any was sent."""
        healing = self.modules.healing
        assert healing is not None
        sent = False
        for action in healing.decide(snap):
            if self._send(snap, partial(healing.send, action, self.input), heal=True):
                sent = True
        return sent

    def _heal_meanwhile(self) -> None:
        """A heal in the middle of a long tick (a search for a way), by a fresh look."""
        now = self._clock()
        if now - self._healed_meanwhile_at < HEAL_MEANWHILE_SECONDS or self.stopped:
            return
        self._healed_meanwhile_at = now
        refresh = getattr(self._perceive, "refresh_bars", None)
        if refresh is None or self.modules.healing is None or not self.state.snapshot().screen_ok:
            return
        if refresh():
            self._heal(self.state.snapshot())

    def _fight_in_place(self, snap: WorldState) -> None:
        """Attack by keys alone while the layout does not fit: no click and no step.

        Owner 2027-01-02: attacking should not stop either. The client goes on hitting
        the selected monster; this adds the spells and the next target.
        """
        targeting, now = self._targeting(), self._clock()
        if targeting is None or self.hand.holds_attacks() or self._targeting_paused(now):
            return
        self._in_place = True
        try:
            if snap.selected_target is not None:
                self._picks_in_place = 0
                self._press_attack_hotkey(snap, targeting, now)
                return
            if self._picks_in_place > len(snap.monsters) + _NEXT_TARGET_EXTRA_PRESSES:
                return  # no outline seen after all these: another press only switches targets
            first = targeting.first_to_attack(snap)
            key = targeting.config.next_target_hotkey
            # The key takes the top row: never one that is ignored or a player.
            if not key or first is None or first.battle_list_row != 0 or now < self._next_pick_at:
                return
            if self._send(snap, lambda: self.input.press_combo(key)):
                self._next_pick_at = now + random_delay(_NEXT_TARGET_WAIT)
                self._picks_in_place += 1
                if self.modules.attack_hotkeys is not None:
                    self.modules.attack_hotkeys.new_target()
        finally:
            self._in_place = False

    def _extra(self, snap: WorldState, only_haste: bool = False) -> bool:
        """Extras: press the due hotkey (food, ring, amulet, haste, buff); True when sent."""
        extras = self.modules.extras
        assert extras is not None
        if self.modules.cavebot is not None and self.modules.cavebot.talking:
            return False  # 2026-12-29: haste in the middle of a shop search emptied it
        key = extras.due(
            walking=self._state is not BotState.IDLE,
            only_haste=only_haste,
            mana=snap.mp_points,
            fighting=self._state is BotState.ATTACK,
            hp=snap.hp_percent,
        )
        if key is None or not self._send(snap, lambda: self.input.press_combo(key)):
            return False
        extras.pressed(key)
        return True

    def _act_attack(self, snap: WorldState) -> None:
        """ATTACK: click the battle-list row targeting chose, one click at a time.

        A click is in flight while the clicker is busy, and after it is sent
        until the row shows as selected or ``_SELECT_OUTLINE_WAIT`` passes.
        A ``step_closer`` or ``step_away`` action presses one walk key. Only once the
        selection matches targeting's choice does an attack hotkey go out.
        """
        targeting, clicker = self._targeting(), self.modules.clicker
        if targeting is None:
            return
        if clicker is None:
            raise RuntimeError("targeting is wired without a clicker")
        drop = self.modules.drop_items
        if drop is not None and drop.mid_drag:
            # doc: docs/prs/drop-items.md#drop-in-fights
            # The button is down or about to be: finish the drag before any click.
            self._send(snap, lambda: drop.step(snap))
            return
        if self._target is not None and self._target.kind == "deselect":
            if self._send(snap, lambda: self.input.press_combo("esc")):
                logger.info("targeting: %s (esc)", self._target.reason)
            return
        if self._target is not None and self._target.kind in ("step_closer", "step_away"):
            key = WALK_KEYS[self._target.step]
            if self._send(snap, lambda: self.input.press_combo(key)):
                self._chase_step_at = self._clock()
                self._chase_steps_sent += 1
                logger.info("targeting: %s (%s)", self._target.reason, key)
            return
        now = self._clock()
        if clicker.busy:
            if self._battle_list_moved_under_the_click():
                clicker.cancel()  # judged as "cancelled before it went out" next tick
                return
            self._send(snap, lambda: self._step_click(clicker, now))
            return
        if self._select_click is not None:
            row, retry_at = self._select_click
            selected = snap.selected_target
            outline_shows = selected is not None and (row == -1 or selected.battle_list_row == row)
            if retry_at is None:  # cancelled before it went out: nothing to judge
                self._screen_click_tile = None
            elif not outline_shows and now < retry_at:
                return
            elif not outline_shows and row != -1:
                logger.info(
                    "targeting: no outline on battle-list row %d (selected: %s)",
                    row,
                    "none" if selected is None else f"row {selected.battle_list_row}",
                )
            if outline_shows:
                self._next_target_presses = 0
            self._select_click = None
        if self._check_screen_click(snap, targeting, now):
            return
        if self._target is None:
            self._press_attack_hotkey(snap, targeting, now)
            selected = snap.selected_target
            chasing = now - self._chase_step_at < CHASE_HOLDS_DROP_SECONDS or (
                selected is not None and selected.hp_percent <= RUNNING_HP
            )
            if drop is not None and not chasing and drop.wants(snap):
                # The target is attacked and the mouse is free: drop meanwhile.
                self._send(snap, lambda: drop.step(snap))
            return
        if self._target.kind == "select" and self._select_by_key(snap, targeting, now):
            return
        row = self._target.battle_list_row
        if self._target.kind == "select_on_screen":
            if snap.game_view_sliding:
                # doc: docs/prs/near-targeting.md#click-when-standing
                return  # the walk key is let go: click the first still frame
            point, side = targeting.slot_center(self._target.creature_slot), ClickSide.RIGHT
            tile: tuple[int, int, int] | None = self._target.creature_tile
        else:
            point, side, tile = targeting.row_click_point(row), ClickSide.LEFT, None

        def click() -> bool | None:
            clicker.request(point, side=side)
            self._select_click = (row, None)
            self._screen_click_tile = tile
            self._click_frame_at = self._tick_started
            if self.modules.attack_hotkeys is not None:
                self.modules.attack_hotkeys.new_target()
            return self._step_click(clicker, now)

        if self._send(snap, click):
            logger.debug("select click row %d at %s", row, point)

    def _select_by_key(self, snap: WorldState, targeting: TargetingDecision, now: float) -> bool:
        """Press the client's "Attack Next Target" key toward the picked row.

        The key steps through the battle list in order, so it may take a few
        presses; after one more than the list holds the row is clicked.
        True when the key took this tick's turn.
        """
        assert self._target is not None
        key = targeting.config.next_target_hotkey
        if not key or self._next_target_presses > len(snap.monsters) + _NEXT_TARGET_EXTRA_PRESSES:
            return False
        row = self._target.battle_list_row
        selected = snap.selected_target
        if row != (0 if selected is None else selected.battle_list_row + 1):
            # The key would first attack a monster above it (owner 2026-11-26:
            # unwanted monsters were hit on the way): click the row instead.
            return False
        if not self._send(snap, lambda: self.input.press_combo(key)):
            return True
        self._next_target_presses += 1
        self._select_click = (row, now + random_delay(_NEXT_TARGET_WAIT))
        if self.modules.attack_hotkeys is not None:
            self.modules.attack_hotkeys.new_target()
        logger.debug("next target key %s toward row %d", key, row)
        return True

    # doc: docs/prs/near-targeting.md#pick-on-screen
    def _check_screen_click(
        self, snap: WorldState, targeting: TargetingDecision, now: float
    ) -> bool:
        """After an on-screen select click: skip its tile when it selected nothing
        or an ignored monster (which Esc drops). True when the tile was skipped:
        this tick's action still points at it."""
        tile, self._screen_click_tile = self._screen_click_tile, None
        selected = snap.selected_target
        if tile is None:
            return False
        if selected is None:
            targeting.missed_tile(tile, now)
            return True
        if targeting.row_for(selected).ignore:
            if self._send(snap, lambda: self.input.press_combo("esc")):
                targeting.skip_tile(tile, now, f"{selected.name or '?'} is ignored")
            else:
                self._screen_click_tile = tile  # the limiter dropped Esc: retry next tick
            return True
        return False

    def _press_attack_hotkey(
        self, snap: WorldState, targeting: TargetingDecision, now: float
    ) -> None:
        """Press the attack hotkey for the selected target, once the screen shows its chase mode."""
        # doc: docs/prs/targeting.md#chase-mode
        attack_hotkeys = self.modules.attack_hotkeys
        selected = snap.selected_target
        if selected is None or selected.is_player:
            return
        row = targeting.row_for(selected)
        if row.ignore or targeting.is_unreachable(selected):
            return
        toggle = targeting.config.toggle_chase_hotkey
        # doc: docs/prs/attack-types.md#keep-distance
        # "follow" walks with the bot's own steps (through fields): the client's
        # chase stays off (owner 2026-12-02).
        wanted_chase_mode = "none"
        if snap.chase_mode is not None and snap.chase_mode != wanted_chase_mode:
            if toggle:
                # The attack key waits until the screen shows the toggled mode.
                if now >= self._chase_toggle_settles_at and self._send(
                    snap, lambda: self.input.press_combo(toggle)
                ):
                    # doc: docs/prs/human-timing.md#reaction
                    self._chase_toggle_settles_at = now + random_reaction(
                        CHASE_TOGGLE_SETTLE_SECONDS
                    )
                return
            if not self._warned_no_chase_toggle_key:
                logger.warning(
                    "chase mode is %r but %s's row wants %r: set the Toggle Chase Mode key",
                    snap.chase_mode,
                    selected.name,
                    wanted_chase_mode,
                )
                self._warned_no_chase_toggle_key = True
        if attack_hotkeys is None:
            return
        if attack_hotkeys.challenge_due(snap, now):
            self._send(snap, lambda: attack_hotkeys.send_challenge(self.input, now))
            return
        press = attack_hotkeys.decide(snap, row, now)
        if press is None:
            return
        # doc: docs/prs/attack-types.md#area-kinds
        if press.aim_slot is None:

            def cast() -> None:
                if press.turn_key:
                    self.input.press_combo(press.turn_key)  # face the wave's best side
                attack_hotkeys.send(press.hotkey, self.input, now)

            self._send(snap, cast)
            return
        clicker = self.modules.clicker
        if self._in_place:
            return  # aimed with the mouse: not on a layout that does not fit
        if clicker is None or not clicker.absolute:
            raise RuntimeError("on-a-tile attacks need the absolute clicker to aim the mouse")
        if snap.game_view_sliding:
            return  # aim at a still frame
        aim = clicker.to_wire(targeting.slot_center(press.aim_slot))

        def cast_on_tile() -> None:
            self.input.mouse_to(*aim)
            attack_hotkeys.send(press.hotkey, self.input, now)

        self._send(snap, cast_on_tile)

    # doc: docs/prs/near-targeting.md#moved-row
    def _battle_list_moved_under_the_click(self) -> bool:
        """A battle-list click not sent yet whose row no longer holds the pick.

        The rows reorder while the mouse travels; the old row may now hold an
        ignored monster or the current target (a click there stops the attack).
        """
        if self._select_click is None or self._select_click[0] == -1:
            return False
        row, retry_at = self._select_click
        if retry_at is not None:
            return False  # already clicked: the clicker only parks the cursor now
        target = self._target
        if target is not None and target.kind == "select" and target.battle_list_row == row:
            return False
        logger.info("battle list moved under the click on row %d, aiming again", row)
        return True

    def _step_click(self, clicker: ClickController, now: float) -> bool | None:
        """One clicker step; on the click, record what it did."""
        result = clicker.step()
        if result is True and self._select_click is not None:
            # doc: docs/prs/human-timing.md#select-retry
            wait = _SCREEN_OUTLINE_WAIT if self._select_click[0] == -1 else _SELECT_OUTLINE_WAIT
            retry_at = now + random_delay(wait)
            if self._select_click[0] == -1:
                logger.info(
                    "targeting: clicked at %s,%s,%s, %.0f ms after its frame",
                    *(self._screen_click_tile or (0, 0, 0)),
                    (self._clock() - self._click_frame_at) * 1000.0,
                )
            else:
                logger.info(
                    "targeting: clicked battle-list row %d, %.0f ms after its frame",
                    self._select_click[0],
                    (self._clock() - self._click_frame_at) * 1000.0,
                )
            self._select_click = (self._select_click[0], retry_at)
        return result

    def _act_loot(self, snap: WorldState) -> None:
        """LOOT: one looting step per tick (rate-limited: it presses keys)."""
        looting = self.modules.looting
        assert looting is not None

        self._send(snap, lambda: looting.step(snap))

    def _loot(self, snap: WorldState, _send: Send) -> None:
        self._act_loot(snap)

    def _attack(self, snap: WorldState, _send: Send) -> None:
        self._act_attack(snap)

    def _script(self, snap: WorldState, send: Send) -> None:
        """A user script's step instead of walking."""
        scripts = self.modules.scripts
        assert scripts is not None
        # A depot break is a script that only waits, for minutes.
        if scripts.idle and self._chat_tab_free(snap) and self._chat_tab(snap, send):
            return
        self._task = f"Script {scripts.running}"
        scripts.act(snap, send, self.input)

    def _drop(self, snap: WorldState, send: Send) -> None:
        """A drop-items round's step instead of walking."""
        drop = self.modules.drop_items
        assert drop is not None
        self._task = "Dropping items"
        drop.act(snap, send)
        # A low-cap round held the walk ~30 s with no haste (owner 2026-12-13).
        if self.modules.extras is not None and not drop.mid_drag:
            self._extra(snap, only_haste=True)

    def _extras(self, snap: WorldState, _send: Send) -> bool:
        return self._extra(snap)

    def _wanted_chat_tab(self) -> Tab | None:
        """The chat tab to click once the mouse is free, None without one."""
        m = self.modules
        if (
            m.chat is None
            or m.extras is None
            or not m.extras.config.chat_tabs
            or m.clicker is None
            or not m.clicker.absolute  # one tick a click: none is left to go out in a fight
            or m.cavebot is None
            or not m.cavebot.is_active()
        ):
            return None
        return self.tab_clicks.wanted(m.chat.tabs, m.chat.in_town, m.cavebot.potions_bought_at)

    def _chat_tab_held_by(self, snap: WorldState) -> str | None:
        """What keeps the mouse from a chat tab now: a fight, talk, drag or loot; None: free."""
        m, hand = self.modules, self.hand
        assert m.chat is not None and m.cavebot is not None and m.clicker is not None
        # Targeting off by a script (all of town on some routes) is no fight. Its range
        # check counts players and NPCs too: only the battle list tells of a monster.
        fight = hand.inputs.fight_in_range is not False and (
            not hand.inputs.walk_past_monsters or any(not mon.is_player for mon in snap.monsters)
        )
        busy = hand.busy
        if m.scripts is not None and m.scripts.idle and m.cavebot.waits_for_script:
            busy = m.clicker.busy  # a depot break: its waypoint holds the hand for minutes
        busy = busy or (m.drop_items is not None and m.drop_items.mid_drag)
        since_fight = self._clock() - self._fight_ended_at
        reasons = (
            (m.chat.tabs is not None and m.chat.tabs.chat_on, "the chat is on"),
            (m.cavebot.shopping, "the shop"),
            (snap.selected_target is not None, "a selected target"),
            (snap.attacked_by_player, "a player attacks"),
            (fight, "a monster is near"),
            (since_fight < AFTER_FIGHT_HOLD_SECONDS, "a fight just ended"),
            (m.cavebot.luring(), "a lure waypoint"),
            (busy, "a click, drag or talk goes on"),
            (hand.near_floor_change, "stairs or a rope spot are near"),
            (hand.loot_pending(snap), "loot is waiting"),
        )
        return next((why for holds, why in reasons if holds), None)

    def _chat_tab_free(self, snap: WorldState) -> bool:
        return self._chat_tab_wanted is not None and self._chat_tab_held_by(snap) is None

    def _report_held_chat_tab(self, snap: WorldState) -> None:
        """Log once what keeps a wanted chat tab click waiting."""
        now, tab = self._clock(), self._chat_tab_wanted
        if tab is None:
            if now - self._chat_tab_wanted_at > CHAT_TAB_HELD_SECONDS:
                self._chat_tab_holds.clear()  # else a look that did not tell, the wait goes on
            return
        if not self._chat_tab_holds:
            self._chat_tab_since, self._chat_tab_reported = now, False
        self._chat_tab_wanted_at = now
        # Free, and still not clicked: a claim before it had the tick.
        self._chat_tab_holds[self._chat_tab_held_by(snap) or f"busy with: {self._task}"] += 1
        if now - self._chat_tab_since > CHAT_TAB_HELD_SECONDS and not self._chat_tab_reported:
            self._chat_tab_reported = True
            logger.info(
                "chat log: the %s tab waits %.0f s for its click: %s",
                LOCAL if tab.name == LOCAL else "unread",
                now - self._chat_tab_since,
                self._chat_tab_holds.most_common(1)[0][0],
            )

    def _chat_tab(self, _snap: WorldState, send: Send) -> bool:
        """Click the unread private message's tab, or Local Chat again; False: it did not go out."""
        clicker, tab = self.modules.clicker, self._chat_tab_wanted
        assert clicker is not None and tab is not None

        def click() -> bool:
            clicker.request(tab.centre)
            done = clicker.step() is True
            if not done:
                clicker.cancel()  # never left waiting: a fight may start
            return done

        if not send(click):
            return False
        self.tab_clicks.clicked(tab)
        self._chat_tab_wanted = None
        self._chat_tab_holds.clear()
        return True

    def _move(self, snap: WorldState, _send: Send) -> None:
        self._act_move(snap)

    def _act_move(self, snap: WorldState) -> None:
        """MOVE: hand control to the waypoint runner (T22).

        The step is gated (focus/screen_ok); its clicks/keys pay at the
        wire limiter like every other command (F-20).
        """
        cavebot = self.modules.cavebot
        self._task = f"Walking to waypoint {cavebot.route.current + 1}" if cavebot else "Walking"
        if self._move_action is None:
            return
        if self._next_monster_coming(snap):
            self._task = "Waiting for the next monster"
            return
        if self._send(snap, self._move_action):
            logger.debug("move: waypoint step")

    def _next_monster_coming(self, snap: WorldState) -> bool:
        """Just back from a fight and a monster to attack is on the battle list."""
        if self._clock() - self._fight_ended_at >= AFTER_FIGHT_HOLD_SECONDS:
            return False
        targeting = self._targeting()
        if targeting is None or self.hand.holds_attacks():
            return False
        return any(
            not m.is_player and not targeting.row_for(m).ignore and not targeting.is_unreachable(m)
            for m in snap.monsters
        )

    # -- stats and lifecycle -------------------------------------------------

    def _record_tick_time(self, t0: float) -> None:
        elapsed = self._clock() - t0
        self._tick_time_total += elapsed
        if elapsed > self._tick_time_max:
            self._tick_time_max = elapsed
        if elapsed >= SLOW_TICK_SECONDS:
            logger.info(
                "slow tick: %.0f ms (screen reading %.0f ms) in %s",
                elapsed * 1000.0,
                self._perceive_time * 1000.0,
                self._state.name.lower(),
            )
        start, ticks, total, perceive, longest = self._timing_window
        ticks, total = ticks + 1, total + elapsed
        perceive, longest = perceive + self._perceive_time, max(longest, elapsed)
        now = self._clock()
        if now - start >= TIMING_LOG_SECONDS:
            if start:
                logger.info(
                    "tick timing: %d ticks, avg %.1f ms (screen reading %.1f ms), max %.1f ms",
                    ticks,
                    total / ticks * 1000.0,
                    perceive / ticks * 1000.0,
                    longest * 1000.0,
                )
            self._timing_window = (now, 0, 0.0, 0.0, 0.0)
        else:
            self._timing_window = (start, ticks, total, perceive, longest)
        self._log_idle(now)

    # doc: docs/prs/idle-log.md#idle-log
    def _log_idle(self, now: float) -> None:
        """Every ``IDLE_LOG_SECONDS`` with no input sent, log why the bot stands
        (a start sat idle with no log line at all, 2026-11-27)."""
        if self._idle_mark is None or self._actions_sent != self._idle_mark[1]:
            self._idle_mark = (now, self._actions_sent)
            return
        since, sent = self._idle_mark
        if now - since < IDLE_LOG_SECONDS:
            return
        self._idle_mark = (now, sent)
        try:
            reason = self.idle_reason()
        except Exception as exc:  # noqa: BLE001 - a log line must never stop the bot
            reason = f"unknown ({exc!r})"
        logger.info("idle %.0f s, no input sent: %s", now - since, reason)

    def idle_reason(self) -> str:
        """What holds the bot: Stop, Pause, the state, the cavebot and its waypoint."""
        parts = [f"state {self._state.value}", f"task {self._task_text()!r}"]
        if self.stopped:
            parts.append("Stop pressed")
        if not self.live_mode:
            parts.append("live mode off")
        if self.paused:
            parts.append("Pause on (cavebot and targeting off)")
        cavebot = self.all_modules.cavebot
        if cavebot is None:
            parts.append("no cavebot")
        else:
            parts.append(cavebot.describe())
        scripts = self.all_modules.scripts
        if scripts is not None and scripts.targeting_turned_off:
            parts.append("targeting off by script")
        return ", ".join(parts)

    def _shutdown(self) -> None:
        if self._f12_monitor is not None:
            self._f12_monitor.stop()
        self.live_mode = False
        self._release("loop stopped")
        try:
            # Stops the Arduino heartbeat so the firmware watchdog can fire.
            self.input.close()
        except Exception:  # noqa: BLE001
            logger.exception("closing the input backend failed")
        # doc: docs/prs/auto-calibration.md#x-connections
        for close in self.on_shutdown:
            try:
                close()
            except Exception:  # noqa: BLE001
                logger.exception("closing %r failed", close)
        uptime = 0.0
        if self._start_time is not None:
            uptime = self._clock() - self._start_time
        logger.info(
            "loop stopped: ticks=%d uptime=%.2fs state=%s",
            self._tick_count,
            uptime,
            self._state.value,
        )

    @staticmethod
    def _validate_config(cfg: LoopConfig) -> None:
        if cfg.tick_rate <= 0:
            raise ValueError("tick_rate must be > 0")
        if cfg.max_actions_per_second <= 0:
            raise ValueError("max_actions_per_second must be > 0")
        if cfg.pause_timeout <= 0.0 or cfg.max_consecutive_errors < 1:
            raise ValueError("pause_timeout must be > 0 and max_consecutive_errors >= 1")

    def get_stats(self) -> dict[str, object]:
        """Performance and safety stats for the GUI and the T30 report."""
        uptime = 0.0
        if self._start_time is not None:
            uptime = self._clock() - self._start_time
        ticks = self._tick_count
        return {
            "state": self._state.value,
            "tick_count": ticks,
            "current_task": self._task_text(),
            "uptime_seconds": round(uptime, 3),
            "avg_tick_time_ms": (
                round(self._tick_time_total / ticks * 1000.0, 3) if ticks else 0.0
            ),
            "max_tick_time_ms": round(self._tick_time_max * 1000.0, 3),
            "actions_sent": self._actions_sent,
            "actions_dropped_rate_limit": self._actions_dropped_rate,
            "actions_dropped_unfocused": self._actions_dropped_unfocused,
            "state_transitions": {s.value: n for s, n in self._state_transitions.items()},
            "kill_switch_active": self.kill_switch_active,
            "stop_requested": self.stop_requested,
            "stamina_minutes": (
                None if self.modules.scripts is None else self.modules.scripts.last_stamina_minutes
            ),
        }

    def _task_text(self) -> str:
        left = self._targeting_paused_until - self._clock()
        if left > 0:
            return f"{self._task} (targeting paused {math.ceil(left)} s)"
        return self._task

    def reset_stats(self) -> None:
        """Zero all counters (tests, UI reset button)."""
        self._tick_count = 0
        self._actions_sent = 0
        self._actions_dropped_rate = 0
        self._actions_dropped_unfocused = 0
        self._tick_time_total = 0.0
        self._tick_time_max = 0.0
        self._state_transitions = {}
        self._reported_alarm = None

    def __enter__(self) -> GameLoop:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop("context exited")
