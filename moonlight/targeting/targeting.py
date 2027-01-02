"""Targeting: which battle-list row to click (monster rows, target choice).

Every monster in the battle list gets a :class:`MonsterRow`: the row whose
name matches (ignoring case), or ``default_monster`` for a monster with no
row or no name yet. So every monster is attacked by default; ``ignore``
drops it from target choice.

:meth:`TargetingDecision.decide` returns a ``select`` action with the
battle-list row to click, or ``None`` when the selection is already right.
The loop clicks the row's name through the ``ClickController``
(:meth:`TargetingDecision.row_center` gives the pixel); the attack key is
never used. Players are never candidates; the alarms keep their own
``players_on_screen`` path.

A selected target whose HP stands still for ``ADJACENT_STUCK_SECONDS`` while
two monsters stand next to the player is ignored for 10 s at once (it is
out of reach behind others). Else, standing still for ``unreachable_after_seconds`` gets
one ``step_closer`` action (a unit step toward the nearest creature slot that
is not adjacent); after the same time again it is ignored for 10 s. With
nothing else to attack it gets a ``pause`` action instead: the loop turns
targeting off for ``PAUSE_SECONDS`` so the cavebot walks on.

With ``only_attack_within_range`` the battle list gives no tile, so a
``select_on_screen`` action right-clicks the best creature within
``attack_range_tiles`` on the game screen instead; monsters further away are
treated as absent (:meth:`TargetingDecision.fight_in_range`).
# doc: docs/prs/near-targeting.md#pick-on-screen

``client_focused`` / ``screen_ok`` gating is the loop's job. The module only
reads a snapshot and returns a decision; one decision thread drives it.
"""

from __future__ import annotations

import heapq
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass

from moonlight.alarms.alarms import AlarmConfig, FastHpDrop
from moonlight.cavebot.pathing import WALK_STEPS
from moonlight.core.random_delay import random_delay
from moonlight.core.state import Monster, Position, WorldState
from moonlight.healing.healing import check_hotkey
from moonlight.perception.battle import NAME_START_X, NAME_WIDTH, SLOT_HEIGHT, TOP_PADDING
from moonlight.perception.corpses import slot_ring
from moonlight.perception.creatures import GRID_COLUMNS, GRID_ROWS, PLAYER_SLOT

__all__ = [
    "AREA_GRID_RADIUS",
    "AREA_KINDS",
    "CIRCLE_AREA",
    "MOVEMENTS",
    "PAUSE_SECONDS",
    "SQUARE_AREA",
    "TARGET_ORDERS",
    "AreaRule",
    "MonsterRow",
    "TargetingAction",
    "TargetingConfig",
    "TargetingDecision",
    "Walkable",
    "screen_slots",
    "target_slot",
    "wall_slots",
]

logger = logging.getLogger(__name__)

#: How far (px at 100 %) a select click may land above/below the row middle.
ROW_CLICK_HALF_HEIGHT = 5

MOVEMENTS = ("none", "follow", "keep distance")
# doc: docs/prs/attack-types.md#area-kinds
AREA_KINDS = ("around me", "wave", "on a tile")
#: Tiles from the middle to the edge of the area editor's grid (13x13).
AREA_GRID_RADIUS = 6
#: The 3x3 square around the middle: exori, exori mas.
SQUARE_AREA = tuple((dx, dy) for dy in (-1, 0, 1) for dx in (-1, 0, 1))
#: The big round area of great fireball, avalanche, thunderstorm, stone shower.
CIRCLE_AREA = tuple(
    (dx, dy) for dy in range(-3, 4) for dx in range(-3, 4) if dx * dx + dy * dy <= 10
)

#: World-tile walkability from the walk map: ``walkable(x, y, z)``.
Walkable = Callable[[int, int, int], bool]
# doc: docs/prs/GUI_visual_changes.md#target-order
#: Which of the highest-priority monsters is attacked first. "battle list"
#: is the client's order: nearest first when its battle list sorts by distance.
TARGET_ORDERS = ("lowest hp", "highest hp", "battle list")

Rect = tuple[int, int, int, int]

#: Seconds an unreachable target (or a skipped on-screen tile) is left alone.
_IGNORE_SECONDS = 10.0
#: Seconds a selected target with no way to it is left alone (owner 2026-12-04:
#: one stepping out from behind others is attacked again soon).
_NO_WAY_SECONDS = 3.0
# A new selection's red square shows a frame or two late. Until then several
# creatures at the target's HP are a guess: the walk waits this long for the
# square (owner 2026-12-07: "fighting 2 walking scripts", a step to the
# nearest wolf, then back to the selected one).
_SQUARE_WAIT_SECONDS = 0.5
#: A skipped creature seen up to this many tiles from its skipped tile is the
#: same one, walked on (it can step twice between looks, 2026-11-28).
_FOLLOW_TILES = 2

#: Seconds between Esc presses dropping a left target the client still shows.
_DESELECT_EVERY_SECONDS = 1.0
#: Seconds a missed on-screen click is remembered: a second miss on the same
#: tile within them skips the tile (something there never selects).
_MISS_MEMORY_SECONDS = 3.0
#: Seconds of a still HP before a target is left for a monster next to the player.
ADJACENT_STUCK_SECONDS = 3.0

#: Seconds between two keep-distance steps (one walk step takes about this long).
_STEP_AWAY_EVERY_SECONDS = 0.4

#: A target at this HP (%) or less may run away: following it goes before looting a
#: corpse and dropping junk (owner 2026-12-29; mutated tigers ran at 3-28 %).
RUNNING_HP = 35.0

#: Seconds without a fast HP drop (and HP back up) before kiting stops.
_KITE_CALM_SECONDS = 3.0

#: Seconds targeting stays off after a lone target's HP stood still.
PAUSE_SECONDS = 5.0
#: Seconds of a still HP before a lone target next to the player is given up:
#: a few misses are no reason to walk off (owner 2026-12-31, a bat at 17 %).
BESIDE_STUCK_SECONDS = 20.0
#: The battle list and the bar over a creature may read this many % apart.
_SAME_HP = 3.0


