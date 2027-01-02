"""Cavebot movement (T22).

Waypoint execution: walk/rope/shovel/ladder/stairs/label/goto/check/say/key, stuck detection.
Waypoint format: ``data/waypoints/README.md``.

How a route is executed (one :meth:`Cavebot.step` per 20 Hz loop tick,
wired into ``loop.py`` as ``move_provider=lambda _s: bot.is_active()`` and
``move_action=bot.step``):

* **Position**: read from ``WorldState.position`` -- perception owns the
  one minimap tracker (seeded with an absolute start position, F-03); the
  cavebot never captures or tracks on its own. ``(0, 0, 0)`` (unknown)
  means no action this tick (fail closed); the stuck timer keeps running.
* **Walking**: the minimap is 1 px = 1 tile with the player at its center,
  so the bot clicks the minimap at ``center + (dx, dy)`` (clamped to the
  radar) and lets the client's auto-walk path there. The click is re-issued
  only after the player has stood still for ``reclick_interval`` seconds.
  With ``walk_keys`` on, the bot holds one WSAD key per step instead:
  the first step of a shortest path on the walk-cost map
  (:mod:`moonlight.cavebot.pathing`), or straight at the waypoint without
  map data. The key stays down while the next step goes the same way, so
  the client walks on without a pause; a turn lets go of it and holds the
  new one, and standing still (a target, stuck, a floor change, stop)
  lets go. The next key goes once the position changed, or after
  ``_KEY_RETRY`` seconds. A key that did not move the player is pressed
  once more (a lag looks the same); a second miss marks its target tile
  blocked (a player, an NPC, a creature) for ``_BLOCK_TTL``
  seconds and the path is searched again around every blocked tile. The
  sidestep below is for minimap clicks only.
* **Creatures** (``walk_keys``): every WSAD key is preceded by a
  health-bar scan of the game grid (:mod:`moonlight.perception.creatures`);
  creature tiles are walked around when that costs at most ``_DETOUR`` more
  steps (no guess where a creature steps next: it closed 2-wide corridors).
  The view scrolls for ``_VIEW_SETTLE`` after a step: on the tick the
  position changed it still shows the previous tile, so the scan is mapped
  from there; later ticks in the scroll keep that scan. The path search
  also steps diagonally (Q/E/Z/C) where that is the cheaper way past.
  **Stuck** means no way around the creatures and bumped tiles, or a way
  around over ``_DETOUR`` steps longer, with monsters in the battle list,
  within ``_STUCK_WINDOW`` seconds of a bump (before one it walks the short
  way and bumps first: the scan can be a tile off): it sets
  :attr:`Cavebot.stuck_on_creatures`, stands still and right-clicks the
  first creature on the way; the loop then targets with every monster
  attacking (spells and area rules included), the top row only if that click
  selected nothing, and calls :meth:`Cavebot.on_target_killed` after each
  kill, so the cavebot looks for a way again over the tiles it bumped too.
  While a target is selected it stands still, whatever selected it, and
  walks on once nothing is (or while :attr:`Cavebot.targeting_paused`).
  A creature on the waypoint's own tile (a ``stand`` on its exact sqm)
  is stuck too once bumped, with any monster listed, even one targeting
  ignores: it is right-clicked and fought.
  Stuck after a bump with nothing to fight and no way over tiles not bumped
  yet: the waypoint is skipped, and the next ones in route order, until one
  on this floor has such a way; none: it stands still and retries the
  blocked tiles every ``_BLOCKED_RETRY`` seconds (a player in the only
  path), walking on once one is free.
* **Echo raids** (``walk_keys``): the same scan finds echo raid triggers;
  :mod:`moonlight.cavebot.echo_raids` decides whether they are avoided or
  walked to and clicked. Triggers are read only from a settled view
  (``_VIEW_SETTLE``), never mid-step.
* **Arrival**: within 1 tile (Chebyshev distance) of the waypoint on the
  same floor; ``node`` within 3 tiles, ``stand`` and ``rope`` only on the
  exact tile (a rope after standing still there ``_ROPE_SETTLE`` s).
  ``walk``/``node``/``stand``/``lure`` are then done (``lure`` walks with
  attacking off, see :meth:`Cavebot.luring`); ``rope``/``shovel``/``ladder`` click
  the waypoint's tile in the game grid (15x11 tiles, player at slot (7, 5))
  and wait for the expected floor change (rope: z - 1, shovel: z + 1,
  ladder: up or down, so a sewer grate is a ``ladder`` too), retrying
  every ``reclick_interval``. ``stairs`` walks onto the
  exact tile and is done when the floor changes, up or down. ``step``
  (docs/prs/steps.md#step-waypoint) walks onto the exact tile, presses its
  label's walk key once, never again, holds 0.5 s and is done, wherever that
  step led (a hole, a teleport, stairs). Arrow-key paths never cross the
  tiles of ``stairs`` and ``shovel`` waypoints, the tile a ``step`` presses
  into, or a tile that moved the player elsewhere when walked onto
  (docs/prs/steps.md#floor-change-tiles); such a tile is only ever the goal.
* **Tiles of label, goto, check and hand actions**: added in Route they
  have the tile the character stood on; the bot walks onto it first, then
  does the action. Old routes have them positionless (x, y, z 0): done
  where the bot stands.
* **label / goto**: ``label`` is a jump target; ``goto`` jumps to the
  waypoint after the named label (route loops).
* **check**: jumps like ``goto`` when refill is due (``supplies_low``: free
  cap or potions under their settings, or :attr:`Cavebot.refill_now` set,
  which the jump clears); otherwise it goes on to the next waypoint. The
  town trip is a section behind a label that ends in a ``goto`` back to
  the hunt.
* **say / key**: ``say`` turns the chat on with its button, types its label,
  presses Enter and turns the chat off again for WASD (:func:`say_steps`);
  with no screen to look at, Enter opens the chat. ``key`` presses its label
  as a hotkey. One key per tick (a key the wire limiter drops is sent again),
  then the route holds 1 s so NPC answers and windows land.
* **wait**: holds the route for its label's seconds.
* **finddepo**: once its tile is in view it finds the depot lockers in the
  game view (:mod:`moonlight.cavebot.town`) and walks to the nearest free
  tile next to one (no creature or player, walkable). None free: it walks on
  to its tile and waits there, looking again every few seconds, with alarm
  ``"depot_taken"`` after 5 min.
* **deposit**: right-clicks the locker ``finddepo`` picked until the stash
  is on screen, then drags each item of the deposit list (*deposit_pictures*)
  from the open backpacks onto the stash, one stack at a time, until none is
  left (owner 2026-12-02: only the listed items go in). The locker window
  stays open.
* **bank**: on its tile, talks to the banker (chat off, Shift+F11 for the
  NPCs tab, chat on): ``hi``, ``deposit all``, ``yes`` with a short random
  pause after each, then the chat off. A chat
  button that will not switch is clicked again; alarm ``"bank"`` after 3 min.
* **trade**: on its tile, talks ``hi``, ``trade`` like ``bank`` and waits up
  to 3 s for the trade window (else talks again), clicks Buy, then buys each
  row of the route's buy list: search the name, pick the first result, drag
  the amount slider to the row's percent, Buy. A health or mana potion whose
  action-bar total did not go up is bought once more, then the trade moves on.
  Alarm ``"trade"`` after 3 min.
* **boat** (docs/prs/boat.md#boat-waypoint): its tile is a travel NPC's
  home sqm from ``data/travel_npcs.csv``, its label the destination said to
  him (``venore``). Once that sqm is in view it reads the names above the
  health bars (:mod:`moonlight.perception.npc_names`, off the tick on a
  worker thread), ring by ring outward from the player, walks next to the
  captain (again each look: he wanders), talks ``hi``, the destination,
  ``yes`` like ``bank``, and is done once the player is within 10 sqm of a
  travel NPC of the destination. No captain in ``_BOAT_TIMEOUT`` s, not next
  to him that long after, or no landing that long after the talk: the route
  stops with alarm ``"boat"`` and a screenshot in ``logs/boat``.
* **script**: runs the user script named by its label
  (:mod:`moonlight.scripts.scripts`); the route holds until it ends.
* **End of route**: a hunting route starts over at waypoint 0; a route
  with ``loop`` off completes and the cavebot stops.
* **Blocked** (an NPC in the way): after ``sidestep_after`` seconds without
  moving, the bot clicks (or with ``walk_keys`` steps onto) the tile left of
  its walking direction, then
  ``sidestep_after`` later the tile right of it. Once it moves again after a
  sidestep, a ``walk`` waypoint is skipped; any other waypoint is retried.
* **Stuck**: position unchanged for ``stuck_timeout`` seconds ->
  :attr:`Cavebot.alarm` is set to ``"stuck"`` (the operator is alerted) but
  the route keeps trying; the alarm clears once it moves. The loop calls
  :meth:`Cavebot.resume` whenever MOVE is (re)entered, so time spent in a
  fight/loot/pause never counts as "stuck" (F-06).
* **Unexpected floor change** (z differs from what the route expects): the
  route re-syncs to the next waypoint on the new floor. With no waypoint on
  that floor it raises alarm ``"lost"`` and waits: a misread floor (right
  after a pause) comes back, and the route goes on from where it was.

Runtime failures never raise from :meth:`step` (an exception would kill
the loop); they stop the route and set :attr:`alarm`.
"""

from __future__ import annotations

import functools
import json
import logging
import random
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import numpy as np

from moonlight.cavebot.boat import BoatStep, BoatTrip, save_shot
from moonlight.cavebot.echo_raids import EchoRaids
from moonlight.cavebot.floor_changes import load_confirmed, record_confirmed
from moonlight.cavebot.npc_places import npc_places
from moonlight.cavebot.pathing import CostMap, next_step
from moonlight.cavebot.route import (
    HAND_ACTIONS,
    JUMP_ACTIONS,
    NO_TILE,
    WALK_KEYS,
    Route,
    Waypoint,
    has_tile,
    npc_talk,
    walked_tiles,
)
from moonlight.cavebot.route_plan import TOWN_ACTIONS, FloorChange, FloorMap
from moonlight.cavebot.town import (
    STASH,
    TRADE,
    find_chat,
    find_item_row,
    find_lockers,
    find_picture,
    item_picture,
    pick_locker,
)
from moonlight.cavebot.travel import TravelNpc, captain_at
from moonlight.core.hand import TickInputs
from moonlight.core.potion_tier import PotionTier
from moonlight.core.random_delay import random_delay, typing_gap
from moonlight.core.state import Position, WorldState
from moonlight.hardware.clicker import ClickController
from moonlight.hardware.input import ClickSide, InputBackend
from moonlight.perception import gear
from moonlight.perception.creatures import PLAYER_SLOT, find_creatures
from moonlight.perception.gear import MUST_WEAR
from moonlight.perception.gold import read_gold, read_price
from moonlight.perception.minimap import Rect

if TYPE_CHECKING:
    from moonlight.scripts.scripts import ScriptRunner

__all__ = [
    "GAME_GRID_COLS",
    "GAME_GRID_ROWS",
    "Cavebot",
]

logger = logging.getLogger(__name__)