# doc: docs/prs/targeting.md#monster-rows
@dataclass(frozen=True)
class MonsterRow:
    """How one monster kind is fought. ``hotkey`` ``""`` = melee only."""

    name: str = ""
    priority: int = 1
    ignore: bool = False
    hotkey: str = ""
    #: Mana points (not percent) needed to press the hotkey; 0 = none.
    minimum_mana: int = 0
    movement: str = "follow"
    #: The hotkey's own cooldown (ms): the spell is not pressed again sooner; 0 = none.
    cooldown_ms: int = 0
    #: Cast "exeta res" on it (``TargetingConfig.challenge_hotkey``).
    challenge: bool = False

    def validate(self) -> None:
        """Raise ValueError on a bad priority, movement or hotkey."""
        where = f"monster row {self.name!r}"
        if isinstance(self.priority, bool) or self.priority not in range(1, 6):
            raise ValueError(f"{where}: priority must be 1-5, got {self.priority!r}")
        if self.movement not in MOVEMENTS:
            raise ValueError(f"{where}: movement must be one of {MOVEMENTS}, got {self.movement!r}")
        if self.hotkey:
            check_hotkey(self.hotkey, where)
        if isinstance(self.minimum_mana, bool) or self.minimum_mana < 0:
            raise ValueError(f"{where}: minimum_mana must be 0 or more mana points")
        if isinstance(self.cooldown_ms, bool) or self.cooldown_ms < 0:
            raise ValueError(f"{where}: cooldown_ms must be 0 or more")


# doc: docs/prs/targeting.md#area-rules
# doc: docs/prs/attack-types.md#area-kinds
@dataclass(frozen=True)
class AreaRule:
    """Press ``hotkey`` when ``area`` would hit this many creatures (only while ``enabled``)."""

    hotkey: str
    kind: str = "around me"
    minimum_monsters: int = 1
    #: Mana points (not percent) needed to press the hotkey; 0 = none.
    minimum_mana: int = 0
    enabled: bool = True
    #: The spell's own cooldown (ms): not pressed again sooner; 0 = none.
    cooldown_ms: int = 0
    #: Hit tiles as (dx, dy) from the middle: the player ("around me", "wave",
    #: drawn facing up) or the landing tile ("on a tile").
    area: tuple[tuple[int, int], ...] = SQUARE_AREA

    def validate(self) -> None:
        """Raise ValueError on a bad hotkey, kind, monster count, mana minimum or area."""
        where = f"area rule {self.hotkey!r}"
        check_hotkey(self.hotkey, where)
        if self.kind not in AREA_KINDS:
            raise ValueError(f"{where}: kind must be one of {AREA_KINDS}, got {self.kind!r}")
        if isinstance(self.minimum_monsters, bool) or self.minimum_monsters < 1:
            raise ValueError(f"{where}: minimum_monsters must be >= 1")
        if isinstance(self.minimum_mana, bool) or self.minimum_mana < 0:
            raise ValueError(f"{where}: minimum_mana must be 0 or more mana points")
        if isinstance(self.cooldown_ms, bool) or self.cooldown_ms < 0:
            raise ValueError(f"{where}: cooldown_ms must be 0 or more")
        if not self.area:
            raise ValueError(f"{where}: the area hits no tile")
        if any(max(abs(dx), abs(dy)) > AREA_GRID_RADIUS for dx, dy in self.area):
            raise ValueError(f"{where}: area tiles must be within {AREA_GRID_RADIUS} of the middle")


@dataclass(frozen=True)
class TargetingConfig:
    """Monster rows, the row for everything else, area rules and the delays."""

    monsters: tuple[MonsterRow, ...] = ()
    default_monster: MonsterRow = MonsterRow()
    area_rules: tuple[AreaRule, ...] = ()
    attack_cooldown_ms: int = 2000
    # doc: docs/prs/first-spell.md#give-up-sooner
    #: Owner 2026-11-01: 8 s was "way too much".
    unreachable_after_seconds: float = 4.0
    #: The client's "Toggle Chase Mode" key; "" = the bot leaves the owner's mode.
    toggle_chase_hotkey: str = ""
    #: The client's "Attack Next Target" key; "" = select by clicking the row.
    next_target_hotkey: str = ""
    target_order: str = "lowest hp"
    # doc: docs/prs/near-targeting.md#in-range
    only_attack_within_range: bool = False
    #: Tiles from the character in any direction (3 = a 7x7 box).
    attack_range_tiles: int = 3
    #: Steps a new target may be away; one further off is left until the route comes
    #: near it, the target being fought is still followed. 0: any distance.
    chase_steps: int = 0
    #: Walk to a target only with fewer monsters than this on screen, a new one or one
    #: that runs; with more the bot fights where it stands. 0: always.
    chase_below_monsters: int = 0
    #: "exeta res" (Challenge): it holds a monster that would run; "" = never.
    challenge_hotkey: str = ""
    #: Cast for the monsters ticked in their row, next to the character at this HP
    #: percent or less.
    challenge_below_hp_percent: int = 50
    #: Walk on until this many monsters are near, then kill them all; 0 or 1: attack at once.
    lure_monsters: int = 0
    #: While luring, HP percent at which it fights with fewer.
    lure_until_hp_percent: int = 70
    # doc: docs/prs/attack-types.md#keep-distance
    #: Tiles a "keep distance" row stays away from its target.
    keep_distance_tiles: int = 3
    # doc: docs/prs/kiting.md#kiting
    #: Keep distance from every monster while in danger (owner 2026-11-20).
    kite_when_in_danger: bool = False
    #: Monsters within 1 tile that count as danger (with low HP or a fast drop).
    kite_when_monsters_within_one_tile: int = 3
    #: HP percent below which, with those monsters, kiting starts.
    kite_when_hp_below_percent: int = 20

    def validate(self) -> None:
        """Raise ValueError on a bad row or rule, a duplicate name or a bad delay."""
        if self.default_monster.name:
            raise ValueError("targeting.default_monster: name must be empty")
        self.default_monster.validate()
        seen: set[str] = set()
        for row in self.monsters:
            if not row.name.strip():
                raise ValueError("targeting.monsters: every row needs a name")
            if row.name.lower() in seen:
                raise ValueError(f"targeting.monsters: duplicate name {row.name!r} (ignoring case)")
            seen.add(row.name.lower())
            row.validate()
        for rule in self.area_rules:
            rule.validate()
        if isinstance(self.attack_cooldown_ms, bool) or self.attack_cooldown_ms < 0:
            raise ValueError("targeting.attack_cooldown_ms must be >= 0")
        if self.unreachable_after_seconds <= 0:
            raise ValueError("targeting.unreachable_after_seconds must be > 0")
        if self.target_order not in TARGET_ORDERS:
            raise ValueError(
                f"targeting.target_order must be one of {TARGET_ORDERS}, got {self.target_order!r}"
            )
        if self.toggle_chase_hotkey:
            check_hotkey(self.toggle_chase_hotkey, "targeting.toggle_chase_hotkey")
        if self.next_target_hotkey:
            check_hotkey(self.next_target_hotkey, "targeting.next_target_hotkey")
        if isinstance(self.attack_range_tiles, bool) or self.attack_range_tiles < 1:
            raise ValueError("targeting.attack_range_tiles must be 1 or more")
        if isinstance(self.chase_steps, bool) or self.chase_steps < 0:
            raise ValueError("targeting.chase_steps must be 0 or more")
        if isinstance(self.chase_below_monsters, bool) or self.chase_below_monsters < 0:
            raise ValueError("targeting.chase_below_monsters must be 0 or more")
        if self.challenge_hotkey:
            check_hotkey(self.challenge_hotkey, "targeting.challenge_hotkey")
        challenge_hp = self.challenge_below_hp_percent
        if isinstance(challenge_hp, bool) or not 1 <= challenge_hp <= 100:
            raise ValueError("targeting.challenge_below_hp_percent must be 1-100")
        if isinstance(self.lure_monsters, bool) or not 0 <= self.lure_monsters <= 8:
            raise ValueError("targeting.lure_monsters must be 0-8")
        lure_hp = self.lure_until_hp_percent
        if isinstance(lure_hp, bool) or not 1 <= lure_hp <= 99:
            raise ValueError("targeting.lure_until_hp_percent must be 1-99")
        if isinstance(self.keep_distance_tiles, bool) or self.keep_distance_tiles < 1:
            raise ValueError("targeting.keep_distance_tiles must be 1 or more")
        monsters = self.kite_when_monsters_within_one_tile
        if isinstance(monsters, bool) or not 1 <= monsters <= 8:
            raise ValueError("targeting.kite_when_monsters_within_one_tile must be 1-8")
        hp = self.kite_when_hp_below_percent
        if isinstance(hp, bool) or not 1 <= hp <= 99:
            raise ValueError("targeting.kite_when_hp_below_percent must be 1-99")

    def challenges(self, name: str) -> bool:
        """True when "exeta res" is ticked for the monster *name* (its row, else the default)."""
        rows = (row for row in self.monsters if row.name.lower() == name.lower())
        return next(rows, self.default_monster).challenge


@dataclass(frozen=True)
class TargetingAction:
    """``"select"``: click battle-list row ``battle_list_row``.

    ``"select_on_screen"``: right-click the creature at game-grid slot
    ``creature_slot`` (world tile ``creature_tile``); ``battle_list_row`` is -1.

    ``"step_closer"`` / ``"step_away"``: press the walk key for the unit step ``step``.

    ``"pause"``: the selected target is unreachable and nothing else is
    there to attack; the loop turns targeting off for ``PAUSE_SECONDS``.

    ``"deselect"``: the client still attacks a target the bot left; Esc drops it.
    """

    kind: str
    battle_list_row: int
    step: tuple[int, int] = (0, 0)
    reason: str = ""
    creature_slot: tuple[int, int] = (0, 0)
    creature_tile: tuple[int, int, int] = (0, 0, 0)


def _is_beside(state: WorldState, target: Monster) -> bool:
    """Whether *target* stands next to the player: its red square, or a bar with its HP."""
    square = state.target_square_slot
    if square is not None:
        return _distance(PLAYER_SLOT, square) <= 1
    return any(
        _distance(PLAYER_SLOT, slot) <= 1 and abs(hp - target.hp_percent) <= _SAME_HP
        for slot, hp in zip(state.creature_slots, state.creature_hp_percents, strict=False)
    )


def _step_toward_creature(
    slots: tuple[tuple[int, int], ...], echo_raid_slots: tuple[tuple[int, int], ...] = ()
) -> tuple[int, int] | None:
    """Unit arrow step toward the nearest slot not adjacent to the player, or None.

    The step never lands on an echo raid trigger: the other axis is tried, else None.
    """
    px, py = PLAYER_SLOT
    far = [(x - px, y - py) for x, y in slots if max(abs(x - px), abs(y - py)) > 1]
    if not far:
        return None
    dx, dy = min(far, key=lambda d: (max(abs(d[0]), abs(d[1])), abs(d[0]) + abs(d[1])))
    along_x = [(1 if dx > 0 else -1, 0)] if dx else []
    along_y = [(0, 1 if dy > 0 else -1)] if dy else []
    steps = along_x + along_y if abs(dx) >= abs(dy) else along_y + along_x
    # doc: docs/prs/echo-raid.md#avoid
    return next((s for s in steps if (px + s[0], py + s[1]) not in echo_raid_slots), None)


# doc: docs/prs/attack-types.md#target-slot
def target_slot(state: WorldState) -> tuple[int, int] | None:
    """Game-grid slot of the selected target: the bar showing its HP, nearest first."""
    # Without the red square, two creatures at the same HP are told apart
    # only by distance.
    selected = state.selected_target
    if selected is None:
        return None
    if state.target_square_slot is not None:
        return state.target_square_slot  # the red square: no guessing by HP
    px, py = PLAYER_SLOT
    matches = [
        slot
        for slot, hp in zip(state.creature_slots, state.creature_hp_percents, strict=True)
        if abs(hp - selected.hp_percent) <= 5
    ]
    return min(
        matches,
        key=lambda s: (max(abs(s[0] - px), abs(s[1] - py)), abs(s[0] - px) + abs(s[1] - py)),
        default=None,
    )


def _same_hp_creatures(state: WorldState) -> int:
    """How many creatures on screen show the selected target's HP."""
    selected = state.selected_target
    if selected is None:
        return 0
    return sum(abs(hp - selected.hp_percent) <= 5 for hp in state.creature_hp_percents)


def _seen(state: WorldState) -> str:
    """The screen as targeting saw it, for the hp-stuck log (owner 2026-12-15:
    targets at deep red HP were left; which read missed them?)."""
    bars = ", ".join(
        f"{c - PLAYER_SLOT[0]:+d},{r - PLAYER_SLOT[1]:+d} hp {hp:.0f}"
        for (c, r), hp in zip(state.creature_slots, state.creature_hp_percents, strict=False)
    )
    return f"screen bars [{bars}], red square {state.target_square_slot}"