def _load_progress() -> dict[str, object]:
    """Route name -> the last waypoint reached (:data:`ROUTE_PROGRESS_FILE`)."""
    try:
        data = json.loads(ROUTE_PROGRESS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def saved_waypoint(route: str) -> int | None:
    """The last waypoint the cavebot reached on *route* (0-based), kept across restarts."""
    index = _load_progress().get(route)
    return index if isinstance(index, int) else None


def _save_progress(route: str, index: int) -> None:
    data = _load_progress()
    if data.get(route) == index:
        return
    data[route] = index
    try:
        ROUTE_PROGRESS_FILE.parent.mkdir(parents=True, exist_ok=True)
        ROUTE_PROGRESS_FILE.write_text(json.dumps(data), encoding="utf-8")
    except OSError as exc:
        logger.warning("cavebot: route progress not saved: %s", exc)


#: After a detour the route goes on to the waypoint it was walking to when
#: that one is at most this many tiles away (else from the nearest one).
RESUME_TILES = 50
#: No items dropped this close to the route's next floor change ...
_NO_DROP_TILES = 6
#: ... among this many waypoints from the current one (stands before a rope).
_NO_DROP_LOOKAHEAD = 4
#: Drops walk on to a ``stand`` waypoint until this many tiles from it.
_STAND_DROP_TILES = 1
#: A waypoint skipped as unreachable this many times ...
UNREACHABLE_LOOP_TIMES = 3
#: ... within this many seconds halts the route with an alarm: the skip only loops.
UNREACHABLE_LOOP_SECONDS = 300.0
#: The first unreachable loop in this many seconds searches the whole map for
#: the position and goes on from the nearest waypoint instead of halting: a
#: look-alike map match 1230 tiles off stopped Forest Fury (2026-12-15).
RELOCATE_SECONDS = 600.0
#: A resync to the same waypoint this many times ...
RESYNC_LOOP_TIMES = 3
#: ... within this many seconds halts the route: its floor change does not work
#: (a stairs on a rope spot, StonerefinerCave 2026-12-01: hundreds of resyncs a second).
RESYNC_LOOP_SECONDS = 20.0
#: A floor that flips back within this many seconds was misread: the route goes
#: on from where it was (a one-tick 11 on floor 12 sent the bot to town by the
#: stairs of the way back, StonerefinerCave 2026-12-02 13:36).
FLOOR_BLIP_SECONDS = 15.0
#: ... while the player is still this close to where the floor first changed
#: (the misread lasted 3.2 s, 2026-12-02 13:50).
FLOOR_BLIP_TILES = 3
#: A step or boat whose next tile waypoint is farther than this sqm went far.
_FAR_LANDING = 30
_FLOOR_CHANGE_ACTIONS = ("rope", "ladder", "stairs", "shovel", "step")
#: Waypoints after the saved one a resume may go on from (past its floor change).
_RESUME_AHEAD = 6
# After a fight: a waypoint counts as covered when the character stood within
# this many tiles of it, at most this walk cost away (3 diagonal steps).
_COVERED_TILES = 3
_COVERED_WALK_COST = 3 * 3
_COVERED_LOOKAHEAD = 20  # waypoints looked at past the current one
_FIGHT_TILES_MAX = 2000
#: Seconds the route holds after a hand action (a wait: its label).
#: The most stacks one ``deposit`` drags onto the stash.
MAX_DEPOSITS = 200
#: A ``deposit`` stops when the same item at the same spot comes back this many times.
DEPOSIT_SAME_SPOT_TRIES = 3
#: Seconds a ``deposit`` waits for the inventory panel, which shows what is worn.
DEPOSIT_BLIND_SECONDS = 10.0
#: The longest a ``deposit`` waits for its drop round.
DROP_BEFORE_DEPOSIT_SECONDS = 60.0


class DropAll(Protocol):
    """What the cavebot needs of DropItems."""

    dropping_all: bool

    def drop_all(self) -> None: ...


_HAND_HOLD = {"say": 1.0, "key": 1.0, "drag": 1.0, "script": 0.0, "step": 0.5, "deposit": 1.0}

#: Floor change each tile action causes (0 = sky, 15 = deepest).
_FLOOR_DELTA = {"rope": -1, "ladder": -1, "shovel": +1}

# doc: docs/prs/position-tracking.md#waypoint-actions
#: Arrival distance in tiles; every other positional action uses 1.
# finddepo 0: it is done only on the stand tile next to the locker it picked
# (doc: docs/prs/depot.md#finddepo-waypoint); its own tile is never reached.
_REACH = {
    "node": 3, "stand": 0, "stairs": 0, "step": 0, "rope": 0, "finddepo": 0,
    # boat -1: never reached by walking; _boat_step decides when it is done.
    "boat": -1,
    "npc": -1,
    **dict.fromkeys(NO_TILE, 0),
}  # fmt: skip
#: A waypoint farther than this on a new floor is not resynced to (path finder window).
_RESYNC_SQM = 30
#: Waypoints looked back through for the floor change that leads to the route's floor.
_RESYNC_BACK = 15
#: Waypoints ahead a floor changed by accident may resync to; further on, go back instead.
_RESYNC_AHEAD = 15
#: A floor change taken early: at most this many waypoints, all within
#: ``_EARLY_TILES`` sqm, were left before the route's own floor change.
_EARLY_WAYPOINTS = 4
#: Seconds a refill check read on the worker still counts for its waypoint.
_CHECK_FRESH = 10.0
#: Seconds a read that said low still counts when a fight kept the bot from the check.
_CHECK_LOW_KEPT = 60.0
#: Tiles from the waypoint before a ``check`` at which its read starts (it takes ~0.4 s).
_CHECK_AHEAD_TILES = 8
#: Seconds between two counts of the potions after a fight.
_COUNT_EVERY = 10.0
#: The same during a fight that does not end.
_COUNT_EVERY_FIGHTING = 20.0
_EARLY_TILES = 2
# doc: docs/prs/steps.md#rope-settle
#: Seconds a rope waits standing on its tile before the rope is used.
_ROPE_SETTLE = 0.2
#: Seconds a step waits standing still on its tile before its key: 0.2 s was
#: shorter than one walk step, so the screen still showed the tile while the
#: walk went one sqm past it (Forest Fury stairs, 2026-12-09).
_STEP_SETTLE_STILL = 0.5
# doc: docs/prs/position-tracking.md#script-tile
#: Seconds a script waits for the floor its next waypoint is on (the wagon took 2.4 s)
#: before it runs again.
_SCRIPT_FLOOR_WAIT = 5.0
# doc: docs/prs/steps.md#floor-change-tiles
#: Waypoint actions whose tile moves the player when walked onto.
_DANGER_ACTIONS = ("stairs", "shovel")
#: Tiles moved in one position change that count as a teleport, not a step.
_JUMP_TILES = 2
#: A tick this late (s) is no proof of a teleport: a held key walks on meanwhile ...
_LATE_TICK = 0.4
#: ... at most this many tiles a second.
_FASTEST_WALK = 10.0
#: Seconds without moving before an WSAD key is pressed again.
_KEY_RETRY = 0.7
#: Outlasts bumping all 8 neighbours (2 presses each); a creature walking off frees its tile.
_BLOCK_TTL = 12.0
#: Times a script is run again in a minute when the way past it is blocked.
_SCRIPT_REDOS = 3
#: Scripts that open no way: a blocked way past them is not theirs to fix.
_NO_WAY_SCRIPTS = frozenset(
    {
        "targeting_off", "targeting_on", "ring_off", "ring_on", "account_rotate",
        "cavebot_rotate", "Depo_Break", "Rest_Break",
    }
)  # fmt: skip
#: Breaks (minutes long): someone may stand in the way after one. The blocked
#: tiles are tried again for this many seconds before the route goes elsewhere,
#: which could lead back through the break.
_BREAK_SCRIPTS = frozenset({"Depo_Break", "Rest_Break"})
_BREAK_WAIT = 30.0
#: Times a ``trade`` is done again when the potions are still at the refill trigger.
_SHOP_REDOS = 2
#: Reads of the potion counts after a ``trade`` (one a second) before it goes on unread.
_COUNT_READS = 3
#: Free capacity (oz) a ``trade`` keeps for the loot.
LOOT_ROOM = 250
#: The same when the potions were too few to hunt with and are bought again.
_LOOT_ROOM_FEW = 100
#: Shopping trips the gold must last for, else a warning; the least a trip counts as.
LOW_GOLD_TRIPS = 5
MIN_TRIP_COST = 5000
#: Looks (one a second) at an equipment slot that seems empty before it counts.
_GEAR_LOOKS = 3
#: Seconds between two talks to an NPC (a guard) that did not let the character past.
_TALK_REDO = 20.0
#: Tiles from the talk's stand within which a blocked way is the NPC's doing.
_TALK_NEAR = 15
#: With no way past the blocked tiles (a player on the only path), they are
#: tried again this often.
_BLOCKED_RETRY = 2.0
_STUCK_WINDOW = 5.0
#: Seconds the battle-list pick waits for a right-click on the creature in the way.
_CREATURE_IN_THE_WAY_CLICK_WAIT = 1.5
#: The game view scrolls a step after the position changed: a scan then sees creatures a tile off.
_VIEW_SETTLE = 0.5
# doc: docs/prs/profiles.md#resume-place
#: The last waypoint reached on each route, kept across restarts: a restart
#: began the route at waypoint 0 and skipped the lap's refill check.
ROUTE_PROGRESS_FILE = Path("data") / "route_progress.json"
_DETOUR = 8  # extra steps worth walking around creatures; longer -> fight through
# doc: docs/prs/depot.md#npc-pacing
#: Seconds paused after each NPC line (owner's ranges: the NPC needs time to react).
_NPC_PAUSE = {"hi": (0.4, 0.7), "deposit all": (0.7, 1.0), "trade": (0.7, 1.0), "yes": (0.4, 0.6)}
#: Seconds a chat button click gets to show before it is clicked again.
_CHAT_CLICK_WAIT = 0.5
# doc: docs/prs/depot.md#retry-alarm
#: Seconds an NPC talk keeps failing before its alarm.
_TALK_ALARM = 180.0
#: Seconds a trade waits for a searched item to show before it types it again.
_ROW_WAIT = 6.0
#: Seconds a trade waits for its window before talking again, lowest and highest.
_TRADE_WAIT = (1.0, 3.0)
# doc: docs/prs/depot.md#finddepo-waypoint
#: Seconds between looks for a free locker, and before the alarm when all are taken.
_DEPOT_RELOOK = 3.0
_DEPOT_ALARM = 300.0

# doc: docs/prs/boat.md#boat-waypoint
# doc: docs/prs/floor-rules.md#wrong-floor
#: Seconds after the route's own floor change in which landing on a floor the
#: route does not expect stops it (later: a fight or a misread, resynced).
_WRONG_FLOOR_WINDOW = 5.0
#: A ``step`` that left the player on its own floor (one sqm off the hole) is
#: walked back to and pressed again this many times before ``wrong_floor``.
_STEP_RETRIES = 5  # 3 ran out in the Forest Fury stairs (2026-12-09)
#: A step whose key never moved the player off its tile (a monster on the
#: ramp, Forest Fury 32424,31716,7 2026-12-09 15:36) tries this long before
#: its retries count.
_STEP_BLOCKED_WAIT = 30.0
#: Seconds a step that teleported may show the old floor before it counts as missed.
_STEP_SETTLE = 3.0
#: The sqm a ``step`` key moves the player to.
_STEP_DELTA = {"w": (0, -1), "s": (0, 1), "a": (-1, 0), "d": (1, 0)}
#: Pause after an NPC line not in _NPC_PAUSE (a boat destination).
_NPC_PAUSE_OTHER = (0.7, 1.0)

#: Game grid layout (docs/ui_layout.md #10): 15x11 tiles, player at (7, 5).
GAME_GRID_COLS = 15
GAME_GRID_ROWS = 11


def say_keys(text: str) -> list[str]:
    """Enter opens the chat box, *text* is typed, Enter sends it and closes the box."""
    return ["enter"] + [ch if ch != " " else "space" for ch in text.lower()] + ["enter"]


#: An NPC talk step (:func:`talk_steps`, :func:`trade_steps`).
TalkStep = str | bool | float | tuple[str, int, int]
#: Waypoints that may talk to an NPC, and how near (tiles) one is still at the same shop.
_NPC_ACTIONS = ("bank", "trade", "npc", "boat", "say", "script")
_SAME_SHOP = 5
# Trade window spots from the centre of ``npc_trade.png`` (2026-10-30 grab).
_BUY_SWITCH = (117, -5)
_SEARCH, _SEARCH_CLEAR = (38, 264), (129, 265)
_FIRST_ROW, _BUY = (53, 44), (116, 325)
#: The amount slider's thumb at amount 1, and how far right it goes.
_SLIDER_MIN, _SLIDER_SPAN = (-20, 283), 93
#: How near (percent of the full amount) the slider must come, and the moves it gets.
_SLIDER_NEAR, _SLIDER_MOVES = 2.0, 10


# doc: docs/prs/depot.md#npc-pacing
def talk_steps(npc_tab_hotkey: str, lines: tuple[str, ...]) -> list[TalkStep]:
    """An NPC talk: True / False turns the chat on / off, a float pauses
    that many seconds, a string is a key. Chat off, *npc_tab_hotkey* (opens
    or selects the NPCs tab; only with the chat off), chat on, each line
    typed with Enter and a random pause, chat off."""
    steps: list[TalkStep] = [False, npc_tab_hotkey, True]
    for line in lines:
        steps += say_keys(line)[1:]  # the chat is on: no Enter to open it
        steps.append(random.uniform(*_NPC_PAUSE.get(line, _NPC_PAUSE_OTHER)))
    return [*steps, False]


def say_steps(text: str, npc_tab_hotkey: str, *, more: bool) -> list[TalkStep]:
    """A ``say`` waypoint's talk: the chat on with its button, *text*, the chat off
    unless a ``say`` follows (*more*). A greeting opens the NPCs tab first.

    Never the Enter key to open it: with that client hotkey gone the letters walked
    the character about in front of Tony and he heard nothing (2026-12-31).
    """
    greets = text.strip().lower() == "hi"
    steps: list[TalkStep] = [False, npc_tab_hotkey] if greets else []
    steps += [True, *say_keys(text)[1:], random.uniform(*_NPC_PAUSE.get(text, _NPC_PAUSE_OTHER))]
    return steps if more else [*steps, False]


# doc: docs/prs/depot.md#trade-waypoint
def trade_steps(buy: list[tuple[str, int]], npc_tab_hotkey: str) -> list[TalkStep]:
    """The ``trade`` talk, then the buy list in the trade window. Tuples are
    ``(op, a, b)``: ``win`` waits for the window, ``click`` / ``to`` click /
    move the mouse at (a, b) from the window's ``npc_trade.png``, ``down`` /
    ``up`` the left button, ``full`` drags the slider to its end, ``slide`` reads the
    price there and moves to the row's percent, ``fit`` moves it on until the price is
    that share of the full one (the percent is given by the row's
    ``count``, less when the loot needs the room), ``row`` clicks the item's row (found by its
    icon: the search also lists stronger potions), ``count`` reads the
    potions, ``health`` / ``mana``
    goes back to step a once when that total did not go up, ``gold`` reads the
    gold (a: 0 before, 1 after buying). Esc closes the
    window at the end so the walk goes on."""
    steps: list[TalkStep] = [*talk_steps(npc_tab_hotkey, ("hi", "trade"))]
    steps += [("win", 0, 0), ("click", *_BUY_SWITCH), 0.3, ("gold", 0, 0)]
    for item, percent in buy:
        row = len(steps)
        steps += [("count", percent, 0), ("click", *_SEARCH_CLEAR), 0.3, ("click", *_SEARCH), 0.3]
        steps += ["ctrl+a", "backspace"]  # the X alone left the last name in (Linux client)
        steps += say_keys(item)[1:-1]  # the search box has the keys: no Enter
        steps += [0.8, ("row", len(steps), 0), 0.3]
        if percent:
            x, y = _SLIDER_MIN
            steps += [("to", x, y), ("down", 0, 0), ("full", 0, 0), 0.3]
            steps += [("slide", 0, 0), 0.3, ("fit", 0, 0), ("up", 0, 0), 0.3]
        steps += [("click", *_BUY), 1.0]
        steps += [(kind, row, 0) for kind in ("health", "mana") if kind in item.lower()]
    return [*steps, ("gold", 1, 0), False, "esc"]


def _check_route_can_run(
    route: Route, input_backend: InputBackend | None, clicker: ClickController
) -> None:
    """Raise ValueError when *route* needs an input backend or clicker the cavebot lacks."""
    keyed = (
        "rope",
        "shovel",
        "say",
        "key",
        "drag",
        "step",
        "deposit",
        "bank",
        "trade",
        "boat",
        "npc",
    )
    needs_keys = any(wp.action in keyed for wp in route.waypoints)
    if needs_keys and input_backend is None:
        raise ValueError("rope/shovel/say/key/drag/step waypoints need an input_backend")
    hand_drags = ("drag", "deposit", "trade")
    if any(wp.action in hand_drags for wp in route.waypoints) and not clicker.absolute:
        raise ValueError("drag, deposit and trade waypoints need the absolute clicker")


class Cavebot:
    """Waypoint runner driven once per tick by ``loop.py``'s MOVE state."""

    def __init__(
        self,
        route: Route,
        minimap_region: Rect,
        clicker: ClickController,
        state: WorldState,
        *,
        game_region: Rect,
        input_backend: InputBackend | None = None,
        rope_hotkey: str = "F9",
        shovel_hotkey: str = "F10",
        npc_tab_hotkey: str = "shift+F11",
        skip_waypoints_passed_in_fight: bool = True,
        trigger_echo_raids: bool = False,
        stuck_timeout: float = 60.0,
        reclick_interval: float = 1.0,
        sidestep_after: float = 3.0,
        walk_keys: bool = False,
        cost_map: CostMap | None = None,
        frames: Callable[[], np.ndarray] | None = None,
        screen: Callable[[], np.ndarray] | None = None,
        clock: Callable[[], float] | None = None,
        on_waypoint_reached: Callable[[int], None] | None = None,
        scripts: ScriptRunner | None = None,
        supplies_low: Callable[..., bool] | None = None,
        deposit_pictures: Callable[[], list[Path]] | None = None,
        potion_counts: Callable[[], dict[str, int | None]] | None = None,
        potions_needed: dict[str, int] | None = None,
        free_cap: Callable[[], int | None] | None = None,
        empty_slots: Callable[[], tuple[str, ...] | None] | None = None,
        potion_tier: PotionTier | None = None,
        background: bool = False,
    ) -> None:
        """Create the runner.

        Args:
            route: The route to execute.
            minimap_region: The ``minimap`` region (walk-click target).
            clicker: Closed-loop clicker for minimap and game-grid clicks.
            state: World state: the position source; the bot does nothing
                unless ``screen_ok``.
            game_region: The ``game_grid`` region ``(x, y, w, h)``.
            input_backend: Presses the rope/shovel hotkeys and the walk
                arrows; required for rope or shovel waypoints and for
                *walk_keys*.
            rope_hotkey: Combo bound to "use rope" in the client.
            shovel_hotkey: Combo bound to "use shovel" in the client.
            npc_tab_hotkey: Combo that opens the NPCs chat tab in the client.
            skip_waypoints_passed_in_fight: After a fight or loot, skip the
                walk/node waypoints the fight came within 3 tiles of, then walk
                on from the farthest of the next 5 that is no farther than the
                current one. Action waypoints are never skipped.
            trigger_echo_raids: Walk onto echo raid triggers when safe
                instead of only walking around them (*walk_keys* only).
            stuck_timeout: Seconds without movement before alarm "stuck".
            reclick_interval: Seconds standing still before a walk click or
                tile action is retried.
            sidestep_after: Seconds without moving before each of the two
                sidestep clicks around a blocker.
            walk_keys: Walk with the WSAD keys instead of minimap clicks.
            cost_map: Walkable tiles for *walk_keys* path finding; without
                it the bot steps straight at the waypoint.
            frames: The current screenshot, for the creature scan; without
                it creatures are found only by bumping into them.
            screen: A full client-window grab for what lies outside the
                tick's regions (chat button, trade window, depot); defaults
                to *frames*. On Linux the tick frame holds only the regions.
            clock: Monotonic-clock override (tests).
            on_waypoint_reached: Called with the index of each reached
                positional waypoint.
            scripts: Starts the user scripts of ``script`` waypoints.
            supplies_low: True when free cap or potions are under their
                Refill settings; a ``check`` then jumps too.
            deposit_pictures: The pictures of the items a ``deposit`` puts in the stash.
            potion_counts: The action-bar health / mana totals a ``trade`` checks.
            potions_needed: The refill triggers of ``health`` / ``mana``: after a
                ``trade`` the hunt only goes on with more than these.
            free_cap: The free capacity: a ``trade`` keeps ``LOOT_ROOM`` of it.
            empty_slots: The empty equipment slots, looked at after a ``trade``.
            potion_tier: A ``trade`` buys the potions of the character's level.
            background: The ``deposit`` look over the item pictures runs on a
                worker thread, so the loop (healing first) never waits for it.

        Raises:
            ValueError: On bad timings, or rope/shovel waypoints or
                *walk_keys* without an input backend.
        """
        self._minimap_region: Rect = minimap_region
        if stuck_timeout <= 0 or reclick_interval <= 0:
            raise ValueError("stuck_timeout and reclick_interval must be > 0")
        _check_route_can_run(route, input_backend, clicker)
        if walk_keys and input_backend is None:
            raise ValueError("walk_keys needs an input_backend for the WSAD keys")
        self.route = route
        # doc: docs/prs/stuck-spots.md#stuck-spots
        logger.info("cavebot: route '%s', %d waypoints", route.name, len(route.waypoints))
        self._clicker = clicker
        self._state = state
        self._game_region = game_region
        self._input = input_backend
        self._hotkeys = {"rope": rope_hotkey, "shovel": shovel_hotkey}
        self._npc_tab_hotkey = npc_tab_hotkey
        self._skip_waypoints_passed_in_fight = skip_waypoints_passed_in_fight
        self._fight_tiles: set[tuple[int, int, int]] = set()
        self._stuck_timeout = float(stuck_timeout)
        self._reclick_interval = float(reclick_interval)
        self._sidestep_after = float(sidestep_after)
        self._walk_keys = walk_keys
        self._cost_map = cost_map
        self._walked: tuple[int, set[tuple[int, int, int]]] = (0, set())
        #: The map shows no way to the waypoint: the route's own lines may cross it.
        self._trust_route = False
        self._blocked: dict[tuple[int, int, int], float] = {}  # tile -> expiry
        self._blocked_wait = False  # no way past the blocked tiles: retrying
        #: Tiles a walk key stepped onto that moved the player elsewhere (a hole, a teleport).
        self._jumped: set[tuple[int, int, int]] = set()
        self._target: tuple[int, int, int] | None = None
        #: (x, y) tiles of the walk planned last on the player's floor, for the
        #: "What the bot sees" view (docs/prs/extras.md#seen-path).
        self.planned_path: list[tuple[int, int]] = []
        # doc: docs/prs/tunnel-fights.md#creature-in-the-way
        self.creature_in_the_way_clicked_until = float("-inf")
        #: The target tile whose key was pressed a second time after not moving.
        self._retried_target: tuple[int, int, int] | None = None
        #: The walk key held down, kept between steps so the client walks on.
        self._held_walk_key: str | None = None
        self._frames = frames
        self._screen_grab = screen
        #: Creatures leave no way through: the loop targets them (cleared after each kill).
        self.stuck_on_creatures = False
        #: The loop's per-tick decisions (the loop's hand shares its own).
        self.inputs = TickInputs()
        self._stuck_allowed_until = float("-inf")
        self._creatures: set[tuple[int, int]] = set()  # tiles the last scan saw
        self.echo_raids = EchoRaids(
            trigger_echo_raids, clicker, self._screen, self.release_walk_key, self._tile_pixel
        )
        self._stepped_at = float("-inf")  # the last tick
        self._previous_pos: Position | None = None  # where the view still is right after a step
        #: Bumped tiles a scan saw a creature on: free again once it walks off.
        self._bumped_into_creature: set[tuple[int, int, int]] = set()
        self._clock = clock if clock is not None else time.monotonic
        #: Waypoint index -> when it was skipped as unreachable (loop guard).
        self._unreachable_skips: dict[int, list[float]] = {}
        #: Waypoint index of a script -> when it was run again after a block.
        self._script_redos: dict[int, list[float]] = {}
        #: The waypoint blocked right after a break script, and since when.
        self._break_blocked: tuple[int, float] = (-1, float("-inf"))
        self._resyncs: dict[int, list[float]] = {}
        #: The last floor resync: (waypoint before it, its floor, when, where).
        self._last_resync: tuple[int, int, float, Position] | None = None
        self._callback = on_waypoint_reached
        self._supplies_low = supplies_low
        #: Refill now: the next ``check`` jumps to town (cleared by the jump).
        self._refill_now = False
        self._scripts = scripts
        self._sends_done = 0  # of the current hand action
        self._hand_done_at: float | None = None
        #: The locker the last ``finddepo`` picked (x, y, z), for ``deposit``.
        self.depot_locker: tuple[int, int, int] | None = None
        self._depot_stand: Waypoint | None = None  # the tile next to it
        self._depot_looked = float("-inf")
        self._depot_wait_since: float | None = None
        #: Drops the throwaway items before a ``deposit`` (the loop wires it).
        self.drop_items: DropAll | None = None
        self._drop_asked_at: float | None = None  # this deposit's drop round
        self._deposit_pictures = deposit_pictures
        #: ``deposit``: the stash's frame pixel once it is on screen.
        self._stash: tuple[int, int] | None = None
        #: ``deposit``: (item, stash) frame pixels of the drag under way.
        self._deposit_drag: tuple[tuple[int, int], tuple[int, int]] | None = None
        #: ``deposit``: drags done, and the last item spot with how often it came back
        #: and how many slots held that item then.
        self._deposits = 0
        self._deposit_again: tuple[tuple[int, int] | None, int, int] = (None, 0, 0)
        self._deposit_stuck: set[Path] = set()  # items the stash would not take
        #: ``deposit``: the look under way (its frame, pictures, next index, worker job).
        self._deposit_look: _DepositLook | None = None
        #: Since when the ``deposit`` does not see which items are worn.
        self._deposit_blind_since: float | None = None
        self._look_pool = ThreadPoolExecutor(1, "deposit-look") if background else None
        #: The refill check read on a worker: (check waypoint, started, its read).
        self._check_pool = ThreadPoolExecutor(1, "refill-check") if background else None
        self._check_job: tuple[int, float, Future[bool]] | None = None
        self._check_answer: bool | None = None
        #: A fight ended: count the potions; when they were last counted, the count under way.
        self._count_wanted = False
        self._counted_at = float("-inf")
        self._count_job: Future[bool] | None = None
        self._locker_clicked = float("-inf")
        #: The NPC talk under way (talk_steps), when it started, and no step before.
        self._talk: list[TalkStep] | None = None
        self._talk_since = 0.0
        self._talk_wait = float("-inf")
        #: ``trade``: the window's anchor, since when it is awaited, the potions before a row.
        self._trade_at: tuple[int, int] | None = None
        self._trade_wait_until: float | None = None
        self._potions_before: dict[str, int | None] = {}
        #: ``trade``: buy rows already bought again (each gets one more try).
        self._rebought_rows: set[int] = set()
        self._potion_counts = potion_counts
        self._potions_needed = {k: n for k, n in (potions_needed or {}).items() if n > 0}
        #: ``trade``: how often it was done again, and the unread counts after it.
        self._shop_redos = self._count_reads = 0
        #: Why the character must not hunt (no potions to be had): the loop logs it out.
        self.leave_game: str | None = None
        #: A message for the operator, taken by the loop.
        self.notice: str | None = None
        self._free_cap, self._empty_slots = free_cap, empty_slots
        self._row_percent = 0.0
        self._full_price: int | None = None  # with the slider at its end
        self._slider_at, self._slider_moves = 0.0, 0
        #: (where the slider was put, its share of the full price) of this row
        self._slider_seen: list[tuple[float, float]] = []
        #: The gold before and after the ``trade``.
        self._gold: list[int | None] = [None, None]
        #: After a ``trade``: the potions are enough; looks at a slot that seems empty.
        self._stocked, self._gear_looks = False, 0
        self._potion_tier = potion_tier
        #: The buy list of the ``trade`` going on, its potions by level.
        self._buying: list[tuple[str, int]] = []
        #: The ``trade`` going on: the potion rows whose total was read to go up.
        self._rows_bought: set[int] = set()
        #: When and where the last ``trade`` ended with every potion row bought;
        #: None since a trade began, or when one was not seen to arrive.
        self._bought: tuple[float, Waypoint] | None = None
        #: ``trade``: when the search is typed again, its item still not in the list.
        self._row_wait_until: float | None = None
        #: When the route's own floor change (stairs, ladder, rope, shovel, step) last
        #: moved the player to another floor; None once on the floor the route expects.
        self._floor_changed_at: float | None = None
        self._floor_change_wp: Waypoint | None = None
        self._step_retries = 0
        self._step_blocked_since: float | None = None
        #: ``start(nearest=True)`` read no position: pick the waypoint on the first tick that does.
        self._resume_pending = False
        #: When an unreachable loop last searched the whole map for the position.
        self._relocated_at = float("-inf")
        #: The stand of the ``say`` talk no waypoint has been reached since, and
        #: when it was last held again.
        self._talk_stand: int | None = None
        self._talk_redone_at = float("-inf")
        #: ``boat``: the trip under way; how names are read (tests swap it).
        self._boat: BoatTrip | None = None
        #: A ``bank`` / ``trade`` with an NPC name: the player stands by the NPC.
        self._by_npc = False

        #: Why the route stopped on its own ("stuck", "lost", "goto_loop"),
        #: or None.
        self.alarm: str | None = None
        self._active = False
        self._last_pos: Position | None = None
        #: Floor-change tile walked to when no waypoint on this floor is reachable.
        self._floor_exit: Waypoint | None = None
        #: The floor change last walked through by :meth:`_leave_floor`.
        self._left_by: Waypoint | None = None
        #: Floor changes that led to a floor with no waypoint: never left by again.
        self._dead_exits: set[tuple[int, int, int]] = set()
        self._floor_map: FloorMap | None = None  # floor change directions, built on use
        self._last_move = 0.0
        #: Last position change (resume() also restarts _last_move, a fight is not "stuck").
        self._moved_at = float("-inf")
        #: ``_ROPE_SETTLE`` with a random spread, picked at each move.
        self._rope_settle = _ROPE_SETTLE
        self._last_cmd = 0.0
        #: ``_KEY_RETRY`` with a random spread, picked at each walk key.
        self._key_retry = _KEY_RETRY
        self._expected_z: int | None = None
        #: (script waypoint, its floor, give-up time) while a script waits for the next floor.
        self._script_floor_wait: tuple[int, int, float] | None = None
        #: Sidestep clicks sent since the player last moved (0-2).
        self._sidesteps = 0
        self._reset_tracking()

    # -- public API ---------------------------------------------------------

    def start(self, nearest: bool = False) -> None:
        """Begin the route (clears any alarm).

        Args:
            nearest: Resume where the bot was: the last waypoint reached on
                this route (saved across restarts) while it is on our floor
                within ``RESUME_TILES``, else the nearest positional
                waypoint (e.g. after a refill trip, F-25), instead of 0.
        """
        # No position yet (Tibia not in front at start): choose on the first
        # tick that reads one. Waypoint 0 once ran targeting_off and go_to_city
        # in the middle of the cave (2026-11-26).
        self._resume_pending = nearest and self._read_position() is None
        self.route.current = self._resume_waypoint() if nearest and not self._resume_pending else 0
        self.alarm = None
        self._active = True
        self._reset_tracking()
        if not self._resume_pending:
            self._replay_targeting_switch()

    def start_at(self, index: int) -> None:
        """Begin the route at waypoint *index* (0-based), targeting set as the
        route left it before there (the Cavebot switch turned on)."""
        self.start()
        self.route.current = index
        self._replay_targeting_switch()

    # doc: docs/prs/near-targeting.md#targeting-script
    def _replay_targeting_switch(self) -> None:
        """Resumed mid-route: set targeting as the last ``targeting_off`` /
        ``targeting_on`` before the current waypoint left it (a restart once
        skipped the route's first ``targeting_off`` and fought in town)."""
        scripts = self._scripts
        if scripts is None:
            return
        wps = self.route.waypoints
        i, jumped = self.route.current - 1, set()
        while i >= 0:
            wp = wps[i]
            if wp.action == "script" and wp.label in ("targeting_off", "targeting_on"):
                scripts.targeting_turned_off = wp.label == "targeting_off"
                logger.info(
                    "cavebot: resumed at waypoint %d after %s: targeting %s",
                    self.route.current, wp.label, "off" if scripts.targeting_turned_off else "on",
                )  # fmt: skip
                return
            # A loop's label is entered from the route's last goto to it
            # (the walk back from town), not from the line above it: the hunt
            # loop starts after the walk back's targeting_on (2026-11-27).
            back = [
                j
                for j, w in enumerate(wps)
                if j >= self.route.current and w.action == "goto" and w.label == wp.label
            ]
            if wp.action == "label" and back and wp.label not in jumped:
                jumped.add(wp.label)
                i = back[-1] - 1
                continue
            i -= 1

    # doc: docs/prs/cavebot-rotate.md#cavebot-rotate
    def switch_route(self, route: Route) -> None:
        """Run *route* from waypoint 0 instead of the current one (``cavebot rotate``).

        Raises:
            ValueError: When the route needs keys or the absolute clicker this cavebot lacks.
        """
        _check_route_can_run(route, self._input, self._clicker)
        self.route = route
        self._clicker.cancel()  # the pending click targeted the old route
        self._depot_stand, self._depot_wait_since = None, None
        self._deposit_drag, self._locker_clicked = None, float("-inf")
        self._stash, self._deposits, self._deposit_again = None, 0, (None, 0, 0)
        self._deposit_stuck = set()
        self._deposit_look = None
        self._trade_at = self._trade_wait_until = None
        self._row_wait_until = None
        self._rebought_rows = set()
        self._stocked, self._gear_looks = False, 0
        self._gold = [None, None]
        self._walked, self._floor_exit, self._left_by = (0, set()), None, None
        self._dead_exits = set()
        self.start()
        logger.info("cavebot: route '%s', %d waypoints", route.name, len(route.waypoints))

    def stop_with_alarm(self, alarm: str) -> None:
        """Stop the route and raise *alarm* (the loop alerts once)."""
        self._halt(alarm)

    def go_to(self, index: int) -> None:
        """Walk to waypoint *index* next (picked in the GUI's waypoint list)."""
        # ponytail: set from the GUI thread while the loop steps; one int write, no lock
        self.route.current = index
        self.alarm = None
        self._active = True
        self._clicker.cancel()  # the pending click targeted the old waypoint
        self._reset_tracking()
        self._resolve_jumps()

    def goto(self, label: str) -> None:
        """Walk on from label *label* (a script's ``bot.goto``); an unknown one is logged."""
        wps = self.route.waypoints
        at = next((i for i, w in enumerate(wps) if w.action == "label" and w.label == label), None)
        if at is None:
            logger.warning("cavebot: goto %r: no such label", label)
        else:
            self.go_to(at)

    def resume(self, after_fight: bool = False) -> None:
        """MOVE (re)entered: restart the stuck timer and re-click at once.

        *after_fight*: back from ATTACK or LOOT, skip waypoints the chase passed.
        """
        self._count_wanted = self._count_wanted or after_fight
        if after_fight and self._skip_waypoints_passed_in_fight:
            self._skip_waypoints_covered_in_fight()
            self._skip_waypoints_passed_in_fight_now()
        self._fight_tiles.clear()
        self._last_move = self._clock()
        self._last_cmd = float("-inf")
        self._sidesteps = 0
        self._clicker.cancel()  # a click queued before leaving MOVE is stale
        # A fight chased the character elsewhere: that is no jump to learn.
        self._last_pos = self._previous_pos = None

    # doc: docs/prs/near-targeting.md#skip-passed-waypoints
    def note_fight_tile(self) -> None:
        """Remember the tile the character stands on during a fight or loot."""
        pos = self._read_position()
        if pos is not None and len(self._fight_tiles) < _FIGHT_TILES_MAX:
            self._fight_tiles.add((pos.x, pos.y, pos.z))

    def _skip_waypoints_covered_in_fight(self) -> None:
        """Go on from the first waypoint the fight did not come near.

        Owner 2026-12-07: a room cleared from its first waypoint need not be
        walked again. A walk/node waypoint is covered when the character stood
        within ``_COVERED_TILES`` of it during the fight. Only an unbroken run
        of covered waypoints from the current one is skipped; an action
        waypoint (stairs, rope, script...) ends the run and is never skipped,
        nor is the walk waypoint leading to it.
        """
        if not self._fight_tiles:
            return
        current = self._positional_from(self.route.current, peek=True)
        if current is None:
            return
        wps = self.route.waypoints
        index = current
        while index < len(wps) and index - current < _COVERED_LOOKAHEAD:
            wp = wps[index]
            if wp.action not in ("walk", "node") or not self._covered(
                wp
            ):  # other floor: not covered
                break
            index += 1
        if index == current:
            return
        # Walk on to the last covered one when the run ends at an action
        # waypoint (it is the way onto the stairs or hole: approach from it,
        # 2026-12-07 a skip straight to a step stood on the hole next to it),
        # at the route's end or the look-ahead limit.
        if (
            index >= len(wps)
            or index - current >= _COVERED_LOOKAHEAD
            or wps[index].action not in ("walk", "node")
        ):
            index -= 1
            if index == current:
                return
        logger.info(
            "cavebot: the fight came near waypoints %d-%d, going on from %d",
            current,
            index - 1,
            index,
        )
        self.route.current = index
        self._target = self._retried_target = None

    def _covered(self, wp: Waypoint) -> bool:
        """True when a fight tile on *wp*'s floor is within reach of *wp* (no wall between)."""
        near = [
            (x, y)
            for x, y, z in self._fight_tiles
            if z == wp.z and max(abs(x - wp.x), abs(y - wp.y)) <= _COVERED_TILES
        ]
        if not near:
            return False
        if self._cost_map is None or self._cost_map.empty:
            return True
        x, y = min(near, key=lambda t: max(abs(t[0] - wp.x), abs(t[1] - wp.y)))
        if (x, y) == (wp.x, wp.y):
            return True
        found = next_step((x, y, wp.z), (wp.x, wp.y, wp.z), self._map_walkable, margin=8)
        return found is not None and found[1] <= _COVERED_WALK_COST

    def _skip_waypoints_passed_in_fight_now(self) -> None:
        """Go on from the farthest of the next 5 walk/node waypoints that is no
        farther to walk than the current one. Never past an action waypoint or
        onto another floor, never backwards."""
        pos = self._read_position()
        current = self._positional_from(self.route.current, peek=True)
        if pos is None or current is None:
            return
        wps = self.route.waypoints
        if wps[current].action not in ("walk", "node") or wps[current].z != pos.z:
            return
        ahead: list[int] = []
        for index in range(current + 1, min(current + 6, len(wps))):
            if wps[index].action not in ("walk", "node") or wps[index].z != pos.z:
                break
            ahead.append(index)
        current_cost = self._walk_cost(pos, wps[current])
        for index in reversed(ahead):
            cost = self._walk_cost(pos, wps[index])
            if cost is not None and (current_cost is None or cost <= current_cost):
                logger.info(
                    "cavebot: after the fight waypoint %d is no farther than %d, skipping %d-%d",
                    index,
                    current,
                    current,
                    index - 1,
                )
                self.route.current = index
                self._target = self._retried_target = None
                return

    def _passed(self, pos: Position, index: int) -> bool:
        """True when the walk waypoint *index* lies behind: a few tiles off, and the
        way over it to the next walk waypoint is longer than the way from here.

        A held walk key can carry the player a tile past a turn; the bot then went
        back to the waypoint and turned again (2027-01-02: 1 turn in 5 on ice).
        """
        wps = self.route.waypoints
        if index + 1 >= len(wps):
            return False
        wp, after = wps[index], wps[index + 1]
        if any(w.action not in ("walk", "node") or w.z != pos.z for w in (wp, after)):
            return False
        if max(abs(wp.x - pos.x), abs(wp.y - pos.y)) > _COVERED_TILES:
            return False
        to, on = self._walk_cost(pos, wp), self._walk_cost(pos, after)
        between = self._walk_cost(Position(wp.x, wp.y, wp.z), after)
        if to is None or on is None or between is None:
            return False
        return to <= _COVERED_WALK_COST and on < to + between

    def _walk_cost(self, pos: Position, wp: Waypoint) -> int | None:
        """Path cost to *wp* on the cost map (None: no path), else tiles in a straight line."""
        if self._cost_map is None or self._cost_map.empty:
            return max(abs(wp.x - pos.x), abs(wp.y - pos.y))
        if (pos.x, pos.y) == (wp.x, wp.y):
            return 0
        found = next_step((pos.x, pos.y, pos.z), (wp.x, wp.y, wp.z), self._map_walkable)
        return None if found is None else found[1]

    def stop(self) -> None:
        """Stop the route (no further input is sent)."""
        self._active = False
        self.stuck_on_creatures = False
        self._clicker.cancel()
        self.release_walk_key()

    def release_walk_key(self) -> None:
        """Let go of the held walk key: the player stops after this step."""
        if self._held_walk_key is not None:
            assert self._input is not None  # a key is held only with walk_keys
            self._input.release_combo(self._held_walk_key)
            self._held_walk_key = None

    # doc: docs/prs/idle-log.md#idle-log
    def describe(self) -> str:
        """The idle log's words: running or not, the waypoint it heads to, where it is."""
        if not self._active:
            return "cavebot not running"
        wps = self.route.waypoints
        if not wps:
            return "cavebot running, empty route"
        i = self.route.current
        wp = wps[i]
        target = f"{wp.action} {wp.label}".strip()
        if has_tile(wp):
            target += f" at {wp.x},{wp.y},{wp.z}"
        pos = self._read_position()
        here = "position unknown" if pos is None else f"standing at {pos.x},{pos.y},{pos.z}"
        return f"cavebot on waypoint {i} ({target}), {here}"

    def standing_is_meant(self) -> bool:
        """The current waypoint waits on purpose (a wait, a script, a free depot locker)."""
        at = self.route.current
        wps = self.route.waypoints
        return 0 <= at < len(wps) and wps[at].action in ("wait", "script", "finddepo")

    def is_active(self) -> bool:
        """True while the route is running."""
        return self._active

    @property
    def talking(self) -> bool:
        """True during an NPC talk or trade: a key pressed now can spoil the typing."""
        return self._talk is not None

    # doc: docs/prs/drop-items.md#drop-items
    @property
    def walking_waypoint(self) -> bool:
        """True while heading to a plain ``walk`` / ``node`` waypoint, or to a
        ``stand`` one still more than a tile away (keys only, no mouse)."""
        wps = self.route.waypoints
        if not wps:
            return False
        wp = wps[self.route.current]
        if wp.action in ("walk", "node"):
            return True
        if wp.action != "stand" or not has_tile(wp):
            return False
        pos = self._read_position()
        return (
            pos is not None
            and pos.z == wp.z
            and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) > _STAND_DROP_TILES
        )

    @property
    def near_floor_change(self) -> bool:
        """True a few tiles from the route's next rope, ladder, stairs, shovel or
        step: no items are dropped there (the bot stood 6 s next to a rope
        spot dropping, "Sorry, not possible", 2026-11-26)."""
        pos = self._read_position()
        if pos is None:
            return False
        start = self.route.current
        return any(
            wp.action in _FLOOR_CHANGE_ACTIONS
            and has_tile(wp)
            and wp.z == pos.z
            and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= _NO_DROP_TILES
            for wp in self.route.waypoints[start : start + _NO_DROP_LOOKAHEAD]
        )

    @property
    def hand_busy(self) -> bool:
        """True mid hand action (a drag, typing, an NPC talk, a deposit): the mouse is taken."""
        return (
            self._sends_done > 0
            or self._hand_done_at is not None
            or self._talk is not None
            or self._deposit_drag is not None
        )

    @property
    def waits_for_script(self) -> bool:
        """On a ``script`` waypoint: the hand is busy with nothing but its script."""
        wps, at = self.route.waypoints, self.route.current
        on_script = 0 <= at < len(wps) and wps[at].action == "script"
        return on_script and self._talk is None and self._deposit_drag is None

    # doc: docs/prs/near-targeting.md#targeting-script
    @property
    def targeting_paused(self) -> bool:
        """Targeting is paused: walk on past a selected target."""
        return self.inputs.targeting_paused

    @targeting_paused.setter
    def targeting_paused(self, value: bool) -> None:
        self.inputs.targeting_paused = value

    # doc: docs/prs/near-targeting.md#fight-in-range
    @property
    def fight_in_range(self) -> bool | None:
        """A fight holds the walk (monsters out of range do not count).
        None (no loop) = any monster in the battle list."""
        return self.inputs.fight_in_range

    @fight_in_range.setter
    def fight_in_range(self, value: bool | None) -> None:
        self.inputs.fight_in_range = value

    @property
    def walk_past_monsters(self) -> bool:
        """Targeting turned off by a script (``targeting_off``): walk past
        monsters, fight only what leaves no way past."""
        return self.inputs.walk_past_monsters

    @walk_past_monsters.setter
    def walk_past_monsters(self, value: bool) -> None:
        self.inputs.walk_past_monsters = value

    def holds_attacks(self) -> bool:
        """True while the loop must not attack: walking to a ``lure`` waypoint, or
        with targeting turned off by a script (:attr:`walk_past_monsters`) or too few
        monsters lured yet, unless creatures block the only way (:attr:`stuck_on_creatures`)."""
        if not self._active:
            return False
        past = self.walk_past_monsters or self.inputs.luring_monsters
        return self.luring() or (past and not self.stuck_on_creatures)

    def luring(self) -> bool:
        """True while walking to a ``lure`` waypoint: the loop holds attacks."""
        wps = self.route.waypoints
        return (
            self._active
            and self.route.current < len(wps)
            and wps[self.route.current].action == "lure"
        )

    def on_waypoint_reached(self, index: int) -> None:
        """Hook called when positional waypoint *index* is reached."""
        logger.debug("cavebot: reached waypoint %d at %s", index, self._where())
        _save_progress(self.route.name, index)
        if self._callback is not None:
            self._callback(index)

    # doc: docs/prs/position-tracking.md#script-tile
    def _where(self) -> str:
        """The player's tile, its source and how long it has stood there, for log lines."""
        pos = self._last_pos
        if pos is None:
            return "unknown position"
        still = self._clock() - self._moved_at
        return f"{pos.x},{pos.y},{pos.z} ({self._state.position_status}), still {still:.2f} s"

    def step(self) -> None:
        """Run one tick of the route (see the module docstring)."""
        if not self._active or not self._state.screen_ok:
            return
        now = self._clock()
        since_tick, self._stepped_at = now - self._stepped_at, now
        pos = self._read_position()
        if self._resume_pending:
            if pos is None:
                return
            self._resume_pending = False
            self.route.current = self._resume_waypoint()
            self._replay_targeting_switch()
        moved_aside = False
        if pos is not None and pos != self._last_pos:
            moved_aside = self._sidesteps > 0
            self._sidesteps = 0
            self._previous_pos, self._last_pos = self._last_pos, pos
            self._last_move = self._moved_at = now
            self._rope_settle = random_delay(_ROPE_SETTLE)  # doc: docs/prs/random-delays.md#spread
            self._learn_jump(pos, since_tick)
            if self._blocked_wait:
                logger.info("cavebot: the way is free again")
                self._blocked_wait = False
            if self.alarm == "stuck":
                logger.info("cavebot: moving again")
                self.alarm = None
        elif now - self._last_move > self._stuck_timeout and self.alarm != "stuck":
            source = self._state.position_status
            seen = "unknown" if pos is None else f"{pos.x},{pos.y},{pos.z} ({source})"
            logger.warning(
                "cavebot: [stuck: no-move] route %r: position %s unchanged for %g s, still trying",
                self.route.name, seen, self._stuck_timeout,
            )  # fmt: skip
            self.alarm = "stuck"  # alert the operator, keep trying
        if pos is None or not self._resolve_jumps():
            self.release_walk_key()
            return
        self._count_after_fight(now)

        wp = self.route.waypoints[self.route.current]
        self._read_check_ahead(wp, pos, now)
        if wp.action != "deposit":
            self._drop_asked_at = None  # the next deposit drops again
        exit_ = self._floor_exit
        if (
            exit_ is not None
            and exit_.action == "stairs"
            and (pos.x, pos.y, pos.z) == (exit_.x, exit_.y, exit_.z)
            and self._cost_map is not None
            and -1 in self._floor_ways(exit_.x, exit_.y, exit_.z)
        ):
            # doc: docs/prs/client-hotkeys.md#climb-back-after-a-fall
            # Walking onto a ladder does nothing: use it (YalaharElves 32753,31287,8).
            logger.info(
                "cavebot: the floor change at %d,%d,%d is a ladder, using it",
                exit_.x, exit_.y, exit_.z,
            )  # fmt: skip
            self._floor_exit = exit_ = Waypoint(exit_.x, exit_.y, exit_.z, "ladder")
        if exit_ is not None and (
            pos.z != exit_.z or (exit_.action == "stairs" and (pos.x, pos.y) == (exit_.x, exit_.y))
        ):
            if pos.z != exit_.z:
                self._left_by = exit_
                self._expected_z = None  # a way out, not the route's own waypoint
            self._floor_exit = exit_ = None  # left the floor, or the tile did not change it
        if exit_ is not None:
            wp = exit_
        elif wp.action == "finddepo":
            stand = self._find_depot(wp, pos, now)
            if stand is None:
                self.release_walk_key()
                return
            wp = stand
        elif wp.action in ("boat", "npc"):
            boat_target = self._boat_step(wp, pos, now)
            if boat_target is None:
                self.release_walk_key()
                return
            wp = boat_target
        elif wp.action in ("bank", "trade") and wp.label and has_tile(wp) and not self._by_npc:
            npc_target = self._find_shop_npc(wp, pos, now)
            if npc_target is None:
                self.release_walk_key()
                return
            wp = npc_target
        if (
            wp.action == "step"
            and (pos.x, pos.y, pos.z) == (wp.x, wp.y, wp.z)
            and now - self._moved_at < max(self._rope_settle, _STEP_SETTLE_STILL)
            and not self._sends_done
            and self._hand_done_at is None
        ):
            # A step key pressed while the last walk is still going lands one sqm
            # off (Tainted Caves hole 32718,31846, 2026-11-26): stand still first.
            self.release_walk_key()
            return
        if (wp.action in HAND_ACTIONS and (not has_tile(wp) or self._by_npc)) or (
            wp.action in (*HAND_ACTIONS, "step") and self._stepped(wp, pos, now)
        ):
            self.release_walk_key()
            self._hand_action(wp, now)
            return
        if wp.action == "script" and has_tile(wp) and (pos.x, pos.y, pos.z) == (wp.x, wp.y, wp.z):
            self.release_walk_key()  # on its tile, the step onto it not over yet
            return
        if moved_aside and wp.action == "walk":
            logger.info(
                "cavebot: [stuck: sidestep] got past a blocker, skipping waypoint %d",
                self.route.current,
            )
            self._advance()
            return
        if self._script_floor_wait is not None:
            script_index, script_z, give_up_at = self._script_floor_wait
            if pos.z != script_z:
                self._script_floor_wait = None  # the script changed the floor
            elif now < give_up_at:
                self.release_walk_key()
                return
            else:
                logger.warning(
                    "cavebot: script %r at waypoint %d did not change the floor, running it again",
                    self.route.waypoints[script_index].label, script_index,
                )  # fmt: skip
                self.route.current, self._script_floor_wait = script_index, None
                return
        if self._expected_z is not None and pos.z == self._expected_z:
            self._floor_changed_at, self._floor_change_wp = now, wp
            self._advance()  # the rope/shovel/ladder action worked
            return
        if pos.z != wp.z and wp.action in ("stairs", "ladder"):
            if exit_ is None and self._left_by is None:
                # the route's own floor change, not a way out
                self._floor_changed_at, self._floor_change_wp = now, wp
            self._advance()  # the stairs, ladder or sewer grate changed the floor
            return
        if pos.z != wp.z and self._overshot_step(wp, pos):
            # The walk ran onto the step's own stairs before its key (Forest
            # Fury 32427,31716,5, 2026-12-09 10:42): the resync went back up
            # the stairs before it and the hunt looped.
            logger.info(
                "cavebot: walked onto waypoint %d's floor change, going on", self.route.current
            )
            self._floor_changed_at, self._floor_change_wp = now, wp
            self._advance()
            return
        if pos.z != wp.z:
            self.release_walk_key()
            if self._wrong_floor(pos, wp, now):
                return
            self._resync_floor(pos)
            return
        if self._floor_changed_at is not None:  # on the floor the route expects
            self._confirm_floor_change(pos)
        if self.alarm == "lost":
            logger.info("cavebot: back on floor %d, route goes on", pos.z)
            self.alarm = None
        if now < self.echo_raids.wait_until:
            self.release_walk_key()  # doc: docs/prs/near-targeting.md#echo-wait
            return
        if self._walk_keys:
            echo = self.echo_raids.step(
                wp, pos, now,
                fight=self._fight,
                hp=self._state.hp_percent,
                settled=now - self._moved_at >= _VIEW_SETTLE,
                rescan=lambda: self._scan(pos, now),
                index=self.route.current,
                travelling=self.walk_past_monsters,
                floor_change=wp.action in _FLOOR_CHANGE_ACTIONS,
            )  # fmt: skip
            if echo.resume:
                self.route.current = self._after_detour()
            if echo.replan or echo.resume:
                self._plan_again()
            if echo.skip:
                self._advance()
            if echo.walk is None:
                return
            wp = echo.walk
        if max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= _REACH.get(wp.action, 1):
            if wp.action not in _FLOOR_DELTA:
                self._advance()
            else:
                self.release_walk_key()
                if wp.action == "rope" and now - self._moved_at < self._rope_settle:
                    return  # stop on the rope spot first
                self._expected_z = wp.z + _FLOOR_DELTA[wp.action]
                self._retry_if_idle(now, lambda: self._tile_action(wp, pos))
            return
        if (
            not self._walk_keys
            and self._sidesteps < 2
            and now - self._last_move >= self._sidestep_after * (self._sidesteps + 1)
        ):
            self._sidestep(wp, pos)
            self._last_cmd = now
            return
        if not self._walk_keys:
            self._retry_if_idle(now, lambda: self._walk_toward(wp, pos))
        elif self._clicker.busy:
            self._clicker.step()  # the chat button
        elif (
            self._state.selected_target is not None
            and not self.holds_attacks()
            and not self.targeting_paused
        ):
            self._target = None  # stand still while a target is selected
            self.release_walk_key()
            self._stuck_allowed_until = now + _STUCK_WINDOW  # the fight may have closed the way
        elif self._creatures_moved(pos, now) and self._way_taken():
            planned_target = self._target
            if planned_target is not None and planned_target[:2] in self._creatures:
                self._stuck_allowed_until = now + _STUCK_WINDOW  # like a bump: it may close the way
            self._step_toward(wp, pos, now)
            if self._target != planned_target:  # same step: keep the bump timer running
                logger.info("cavebot: creatures moved, walking another way")
                self._retried_target = None
                self._last_cmd = now
        elif self._last_move > self._last_cmd or now - self._last_cmd >= self._key_retry:
            target = self._target if self._last_move <= self._last_cmd else None
            step = None if target is None else (target[0] - pos.x, target[1] - pos.y)
            if step is not None and target != self._retried_target and step in WALK_KEYS:
                self._retried_target = target  # a lag looks like a block: press once more
                self._press_walk_key(step, again=True)
            elif target is not None and self._chat_turned_off():
                self._retried_target = None  # the key typed into the chat: press it again
            else:
                if target is not None:
                    logger.info(
                        "cavebot: [stuck: blocked-tile] tile %s,%s,%s blocked, walking around",
                        *target,
                    )
                    self._blocked[target] = now + _BLOCK_TTL
                    self._stuck_allowed_until = now + _STUCK_WINDOW
                self._retried_target = None
                self._step_toward(wp, pos, now)
            self._last_cmd = now
            self._key_retry = random_delay(_KEY_RETRY)  # doc: docs/prs/random-delays.md#spread

    def _plan_again(self) -> None:
        """The goal changed: plan the next step this tick, not after the key retry."""
        self._target = self._retried_target = None
        self._last_cmd = float("-inf")

    def on_target_killed(self) -> None:
        """A kill: look for a way again, over the tiles bumped so far too.

        The bumped tile is most often the dead creature's; kept, it closes a
        one-tile corridor and the waypoint is skipped instead of walked to.
        """
        self.stuck_on_creatures = False
        self._blocked.clear()  # ponytail: a wall is bumped once more, cheap
        self._bumped_into_creature.clear()
        # A look for echo raids mid-fight too: the scans run only while walking,
        # so one seen and gone in a fight left no trace (2026-12-03 Poacher Caves).
        pos = self._read_position()
        if pos is not None and self._frames is not None and self._active:
            self._scan(pos, self._clock())

    # -- internals ----------------------------------------------------------

    def _screen(self) -> np.ndarray | None:
        """The whole client window, for looking outside the tick regions."""
        grab = self._screen_grab or self._frames
        return None if grab is None else grab()

    # doc: docs/prs/depot.md#chat-toggle
    def _chat_turned_off(self) -> bool:
        """A walk key that did not move: with the chat on it typed a letter,
        so click the chat button off. True when it was on."""
        frame = self._screen()
        chat = None if frame is None else find_chat(frame)
        if chat is None or not chat[0]:
            return False
        logger.info(
            "cavebot: [stuck: chat-on] the chat is on, the walk keys type into it: turning it off"
        )
        self.release_walk_key()
        self._clicker.cancel()
        self._clicker.request(chat[1])
        return True

    def _reset_tracking(self) -> None:
        self._floor_changed_at = self._floor_change_wp = None
        self._last_pos = None
        self._last_move = self._clock()
        self._last_cmd = float("-inf")
        self._expected_z = None
        self._script_floor_wait = None
        self._sidesteps = 0
        self.stuck_on_creatures = False
        self._sends_done, self._hand_done_at = 0, None
        self._talk = None
        self._blocked_wait = False
        self._talk_stand = None
        self._boat, self._by_npc = None, False
        self._resyncs.clear()

    def _halt(self, alarm: str) -> None:
        logger.warning("cavebot: [stuck: %s] route %r stopped", alarm, self.route.name)
        self.alarm = alarm
        self._active = False
        self.stuck_on_creatures = False
        self._clicker.cancel()
        self.release_walk_key()

    def _read_position(self) -> Position | None:
        pos = self._state.snapshot().position
        return None if pos == Position(0, 0, 0) else pos

    def _nearest_waypoint(self) -> int:
        """Index of the positional waypoint closest to us on our floor (else 0)."""
        pos = self._read_position()
        if pos is None:
            return 0
        candidates = [
            (max(abs(wp.x - pos.x), abs(wp.y - pos.y)), i)
            for i, wp in enumerate(self.route.waypoints)
            if has_tile(wp) and wp.z == pos.z
        ]
        return min(candidates)[1] if candidates else 0

    def _resume_waypoint(self) -> int:
        """The last waypoint reached on this route when still close, else the nearest."""
        saved = _load_progress().get(self.route.name)
        pos = self._read_position()
        wps = self.route.waypoints
        if isinstance(saved, int) and 0 <= saved < len(wps) and pos is not None:
            after = self._after_done_tileless(saved, pos)
            if after is not None:
                return after
            # the saved one, or (just after its floor change) the next few on our floor:
            # 2026-11-26 a restart after a step 6->7 took the nearest, a ladder of
            # another leg one tile away, and climbed it for 18 minutes
            last = wps[saved]
            changed_floor = has_tile(last) and last.z != pos.z
            ahead = _RESUME_AHEAD if changed_floor else 1
            for index in range(saved, min(saved + ahead, len(wps))):
                wp = wps[index]
                if (
                    has_tile(wp)
                    and wp.z == pos.z
                    and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= RESUME_TILES
                ):
                    if index == saved and self._passed(pos, saved):
                        index += 1  # walking back to it is a step back for nothing
                    logger.info("cavebot: going on from waypoint %d, where the bot was", index)
                    return index
        nearest = self._nearest_waypoint()
        wp = wps[nearest]
        if pos is not None and not (
            has_tile(wp)
            and wp.z == pos.z
            and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= RESUME_TILES
        ):
            # Far from every waypoint (2026-12-03: in the Yalahar depot on a
            # Venore route, the nearest was 450 sqm off on the Ab'Dendriel way):
            # the start, whose go_to_city picks the way from this depot.
            logger.info("cavebot: no waypoint within %d sqm, starting the route", RESUME_TILES)
            return 0
        return nearest

    def _after_done_tileless(self, saved: int, pos: Position) -> int | None:
        """The waypoint after *saved* when *saved* (done) has no tile, a script
        or a deposit, and the next waypoint with one is close; else None.

        YalaharElves 2026-12-13 16:53-17:15: the timed recalibration restarted
        the bot as Depo_Break ended; with no tile to go by, the restart took the
        nearest walk waypoint, before the deposit: deposit and break again, four
        times. A goto or check (the next one is elsewhere) is not resumed after.
        """
        done = self.route.waypoints[saved]
        if has_tile(done) or done.action in ("goto", "check"):
            return None
        for wp in self.route.waypoints[saved + 1 :]:
            if has_tile(wp):
                if wp.z == pos.z and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= RESUME_TILES:
                    logger.info(
                        "cavebot: going on from waypoint %d, after waypoint %d (%s %s) done",
                        saved + 1, saved, done.action, done.label,
                    )  # fmt: skip
                    return saved + 1
                return None
        return None

    def _after_detour(self) -> int:
        """The waypoint to go on with after a detour: the one we were walking to
        when it is on our floor and within ``RESUME_TILES``, else the nearest.

        Not just the nearest: a way to town and the way back share streets
        (2026-11-22: an echo raid on the way to the depot resumed on the way
        back, whose check jumped to town again, a loop).
        """
        pos = self._read_position()
        wp = self.route.waypoints[self.route.current]
        if (
            pos is not None
            and has_tile(wp)
            and wp.z == pos.z
            and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= RESUME_TILES
        ):
            return self.route.current
        return self._nearest_waypoint()

    def _resolve_jumps(self) -> bool:
        """Skip labels / follow gotos; False when the route ended or looped, or while
        a ``check`` without a tile is read on the worker."""
        check = self._check_at(self.route.current)
        if check is not None:
            self.route.current = check
            if self._check_pending():
                return False
        index = self._positional_from(self.route.current)
        if index is None:
            if self._active:
                logger.info("cavebot: route %r complete", self.route.name)
                self._active = False
            return False
        self.route.current = index
        return True

    def _positional_from(self, index: int, *, peek: bool = False) -> int | None:
        """The first positional waypoint from *index* on, following labels and gotos.

        None at the end of a route with ``loop`` off, or after a goto loop
        (which halts the route). *peek* (a lookahead, not the bot moving on):
        a ``check`` jumps only on a pressed Refill now and leaves it pressed,
        and no supplies are read (2026-12-19: fights looked ahead every tick).
        """
        wps = self.route.waypoints
        for _ in range(len(wps) + 1):
            if index >= len(wps):
                if not self.route.loop:
                    return None
                index = 0
                continue
            wp = wps[index]
            if has_tile(wp):
                return index
            elif wp.action == "label":
                index += 1
            elif wp.action == "goto" or (
                wp.action == "check" and (self.refill_now if peek else self._refill_due())
            ):
                if wp.action == "check" and not peek:
                    logger.info("cavebot: refill due, jump to %r", wp.label)
                    self.refill_now = False
                index = next(
                    i + 1 for i, w in enumerate(wps) if w.action == "label" and w.label == wp.label
                )
            elif wp.action == "check":
                index += 1
            else:
                return index
        self._halt("goto_loop")
        return None

    def in_town_part(self) -> bool:
        """The route runs its town part: a depot or shop comes before the next ``check``."""
        checks = any(wp.action == "check" for wp in self.route.waypoints)
        return self._active and checks and not self.check_ahead()

    def check_ahead(self) -> bool:
        """The route comes to a refill ``check`` before any depot or shop: it is hunting."""
        wps, index = self.route.waypoints, self.route.current
        for _ in range(len(wps)):
            if index >= len(wps):
                if not self.route.loop:
                    return False
                index = 0
            wp = wps[index]
            if wp.action == "check":
                return True
            if wp.action in TOWN_ACTIONS:
                return False
            if wp.action == "goto":
                index = next(
                    i for i, w in enumerate(wps) if w.action == "label" and w.label == wp.label
                )
            index += 1
        return False

    @property
    def refill_now(self) -> bool:
        """Refill now was pressed: the next ``check`` jumps to town."""
        return self._refill_now

    @refill_now.setter
    def refill_now(self, on: bool) -> None:
        if on != self._refill_now:  # logged: a press that went nowhere shows (2026-12-19)
            logger.info("cavebot: Refill now %s", "pressed" if on else "used")
        self._refill_now = on

    # doc: docs/prs/refill.md#check-waypoint
    def _refill_due(self) -> bool:
        self._check_job = None  # answered: a read under way is for a check now behind
        if self.refill_now:
            logger.info("check: Refill now | refill")
            return True
        answer, self._check_answer = self._check_answer, None
        if answer is None:
            answer = self._supplies_low is not None and self._supplies_low()
        return answer

    def count_in_fight(self) -> None:
        """Count the potions while a fight goes on too: the loop calls it every tick."""
        now = self._clock()
        if self._active and now - self._counted_at >= _COUNT_EVERY_FIGHTING:
            self._count_wanted = True
        self._count_after_fight(now)

    def _count_after_fight(self, now: float) -> None:
        """Count cap and potions after a fight, not only at the ``check`` waypoints.

        2026-12-30: a check passed with 151 mana potions, the next was 100 steps
        on, and nine minutes of fights on the way drank them all. Low: the next
        check jumps. Targeting stays on all the way out, never past the monsters
        (owner, 2026-12-30 and 2026-12-31).
        """
        job = self._count_job
        if job is not None:
            if not job.done():
                return
            self._count_job = None
            try:
                low = job.result()
            except Exception:  # noqa: BLE001 - the next fight counts again
                logger.exception("cavebot: potion count after a fight failed")
                return
            if low and self._hunting():
                logger.info("cavebot: supplies low, leaving at the next check, targeting stays on")
                self.refill_now = True
            return
        if not self._count_wanted or now - self._counted_at < _COUNT_EVERY:
            return
        self._count_wanted = False
        if self._check_pool is None or self._supplies_low is None or not self._hunting():
            return
        if (frame := self._screen()) is not None:
            self._counted_at = now
            self._count_job = self._check_pool.submit(self._supplies_low, frame, unread_low=False)

    def _hunting(self) -> bool:
        """Fighting on the way to a refill ``check``, with no refill asked for yet."""
        off = self._scripts is not None and self._scripts.targeting_turned_off
        return not off and not self.refill_now and self.check_ahead()

    def _check_at(self, index: int) -> int | None:
        """The ``check`` without a tile the route comes to at *index*, over labels
        and gotos; None when something else comes first."""
        wps = self.route.waypoints
        for _ in range(len(wps)):
            if index >= len(wps):
                if not self.route.loop:
                    return None
                index = 0
            wp = wps[index]
            if wp.action == "check" and not has_tile(wp):
                return index
            if wp.action == "goto":
                index = next(
                    i for i, w in enumerate(wps) if w.action == "label" and w.label == wp.label
                )
            elif wp.action != "label":
                return None
            index += 1
        return None

    def _read_check_ahead(self, wp: Waypoint, pos: Position, now: float) -> None:
        """Start the read of a ``check`` right after the walk waypoint *wp* near it.

        Read on arrival it held the tick 0.4 s with a walk key down: the bot ran
        past the turn and lost a second at every check (Middle Spike 2026-12-31).
        """
        if self._check_pool is None or self._supplies_low is None or self.refill_now:
            return
        if wp.action not in ("walk", "node") or wp is not self.route.waypoints[self.route.current]:
            return
        if max(abs(wp.x - pos.x), abs(wp.y - pos.y)) > _CHECK_AHEAD_TILES:
            return
        index, job = self._check_at(self.route.current + 1), self._check_job
        if index is None:
            return
        if job is not None and job[0] == index:
            fresh = now - job[1] <= _CHECK_FRESH or not job[2].done()
            if fresh or self._still_low(job):
                return
        if (frame := self._screen()) is not None:
            self._check_job = (index, now, self._check_pool.submit(self._supplies_low, frame))

    def _still_low(self, job: tuple[int, float, Future[bool]]) -> bool:
        """A read that said low a short while ago: potions only get fewer until the shop."""
        _, at, answer = job
        recent = self._clock() - at <= _CHECK_LOW_KEPT
        return recent and answer.done() and answer.exception() is None and answer.result()

    def _check_pending(self) -> bool:
        """True while the refill check of the reached ``check`` waypoint is read on
        the worker: the bot waits on it (its potion search held the tick ~1 s,
        Forest Fury 2026-12-11 12:51:36). Its answer is then taken by
        :meth:`_refill_due`, exactly as if read in the tick."""
        if self._check_pool is None or self._supplies_low is None or self.refill_now:
            return False
        index, now = self.route.current, self._clock()
        job = self._check_job
        if job is not None and (job[0] != index or now - job[1] > _CHECK_FRESH):
            # Left the check meanwhile: read again. A low answer stays true.
            if job[0] != index or not self._still_low(job):
                job = self._check_job = None
        if job is None:
            frame = self._screen()
            if frame is None:
                return False  # no frame to hand over: read in the tick as before
            self._check_job = (index, now, self._check_pool.submit(self._supplies_low, frame))
            return True
        if not job[2].done():
            return True
        self._check_job = None
        try:
            self._check_answer = job[2].result()
        except Exception:  # noqa: BLE001 - read in the tick instead, as before
            logger.exception("cavebot: refill check failed on the worker")
        return False

    # doc: docs/prs/refill.md#drag-waypoint
    def _hand_sends(self, wp: Waypoint) -> list[Callable[[], object]]:
        """The wire commands of a ``say`` / ``key`` / ``drag``, in order."""
        if wp.action == "wait":
            return []
        if wp.action == "script":
            scripts = self._scripts
            return [] if scripts is None else [lambda: scripts.start(wp.label)]
        send = self._input
        assert send is not None  # __init__: hand actions need it
        if wp.action in ("drag", "deposit"):
            if wp.action == "deposit":
                assert self._deposit_drag is not None  # _hand_action: found first
                (x1, y1), (x2, y2) = self._deposit_drag
            else:
                x1, y1, x2, y2 = (int(v) for v in wp.label.split())
            a, b = self._clicker.to_wire((x1, y1)), self._clicker.to_wire((x2, y2))
            return [
                lambda: send.mouse_to(*a),
                lambda: send.mouse_down(ClickSide.LEFT),
                lambda: send.mouse_to(*b),
                lambda: send.mouse_up(ClickSide.LEFT),
            ]
        keys = [wp.label] if wp.action in ("key", "step") else say_keys(wp.label)
        return [functools.partial(send.press_combo, k) for k in keys]

    def _drop_first(self, now: float) -> bool:
        """True while the throwaway items drop before this deposit (at most
        DROP_BEFORE_DEPOSIT_SECONDS)."""
        drop = self.drop_items
        if drop is None or self._clicker.busy:
            return False
        if self._drop_asked_at is None:
            self._drop_asked_at = now
            drop.drop_all()
            logger.info("cavebot: deposit: dropping the throwaway items first")
            return True
        return drop.dropping_all and now - self._drop_asked_at < DROP_BEFORE_DEPOSIT_SECONDS

    # doc: docs/prs/refill.md#say-key-waypoints
    def _hand_action(self, wp: Waypoint, now: float) -> None:
        """Send the next command of a hand action, then hold before moving on."""
        self._last_move = now  # standing still here is not being stuck
        if wp.action == "deposit" and self._deposit_drag is None:
            if self._drop_first(now):
                self.release_walk_key()
                return
            if self._clicker.busy:
                self._clicker.step()  # the right-click on the locker
            elif self._stash is None:
                self._open_locker(now)
            elif not self._next_deposit():
                self._sends_done, self._hand_done_at = 0, None
                self._advance()
            return
        sees = (self._screen_grab or self._frames) is not None
        if wp.action in ("bank", "trade") or (wp.action == "say" and sees):
            self._talk_step(wp, now)
            return
        if self._hand_done_at is None:
            sends = self._hand_sends(wp)
            if self._sends_done < len(sends):
                if now < self._talk_wait:
                    return  # the gap after a typed key
                if self._sends_done == 0 and wp.action == "script":
                    logger.info("cavebot: script %r from %s", wp.label, self._where())
                dropped = getattr(self._input, "dropped", 0)
                sends[self._sends_done]()
                if getattr(self._input, "dropped", 0) == dropped:
                    self._sends_done += 1
                    if wp.action == "say":  # doc: docs/prs/human-timing.md#typing
                        self._talk_wait = now + typing_gap()
                return
            self._hand_done_at = now
        hold = float(wp.label) if wp.action == "wait" else _HAND_HOLD[wp.action]
        if now - self._hand_done_at >= hold:
            self._sends_done, self._hand_done_at = 0, None
            if wp.action == "deposit":  # the next listed item, or done when none is left
                self._deposit_drag = None
                self._deposits += 1
                return
            script_index = self.route.current
            if wp.action == "step":  # a step may lead down a hole or stairs
                self._floor_changed_at, self._floor_change_wp = now, wp
            self._advance()
            if wp.action == "step":
                self._hint_far_landing(wp)
            following = [
                w for w in self.route.waypoints[self.route.current :]
                if has_tile(w) and w.action not in JUMP_ACTIONS
            ]  # fmt: skip
            if wp.action == "script" and has_tile(wp) and following and following[0].z != wp.z:
                self._script_floor_wait = (script_index, wp.z, now + _SCRIPT_FLOOR_WAIT)

    # doc: docs/prs/depot.md#chat-toggle
    # doc: docs/prs/depot.md#bank-deposit
    def _talk_step(self, wp: Waypoint, now: float) -> None:
        """One step of an NPC talk (:func:`talk_steps`) per tick, then the route moves on."""
        if self._talk is None:
            if wp.action == "trade":
                self._buying = self._buy_list()
                self._rows_bought, self._bought = set(), None
                self._talk = trade_steps(self._buying, self._npc_tab_hotkey)
            elif wp.action == "say":
                following = self.route.waypoints[self.route.current + 1 :][:1]
                more = any(w.action == "say" for w in following)
                self._talk = say_steps(wp.label, self._npc_tab_hotkey, more=more)
            else:  # doc: docs/prs/random-delays.md#one-bank-round
                self._talk = talk_steps(self._npc_tab_hotkey, ("hi", "deposit all", "yes"))
            self._talk_since, self._talk_wait = now, float("-inf")
        if now - self._talk_since >= _TALK_ALARM and self.alarm != wp.action:
            logger.warning("cavebot: %s: no success for 3 min, still trying", wp.action)
            self.alarm = wp.action
        if self._clicker.busy:
            self._clicker.step()  # the chat button
            return
        if now < self._talk_wait:
            return
        if self._sends_done == len(self._talk):
            if self.alarm == wp.action:
                self.alarm = None
            if wp.action == "boat" and self._boat is not None:
                self._talk, self._sends_done = None, 0
                self._boat.sail(now)
                return
            if wp.action == "trade":
                if not self._ready_to_hunt(now):
                    return
                rows = {
                    s[1] for s in self._talk if isinstance(s, tuple) and s[0] in ("health", "mana")
                }
                if rows and rows <= self._rows_bought:
                    self._bought = now, wp
            if wp.action == "npc":
                logger.info(
                    "cavebot: npc: talked to %s", self._boat.captain.name if self._boat else "?"
                )
            self._advance()
            return
        step = self._talk[self._sends_done]
        if isinstance(step, bool):  # the chat on (True) or off
            frame = self._screen()
            chat = None if frame is None else find_chat(frame)
            if chat is None:
                return  # not seen: look again
            if chat[0] == step:
                self._sends_done += 1
            else:
                self._clicker.request(chat[1])
                self._talk_wait = now + random_delay(_CHAT_CLICK_WAIT)
        elif isinstance(step, float):
            self._talk_wait = now + step
            self._sends_done += 1
        elif isinstance(step, tuple):
            self._trade_op(*step, now)
        else:
            assert self._input is not None  # __init__: bank needs it
            dropped = getattr(self._input, "dropped", 0)
            self._input.press_combo(step)
            if getattr(self._input, "dropped", 0) == dropped:
                self._sends_done += 1
                self._talk_wait = now + typing_gap()  # doc: docs/prs/human-timing.md#typing

    @property
    def shopping(self) -> bool:
        """A ``trade`` goes on, also for the moment between two when it buys again."""
        at, wps = self.route.current, self.route.waypoints
        on_trade = 0 <= at < len(wps) and wps[at].action == "trade"
        return on_trade and (self._talk is not None or self._shop_redos > 0)

    @property
    def potions_bought_at(self) -> float | None:
        """When the last ``trade`` got its potions, None while the shop is not done with:
        the purchase failed or goes on, or an NPC talk comes next at the same shop."""
        if self._bought is None or self._talk is not None:
            return None
        at, shop = self._bought
        wps, index = self.route.waypoints, self.route.current
        for _ in range(len(wps)):
            if index >= len(wps):
                break
            wp = wps[index]
            if wp.action == "goto":
                index = next(
                    i for i, w in enumerate(wps) if w.action == "label" and w.label == wp.label
                )
            elif has_tile(wp) and (
                wp.z != shop.z or max(abs(wp.x - shop.x), abs(wp.y - shop.y)) > _SAME_SHOP
            ):
                break  # the route has left the shop
            elif wp.action in _NPC_ACTIONS:
                return None
            index += 1
        return at

    def _ready_to_hunt(self, now: float) -> bool:
        """After a ``trade``: enough potions, then the gear."""
        if not self._stocked:
            self._stocked = self._stocked_up(now)
        if not self._stocked or not self._geared_up(now):
            return False
        self._stocked = False
        self._check_gold()
        return True

    def _check_gold(self) -> None:
        """Warn when the gold left is under ``LOW_GOLD_TRIPS`` such shopping trips."""
        (before, after), self._gold = self._gold, [None, None]
        if after is None:
            logger.info("cavebot: gold after shopping: does not read")
            return
        spent = max(0, before - after) if before is not None else 0
        logger.info("cavebot: gold after shopping: %d (%d spent)", after, spent)
        trips = after // max(spent, MIN_TRIP_COST)
        if trips < LOW_GOLD_TRIPS:
            text = f"only {after:,} gold left, enough for about {trips} more shopping trips"
            self.notice = f"{self.notice}; {text}" if self.notice else text

    def _stocked_up(self, now: float) -> bool:
        """After a ``trade``: more potions than the refill trigger, or the count does not read.

        Too few: the trade is done again, ``_SHOP_REDOS`` times, then the
        character leaves the game: with so few the hunt would turn back at its
        first check, or worse.
        """
        if not self._potions_needed or self._potion_counts is None:
            return True
        counts = self._potion_counts()
        got = {kind: counts.get(kind) for kind in self._potions_needed}
        text = ", ".join(
            f"{kind} {'?' if n is None else n} (refill under {self._potions_needed[kind]})"
            for kind, n in got.items()
        )
        few = [k for k, n in got.items() if n is not None and n <= self._potions_needed[k]]
        if few:
            self._count_reads = 0
            if self._shop_redos < _SHOP_REDOS:
                self._shop_redos += 1
                logger.warning("cavebot: too few potions to hunt: %s: buying again", text)
                self._talk, self._sends_done = None, 0
                self._rebought_rows = set()
                return False
            self._shop_redos = 0
            self.leave_game = f"too few potions to hunt after shopping: {text}"
            self._halt("no potions")
            return False
        if None in got.values() and self._count_reads < _COUNT_READS:
            self._count_reads += 1
            self._talk_wait = now + 1.0
            return False
        self._shop_redos = self._count_reads = 0
        logger.info("cavebot: potions before the hunt: %s: go", text)
        return True

    def _row_kind(self) -> str | None:
        """``health`` or ``mana``: what the buy-list row under way counts; else None."""
        steps = (self._talk or [])[self._sends_done + 1 :]
        ops = [s[0] for s in steps if isinstance(s, tuple)]
        return next((op for op in ops if op in ("health", "mana", "count")), None)

    def _with_loot_room(
        self, percent: int, counts: dict[str, int | None], row: str | None = None
    ) -> float:
        """*percent* of the free capacity above the loot's room, as a percent of all of it.

        Buying 80 % and then 50 % of the rest left 30 oz: the bot turned back
        after one round (Forest Fury 2026-12-29 11:32). With too few potions
        to hunt and little room the row's own percent stands. 100 oz were full
        after the first fights (Yalahar Arena 2026-12-31: 6 oz left). Only the
        kind the *row* buys counts: more mana is no help with too few health potions.
        """
        few = any(
            (n := counts.get(kind)) is None or n <= need
            for kind, need in self._potions_needed.items()
            if row not in self._potions_needed or kind == row
        )
        cap = self._free_cap() if percent and self._free_cap is not None else None
        if not cap or (few and cap <= 2 * _LOOT_ROOM_FEW):
            return percent
        keep = LOOT_ROOM if self.route.loot_room is None else self.route.loot_room
        if few and self._shop_redos:
            keep = min(keep, _LOOT_ROOM_FEW)
        room = percent * max(0, cap - keep) / cap
        if round(room) < percent:
            logger.info(
                "cavebot: trade: %d oz free, %d kept for loot: %d%% instead of %d%%",
                cap, keep, round(room), percent,
            )  # fmt: skip
        return room

    def _geared_up(self, now: float) -> bool:
        """Before the hunt: weapon, armor and backpack are worn (or the slots do not read)."""
        empty = self._empty_slots() if self._empty_slots is not None else None
        if empty and self._gear_looks < _GEAR_LOOKS:
            self._gear_looks += 1  # a tooltip or a drag may cover a slot: look again
            self._talk_wait = now + 1.0
            return False
        self._gear_looks = 0
        if empty is not None:
            logger.info(
                "cavebot: gear before the hunt: %s", f"no {', '.join(empty)}" if empty else "ok"
            )
        if not empty:
            return True
        if any(slot in MUST_WEAR for slot in empty):
            self.leave_game = f"no {', '.join(empty)} on"
            self._halt("no gear")
            return False
        self.notice = f"hunting with no {', '.join(empty)} on"
        return True

    def _buy_list(self) -> list[tuple[str, int]]:
        """The route's buy list with the potions the character drinks now."""
        tier = self._potion_tier
        if tier is None:
            return list(self.route.buy)
        return [(tier.item(item), percent) for item, percent in self.route.buy]

    # doc: docs/prs/depot.md#trade-waypoint
    def _trade_op(self, op: str, a: int, b: int, now: float) -> None:
        """One tuple step of :func:`trade_steps`."""
        if op == "win":
            frame = self._screen()
            self._trade_at = None if frame is None else find_picture(frame, TRADE)
            if self._trade_at is not None:
                self._trade_wait_until = None
                self._sends_done += 1
            elif self._trade_wait_until is None:
                # doc: docs/prs/human-timing.md#trade-wait
                self._trade_wait_until = now + random.uniform(*_TRADE_WAIT)
            elif now >= self._trade_wait_until:
                logger.info("cavebot: trade: no trade window, talking again")
                self._trade_wait_until, self._sends_done = None, 0
                self._boat, self._by_npc = None, False  # the NPC may have walked off
            return
        if op == "gold":
            frame = self._screen()
            gold = None if frame is None or not self._trade_at else read_gold(frame, self._trade_at)
            if a or self._gold[0] is None:  # bought again: the first look stands
                self._gold[a] = gold
            self._sends_done += 1
            return
        if op == "full":
            op, a, b = "to", _SLIDER_MIN[0] + _SLIDER_SPAN, _SLIDER_MIN[1]
        if op == "slide":
            self._full_price, self._slider_moves = self._price(), 0
            self._slider_at, self._slider_seen = self._row_percent, []
            op, a, b = "to", *self._slider_spot()
        if op == "fit":
            if not self._slider_off():
                self._sends_done += 1
                return
            self._sends_done -= 1  # "to" adds it back: this step looks again
            self._talk_wait = now + 0.5
            op, a, b = "to", *self._slider_spot()
        if op in ("count", "health", "mana"):
            counts = self._potion_counts() if self._potion_counts is not None else {}
            if op == "count":
                self._potions_before = counts
                self._row_percent = self._with_loot_room(a, counts, self._row_kind())
            else:
                before, after = self._potions_before.get(op), counts.get(op)
                if before is not None and after is not None and after <= before:
                    if a in self._rebought_rows:
                        logger.warning("cavebot: trade: %s potions still not up, moving on", op)
                    else:
                        logger.info("cavebot: trade: %s potions did not go up, buying again", op)
                        self._rebought_rows.add(a)
                        self._sends_done = a
                        return
                elif before is not None and after is not None:
                    self._rows_bought.add(a)
            self._sends_done += 1
            return
        if op == "row":
            assert self._trade_at is not None  # "win" came first
            frame = self._screen()
            item = self._trade_item(a)
            if not item_picture(item).exists():  # no icon to tell it by: the first row
                spot: tuple[int, int] | None = (
                    self._trade_at[0] + _FIRST_ROW[0],
                    self._trade_at[1] + _FIRST_ROW[1],
                )
            else:
                spot = None if frame is None else find_item_row(frame, self._trade_at, item)
            if spot is None:  # the list is still filtering: look again next tick
                if self._row_wait_until is None:
                    self._row_wait_until = now + _ROW_WAIT
                elif now >= self._row_wait_until:
                    # 2026-12-29: the search box was empty (haste pressed while
                    # typing) and the trade waited for the row for good
                    logger.info("cavebot: trade: %r not in the list, typing it again", item)
                    self._row_wait_until = None
                    self._sends_done = self._row_start(a)
                return
            self._row_wait_until = None
            self._clicker.request(spot)
            self._sends_done += 1
            return
        send = self._input
        assert self._trade_at is not None and send is not None  # "win" came first
        point = (self._trade_at[0] + a, self._trade_at[1] + b)
        if op == "click":
            self._clicker.request(point)
            self._sends_done += 1
            return
        dropped = getattr(send, "dropped", 0)
        if op == "to":
            send.mouse_to(*self._clicker.to_wire(point))
        elif op == "down":
            send.mouse_down(ClickSide.LEFT)
        else:
            send.mouse_up(ClickSide.LEFT)
        if getattr(send, "dropped", 0) == dropped:
            self._sends_done += 1

    def _price(self) -> int | None:
        frame = self._screen()
        return None if frame is None or not self._trade_at else read_price(frame, self._trade_at)

    def _slider_spot(self) -> tuple[int, int]:
        x, y = _SLIDER_MIN
        return x + round(self._slider_at * _SLIDER_SPAN / 100), y

    def _slider_off(self) -> bool:
        """True when the slider must move on; ``_slider_at`` then holds where to.

        2026-12-30: it stood at 31 % instead of 60 %, unseen: 90 mana potions, and
        the health row then took the rest of the backpack.
        """
        price, full = self._price(), self._full_price
        if price is None or not full:
            logger.info("cavebot: trade: the price does not read, the amount is not checked")
            return False
        share = 100 * price / full
        off = self._row_percent - share
        self._slider_seen.append((self._slider_at, share))
        if abs(off) > _SLIDER_NEAR and self._slider_moves <= _SLIDER_MOVES:
            to = self._slider_next(off)
            self._slider_moves += 1
            logger.info(
                "cavebot: trade: slider put at %.0f%% stands at %.0f%% (wanted %.0f%%), to %.0f%%",
                self._slider_at, share, self._row_percent, to,
            )  # fmt: skip
            self._slider_at = to
            return True
        logger.info(
            "cavebot: trade: slider at %.0f%% (wanted %.0f%%), price %d of %d, %d corrections",
            share, self._row_percent, price, full, self._slider_moves,
        )  # fmt: skip
        return False

    def _slider_next(self, off: float) -> float:
        """Where to put the slider next, *off* percent short of the row's share.

        Between the nearest spots that gave too little and too much: moving by
        *off* alone swung past the amount, and after five moves it stood at 87 %
        instead of 69 % (2026-12-30 22:38: 422 mana potions, room for 45 health).
        The last move goes to the best spot seen.
        """
        want, seen = self._row_percent, self._slider_seen
        if self._slider_moves == _SLIDER_MOVES:
            return min(seen, key=lambda s: abs(s[1] - want))[0]
        under = max((at for at, share in seen if share < want), default=0.0)
        over = min((at for at, share in seen if share > want), default=100.0)
        to = min(100.0, max(0.0, self._slider_at + off))
        if under < over and not under < to < over:
            to = (under + over) / 2
        return to

    def _trade_item(self, step: int) -> str:
        """The item whose search was typed before *step* of the trade."""
        assert self._talk is not None
        rows = [
            i for i, s in enumerate(self._talk[:step]) if isinstance(s, tuple) and s[0] == "count"
        ]
        return self._buying[len(rows) - 1][0]

    def _row_start(self, step: int) -> int:
        """The first step of the buy-list row that *step* of the trade belongs to."""
        assert self._talk is not None
        return max(
            i for i, s in enumerate(self._talk[:step]) if isinstance(s, tuple) and s[0] == "count"
        )

    # doc: docs/prs/steps.md#step-waypoint
    def _stepped(self, wp: Waypoint, pos: Position, now: float) -> bool:
        """True once a ``step`` or hand action is on its tile: from then on it runs.

        A script waits there until the step is over: it clicks tiles around the player.

        # doc: docs/prs/position-tracking.md#script-tile
        """
        started = self._sends_done > 0 or self._hand_done_at is not None or self._talk is not None
        settled = wp.action != "script" or now - self._moved_at >= _VIEW_SETTLE
        if not started and settled and (pos.x, pos.y, pos.z) == (wp.x, wp.y, wp.z):
            self._clicker.cancel()  # no walk click after the key
            return True
        return started

    # doc: docs/prs/steps.md#floor-change-tiles
    def _learn_jump(self, pos: Position, since_tick: float = 0.0) -> None:
        """Remember the key's target tile when walking onto it moved the player elsewhere.

        Not after a late tick with the player as far off as a held key walks in that
        time: ordinary floor was avoided from then on (2027-01-02, 8 times).
        """
        old, target = self._previous_pos, self._target
        wp = self.route.waypoints[self.route.current]
        if (
            old is None
            or target is None
            or wp.action in ("step", "boat", "npc", "say", *_DANGER_ACTIONS, *_FLOOR_DELTA)
        ):
            return
        if pos.z != old.z or max(abs(pos.x - old.x), abs(pos.y - old.y)) > _JUMP_TILES:
            far = max(abs(pos.x - old.x), abs(pos.y - old.y))
            if pos.z == old.z and since_tick > _LATE_TICK and far <= since_tick * _FASTEST_WALK:
                return
            if self._took_stairs_beside(old, target, pos):
                logger.info("cavebot: walked onto the stairs beside %s,%s,%s", *target)
                return
            logger.info("cavebot: tile %s,%s,%s moved the player, avoiding it", *target)
            self._jumped.add(target)

    def _took_stairs_beside(
        self, old: Position, target: tuple[int, int, int], pos: Position
    ) -> bool:
        """The map's stairs next to *old* lead to *pos*: they moved the player, not *target*.

        2026-12-31: blamed for them, the only gap in a wall was avoided from then on.
        """
        cost = self._cost_map
        if pos.z == old.z or cost is None or cost.empty or cost.floor_change(*target):
            return False
        near = range(-_JUMP_TILES, _JUMP_TILES + 1)
        return any(
            change.to[2] == pos.z and max(abs(change.to[0] - pos.x), abs(change.to[1] - pos.y)) <= 1
            for dx in near
            for dy in near
            for change in self._floor_changes(old.x + dx, old.y + dy, old.z)
        )

    def _danger_tiles(self) -> set[tuple[int, int, int]]:
        """Tiles that change the floor or teleport: stairs, holes, step targets, learned jumps."""
        tiles = set(self._jumped)
        for wp in self.route.waypoints:
            if wp.action in _DANGER_ACTIONS:
                tiles.add((wp.x, wp.y, wp.z))
            elif wp.action == "step":
                dx, dy = next(d for d, key in WALK_KEYS.items() if key == wp.label)
                tiles.add((wp.x + dx, wp.y + dy, wp.z))
        return tiles

    # doc: docs/prs/walking.md#skip-unreachable
    def _unreachable_again(self, index: int) -> bool:
        """Count a skip of waypoint *index*; halt the route on the
        ``UNREACHABLE_LOOP_TIMES``-th within ``UNREACHABLE_LOOP_SECONDS``.

        A closed door on YalaharElves made waypoint 218 unreachable: the skip
        went back to 209, the route walked round to 217 and was stuck at 218
        again, 10 min in a loop (2026-11-28).
        """
        now = self._clock()
        recent = self._unreachable_skips.get(index, [])
        times = [t for t in recent if now - t < UNREACHABLE_LOOP_SECONDS]
        times.append(now)
        self._unreachable_skips[index] = times
        if len(times) < UNREACHABLE_LOOP_TIMES:
            return False
        logger.warning(
            "cavebot: [stuck: unreachable-loop] waypoint %d unreachable %d times in %g s",
            index,
            len(times),
            UNREACHABLE_LOOP_SECONDS,
        )
        self._unreachable_skips.pop(index, None)
        if now - self._relocated_at >= RELOCATE_SECONDS:
            self._relocate(now)
            return True
        self._halt("unreachable_loop")
        return True

    def _relocate(self, now: float) -> None:
        """Forget the position, search the whole map for it, then go on from
        the nearest waypoint (:meth:`_resume_waypoint`)."""
        logger.warning("cavebot: position may be wrong: searching the whole map, then going on")
        self._relocated_at = now
        self._unreachable_skips.clear()
        self.release_walk_key()
        self._clicker.cancel()
        with self._state.lock():
            self._state.position = Position(0, 0, 0)
            self._state.position_hint = Position(0, 0, 0)
        self._resume_pending = True
        self._target = self._retried_target = None

    def _redo_script(self, pos: Position) -> bool:
        """Run the script just passed again when the way past it is blocked.

        A door script (``door_up``) that did not open the door, or a creature
        standing in it, left the route blocked for good: the script only ran
        once (owner 2026-12-02: stuck 100 times at the cave door). Only a script
        within 2 waypoints back, with its stand (the positional waypoint
        before it) within 3 tiles, and at most ``_SCRIPT_REDOS`` times a minute.
        """
        wps = self.route.waypoints
        now = self._clock()
        for index in range(self.route.current - 1, max(self.route.current - 3, -1), -1):
            wp = wps[index]
            if wp.action != "script" or wp.label in _NO_WAY_SCRIPTS:
                continue
            stand = next((w for w in reversed(wps[:index]) if has_tile(w)), None)
            if stand is None or stand.z != pos.z:
                return False
            if max(abs(stand.x - pos.x), abs(stand.y - pos.y)) > 3:
                return False
            times = [t for t in self._script_redos.get(index, []) if now - t < 60.0]
            if len(times) >= _SCRIPT_REDOS:
                return False
            self._script_redos[index] = [*times, now]
            logger.info(
                "cavebot: [stuck: blocked-tile] no way past after script %r, running it again",
                wp.label,
            )
            self.route.current = index
            self._blocked.clear()
            self._target = self._retried_target = None
            return True
        return False

    def _wait_after_break(self) -> bool:
        """Just past a break script and the way is blocked (a player at the depot):
        wait for it, ``_BREAK_WAIT`` seconds at most.

        The break was run again instead, as a door script is: 7 more minutes
        in the depot (2026-12-29 23:22).
        """
        wps, current = self.route.waypoints, self.route.current
        if not any(
            wp.action == "script" and wp.label in _BREAK_SCRIPTS
            for wp in wps[max(current - 2, 0) : current]
        ):
            return False
        now = self._clock()
        index, since = self._break_blocked
        if index != current or now - since > 2 * _BREAK_WAIT:  # a new one
            self._break_blocked = (current, now)
            logger.info(
                "cavebot: [stuck: blocked-tile] the way out after the break is blocked, waiting"
            )
        elif now - since > _BREAK_WAIT:
            return False
        retry = now + random_delay(_BLOCKED_RETRY)
        self._blocked = {t: min(end, retry) for t, end in self._blocked.items()}
        return True

    def _stand_of_talk(self) -> int | None:
        """The tile waypoint before the ``say`` waypoints just passed, else None."""
        wps = self.route.waypoints
        index = self.route.current - 1
        while index > 0 and wps[index].action == "say" and not has_tile(wps[index]):
            index -= 1
        said = index < self.route.current - 1
        return index if said and index >= 0 and has_tile(wps[index]) else None

    def _redo_talk(self, pos: Position, walkable: Callable[[int, int, int], bool]) -> bool:
        """Talk to the guard again when the way past them stays blocked.

        A guard that does not let the character past (Tony at the Yalahar arena,
        2026-12-29) was only asked once: the route tried every later waypoint
        behind the gate for 48 minutes. Every ``_TALK_REDO`` seconds the route
        goes back to the talk's stand; in between it waits, and skips nothing.
        """
        stand = self._stand_of_talk()
        if stand is None:
            stand = self._talk_stand
        if stand is None or stand >= len(self.route.waypoints):
            return False
        wp = self.route.waypoints[stand]
        start, goal = (pos.x, pos.y, pos.z), (wp.x, wp.y, wp.z)
        if wp.z != pos.z or max(abs(wp.x - pos.x), abs(wp.y - pos.y)) > _TALK_NEAR:
            return False
        if start != goal and next_step(start, goal, walkable) is None:
            return False
        self._talk_stand = stand
        now = self._clock()
        if now - self._talk_redone_at < _TALK_REDO:
            retry = now + random_delay(_BLOCKED_RETRY)
            self._blocked = {t: min(end, retry) for t, end in self._blocked.items()}
            return True
        self._talk_redone_at = now
        logger.info("cavebot: [stuck: no-way-past] not let past after the talk, talking again")
        self.route.current = stand
        self._blocked.clear()
        self._target = self._retried_target = None
        return True

    def _skip_unreachable(self, pos: Position, walkable: Callable[[int, int, int], bool]) -> None:
        """Move on to the next waypoint with a path over *walkable*.

        None has one: try the next waypoint on this floor anyway (wrapping), so
        an earlier waypoint gets the character unstuck. The map reaches none on
        this floor (a closed-off platform): leave by the nearest floor change.
        None on this floor: retry the blocked tiles.

        # doc: docs/prs/client-hotkeys.md#next-waypoint-when-stuck
        """
        if self._wait_after_break() or self._redo_script(pos) or self._redo_talk(pos, walkable):
            return
        start, index = (pos.x, pos.y, pos.z), self.route.current
        same_floor: int | None = None
        for _ in range(len(self.route.waypoints)):
            following = self._positional_from(index + 1, peek=True)
            if following is None or following == self.route.current:
                break
            index = following
            wp = self.route.waypoints[index]
            goal = (wp.x, wp.y, wp.z)
            if max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= _REACH.get(wp.action, 1):
                continue  # reached at once: straight back to the unreachable one
            if wp.z == pos.z and same_floor is None:
                same_floor = index
            if wp.z == pos.z and next_step(start, goal, walkable) is not None:
                if self._unreachable_again(self.route.current):
                    return
                logger.info(
                    "cavebot: [stuck: unreachable] waypoint %d unreachable, skipping to %d",
                    self.route.current,
                    index,
                )
                self.route.current = index
                self._target = self._retried_target = None
                return
        if not self._active:  # a goto loop already halted it
            return
        on_floor = [w for w in self.route.waypoints if has_tile(w) and w.z == pos.z]
        if not any(self._map_reaches(pos, w) for w in on_floor) and self._leave_floor(
            pos, self.route.waypoints[self.route.current].z
        ):
            return
        if same_floor is not None:
            logger.info(
                "cavebot: [stuck: no-way-past] no way to waypoint %d, trying waypoint %d",
                self.route.current,
                same_floor,
            )
            self.route.current = same_floor
            self._target = self._retried_target = None
            return
        if not self._blocked_wait:
            logger.info(
                "cavebot: [stuck: no-way-past] no way past the blocked tiles, retry every %g s",
                _BLOCKED_RETRY,
            )
            self._blocked_wait = True
        # The blocked tiles expire soon: the next try walks into them again.
        retry = self._clock() + random_delay(_BLOCKED_RETRY)
        self._blocked = {t: min(end, retry) for t, end in self._blocked.items()}

    def _hint_far_landing(self, origin: Waypoint) -> None:
        """After a teleport or boat from *origin*, re-anchor the position at the
        next tile waypoint when it is far: the radar count would keep the old
        spot and beat a weak map match (Aragonia tortoise, 2026-12-08)."""
        nxt = next((w for w in self.route.waypoints[self.route.current :] if has_tile(w)), None)
        if nxt is None or max(abs(nxt.x - origin.x), abs(nxt.y - origin.y)) <= _FAR_LANDING:
            return  # a hole or stairs lands next to it: the floor-change guess covers that
        if origin.action == "step" and abs(nxt.z - origin.z) == 1:
            # Stairs one floor up or down, then a long walk: the player is next to
            # the stairs, not at the far waypoint (Forest Fury 32438,31729,4 put the
            # bot 35 sqm off and stopped it on wrong_floor, 2026-12-09).
            return
        logger.info("cavebot: far landing, position near %d,%d,%d", nxt.x, nxt.y, nxt.z)
        with self._state.lock():
            self._state.position_hint = Position(nxt.x, nxt.y, nxt.z)

    def _advance(self) -> None:
        wp = self.route.waypoints[self.route.current]
        if wp.action == "check" and self._check_pending():
            return  # waits on the waypoint for its refill check
        self.on_waypoint_reached(self.route.current)
        if has_tile(wp) and self.route.current != self._talk_stand:
            self._talk_stand = None  # got past
        if wp.action == "goto" or (wp.action == "check" and self._refill_due()):
            if wp.action == "check":
                logger.info("cavebot: refill due, jump to %r", wp.label)
                self.refill_now = False
            wps = self.route.waypoints
            self.route.current = next(
                i for i, w in enumerate(wps) if w.action == "label" and w.label == wp.label
            )
        self.route.current += 1
        self._depot_stand, self._depot_wait_since = None, None
        self._deposit_drag, self._locker_clicked = None, float("-inf")
        self._stash, self._deposits, self._deposit_again = None, 0, (None, 0, 0)
        self._deposit_stuck = set()
        self._deposit_look = None
        self._talk, self._sends_done = None, 0
        self._trade_at = self._trade_wait_until = None
        self._row_wait_until = None
        self._rebought_rows = set()
        self._boat, self._by_npc = None, False
        self._expected_z = None
        self._last_cmd = float("-inf")
        self._clicker.cancel()  # the pending click targeted the old waypoint
        self._resolve_jumps()

    # doc: docs/prs/depot.md#finddepo-waypoint
    def _find_depot(self, wp: Waypoint, pos: Position, now: float) -> Waypoint | None:
        """Where ``finddepo`` walks: toward its own tile, looking for lockers
        once that tile is in view, then the tile next to the picked locker;
        None while it waits on its tile for a free locker."""
        if self._depot_stand is not None:
            return self._depot_stand
        dx, dy = wp.x - pos.x, wp.y - pos.y
        if pos.z != wp.z or abs(dx) > PLAYER_SLOT[0] or abs(dy) > PLAYER_SLOT[1]:
            return wp  # walk to where the lockers are in view
        on_tile = dx == dy == 0
        if on_tile:
            self._last_move = now  # waiting here is not being stuck
        settled = now - self._moved_at >= _VIEW_SETTLE  # mid-step a locker is a tile off
        if not settled or now - self._depot_looked < _DEPOT_RELOOK:
            return None if on_tile else wp
        self._depot_looked = now
        frame = self._screen()
        picked = None
        if frame is not None:
            px, py = pos.x - PLAYER_SLOT[0], pos.y - PLAYER_SLOT[1]
            lockers = {(px + c, py + r) for c, r in find_lockers(frame, self._game_region)}
            taken = {(px + c, py + r) for c, r in find_creatures(frame, self._game_region)}
            cost = (
                self._cost_map if self._cost_map is not None and not self._cost_map.empty else None
            )

            def free(x: int, y: int) -> bool:
                if (x, y) in taken:
                    return False
                if cost is None:  # ponytail: no cost map, only the tile south of a locker
                    return (x, y - 1) in lockers
                return cost.walkable(x, y, pos.z)

            picked = pick_locker(lockers, (pos.x, pos.y), free)
        if picked is None:
            if not on_tile:
                return wp  # lockers taken or not in view yet: keep going
            if self._depot_wait_since is None:
                logger.info("cavebot: no free depot locker, waiting")
                self._depot_wait_since = now
            elif now - self._depot_wait_since >= _DEPOT_ALARM and self.alarm != "depot_taken":
                logger.warning("cavebot: every depot locker taken for 5 min, still waiting")
                self.alarm = "depot_taken"
            return None
        (lx, ly), (sx, sy) = picked
        logger.info("cavebot: depot locker %s,%s, standing at %s,%s", lx, ly, sx, sy)
        if self.alarm == "depot_taken":
            self.alarm = None
        self.depot_locker = (lx, ly, pos.z)
        self._depot_stand = Waypoint(sx, sy, pos.z, "stand")
        return self._depot_stand

    @property
    def boat(self) -> BoatTrip | None:
        """The ``boat`` waypoint under way, if any."""
        return self._boat

    # doc: docs/prs/boat.md#boat-waypoint
    def _boat_step(self, wp: Waypoint, pos: Position, now: float) -> Waypoint | None:
        """Where a ``boat`` waypoint walks (its own sqm, then next to the
        captain), or None while it looks, talks or sails."""
        trip = self._boat
        if trip is None and wp.action == "npc":
            talk = npc_talk(wp.label)
            assert talk is not None  # the route loader checked the label
            npc = TravelNpc("npc", "", talk[0], wp.x, wp.y, wp.z)
            trip = self._boat = BoatTrip(npc, "", lines=talk[1])
        if trip is None:
            captain = captain_at(wp.x, wp.y, wp.z)
            if captain is None:
                logger.warning(
                    "cavebot: boat: no travel NPC at %s,%s,%s in travel_npcs.csv", wp.x, wp.y, wp.z
                )
                self._halt("boat")
                return None
            trip = self._boat = BoatTrip(captain, wp.label)
        if self._talk is not None:  # never while sailing: the talk ends before
            self._last_move = now  # talking is not being stuck
            self._talk_step(wp, now)
            return None

        step = self._trip_step(trip, wp, pos, now)
        if step.landed:
            logger.info("cavebot: boat: landed in %s at %s", wp.label, self._where())
            # A first landing can open a welcome window over the game view
            # (Targuna, 2026-12-08): Esc closes it and does nothing otherwise.
            if self._input is not None:
                self._input.press_combo("esc")
            self._advance()
            self._hint_far_landing(wp)
        elif step.failed:
            logger.warning("cavebot: boat: %s", step.failed)
            save_shot(self._screen())
            self._halt("boat")
        elif step.talk:
            self.release_walk_key()
            self._talk = talk_steps(self._npc_tab_hotkey, step.talk)
            self._talk_since, self._talk_wait, self._sends_done = now, float("-inf"), 0
        return step.walk

    def _trip_step(self, trip: BoatTrip, wp: Waypoint, pos: Position, now: float) -> BoatStep:
        """*trip*'s step for this tick."""
        mapped = self._cost_map is not None and not self._cost_map.empty

        def free(x: int, y: int, z: int) -> bool:
            walkable = not mapped or self._map_walkable(x, y, z)
            return walkable and self._blocked.get((x, y, z), 0.0) <= self._clock()

        step = trip.step(
            wp, pos, now,
            settled=now - self._moved_at >= _VIEW_SETTLE,
            screen=self._screen,
            region=self._game_region,
            free=free,
        )  # fmt: skip
        if step.busy:
            self._last_move = now  # looking or sailing is not being stuck
        return step

    def _find_shop_npc(self, wp: Waypoint, pos: Position, now: float) -> Waypoint | None:
        """Where a ``bank`` / ``trade`` waypoint with an NPC name walks: up to that
        NPC, wherever it stands; not in view, it walks about to look for it.
        None while it stands and looks, and once it is there.

        Etzel walks about his shop: from the waypoint's own sqm he was 5 sqm
        away and never answered (Kazordoon 2026-12-30).
        """
        if self._boat is None:
            npc = TravelNpc("npc", "", wp.label, wp.x, wp.y, wp.z)
            self._boat = BoatTrip(npc, "", lines=("hi",), roam=True, places=npc_places(wp.label))
        step = self._trip_step(self._boat, wp, pos, now)
        if step.failed:
            logger.warning("cavebot: %s: %s, talking from here", wp.action, step.failed)
        if step.failed or step.talk:
            self._by_npc = True
        # Walked to like a captain: reaching the waypoint's own sqm is not the talk.
        return (
            None if step.walk is None else Waypoint(step.walk.x, step.walk.y, step.walk.z, "boat")
        )

    # doc: docs/prs/depot.md#deposit-waypoint
    def _open_locker(self, now: float) -> None:
        """``deposit``: right-click the picked locker until the stash and the
        loot backpack are on screen; still missing 3 s later, alarm ``"deposit"``."""
        frame = self._screen()
        stash = None if frame is None else find_picture(frame, STASH)
        if stash is not None:
            if self.alarm == "deposit":
                self.alarm = None
            self._stash = stash
            return
        if now - self._locker_clicked < _DEPOT_RELOOK or now - self._moved_at < _VIEW_SETTLE:
            return  # mid-step the click lands a tile off
        if self._locker_clicked > float("-inf") and self.alarm != "deposit":
            logger.warning("cavebot: deposit: no stash on screen, still trying")
            self.alarm = "deposit"
        self._locker_clicked = now
        locker, pos = self.depot_locker, self._last_pos
        if locker is not None and pos is not None and locker[2] == pos.z:
            self._clicker.request(self._tile_pixel(locker[:2], pos), side=ClickSide.RIGHT)

    def locker_pixel(self) -> tuple[int, int] | None:
        """Frame pixel of the locker he stands at; None away from the picked one."""
        locker, pos = self.depot_locker, self._last_pos
        if locker is None or pos is None or locker[2] != pos.z:
            return None
        if max(abs(locker[0] - pos.x), abs(locker[1] - pos.y)) > 1:
            return None
        return self._tile_pixel(locker[:2], pos)

    def _next_deposit(self) -> bool:
        """``deposit``: start the drag of the next listed item seen right of the
        game window onto the stash. False when the deposit is done: no item
        left, the same item would not go in (a full stash), or MAX_DEPOSITS.
        True also while the look runs on (background: a look over every
        picture took up to 1.7 s, and the whole tick waited for it)."""
        if self._deposit_look is None:
            pictures = self._deposit_pictures() if self._deposit_pictures is not None else []
            screen = self._screen() if pictures else None
            frame = None if screen is None else gear.hide_worn(screen)
            if screen is not None and frame is None:
                now = self._clock()
                if self._deposit_blind_since is None:
                    self._deposit_blind_since = now
                if now - self._deposit_blind_since < DEPOSIT_BLIND_SECONDS:
                    return True
                logger.warning("cavebot: deposit: the inventory panel is not on screen")
                self.notice = "nothing deposited: the inventory panel is not on screen"
            self._deposit_blind_since = None
            if frame is None or self._stash is None or self._deposits >= MAX_DEPOSITS:
                logger.info("cavebot: deposit: done, %d stacks in the stash", self._deposits)
                return False
            self._deposit_look = _DepositLook(frame, pictures, self._game_region)
        look, stash = self._deposit_look, self._stash
        while stash is not None:
            found = look.next_found(self._deposit_stuck, self._look_pool)
            if found is _PENDING:
                return True
            if found is None:
                self._deposit_look = None
                logger.info("cavebot: deposit: done, %d stacks in the stash", self._deposits)
                return False
            assert isinstance(found, tuple)
            index, path, spot = found
            look.start = index + 1
            if self._look_pool is not None and not _still_at(self._screen(), path, spot):
                # Loot or a used item moved the backpack while the worker looked.
                logger.info("cavebot: deposit: %s moved during the look, looking again", path.stem)
                self._deposit_look = None
                return True
            last, times, slots_before = self._deposit_again
            slots = look.count(path)
            # Items that do not stack (swampling clubs): the next one slides into the
            # stored one's slot, so the same spot again with fewer slots is a stored
            # drag, not a refused one (the deposit gave up after 3 clubs, 2026-12-12).
            times = times + 1 if spot == last and slots >= slots_before else 1
            if times > 1:  # still there: the last drag stored nothing
                self._deposits -= 1
            if times > DEPOSIT_SAME_SPOT_TRIES:
                # An adventurer backpack on the Forest Fury list stopped the whole
                # deposit (2026-12-09 11:36): the stash takes no containers.
                logger.warning("cavebot: deposit: %s stays in the backpack, skipped", path.stem)
                self._deposit_stuck.add(path)
                self._deposit_again = (None, 0, 0)
                continue
            self._deposit_again = (spot, times, slots)
            self._deposit_drag = (spot, stash)
            self._deposit_look = None
            return True
        self._deposit_look = None
        return False

    # doc: docs/prs/floor-rules.md#confirmed
    def _confirm_floor_change(self, pos: Position) -> None:
        """The route's floor change landed on the floor it expects: list it as confirmed."""
        wp = self._floor_change_wp
        self._floor_changed_at = self._floor_change_wp = None
        self._step_retries = 0
        self._step_blocked_since = None
        if wp is not None and wp.z != pos.z:
            record_confirmed((wp.x, wp.y, wp.z), wp.action, pos.z)

    def _overshot_step(self, wp: Waypoint, pos: Position) -> bool:
        """The player is on the floor after step *wp*, next to the sqm its key leads onto."""
        wps, nxt = self.route.waypoints, self.route.current + 1
        if wp.action != "step" or wp.label not in _STEP_DELTA or nxt >= len(wps):
            return False
        if abs(pos.z - wp.z) != 1 or not has_tile(wps[nxt]) or wps[nxt].z != pos.z:
            return False
        dx, dy = _STEP_DELTA[wp.label]
        return max(abs(pos.x - wp.x - dx), abs(pos.y - wp.y - dy)) <= 1

    @staticmethod
    def _step_landed_off(step: Waypoint, pos: Position) -> bool:
        """The step's key left the player next to its target sqm (or still on
        its own tile) instead of on it: the floor change missed."""
        dx, dy = _STEP_DELTA.get(step.label, (0, 0))
        tx, ty = step.x + dx, step.y + dy
        return (pos.x, pos.y) != (tx, ty) and max(abs(pos.x - tx), abs(pos.y - ty)) <= 1

    # doc: docs/prs/floor-rules.md#wrong-floor
    def _wrong_floor(self, pos: Position, wp: Waypoint, now: float) -> bool:
        """Stop with alarm ``"wrong_floor"`` when the route's own floor change
        just led to a floor the route does not expect next. True when stopped.

        A wrongly marked floor change (a sewer grate taken for stairs up) once
        led into the sewers and the resync then walked other waypoints there.
        A floor left during a fight is still resynced (:meth:`_resync_floor`).
        """
        changed = self._floor_changed_at
        pending = self._expected_z is not None  # a rope/shovel/ladder went the other way
        if not pending and (changed is None or now - changed > _WRONG_FLOOR_WINDOW):
            return False
        step = self._floor_change_wp
        if (
            not pending
            and step is not None
            and step.action == "step"
            and pos.z == step.z
            and self._step_retries < _STEP_RETRIES
        ):
            if not self._step_landed_off(step, pos) and now - (changed or now) < _STEP_SETTLE:
                # On the step's own tile, or far off: a portal whose new floor
                # the screen does not show yet (Crimson Court 32413,32690,
                # 2026-12-08). Wait instead of walking back on a stale floor.
                return True
            # The floor did not change: the key moved the player one sqm off the
            # hole (Tainted Caves 32718,31847 'w' -> 32719,31846, 2026-11-26).
            index = next(i for i, w in enumerate(self.route.waypoints) if w is step)
            if (pos.x, pos.y) == (step.x, step.y):  # the key did not move the player
                if self._step_blocked_since is None:
                    self._step_blocked_since = now
                    logger.info("cavebot: step %d is blocked, trying for a while", index)
                if now - self._step_blocked_since < _STEP_BLOCKED_WAIT:
                    self._floor_changed_at = self._floor_change_wp = None
                    self.route.current = index
                    return True
            self._step_retries += 1
            logger.info(
                "cavebot: step %d left the player on floor %d at %d,%d: back to it (try %d of %d)",
                index, pos.z, pos.x, pos.y, self._step_retries, _STEP_RETRIES,
            )  # fmt: skip
            self._floor_changed_at = self._floor_change_wp = None
            self.route.current = index
            return True
        logger.warning(
            "cavebot: [stuck: wrong_floor] the floor change before waypoint %d led to "
            "floor %d at %d,%d; the route expects floor %d: stopped",
            self.route.current, pos.z, pos.x, pos.y, wp.z,
        )  # fmt: skip
        self._floor_changed_at = self._floor_change_wp = None
        self._halt("wrong_floor")
        return True

    def _resync_floor(self, pos: Position) -> None:
        """Jump to the next waypoint on the new floor the map can reach (wrapping).

        None reachable (a step or a fight led onto a closed-off platform or
        roof): keep the route where it was and leave by the nearest floor
        change, so the route goes on where it left off. A floor change that
        led to a floor with no waypoint is not taken again. No floor change
        either: the next waypoint on the floor anyway, or with none wait as
        ``lost``.

        # doc: docs/prs/client-hotkeys.md#keep-route-on-a-wrong-floor
        """
        wps = self.route.waypoints
        n, z = len(wps), pos.z
        blip, self._last_resync = self._last_resync, None
        if (
            blip is not None
            and blip[1] == z
            and self._clock() - blip[2] < FLOOR_BLIP_SECONDS
            and max(abs(pos.x - blip[3].x), abs(pos.y - blip[3].y)) <= FLOOR_BLIP_TILES
        ):
            logger.info("cavebot: floor back to %d at once, going on from waypoint %d", z, blip[0])
            self.route.current = blip[0]
            self._expected_z = None
            self._last_cmd = float("-inf")
            self._clicker.cancel()
            return
        # doc: docs/prs/client-hotkeys.md#resume-on-the-other-floor
        # The route's waypoint is on another floor (resumed by hand at the depot
        # while the character stood on the harbour above, VenoreTaintedCaves4
        # 2026-11-30 16:13): go back to the floor change that leads there, not on
        # to the next waypoint of this floor, which skips the trip.
        route_z = wps[self.route.current].z
        early = self._took_floor_change_early(pos)
        if early is not None:
            logger.info(
                "cavebot: floor changed to %d by waypoint %d's floor change, going on",
                z, early - 1,
            )  # fmt: skip
            self._resync_to(early, z, pos)
            self._hint_far_landing(wps[early - 1])
            return
        for k in range(self.route.current - 1, max(self.route.current - _RESYNC_BACK, -1), -1):
            wp = wps[k]
            if (
                wp.action in _FLOOR_CHANGE_ACTIONS
                and has_tile(wp)
                and wp.z == z
                and k + 1 < n
                and has_tile(wps[k + 1])
                and wps[k + 1].z == route_z
                and max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= _RESYNC_SQM
                and self._map_reaches(pos, wp)
            ):
                self._resync_to(k, z, pos)
                return
        # Nearby only: after a fall in Yalahar the Ab'Dendriel floor-8 ladder
        # counted as on the floor and the bot went on down (bot.log 2026-11-29 23:42).
        on_floor = [
            i for i in ((self.route.current + k) % n for k in range(n))
            if has_tile(wps[i]) and wps[i].z == z
            and max(abs(wps[i].x - pos.x), abs(wps[i].y - pos.y)) <= _RESYNC_SQM
        ]  # fmt: skip
        reachable = [i for i in on_floor if self._map_reaches(pos, wps[i])]
        # Only a waypoint just ahead is the route going on. A fight on the way to
        # refill stepped onto tower stairs and the resync went on with the hunt
        # loop up there: the refill was lost (YalaharMagicians bot.log 2026-12-03
        # 17:42:44). Anywhere else, first go back down (or up) the way it came.
        ahead = [i for i in reachable if (i - self.route.current) % n <= _RESYNC_AHEAD]
        if ahead:
            self._resync_to(ahead[0], z, pos)
            return
        if reachable:
            logger.info(
                "cavebot: floor changed to %d off the route (waypoint %d is not just ahead), "
                "going back to floor %d",
                z, reachable[0], wps[self.route.current].z,
            )  # fmt: skip
            if self._leave_floor(pos, wps[self.route.current].z):
                return
            self._resync_to(reachable[0], z, pos)
            return
        left_by, route_z, before = self._left_by, wps[self.route.current].z, self._previous_pos
        # doc: docs/prs/client-hotkeys.md#climb-back-after-a-fall
        # After a fall 7->8 the nearest floor change was a hole to 9 and the bot
        # bounced 8<->9 (YalaharElves bot.log 2026-11-29 16:21). A fall lands
        # under the hole: the walk avoids it from now on.
        hole = (pos.x, pos.y, z - 1)
        fell = left_by is None and before is not None and before.z == z - 1
        if fell and hole not in self._jumped:
            logger.warning("cavebot: fell through a hole at %d,%d,%d, avoiding it", *hole)
            self._jumped.add(hole)
        # A way out that led further from the route's floor is not taken again.
        further = left_by is not None and abs(z - route_z) > abs(left_by.z - route_z)
        if left_by is not None and left_by.z != z and (not on_floor or further):
            logger.info(
                "cavebot: floor change at %d,%d,%d leads to floor %d, away from the route, "
                "not taken again",
                left_by.x, left_by.y, left_by.z, z,
            )  # fmt: skip
            self._dead_exits.add((left_by.x, left_by.y, left_by.z))
            self._left_by = None
        if self._leave_floor(pos, route_z):
            return
        if on_floor:
            self._resync_to(on_floor[0], z, pos)
            return
        # doc: docs/prs/position-lost.md#wait-on-an-unknown-floor
        # The route used to stop here for good: a floor misread for one tick
        # after a pause (bot.log 2026-10-31 22:44:01) ended the hunt.
        if self.alarm != "lost":
            logger.warning(
                "cavebot: [stuck: lost] no waypoint on floor %d (%s), waiting",
                z, self._state.position_status,
            )  # fmt: skip
            self.alarm = "lost"

    def _took_floor_change_early(self, pos: Position) -> int | None:
        """The waypoint after the route's own floor change to *pos*'s floor, when the
        player is at it and only its approach tiles were left; else None.

        Forest Fury 2026-12-11 12:28 and 12:39: a tile next to the stairs down to 4
        took the player down while the route stood at the stairs (waypoint 179);
        the resync went back to the stairs up (173) and the whole floor-3 leg
        was walked again.
        """
        wps, cur = self.route.waypoints, self.route.current
        end = wps[cur]
        if not has_tile(end):
            return None
        for k in range(cur, min(cur + _EARLY_WAYPOINTS, len(wps) - 1)):
            wp, nxt = wps[k], wps[k + 1]
            if not has_tile(wp) or wp.z != end.z:
                return None
            if max(abs(wp.x - end.x), abs(wp.y - end.y)) > _EARLY_TILES:
                return None  # a leg is left on the route's floor
            if wp.action in _FLOOR_CHANGE_ACTIONS and has_tile(nxt) and nxt.z == pos.z:
                near = max(abs(wp.x - pos.x), abs(wp.y - pos.y)) <= FLOOR_BLIP_TILES
                # A far teleporter: the count still has the old x, y on the new floor, from
                # where nothing is reached. The route was given up (2027-01-02 14:22).
                far = max(abs(wp.x - nxt.x), abs(wp.y - nxt.y)) > _FAR_LANDING
                teleported = far and wp.action == "step" and abs(nxt.z - wp.z) != 1
                return k + 1 if near and (teleported or self._map_reaches(pos, nxt)) else None
        return None

    def _resync_to(self, index: int, z: int, pos: Position) -> None:
        now = self._clock()
        times = [t for t in self._resyncs.get(index, []) if now - t < RESYNC_LOOP_SECONDS]
        times.append(now)
        self._resyncs[index] = times
        if len(times) >= RESYNC_LOOP_TIMES:
            wp = self.route.waypoints[index]
            logger.warning(
                "cavebot: [stuck: floor-change] %s at %d,%d,%d did not change the floor "
                "(%d times in %g s): is it a ladder, rope or step?",
                wp.action, wp.x, wp.y, wp.z, len(times), RESYNC_LOOP_SECONDS,
            )  # fmt: skip
            self._resyncs.pop(index, None)
            self._halt("floor_change")
            return
        logger.info("cavebot: floor changed to %d, resync to waypoint %d", z, index)
        before = self.route.current
        self._last_resync = (before, self.route.waypoints[before].z, now, pos)
        self.route.current = index
        self._expected_z = None
        self._last_cmd = float("-inf")
        self._clicker.cancel()

    def _map_reaches(self, pos: Position, wp: Waypoint) -> bool:
        """True without a cost map, or when it (or the route's lines) shows a way to *wp*."""
        if self._cost_map is None or self._cost_map.empty or (pos.x, pos.y) == (wp.x, wp.y):
            return True
        self._trust_route = True  # _step_toward sets it again before it walks
        return next_step((pos.x, pos.y, pos.z), (wp.x, wp.y, wp.z), self._map_walkable) is not None

    # doc: docs/prs/client-hotkeys.md#leave-floor
    def _leave_floor(self, pos: Position, route_z: int) -> bool:
        """Head for the nearest reachable floor change within 30 sqm; False when none.

        Off the route's floor only a floor change that the map shows leading
        toward it (or cannot tell) is taken, the ones toward it first: after a
        fall 7->8 the nearest one was a hole to 9 and the next one to the
        dragons on 10 (YalaharElves bot.log 2026-11-29 22:56, 23:10). Floor
        changes next to a dead exit (the same stairs) are skipped.
        """
        cost = self._cost_map
        if cost is None or cost.empty:
            return False
        toward = (route_z > pos.z) - (route_z < pos.z)  # 1: down, -1: up, 0: on it
        near = sorted(
            ((x, y) for x in range(pos.x - 30, pos.x + 31) for y in range(pos.y - 30, pos.y + 31)),
            key=lambda t: max(abs(t[0] - pos.x), abs(t[1] - pos.y)),
        )
        exits: list[tuple[int, int]] = []
        unsure: list[tuple[int, int]] = []
        for i, (x, y) in enumerate(near):
            dead = any(
                dz == pos.z and max(abs(dx - x), abs(dy - y)) <= 1
                for dx, dy, dz in self._dead_exits
            )  # fmt: skip
            if dead or not cost.floor_change(x, y, pos.z):
                continue
            ways = self._floor_ways(x, y, pos.z) if toward else set()
            if toward in ways:
                exits.append((x, y))  # [0] is the player's own tile: a fall onto the ladder
            elif not ways and i:  # (YalaharElves 32753,31287,8, 2026-12-01 18:20: lost)
                unsure.append((x, y))
            else:
                pass  # leads only away from the route's floor
        for x, y in exits + unsure:
            stairs = Waypoint(x, y, pos.z, "stairs")
            if self._map_reaches(pos, stairs):
                logger.warning(
                    "cavebot: [stuck: off-route] no reachable waypoint on floor %d, "
                    "leaving by the floor change at %d,%d",
                    pos.z, x, y,
                )  # fmt: skip
                self._floor_exit = stairs
                self._target = self._retried_target = None
                self._clicker.cancel()
                return True
        return False

    def _floor_ways(self, x: int, y: int, z: int) -> set[int]:
        """Which ways (1 down, -1 up) the map shows the floor change at x,y,z going."""
        return {(c.to[2] > z) - (c.to[2] < z) for c in self._floor_changes(x, y, z)}

    def _floor_changes(self, x: int, y: int, z: int) -> tuple[FloorChange, ...]:
        """The floor changes the map shows at x,y,z (needs a cost map)."""
        if self._floor_map is None or self._floor_map.cost is not self._cost_map:
            assert self._cost_map is not None
            known_to = {spot: to_z for (spot, _kind), to_z in load_confirmed().items()}
            self._floor_map = FloorMap(self._cost_map, {}, known_to=known_to)
        return self._floor_map.changes_at(x, y, z)

    def _retry_if_idle(self, now: float, command: Callable[[], None]) -> None:
        """Send *command* first time, then only after standing still a while."""
        if self._clicker.busy:
            self._clicker.step()  # P5: one capture + one move per tick
            return
        idle_since = max(self._last_cmd, self._last_move)
        if self._last_cmd == float("-inf") or now - idle_since >= self._reclick_interval:
            command()
            self._last_cmd = now

    def _walk_toward(self, wp: Waypoint, pos: Position) -> None:
        mx, my, mw, mh = self._minimap_region
        # Clamp to the radar (keep 2 px off the edge, minimap.py marker check).
        dx = max(-(mw // 2 - 2), min(mw // 2 - 2, wp.x - pos.x))
        dy = max(-(mh // 2 - 2), min(mh // 2 - 2, wp.y - pos.y))
        self._clicker.request((mx + mw // 2 + dx, my + mh // 2 + dy))

    def _map_walkable(self, x: int, y: int, z: int) -> bool:
        """The cost map's word (never a floor change), or, while the map shows no
        way at all (``_trust_route``), a tile the route walked between two waypoints."""
        cost = self._cost_map
        assert cost is not None
        # doc: docs/prs/avoid-holes.md#floor-change-tiles
        if cost.floor_change(x, y, z):
            return False  # only ever the goal tile, which next_step allows
        if cost.walkable(x, y, z):
            return True
        if not self._trust_route:
            return False
        key = hash((id(self.route.waypoints), len(self.route.waypoints), self.route.loop))
        if self._walked[0] != key:
            self._walked = (key, walked_tiles(self.route.waypoints, self.route.loop))
        return (x, y, z) in self._walked[1]

    def _step_toward(self, wp: Waypoint, pos: Position, now: float) -> None:
        """Press the walk key of the next step to *wp* around blocked tiles.

        Without map data every tile but the blocked ones counts as walkable.
        Stuck (no way around the creatures and bumped tiles, or the way
        around costs over ``_DETOUR`` more) with monsters in the battle list:
        it sets :attr:`stuck_on_creatures` and waits. Otherwise it tries
        tiles not bumped yet, and with no way over them skips the waypoint.
        """
        self._blocked = {t: end for t, end in self._blocked.items() if end > now}
        cost = self._cost_map if self._cost_map is not None and not self._cost_map.empty else None
        if self._scan(pos, now):
            self._release_tiles_creatures_left()
        danger = self._danger_tiles()  # never walked over, only onto as the goal
        # doc: docs/prs/echo-raid.md#avoid
        echo_raids = self.echo_raids.tiles - {(wp.x, wp.y)}  # the goal only when walking onto it

        def free(x: int, y: int, z: int) -> bool:  # a creature on a bumped tile can be killed
            return (
                ((x, y, z) not in self._blocked or (x, y) in self._creatures)
                and (x, y, z) not in danger
                and (x, y) not in echo_raids
                and (cost is None or self._map_walkable(x, y, z))
            )

        def walkable(x: int, y: int, z: int) -> bool:
            return (x, y) not in self._creatures and free(x, y, z)

        def not_bumped(x: int, y: int, z: int) -> bool:
            return (
                (x, y, z) not in self._blocked
                and (x, y, z) not in danger
                and (x, y) not in echo_raids
                and (cost is None or self._map_walkable(x, y, z))
            )

        start, goal = (pos.x, pos.y, pos.z), (wp.x, wp.y, wp.z)
        if cost is not None:
            # doc: docs/prs/avoid-holes.md#route-lines-last
            # The route's lines only where the map shows no way at all: a line
            # can cut over a hole the recording walked around (2026-11-01).
            self._trust_route = False
            self._trust_route = next_step(start, goal, self._map_walkable) is None
        path = next_step(start, goal, walkable)
        detour_too_long = False
        if path is not None and self._creatures:
            short = next_step(start, goal, free)
            detour_too_long = short is not None and path[1] > short[1] + _DETOUR
        # doc: docs/prs/near-targeting.md#kill-on-goal
        # The goal counts as walkable, so a creature on it never makes the way
        # "stuck": once bumped it is fought, even a monster targeting ignores.
        creature_on_goal = (
            goal in self._blocked and (wp.x, wp.y) in self._creatures and bool(self._state.monsters)
        )
        # doc: docs/prs/near-targeting.md#targeting-script
        # With targeting off only a blocked way is fought: a long way round is walked.
        long_way_fought = detour_too_long and not self.walk_past_monsters
        stuck = path is None or long_way_fought or creature_on_goal
        fight = (self._fight() or creature_on_goal) and not self.targeting_paused
        if stuck and fight and now < self._stuck_allowed_until:
            if not self.stuck_on_creatures:
                logger.info(
                    "cavebot: [stuck: creatures] creatures block the way, targeting takes over"
                )
            self.stuck_on_creatures = True
            self._target = None
            self.planned_path = []
            self.release_walk_key()
            self._stuck_allowed_until = now + _STUCK_WINDOW  # stay put while it fights
            through_creatures = next_step(start, goal, free)
            if through_creatures is not None:
                self._attack_creature_in_the_way(through_creatures[2], pos, now)
            return
        self.stuck_on_creatures = False
        if stuck and now >= self._stuck_allowed_until:
            path = next_step(start, goal, free)  # no bump yet: walk into it, then react
        elif stuck:
            # Nothing to fight: the scan can be a tile off, so try every tile not bumped yet.
            path = next_step(start, goal, not_bumped)
            if path is None and self.echo_raids.give_up(now):
                self.release_walk_key()
                return
            if path is None:
                self.release_walk_key()
                self._skip_unreachable(pos, not_bumped)
                return
        if path is None:
            step = self._best_unbumped_step(wp, pos, danger)
            self.planned_path = [(pos.x + step[0], pos.y + step[1])]
        else:
            step = path[0]
            self.planned_path = path[2]
        back, at = self._previous_pos, self.route.current
        if (
            back is not None
            and (pos.x + step[0], pos.y + step[1], pos.z) == (back.x, back.y, back.z)
            and wp is self.route.waypoints[at]
            and self._passed(pos, at)
        ):
            logger.info("cavebot: waypoint %d passed, not stepping back to it", at)
            self._advance()
            self._step_toward(self.route.waypoints[self.route.current], pos, now)
            return
        self._target = (pos.x + step[0], pos.y + step[1], pos.z)
        self._press_walk_key(step)

    def _creatures_moved(self, pos: Position, now: float) -> bool:
        """The creatures on screen moved since the last scan: the way is planned again.

        # doc: docs/prs/tunnel-fights.md#replan-on-creature-move
        """
        seen_before = self._creatures
        return self._scan(pos, now) and self._creatures != seen_before

    def _way_taken(self) -> bool:
        """A creature now stands on the planned way (or none is planned): plan again.

        Owner 2026-12-04: in a busy depot every player's step planned the way
        again, and the shortest way flipped between two rows: up, down, up.
        A creature moving elsewhere keeps the way chosen.
        """
        return not self.planned_path or any(t in self._creatures for t in self.planned_path)

    def _fight(self) -> bool:
        """A fight is on: the loop's :attr:`fight_in_range`, else any battle-list monster."""
        if self.fight_in_range is None:
            return bool(self._state.monsters)
        return self.fight_in_range

    def _attack_creature_in_the_way(
        self, path: list[tuple[int, int]], pos: Position, now: float
    ) -> None:
        """Right-click the first creature on *path*: that one is attacked, not the top row."""
        if self._state.selected_target is not None or now < self.creature_in_the_way_clicked_until:
            return
        creature = next((tile for tile in path if tile in self._creatures), None)
        if creature is None:
            return  # the scan saw none on the way: the battle list picks
        logger.info(
            "cavebot: [stuck: creatures] attacking the creature in the way at %s,%s", *creature
        )
        self._clicker.request(self._tile_pixel(creature, pos), side=ClickSide.RIGHT)
        self.creature_in_the_way_clicked_until = now + random_delay(_CREATURE_IN_THE_WAY_CLICK_WAIT)

    def _tile_pixel(self, tile: tuple[int, int], pos: Position) -> tuple[int, int]:
        """Frame pixel at the middle of world *tile* on the game grid."""
        gx, gy, gw, gh = self._game_region
        tw, th = gw // GAME_GRID_COLS, gh // GAME_GRID_ROWS
        col = PLAYER_SLOT[0] + tile[0] - pos.x
        row = PLAYER_SLOT[1] + tile[1] - pos.y
        return gx + col * tw + tw // 2, gy + row * th + th // 2

    def _release_tiles_creatures_left(self) -> None:
        """A bumped tile is free again once the creature that stood on it walked off."""
        self._bumped_into_creature &= self._blocked.keys()
        for tile in list(self._blocked):
            if (tile[0], tile[1]) in self._creatures:
                self._bumped_into_creature.add(tile)
            elif tile in self._bumped_into_creature:
                del self._blocked[tile]
                self._bumped_into_creature.discard(tile)

    def _best_unbumped_step(
        self, wp: Waypoint, pos: Position, danger: set[tuple[int, int, int]]
    ) -> tuple[int, int]:
        """No path: the step nearest *wp*, safe unbumped tiles first (map data can be wrong)."""

        def rank(step: tuple[int, int]) -> tuple[bool, bool, int, int]:
            x, y = pos.x + step[0], pos.y + step[1]
            dx, dy = abs(wp.x - x), abs(wp.y - y)
            on_goal = (x, y) == (wp.x, wp.y)
            unsafe = ((x, y, pos.z) in danger or (x, y) in self.echo_raids.tiles) and not on_goal
            return unsafe, (x, y, pos.z) in self._blocked, max(dx, dy), dx + dy

        return min(WALK_KEYS, key=rank)

    def _scan(self, pos: Position, now: float) -> bool:
        """Refresh the creature tiles from the game grid (see the module docstring).

        Returns whether a frame was scanned.
        """
        scrolling = now - self._moved_at < _VIEW_SETTLE
        if scrolling and now != self._moved_at:
            return False  # mid-step: keep the last scan (its tiles are absolute)
        frame = self._frames() if self._frames is not None else None
        if frame is None:
            self._creatures = set()
            self.echo_raids.forget()
            return False
        view, step = pos, (0, 0)
        if scrolling and self._previous_pos is not None:
            view = self._previous_pos
            moved = (pos.x - view.x, pos.y - view.y)
            if view.z == pos.z and max(map(abs, moved)) == 1:
                step = moved
        px, py = view.x - PLAYER_SLOT[0], view.y - PLAYER_SLOT[1]
        known = {(x - px, y - py) for x, y in self._creatures}
        found = find_creatures(frame, self._game_region, step, known)
        self._creatures = {(px + c, py + r) for c, r in found}
        if scrolling and self._previous_pos is not None:
            return True  # echo raids only from a settled view: a tile off read as "gone"
        self.echo_raids.see(frame, self._game_region, px, py, pos, now)
        return True

    def _press_walk_key(self, step: tuple[int, int], again: bool = False) -> None:
        """Hold the key of *step*; *again* lets go first for a fresh key press.

        A held key keeps the client walking, and the key for the next step is
        down when the current step ends: a tap sent mid-step is dropped.
        """
        assert self._input is not None  # checked in __init__
        key = WALK_KEYS[step]
        if self._onto_exact_tile() or self._stairs_after(step):
            # A held key walked one tile past a rope spot and back, and the
            # rope used mid-walk failed (2026-11-26): a tap stops on the tile.
            # A tap mid-step is dropped: the key retry taps again.
            self.release_walk_key()
            self._input.press_combo(key)
            return
        if again or key != self._held_walk_key:
            self.release_walk_key()
        self._input.hold_combo(key)
        self._held_walk_key = key

    def _stairs_after(self, step: tuple[int, int]) -> bool:
        """One tile too far with a held key would be onto a floor change (2026-12-31)."""
        if self._target is None:
            return False
        x, y, z = self._target
        beyond = (x + step[0], y + step[1], z)
        cost = self._cost_map
        shown = cost is not None and not cost.empty and cost.floor_change(*beyond)
        return shown or beyond in self._danger_tiles()

    def _onto_exact_tile(self) -> bool:
        """The step under way ends on a waypoint to stop exactly on (stand, rope, stairs...)."""
        wps = self.route.waypoints
        if not wps or self._target is None:
            return False
        wp = wps[self.route.current]
        return has_tile(wp) and _REACH.get(wp.action, 1) == 0 and self._target == (wp.x, wp.y, wp.z)

    def _sidestep(self, wp: Waypoint, pos: Position) -> None:
        """Step to the tile beside the walking direction: left first, then right."""
        sx = (wp.x > pos.x) - (wp.x < pos.x)
        sy = (wp.y > pos.y) - (wp.y < pos.y)
        side = (sy, -sx) if self._sidesteps == 0 else (-sy, sx)  # y grows downward
        self._sidesteps += 1
        logger.info(
            "cavebot: [stuck: sidestep] blocked, sidestep %d to %+d,%+d", self._sidesteps, *side
        )
        mx, my, mw, mh = self._minimap_region
        self._clicker.cancel()
        self._clicker.request((mx + mw // 2 + side[0], my + mh // 2 + side[1]))

    def _tile_action(self, wp: Waypoint, pos: Position) -> None:
        tile = self._tile_pixel((wp.x, wp.y), pos)
        if wp.action == "ladder":
            self._clicker.request(tile, side=ClickSide.RIGHT)  # "use" the ladder
            return
        assert self._input is not None  # checked in __init__
        self._input.press_combo(self._hotkeys[wp.action])
        self._clicker.request(tile)
        if wp.action == "shovel":
            # Steps into the hole after digging; the clicker drops this
            # follow-up when the dig click fails. ponytail: add a delay if
            # the client drops the walk click during the dig animation.
            self._clicker.request(tile)


#: :meth:`_DepositLook.next_found`: the worker is still looking.
_PENDING = object()


class _DepositLook:
    """One ``deposit`` look: the deposit pictures, in list order, on one frame's side panels."""

    def __init__(
        self, frame: np.ndarray, pictures: list[Path], game_region: tuple[int, int, int, int]
    ) -> None:
        left = game_region[0]
        right = left + game_region[2]
        # Both side panels: an elven hoof stack in a backpack left of the game
        # window was never stored (Forest Fury 2026-12-09 15:46).
        self.sides = [(right, np.ascontiguousarray(frame[:, right:]))]
        if left > 0:
            self.sides.append((0, np.ascontiguousarray(frame[:, :left])))
        self.pictures = pictures
        #: The first picture not looked at yet.
        self.start = 0
        self._job: Future[tuple[int, Path, tuple[int, int]] | None] | None = None
        self._job_start = -1

    def find_from(
        self, start: int, skip: frozenset[Path]
    ) -> tuple[int, Path, tuple[int, int]] | None:
        """The first picture from *start* on (not in *skip*) seen in a side panel."""
        from moonlight.looting.drop_items import find_item, one_look

        with one_look():
            for index in range(start, len(self.pictures)):
                path = self.pictures[index]
                if path in skip:
                    continue
                for x0, side in self.sides:
                    at = find_item(side, path)
                    if at is not None:
                        return index, path, (at[0] + x0, at[1])
        return None

    def count(self, path: Path) -> int:
        """How many side-panel slots hold the item at *path*."""
        from moonlight.looting.drop_items import count_items

        return sum(count_items(side, path) for _, side in self.sides)

    def next_found(
        self, skip: set[Path], pool: ThreadPoolExecutor | None
    ) -> tuple[int, Path, tuple[int, int]] | None | object:
        """``(index, picture, frame spot)`` of the next item from :attr:`start`, None when
        no item is left, or ``_PENDING`` while *pool*'s worker looks."""
        if pool is None:
            return self.find_from(self.start, frozenset(skip))
        if self._job is None or self._job_start != self.start:
            self._job = pool.submit(self.find_from, self.start, frozenset(skip))
            self._job_start = self.start
        if not self._job.done():
            return _PENDING
        job, self._job = self._job, None
        return job.result()


def _still_at(frame: np.ndarray | None, path: Path, spot: tuple[int, int]) -> bool:
    """The item at *path* is still at *spot* (its frame centre) in *frame*, give or take
    a few px (as the drop's check before a drag)."""
    from moonlight.looting.drop_items import SAME_SPOT_PIXELS, _load, find_item

    loaded = _load(path)
    frame = None if frame is None else gear.hide_worn(frame)
    if frame is None or loaded is None:
        return False
    h, w = loaded[0].shape[:2]
    x, y = spot
    pad = SAME_SPOT_PIXELS
    top, left = max(0, y - h // 2 - pad), max(0, x - w // 2 - pad)
    at = find_item(np.ascontiguousarray(frame[top : y + h, left : x + w]), path)
    return at is not None and abs(left + at[0] - x) <= pad and abs(top + at[1] - y) <= pad