def _distance(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def screen_slots() -> list[tuple[int, int]]:
    """Every game-grid slot on the screen."""
    return [(column, row) for column in range(GRID_COLUMNS) for row in range(GRID_ROWS)]


def wall_slots(state: WorldState, walkable: Walkable | None) -> set[tuple[int, int]]:
    """Screen slots the walk map marks blocked; none without a map or a known position."""
    if walkable is None or state.position.x == 0:
        return set()
    return {slot for slot in screen_slots() if not walkable(*_world_tile(state, slot))}


# doc: docs/prs/near-targeting.md#unreachable
def _reachable_slots(blocked: set[tuple[int, int]]) -> set[tuple[int, int]]:
    """Screen slots the player can walk to without leaving the screen or crossing *blocked*."""
    seen = {PLAYER_SLOT}
    todo = [PLAYER_SLOT]
    while todo:
        x, y = todo.pop()
        for (dx, dy), _ in WALK_STEPS:
            nxt = (x + dx, y + dy)
            if (
                0 <= nxt[0] < GRID_COLUMNS
                and 0 <= nxt[1] < GRID_ROWS
                and nxt not in blocked
                and nxt not in seen
            ):
                seen.add(nxt)
                todo.append(nxt)
    return seen


# doc: docs/prs/attack-types.md#keep-distance
def _keep_distance_goal(
    creature_slots: tuple[tuple[int, int], ...],
    blocked: set[tuple[int, int]],
    keep_distance_tiles: int,
) -> list[tuple[int, int]] | None:
    """The slots walked to the safest slot on screen (goal last), or None to stay.

    A slot's safety is its distance to the closest creature. The goal is the
    cheapest walk to a slot at least *keep_distance_tiles* from every
    creature; with none, the safest slot, then the cheapest. The way there
    may pass next to creatures but never onto a *blocked* slot.
    """
    cost = {PLAYER_SLOT: 0}
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    queue = [(0, PLAYER_SLOT)]
    while queue:
        so_far, slot = heapq.heappop(queue)
        if so_far > cost[slot]:
            continue
        for (dx, dy), step_cost in WALK_STEPS:
            nxt = (slot[0] + dx, slot[1] + dy)
            if not (0 <= nxt[0] < GRID_COLUMNS and 0 <= nxt[1] < GRID_ROWS) or nxt in blocked:
                continue
            if so_far + step_cost < cost.get(nxt, so_far + step_cost + 1):
                cost[nxt], came_from[nxt] = so_far + step_cost, slot
                heapq.heappush(queue, (so_far + step_cost, nxt))

    def safety(slot: tuple[int, int]) -> int:
        return min(_distance(slot, creature) for creature in creature_slots)

    safe = [slot for slot in cost if safety(slot) >= keep_distance_tiles]
    if safe:
        goal = min(safe, key=lambda s: (cost[s], -safety(s)))
    else:
        goal = min(cost, key=lambda s: (-safety(s), cost[s]))
    if goal == PLAYER_SLOT:
        return None
    path = [goal]
    while came_from[path[-1]] != PLAYER_SLOT:
        path.append(came_from[path[-1]])
    return path[::-1]


def _walk_to_target(
    target: tuple[int, int], blocked: set[tuple[int, int]]
) -> list[tuple[int, int]] | None:
    """The slots walked to the cheapest free slot next to *target* (goal last).

    None when the player already stands next to it or no way leads there.
    Fire and poison fields are not blocked: the bot walks over them, the
    client's own chase walks around them (owner 2026-12-02).
    """
    if _distance(PLAYER_SLOT, target) <= 1:
        return None
    cost = {PLAYER_SLOT: 0}
    came_from: dict[tuple[int, int], tuple[int, int]] = {}
    queue = [(0, PLAYER_SLOT)]
    while queue:
        so_far, slot = heapq.heappop(queue)
        if so_far > cost[slot]:
            continue
        if _distance(slot, target) <= 1:
            path = [slot]
            while came_from[path[-1]] != PLAYER_SLOT:
                path.append(came_from[path[-1]])
            return path[::-1]
        for (dx, dy), step_cost in WALK_STEPS:
            nxt = (slot[0] + dx, slot[1] + dy)
            if not (0 <= nxt[0] < GRID_COLUMNS and 0 <= nxt[1] < GRID_ROWS) or nxt in blocked:
                continue
            if so_far + step_cost < cost.get(nxt, so_far + step_cost + 1):
                cost[nxt], came_from[nxt] = so_far + step_cost, slot
                heapq.heappush(queue, (so_far + step_cost, nxt))
    return None


def _world_tile(state: WorldState, slot: tuple[int, int]) -> tuple[int, int, int]:
    """World tile under game-grid *slot*, from the player's position."""
    pos = state.position
    return pos.x + slot[0] - PLAYER_SLOT[0], pos.y + slot[1] - PLAYER_SLOT[1], pos.z


# doc: docs/prs/targeting.md#target-choice
# doc: docs/prs/targeting.md#unreachable-drop
class TargetingDecision:
    """Pick the battle-list row to attack; see the module docstring."""

    def __init__(
        self,
        config: TargetingConfig | None = None,
        battle_list_region: Rect | None = None,
        ui_scale: float = 1.0,
        attack_top_row_first: bool = False,
        game_grid_region: Rect | None = None,
        walkable: Walkable | None = None,
        wall: Walkable | None = None,
        alarms: AlarmConfig | None = None,
    ) -> None:
        self.config = config if config is not None else TargetingConfig()
        # doc: docs/prs/kiting.md#kiting
        #: Same fast-drop rule as the alarm (its threshold and window).
        self._fast_hp_drop = FastHpDrop(alarms if alarms is not None else AlarmConfig())
        self._last_fast_hp_drop_at = float("-inf")
        #: True while in danger: every target is fought at keep distance.
        self.kiting = False
        #: The walk map, for keep distance; None: no walls known.
        self._walkable = walkable
        #: Tiles the walk map knows are blocked (unknown tiles are floor), for
        #: telling which creatures on screen have a way to them; None: none known.
        self._wall = wall
        #: World tiles already logged as having no way to them.
        self._no_way_logged: set[tuple[int, int, int]] = set()
        # Stuck in a corridor: the top row is the nearest creature (the battle
        # list sorted by distance), most often the one in the way.
        self._attack_top_row_first = attack_top_row_first
        self.config.validate()
        self._rows = {row.name.lower(): row for row in self.config.monsters}
        self._battle_list_region = battle_list_region
        self._ui_scale = ui_scale
        # HP watch on the selected target: its key, since when, and whether
        # the step closer was already taken.
        self._watched: tuple[str, float] | None = None
        self._watched_at: Position | None = None
        self._watched_since = 0.0
        self._stepped = False
        self._ignored_until: dict[tuple[str, float], float] = {}
        self._game_grid_region = game_grid_region
        #: World tiles whose on-screen click selected nothing or an ignored monster.
        self._skipped_tiles: dict[tuple[int, int, int], float] = {}
        #: World tile -> when an on-screen click there last selected nothing.
        self._missed_tiles: dict[tuple[int, int, int], float] = {}
        self._next_step_away_at = float("-inf")
        #: The walk to a "follow" target: from where, the step pressed, the slots left.
        self._walk: tuple[Position, tuple[int, int], list[tuple[int, int]]] | None = None
        self._walk_selection: tuple[int, str] | None = None
        #: World tile the chased target was last seen on (the red square or the
        #: creature chased); a same-HP guess picks the creature nearest to it.
        self._target_tile: tuple[int, int, int] | None = None
        self._square_wait_until = 0.0
        self._next_deselect_at = float("-inf")
        #: Screen slots of the last keep-distance walk (goal last), for the
        #: "What the bot sees" view; empty when not keeping distance.
        self.keep_distance_path: list[tuple[int, int]] = []

    def row_for(self, monster: Monster) -> MonsterRow:
        """The row for *monster*: its name's row, else ``default_monster``."""
        return self._rows.get(monster.name.lower(), self.config.default_monster)

    def is_unreachable(self, monster: Monster) -> bool:
        """True while *monster* is on the 10 s ignore list."""
        return self._key(monster) in self._ignored_until

    @staticmethod
    def _key(monster: Monster) -> tuple[str, float]:
        # ponytail: two same-kind monsters at the same HP count as one; the
        # battle list gives no ids.
        return (monster.name_hash, monster.hp_percent)

    def _watch_hp(
        self, state: WorldState, now: float, candidates: list[Monster]
    ) -> TargetingAction | None:
        """Step closer once when the selected target's HP stands still, then ignore it.

        With no other candidate it asks for a pause instead.
        """
        selected = state.selected_target
        if selected is None or self.is_unreachable(selected):
            self._watched = None
            return None
        key = self._key(selected)
        if key != self._watched:
            self._watched, self._watched_since, self._stepped = key, now, False
            self._watched_at = state.position
            return None
        if state.position != self._watched_at:
            # Still walking to it (chasing): not stuck yet (2026-11-21: paused
            # after 2 s on an amazon the bot was walking to).
            self._watched_at, self._watched_since = state.position, now
            return None
        pc, pr = PLAYER_SLOT
        # Two next to the player: at least one is not the stuck target (one may be it).
        beside = sum(max(abs(c - pc), abs(r - pr)) <= 1 for c, r in state.creature_slots)
        holding = self._holds_ground(state)
        square = state.target_square_slot
        ran = holding and square is not None and _distance(PLAYER_SLOT, square) > 1
        next_to_me = beside >= (1 if ran else 2)  # the one that ran is not chased: fight this one
        stuck_for = now - self._watched_since
        if (
            next_to_me
            and stuck_for >= min(ADJACENT_STUCK_SECONDS, self.config.unreachable_after_seconds)
            and any(m.battle_list_row != selected.battle_list_row for m in candidates)
        ):
            # A target behind others in a corridor while one hits from next to the
            # player: no step closer (the way is blocked), fight the one in reach
            # (2026-11-21: 16 s on an amazon at 8 % behind two others).
            self._ignored_until[key] = now + _IGNORE_SECONDS
            self._watched = None
            logger.info(
                "targeting: %s hp stuck at %.0f, a monster is next to me: switching",
                selected.name or "?",
                selected.hp_percent,
            )
            return None
        if stuck_for < self.config.unreachable_after_seconds:
            return None
        alone = all(m.battle_list_row == selected.battle_list_row for m in candidates)
        if alone and stuck_for < BESIDE_STUCK_SECONDS and _is_beside(state, selected):
            return None
        self._watched_since = now
        name = selected.name or "?"
        logger.info("targeting: %s hp stuck at %.0f, %s", name, selected.hp_percent, _seen(state))
        if alone:
            self._watched = None
            reason = f"{name} hp stuck at {selected.hp_percent:.0f}, nothing else to attack"
            return TargetingAction("pause", selected.battle_list_row, reason=reason)
        if not self._stepped and not holding:
            self._stepped = True
            step = _step_toward_creature(state.creature_slots, state.echo_raid_slots)
            if step is None:
                return None
            reason = f"{name} hp stuck at {selected.hp_percent:.0f}, step closer"
            return TargetingAction("step_closer", selected.battle_list_row, step, reason)
        self._ignored_until[key] = now + _IGNORE_SECONDS
        self._watched = None
        return None

    def decide(self, state: WorldState, now: float) -> TargetingAction | None:
        """The action to take, or None when the selection is already right."""
        self._ignored_until = {k: end for k, end in self._ignored_until.items() if end > now}
        if state.selected_target is None:
            self.keep_distance_path = []
            self._walk = None
            self._walk_selection = None
        self._update_kiting(state, now)
        candidates = [
            m
            for m in state.monsters
            if not m.is_player and not self.row_for(m).ignore and not self.is_unreachable(m)
        ]
        # Kiting walks away from a melee target on purpose: its HP standing
        # still must not get it ignored or targeting paused (never stop attacking).
        watched = None if self.kiting else self._watch_hp(state, now, candidates)
        if watched is not None:
            return watched
        candidates = [m for m in candidates if not self.is_unreachable(m)]  # just ignored
        if not candidates:
            return None if self.config.only_attack_within_range else self._deselect(state, now)
        if self.config.only_attack_within_range:
            if state.selected_target in candidates:
                # finish the current target, even when a higher priority one comes
                return self._keep_distance(state, now, state.selected_target)
            return self._pick_on_screen(state, now)
        # doc: docs/prs/near-targeting.md#unreachable
        # The battle list gives no tile: the creatures on screen tell whether any
        # has a way (owner 2026-11-29: elf scouts behind fences were attacked
        # from the battle list, 3 s each, then a step closer).
        with_way = self._creatures_with_way(state)
        selected = state.selected_target
        if selected in candidates:
            assert selected is not None
            if with_way is not None and not self._target_has_way(state, selected, with_way):
                self._ignored_until[self._key(selected)] = now + _NO_WAY_SECONDS
                self._watched = None
                logger.info(
                    "targeting: %s at %.0f %% has no way, leaving it",
                    selected.name or "?",
                    selected.hp_percent,
                )
            else:
                # finish the current target, even when a higher priority one comes
                return self._keep_distance(state, now, selected)
            candidates = [m for m in candidates if not self.is_unreachable(m)]
        if with_way is not None:
            # Rows whose HP shows only on creatures with no way to them are
            # skipped up front, not clicked and left a tick later (owner
            # 2026-11-29: "drop monsters it can't reach immediately").
            candidates = [m for m in candidates if self._target_has_way(state, m, with_way)]
        if not candidates:
            return self._deselect(state, now)
        if self._attack_top_row_first:
            best = min(candidates, key=lambda m: m.battle_list_row)
        else:
            best = min(candidates, key=self._target_order_key)
        priority = self.row_for(best).priority
        reason = f"{best.name or '?'} priority {priority}, hp {best.hp_percent:.0f}"
        return TargetingAction("select", best.battle_list_row, reason=reason)

    def _deselect(self, state: WorldState, now: float) -> TargetingAction | None:
        """``"deselect"`` while the client still attacks a target the bot left.

        The cavebot stands still while anything is selected: an elf scout behind
        a fence left selected kept the bot in a doorway (owner 2026-11-29).
        """
        selected = state.selected_target
        if (
            selected is None
            or selected.is_player
            or not self.is_unreachable(selected)
            or now < self._next_deselect_at
        ):
            return None
        self._next_deselect_at = now + _DESELECT_EVERY_SECONDS
        name = selected.name or "?"
        reason = f"{name} at {selected.hp_percent:.0f} % left, nothing else to attack"
        return TargetingAction("deselect", selected.battle_list_row, reason=reason)

    # doc: docs/prs/kiting.md#kiting
    def _update_kiting(self, state: WorldState, now: float) -> None:
        """Start kiting on danger, stop once HP is back up and has not dropped fast for 3 s.

        Danger: ``kite_when_monsters_within_one_tile`` creatures within 1 tile,
        with HP below ``kite_when_hp_below_percent`` or a fast HP drop.
        """
        cfg = self.config
        hp = state.hp_percent
        if hp <= 0.0:  # unknown: change nothing
            return
        if self._fast_hp_drop.dropped(now, hp):
            self._last_fast_hp_drop_at = now
        if not cfg.kite_when_in_danger:
            self.kiting = False
            return
        low = hp < cfg.kite_when_hp_below_percent
        if self.kiting:
            if not low and now - self._last_fast_hp_drop_at >= _KITE_CALM_SECONDS:
                self.kiting = False
                logger.info("targeting: kiting over (hp %.0f%%)", hp)
            return
        near = sum(_distance(PLAYER_SLOT, slot) <= 1 for slot in state.creature_slots)
        fast = self._last_fast_hp_drop_at == now
        if near >= cfg.kite_when_monsters_within_one_tile and (low or fast):
            self.kiting = True
            why = "hp dropping fast" if fast else f"hp {hp:.0f}%"
            logger.info("targeting: kiting (%d monsters within 1 tile, %s)", near, why)

    def _keep_distance(
        self, state: WorldState, now: float, selected: Monster
    ) -> TargetingAction | None:
        """A ``step_away`` toward the safest spot while fighting a "keep distance" target.

        While kiting every target is fought this way. With no way to a safer
        spot it stays and keeps attacking.
        """
        keep_away = self.kiting or self.row_for(selected).movement == "keep distance"
        if not keep_away and self.row_for(selected).movement == "follow":
            self.keep_distance_path = []
            return self._walk_closer(state, now, selected)
        if not keep_away or not state.creature_slots:
            self.keep_distance_path = []
            return None
        if state.game_view_sliding or now < self._next_step_away_at:
            return None
        creatures = state.creature_slots
        blocked = set(creatures) | set(state.echo_raid_slots) | wall_slots(state, self._walkable)
        path = _keep_distance_goal(creatures, blocked, self.config.keep_distance_tiles)
        self.keep_distance_path = path or []
        if path is None:
            return None
        goal = path[-1]
        step = (path[0][0] - PLAYER_SLOT[0], path[0][1] - PLAYER_SLOT[1])
        # doc: docs/prs/random-delays.md#spread
        self._next_step_away_at = now + random_delay(_STEP_AWAY_EVERY_SECONDS)
        here = min(_distance(PLAYER_SLOT, c) for c in creatures)
        there = min(_distance(goal, c) for c in creatures)
        why = "kiting" if self.kiting else "keep distance"
        reason = (
            f"{why} from {selected.name or '?'}: closest monster {here} tiles away,"
            f" going {goal[0] - PLAYER_SLOT[0]},{goal[1] - PLAYER_SLOT[1]} to a tile {there} away"
        )
        return TargetingAction("step_away", selected.battle_list_row, step, reason)

    def _holds_ground(self, state: WorldState) -> bool:
        """``chase_below_monsters`` or more on screen: no step toward any target.

        Those left alone as unreachable count too: they still bite.
        2026-12-30: one fleeing bat led the bot 25 tiles off its route among ten.
        """
        limit = self.config.chase_below_monsters
        dangerous = sum(not m.is_player and not self.row_for(m).ignore for m in state.monsters)
        return 0 < limit <= dangerous

    def _walk_closer(
        self, state: WorldState, now: float, selected: Monster
    ) -> TargetingAction | None:
        """A ``step_closer`` toward a "follow" target: the bot walks, not the client's chase.

        # doc: docs/prs/fast-chase.md#fast-chase
        Owner 2026-12-04 (walking "clanky" with mobs): once the position shows
        the last step taken, a fresh path to where the target stands now goes
        out at once, while the screen still slides, so the client walks on
        without a stop and turns with the monster. A step not taken after
        about 0.4 s is planned again. While the screen slides the creatures
        can show a tile off: a fresh step straight back is not taken then,
        the old path goes on instead.
        """
        if self._holds_ground(state):
            self._walk = None
            return None
        selection = (selected.battle_list_row, selected.name_hash)
        if selection != self._walk_selection:
            self._walk_selection = selection
            self._square_wait_until = now + _SQUARE_WAIT_SECONDS
            self._target_tile = None
        queued: tuple[tuple[int, int], int] | None = None
        if self._walk is not None:
            if state.position.x == 0 or state.position == self._walk[0]:
                if now < self._next_step_away_at:
                    return None  # not taken yet (or no position to tell)
                self._walk = None  # lost: plan again
            else:
                last_step = self._walk[1]
                queued = self._next_walk_step(state)
                fresh = self._plan_walk(state, now)
                if fresh is not None and not (
                    state.game_view_sliding
                    and (fresh[0][0] - PLAYER_SLOT[0], fresh[0][1] - PLAYER_SLOT[1])
                    == (-last_step[0], -last_step[1])
                    and queued is not None
                ):
                    return self._send_walk(state, now, selected, fresh)
                if queued is not None:
                    step, left = queued
                    self._next_step_away_at = now + random_delay(_STEP_AWAY_EVERY_SECONDS)
                    reason = f"walking to {selected.name or '?'}, {left} steps"
                    return TargetingAction("step_closer", selected.battle_list_row, step, reason)
                return None
        fresh = self._plan_walk(state, now)
        return None if fresh is None else self._send_walk(state, now, selected, fresh)

    def _plan_walk(self, state: WorldState, now: float) -> list[tuple[int, int]] | None:
        """The slots walked to the selected target as the screen shows it now."""
        if len(state.creature_slots) == len(state.creature_hp_percents):
            if (
                state.target_square_slot is None
                and now < self._square_wait_until
                and _same_hp_creatures(state) > 1
            ):
                return None  # which one is a guess: wait for the red square
            target = target_slot(state)
            if state.target_square_slot is None and _same_hp_creatures(state) > 1:
                target = self._nearest_to_last_seen(state, target)
        else:
            target = state.target_square_slot
        if target is None:
            return None
        if state.position.x != 0:
            self._target_tile = _world_tile(state, target)
        blocked = (set(state.creature_slots) | set(state.echo_raid_slots)) - {target}
        blocked |= wall_slots(state, self._walkable)
        return _walk_to_target(target, blocked)

    def _nearest_to_last_seen(
        self, state: WorldState, guess: tuple[int, int] | None
    ) -> tuple[int, int] | None:
        """Of the creatures at the target's HP, the one nearest to where the target
        was last seen (owner 2026-12-14: with the square gone for a moment the
        chase went to a nearer creature at the same HP); *guess* without one."""
        last, pos, selected = self._target_tile, state.position, state.selected_target
        if last is None or selected is None or pos.x == 0 or last[2] != pos.z:
            return guess
        seen = (last[0] - pos.x + PLAYER_SLOT[0], last[1] - pos.y + PLAYER_SLOT[1])
        matches = [
            slot
            for slot, hp in zip(state.creature_slots, state.creature_hp_percents, strict=True)
            if abs(hp - selected.hp_percent) <= 5
        ]
        kept = min(
            matches, key=lambda s: (_distance(s, seen), _distance(s, PLAYER_SLOT)), default=guess
        )
        if kept != guess:
            logger.info("targeting: no red square, kept the target at %s, not %s", kept, guess)
        return kept

    def _send_walk(
        self, state: WorldState, now: float, selected: Monster, path: list[tuple[int, int]]
    ) -> TargetingAction:
        self._next_step_away_at = now + random_delay(_STEP_AWAY_EVERY_SECONDS)
        step = (path[0][0] - PLAYER_SLOT[0], path[0][1] - PLAYER_SLOT[1])
        self._walk = (state.position, step, path[1:])
        reason = f"walking to {selected.name or '?'}, {len(path)} steps"
        return TargetingAction("step_closer", selected.battle_list_row, step, reason)

    def step_not_sent(self) -> None:
        """The step :meth:`decide` gave this tick was not pressed: plan it again next tick.

        Else it counted as under way for about 0.4 s (2026-12-29: after each loot
        the bot stood that long before it followed the target).
        """
        self._walk = None

    def _next_walk_step(self, state: WorldState) -> tuple[tuple[int, int], int] | None:
        """The next step of the walk to the target once the last one shows taken."""
        if self._walk is None or state.position.x == 0:
            return None
        start, (dx, dy), rest = self._walk
        pos = state.position
        if pos == start:
            return None
        self._walk = None
        if (pos.x - start.x, pos.y - start.y, pos.z) != (dx, dy, start.z) or not rest:
            return None
        # The path's slots were seen from the old tile: shift them by the step taken.
        rest = [(x - dx, y - dy) for x, y in rest]
        step = (rest[0][0] - PLAYER_SLOT[0], rest[0][1] - PLAYER_SLOT[1])
        self._walk = (pos, step, rest[1:])
        return step, len(rest)

    def _near_creatures(self, state: WorldState, now: float) -> list[tuple[tuple[int, int], float]]:
        """``(slot, hp)`` of the creatures in range with a way to them, tile not skipped."""
        self._skipped_tiles = {t: end for t, end in self._skipped_tiles.items() if end > now}
        self._follow_skipped(state)
        reach = self.config.attack_range_tiles
        near = [
            (slot, hp)
            for slot, hp in zip(state.creature_slots, state.creature_hp_percents, strict=True)
            if _distance(PLAYER_SLOT, slot) <= reach
            and _world_tile(state, slot) not in self._skipped_tiles
        ]
        if all(_distance(PLAYER_SLOT, slot) <= 1 for slot, _ in near):
            return near
        blocked = set(state.creature_slots)
        if self._wall is not None and state.position.x != 0:
            wall = self._wall
            blocked |= {s for s in screen_slots() if wall(*_world_tile(state, s))}
        reached = _reachable_slots(blocked)
        return [(slot, hp) for slot, hp in near if self._has_way(state, slot, reached)]

    # doc: docs/prs/near-targeting.md#unreachable
    def _has_way(
        self, state: WorldState, slot: tuple[int, int], reached: set[tuple[int, int]]
    ) -> bool:
        """True when the player is next to *slot* or can walk to a free tile next to it.

        *reached* are the slots walkable to on screen: walls come from the walk
        map (unknown tiles are floor) and every creature, players included, blocks.
        """
        if any(_distance(slot, free) <= 1 for free in reached):
            return True
        tile = _world_tile(state, slot)
        if tile not in self._no_way_logged:
            if len(self._no_way_logged) > 1000:
                self._no_way_logged.clear()
            self._no_way_logged.add(tile)
            logger.info("targeting: creature at %s,%s,%s: no way, skipped", *tile)
        return False

    def _creatures_with_way(self, state: WorldState) -> list[tuple[tuple[int, int], float]] | None:
        """``(slot, hp)`` of the creatures on screen with a way to them; None when
        that cannot be told (no creatures seen, no walk map or position)."""
        if not state.creature_slots or self._wall is None or state.position.x == 0:
            return None
        wall = self._wall
        blocked = set(state.creature_slots)
        blocked |= {s for s in screen_slots() if wall(*_world_tile(state, s))}
        reached = _reachable_slots(blocked)
        return [
            (slot, hp)
            for slot, hp in zip(state.creature_slots, state.creature_hp_percents, strict=True)
            if self._has_way(state, slot, reached) and not self._too_far(state, slot, blocked)
        ]

    def _too_far(
        self, state: WorldState, slot: tuple[int, int], blocked: set[tuple[int, int]]
    ) -> bool:
        """True when *slot* is a walk of more than ``chase_steps`` and not the target's.

        2026-12-30: a 10-step chase off the route ended among ten monsters.
        """
        steps = self.config.chase_steps
        selected = state.selected_target
        if not steps or _distance(PLAYER_SLOT, slot) <= 1:
            return False
        if selected is not None and slot == target_slot(state):
            return False  # fought already: follow it when it runs
        path = _walk_to_target(slot, blocked - {slot})
        return path is not None and len(path) > steps

    @staticmethod
    def _target_has_way(
        state: WorldState, target: Monster, with_way: list[tuple[tuple[int, int], float]]
    ) -> bool:
        """False only when creatures on screen show *target*'s HP and none has a way.

        The selected target is told by the client's red square when it is seen.

        Told apart by HP alone (the battle list gives no tile): with no bar at its
        HP on screen it may stand anywhere, so it keeps its benefit of the doubt.
        """
        square = state.target_square_slot
        if target == state.selected_target and square in state.creature_slots:
            # The red square shows where it stands (owner 2026-11-29).
            return any(slot == square for slot, _ in with_way)
        at_its_hp = [
            slot
            for slot, hp in zip(state.creature_slots, state.creature_hp_percents, strict=True)
            if abs(hp - target.hp_percent) <= 5
        ]
        if not at_its_hp:
            return True
        return any(slot in at_its_hp for slot, _ in with_way)

    # doc: docs/prs/near-targeting.md#fight-in-range
    def _attackable(self, state: WorldState) -> list[Monster]:
        return [
            m
            for m in state.monsters
            if not m.is_player and not self.row_for(m).ignore and not self.is_unreachable(m)
        ]

    def first_to_attack(self, state: WorldState) -> Monster | None:
        """The highest battle-list monster to attack, or None."""
        return min(self._attackable(state), key=lambda m: m.battle_list_row, default=None)

    def monsters_in_reach(self, state: WorldState) -> int:
        """How many monsters to attack have a way to them within ``chase_steps``.

        Creatures on screen can be players too, so the battle list caps the count.
        """
        with_way = self._creatures_with_way(state)
        listed = len(self._attackable(state))
        return listed if with_way is None else min(listed, len(with_way))

    def wounded_left(self, state: WorldState) -> bool:
        """A monster hit already is still on the battle list, however far it ran."""
        return any(m.hp_percent < 100 for m in self._attackable(state))

    def fight_in_range(self, state: WorldState, now: float) -> bool:
        """True while a fight holds the cavebot: a selected target or a creature in range.

        Without ``only_attack_within_range``: any battle-list monster that may
        have a way to it (see :meth:`_target_has_way`).
        """
        if not self.config.only_attack_within_range:
            # Only monsters with a way hold it: two elf scouts behind a fence
            # kept the bot standing in a doorway (owner 2026-11-29).
            with_way = self._creatures_with_way(state)
            if with_way is None:
                return bool(state.monsters)
            return any(
                not m.is_player
                and not self.row_for(m).ignore
                and not self.is_unreachable(m)
                and self._target_has_way(state, m, with_way)
                for m in state.monsters
            )
        return state.selected_target is not None or bool(self._near_creatures(state, now))

    def _follow_skipped(self, state: WorldState) -> None:
        """A skipped creature that stepped to a next tile stays skipped there:
        an ignored tainted soul walking off its tile was clicked again every
        second (owner 2026-11-28)."""
        if not self._skipped_tiles:
            return
        for slot in state.creature_slots:
            tile = _world_tile(state, slot)
            if tile in self._skipped_tiles:
                continue
            ends = [
                end
                for (x, y, z), end in self._skipped_tiles.items()
                if z == tile[2] and max(abs(x - tile[0]), abs(y - tile[1])) <= _FOLLOW_TILES
            ]
            if ends:
                self._skipped_tiles[tile] = max(ends)

    def skip_tile(self, tile: tuple[int, int, int], now: float, why: str) -> None:
        """Leave the creature on world *tile* alone for 10 s (an on-screen click went wrong)."""
        logger.info("targeting: %s at %s,%s,%s, skipping that tile 10 s", why, *tile)
        self._skipped_tiles[tile] = now + _IGNORE_SECONDS

    # doc: docs/prs/near-targeting.md#missed-click
    def missed_tile(self, tile: tuple[int, int, int], now: float) -> None:
        """An on-screen click on *tile* selected nothing.

        Most often the creature had just walked off it, so the next pick aims
        again from a fresh frame. A second miss on the tile within
        ``_MISS_MEMORY_SECONDS`` skips it for 10 s (a player, an NPC).
        """
        self._missed_tiles = {
            t: at for t, at in self._missed_tiles.items() if now - at < _MISS_MEMORY_SECONDS
        }
        if tile in self._missed_tiles:
            del self._missed_tiles[tile]
            self.skip_tile(tile, now, "nothing selected twice")
            return
        self._missed_tiles[tile] = now
        logger.info("targeting: nothing selected at %s,%s,%s, aiming again", *tile)

    def _pick_on_screen(self, state: WorldState, now: float) -> TargetingAction | None:
        """Right-click the best creature in range: by ``target_order`` on its screen-bar HP."""
        near = self._near_creatures(state, now)
        if not near:
            return None
        px, py = PLAYER_SLOT

        def distance(slot: tuple[int, int]) -> tuple[int, int]:
            dx, dy = abs(slot[0] - px), abs(slot[1] - py)
            return max(dx, dy), dx + dy

        order = self.config.target_order
        if self._attack_top_row_first or order == "battle list":
            slot, hp = min(near, key=lambda c: distance(c[0]))
        else:
            sign = 1 if order == "lowest hp" else -1
            slot, hp = min(near, key=lambda c: (sign * c[1], distance(c[0])))
        tile = _world_tile(state, slot)
        reason = f"creature at {tile[0]},{tile[1]} hp {hp:.0f}"
        return TargetingAction(
            "select_on_screen", -1, reason=reason, creature_slot=slot, creature_tile=tile
        )

    def slot_center(self, slot: tuple[int, int]) -> tuple[int, int]:
        """Frame pixel at the middle of game-grid *slot*.

        Raises:
            ValueError: If no ``game_grid`` region was given.
        """
        if self._game_grid_region is None:
            raise ValueError("targeting has no game_grid region to click in")
        return slot_ring(self._game_grid_region, slot).point

    def _target_order_key(self, monster: Monster) -> tuple[float, ...]:
        """Sort key: highest priority first, then ``target_order``, then the top row."""
        priority = -self.row_for(monster).priority
        order = self.config.target_order
        if order == "battle list":
            return (priority, monster.battle_list_row)
        hp = monster.hp_percent if order == "lowest hp" else -monster.hp_percent
        return (priority, hp, monster.battle_list_row)

    def row_click_point(self, battle_list_row: int) -> tuple[int, int]:
        """A random frame pixel on *battle_list_row*'s name, new each call.

        A real hand never hits the same pixel twice; clicks anywhere on the
        name (the text rows above the HP bar) select the row.

        Raises:
            ValueError: If no ``battle_list`` region was given.
        """
        cx, cy = self.row_center(battle_list_row)
        half_w = round(NAME_WIDTH * self._ui_scale * 0.35)
        half_h = round(ROW_CLICK_HALF_HEIGHT * self._ui_scale)
        return cx + random.randint(-half_w, half_w), cy + random.randint(-half_h, half_h)

    def row_center(self, battle_list_row: int) -> tuple[int, int]:
        """Frame pixel at the middle of *battle_list_row*'s name.

        Scales the slot geometry as :class:`BattleReader` does.

        Raises:
            ValueError: If no ``battle_list`` region was given.
        """
        if self._battle_list_region is None:
            raise ValueError("targeting has no battle_list region to click in")
        left, top, _, _ = self._battle_list_region

        def px(value: int) -> int:
            return round(value * self._ui_scale)

        slot = px(SLOT_HEIGHT)
        x = left + px(NAME_START_X) + px(NAME_WIDTH) // 2
        y = top + px(TOP_PADDING) + battle_list_row * slot + slot // 2
        return x, y
