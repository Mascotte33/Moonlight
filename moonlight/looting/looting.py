"""Looting: the loot hotkey loots every ringed corpse around the player.

Each tick the loop asks :meth:`Looting.ring_due` for a turning loot ring on
the player's tile or the 8 around it. One shows the instant its monster
dies (owner 2026-11-04: no waiting after the kill); once it has turned on
its tile for ``RING_CONFIRM_SECONDS`` (a spell flash or a rock does not)
and no creature stands on it (a live amazon's outfit sparkles the same
blue, loot shots 2026-11-04), ``loot_hotkey`` is pressed, any time, also
mid-fight. The client's quick loot takes every corpse in that 3x3 at once.
Then the bot stands ``wait_ms`` and until no ring shows around it for
``RING_LOOTED_SECONDS`` (owner 2026-11-04: the rings go away once looted,
then the next target). Rings still there ``RING_GONE_TIMEOUT`` after a
press get another press, up to ``RING_PRESSES``; then they are left (a full
backpack) until the character moves. A ring farther than the hotkey's reach is looted only when
the character passes by it (owner 2026-11-28: walking to rings was off by
``RING_WALK_TILES`` = 1; it walked up to 5 tiles before).
Below ``min_hp_to_loot`` it holds still and heals instead.

Kill tiles (owner 2026-11-29: "missing way too much loot"): while a target
is selected its map tile is kept (the player's position plus the target's
slot off the player's). When it dies the tile is a pending corpse, ringed
or not. One in the hotkey's reach is pressed for once it lies
``CORPSE_LAND_SECONDS``; one up to ``CORPSE_WALK_TILES`` away is walked to
with no fight on (the walk-map path when there is one), then pressed for.
A corpse not reached in ``CORPSE_EXTRA_STEPS`` more steps than its distance,
or older than ``CORPSE_KEEP_SECONDS``, is left, and logged.
"""

# doc: docs/prs/looting.md#loot-hotkey
# doc: docs/prs/client-hotkeys.md#hotkey-loot

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.pathing import next_step
from moonlight.cavebot.route import WALK_KEYS
from moonlight.core.pictures import prune_pictures
from moonlight.core.random_delay import random_delay, random_reaction
from moonlight.core.state import Position, WorldState
from moonlight.hardware.input import InputBackend
from moonlight.perception.corpses import Ring, RingWatch, slot_ring
from moonlight.perception.creatures import PLAYER_SLOT
from moonlight.targeting.targeting import RUNNING_HP, target_slot

__all__ = [
    "CORPSE_KEEP_SECONDS",
    "CORPSE_LAND_SECONDS",
    "CORPSE_WALK_TILES",
    "LootingConfig",
    "Looting",
    "RING_CONFIRM_LOOKS",
    "RING_CONFIRM_SECONDS",
    "RING_GONE_SECONDS",
    "RING_GONE_TIMEOUT",
    "RING_LOOTED_SECONDS",
    "RING_STEP_SECONDS",
    "RING_WALK_TILES",
]

#: A ring is looted only once seen this many times, up to a tile off ...
RING_CONFIRM_LOOKS = 3
#: ... over at least this many seconds: a real ring turns for seconds, a spell
#: flash or a rock caught mid-scroll shows once (loot shots 2026-11-04).
RING_CONFIRM_SECONDS = 0.4
#: Sightings older than this are forgotten.
RING_FORGET_SECONDS = 1.0
#: A far ring is still wanted this long after it was last seen (a ring's dots
#: can hide a moment, 2026-11-28).
RING_GONE_SECONDS = 0.8
#: After a press the rings around the player are looted once none was seen this
#: long. Recorded at 25 looks/s (2026-11-29): a ring by the player shows on every
#: look but for gaps of 0.2 s at most, and a press that loots takes it away within
#: 0.1 s; with 0.8 s here the bot stood 0.9 s after each loot ...
RING_LOOTED_SECONDS = 0.35
#: ... and the hotkey is pressed again when one still shows this long after a
#: press (it would be gone within 0.1 s had it looted; was 1.5 s).
RING_GONE_TIMEOUT = 0.7
#: Presses for the same rings before they are left until the character moves.
RING_PRESSES = 3
#: Farthest ring walked to (tiles); the hotkey loots up to 1 tile away, so 1: none
#: is walked to, rings are looted in passing (owner 2026-11-28).
RING_WALK_TILES = 1
#: Seconds between two steps toward a ring 2+ tiles away (one step takes about 0.3 s).
RING_STEP_SECONDS = 0.5
#: Steps beyond its distance before a ring is left (a wall or a player in the way):
#: 3 for a ring 2 tiles away, as before.
RING_EXTRA_STEPS = 2
#: A selected target that leaves the battle list was killed (or walked off: then the
#: wait below only costs a moment). Any HP: one hit from 40 % killed trolls the 25 %
#: floor missed, and the cavebot walked off the corpse (2026-11-21) ...
KILL_HP = 100.0
#: ... and its corpse's ring shows a moment later: no new attack before this many
#: seconds (random) pass or a ring by the player is seen (owner 2026-11-21: the bot
#: attacked the next monster before the ring showed and walked off the corpse).
KILL_RING_WAIT = 0.8
#: Seconds (random) after a kill's first loot press to press again: the target can
#: leave the battle list a moment before its corpse lies there to loot.
SECOND_PRESS_SECONDS = 0.6
#: Presses for a kill next to the player (the first, then one every
#: ``SECOND_PRESS_SECONDS``): a corpse that lands late is still looted.
KILL_PRESSES = 2
#: A kill tile's corpse is pressed for once it lies this long (the target can
#: leave the battle list a moment before its corpse lies there) ...
CORPSE_LAND_SECONDS = 0.4
#: ... walked to with no fight on when up to this many tiles away ...
CORPSE_WALK_TILES = 6
#: ... left when not reached in this many steps more than its distance ...
CORPSE_EXTRA_STEPS = 4
#: ... or once it is this old (a corpse with loot lies for minutes).
CORPSE_KEEP_SECONDS = 90.0
#: Corpses farther than this from the player are left (the route walked on).
FARTHEST_CORPSE = 8
#: The next walk step toward a corpse goes once the position changed, or after
#: this long (a step takes about 0.3 s).
CORPSE_STEP_SECONDS = 0.6
#: A screenshot of each loot press, the ring circled.
# ponytail: a diagnosis aid (owner 2026-11-04: "it didnt loot"); delete it
# once ring looting is trusted.
LOOT_SHOTS_DIR = Path("logs") / "loot_rings"
#: Only the newest shots stay.
KEEP_LOOT_SHOTS = 40

log = logging.getLogger(__name__)


@dataclass
class Corpse:
    """A kill tile not looted yet."""

    tile: tuple[int, int, int]
    died_at: float
    #: Steps walked toward it, and the steps it may take.
    steps: int = 0
    budget: int = 0


def _tiles_apart(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    """Chebyshev distance on one floor; a large number across floors."""
    if a[2] != b[2]:
        return 99
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


@dataclass(frozen=True)
class LootingConfig:
    loot_hotkey: str = "alt+q"
    wait_ms: int = 400
    min_hp_to_loot: float = 70.0
    # doc: docs/prs/drop-items.md#drop-items
    #: Every 20-60 s, drop the picked items (``DROP_ITEMS_DIR``) out of the backpacks.
    drop_items: bool = False


class Looting:
    """Press the loot hotkey for the ringed corpses around the player, then wait."""

    def __init__(
        self,
        input: InputBackend,
        config: LootingConfig | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        frames: Callable[[], np.ndarray] | None = None,
        game_region: tuple[int, int, int, int] | None = None,
        walkable: Callable[[int, int, int], bool] | None = None,
    ) -> None:
        self._input = input
        #: The walk map, for the path to a far corpse (None: straight steps).
        self._walkable = walkable
        #: The selected target's map tile last tick, and the kill tiles not looted yet.
        self._target_tile: tuple[int, int, int] | None = None
        self._corpses: list[Corpse] = []
        #: The corpse walked to, and where the player stood at the last step.
        self._walk_corpse: Corpse | None = None
        self._stepped_from: Position | None = None
        #: The player's map tile at this tick's ring check.
        self._here: tuple[int, int, int] = (0, 0, 0)
        self._config = config or LootingConfig()
        self._clock = clock
        self._frames = frames
        self._game_region = game_region
        # A tile past the farthest ring looted or walked to: one seen mid-step.
        self._rings = (
            RingWatch(game_region, RING_WALK_TILES + 1) if game_region is not None else None
        )
        #: The ring around the player seen this tick, not looted yet.
        self._ring: Ring | None = None
        #: A ring by the player was seen lately and is not confirmed yet.
        self._checking = False
        #: The selected target's last HP, and until when a kill waits for its ring.
        self._target_hp: float | None = None
        #: A creature stood next to the player while the target was selected; a kill
        #: then presses the loot hotkey at once, no ring needed (owner 2026-11-21).
        self._target_near = False
        self._kill_press = False
        #: When a kill's second loot press goes: the first can come before the corpse.
        self._second_press_at: float | None = None
        self._kill_presses = 0
        self._kill_wait_until = float("-inf")
        #: The nearest ring 2+ tiles away seen this tick: walked to when no fight is on.
        self._far_ring: Ring | None = None
        #: Where and when rings were seen lately.
        self._ring_sightings: list[tuple[tuple[int, int], float]] = []
        #: When the hotkey was last pressed, and how often for these rings.
        self._pressed_at: float | None = None
        #: ``wait_ms`` with a random spread, picked at each press.
        self._wait_seconds = 0.0
        # doc: docs/prs/human-timing.md#reaction
        #: ``RING_CONFIRM_SECONDS`` up to half longer, picked again at each press.
        self._ring_confirm_seconds = random_reaction(RING_CONFIRM_SECONDS)
        self._presses = 0
        #: Rings around this position were pressed for and stayed: left alone here.
        self._given_up_at: Position | None = None
        self._next_step_at = float("-inf")
        #: Steps toward a far ring since the last press, and the steps it may take.
        self._steps = 0
        self._step_budget = 0
        #: The last far ring seen, when, and where the character stood.
        self._last_far: tuple[Ring, float, Position] | None = None

    def _hp_too_low(self, snap: WorldState) -> bool:
        return 0 < snap.hp_percent < self._config.min_hp_to_loot

    def ring_due(self, reach: range, snap: WorldState) -> bool:
        """True when the hotkey should be pressed for a ring *reach* tiles away.

        *reach* is the tiles looted by the hotkey, ``range(0, 2)``. A ring
        one tile farther is kept for :meth:`step` to walk to.
        """
        self._ring = self._far_ring = None
        self._checking = False
        now = self._clock()
        if self._second_press_at is not None and now >= self._second_press_at:
            self._second_press_at = None
            self._kill_press = True  # pressed below like the first
            self._pressed_at = None
        if self._kill_press and self._pressed_at is None:
            # A kill next to the player: Quick Loot takes every corpse around, no ring needed.
            if self._frames is not None and snap.client_focused and snap.screen_ok:
                assert self._game_region is not None
                self._ring = Ring(slot_ring(self._game_region, PLAYER_SLOT).point, 0)
                return not self._hp_too_low(snap)
        if self._frames is None or self._rings is None:
            return False
        if not (snap.client_focused and snap.screen_ok):
            return False  # no input to an unfocused client
        if self._given_up_at is not None and snap.position != self._given_up_at:
            self._given_up_at = None  # moved: the rings here are new ones
        seen = self._rings.rings(self._frames(), now)
        self._ring_sightings = [
            (point, t) for point, t in self._ring_sightings if now - t <= RING_FORGET_SECONDS
        ] + [(ring.point, now) for ring in seen]
        assert self._game_region is not None
        creatures = {slot_ring(self._game_region, slot).point for slot in snap.creature_slots}
        rings = [
            ring for ring in seen if ring.point not in creatures and self._confirmed(ring, now)
        ]
        holding = self._holding(now, snap.position)
        self._here = self._player_tile(snap)
        if not holding and self._corpse_due(snap, now):
            # A kill tile in reach: Quick Loot takes it, ringed or not.
            self._ring = Ring(slot_ring(self._game_region, PLAYER_SLOT).point, 0)
            return not self._hp_too_low(snap)
        if holding or self._given_up_at is not None:
            return False
        # A ring by the player still being confirmed: no new target walks off from it.
        player = slot_ring(self._game_region, PLAYER_SLOT).point
        self._checking = any(
            self._near(point, player)
            and point not in creatures
            and now - t < RING_LOOTED_SECONDS  # a flash held the walk 1 s (2027-01-02)
            for point, t in self._ring_sightings
        )
        walk = range(reach.stop, RING_WALK_TILES + 1)
        self._far_ring = next((r for r in rings if r.tiles_away in walk), None)  # the nearest
        if self._far_ring is not None:
            self._last_far = (self._far_ring, now, snap.position)
        elif self._last_far is not None:
            # A ring's dots hide up to 0.6 s of each turn: keep it that long while the
            # character stands, or the route walked off from it (2026-11-28).
            ring, seen_at, at = self._last_far
            if now - seen_at < RING_GONE_SECONDS and snap.position == at:
                self._far_ring = ring
            else:
                self._last_far = None
        if self._far_ring is None:
            self._steps = 0
        elif self._steps == 0:
            self._step_budget = self._far_ring.tiles_away - 1 + RING_EXTRA_STEPS
        self._ring = next((r for r in rings if r.tiles_away in reach), None)  # the nearest
        return self._ring is not None and not self._hp_too_low(snap)

    def _near(self, a: tuple[int, int], b: tuple[int, int]) -> bool:
        """Up to a tile apart (the view scrolls as one walks)."""
        assert self._game_region is not None
        tile = self._game_region[2] / 15  # the grid is 15 tiles wide
        return abs(a[0] - b[0]) <= tile and abs(a[1] - b[1]) <= tile

    def _confirmed(self, ring: Ring, now: float) -> bool:
        """Seen enough looks for long enough, up to a tile off."""
        times = [t for point, t in self._ring_sightings if self._near(point, ring.point)]
        return len(times) >= RING_CONFIRM_LOOKS and now - times[0] >= self._ring_confirm_seconds

    def _rings_around_gone(self, now: float) -> bool:
        """No ring seen on the player's tile or the 8 around it for ``RING_LOOTED_SECONDS``."""
        assert self._game_region is not None
        player = slot_ring(self._game_region, PLAYER_SLOT).point
        return not any(
            self._near(point, player) and now - t < RING_LOOTED_SECONDS
            for point, t in self._ring_sightings
        )

    def _holding(self, now: float, position: Position) -> bool:
        """True while a press's loot lands and its rings go; ends the hold when they do or stay."""
        if self._pressed_at is None:
            return False
        if now < self._pressed_at + self._wait_seconds:
            return True
        if self._rings_around_gone(now):
            log.info("looting: rings around the player gone")
            self._pressed_at, self._presses = None, 0
            if not self._corpses:
                # Looted: the kill's ring wait has nothing left to wait for
                # (owner 2026-12-04: it held the next attack 0.2 s more).
                self._kill_wait_until = now
            # The looted rings' sightings: kept, they held the next attack up to
            # RING_FORGET_SECONDS more as a ring "being confirmed" (2026-11-29).
            assert self._game_region is not None
            player = slot_ring(self._game_region, PLAYER_SLOT).point
            self._ring_sightings = [
                (point, t) for point, t in self._ring_sightings if not self._near(point, player)
            ]
            return False
        if now - self._pressed_at < RING_GONE_TIMEOUT:
            return True
        self._pressed_at = None  # still there: press again, or give up below
        if self._presses >= RING_PRESSES:
            log.warning("looting: rings still there after %d presses, left here", self._presses)
            self._given_up_at, self._presses = position, 0
        else:
            log.warning("looting: rings still there, pressing again")
        return False

    def press_ring(self) -> None:
        """Press the loot hotkey for the seen ring.

        Raises:
            RuntimeError: When no ring is due.
        """
        if self._ring is None:
            raise RuntimeError("press_ring needs a seen ring")
        log.info(
            "looting: ring at %s, %d tiles away: press %s", *self._ring, self._config.loot_hotkey
        )
        dropped = getattr(self._input, "dropped", 0)
        self._input.press_combo(self._config.loot_hotkey)
        if getattr(self._input, "dropped", 0) != dropped:
            # The wire rate limit kept it (right after attack or heal keys): the ring
            # stays due and the press goes again next tick, not "looted".
            log.info("looting: the press was held back by the rate limit, again next tick")
            return
        if self._kill_press:
            self._kill_presses += 1
            if self._kill_presses < KILL_PRESSES:
                self._second_press_at = self._clock() + random_delay(SECOND_PRESS_SECONDS)
            else:
                self._kill_presses = 0
        # Once: the second press scheduled another one each time (Alt+Q every 0.6 s
        # for 1.5 min, no attack, 2026-11-21).
        self._kill_press = False
        now = self._clock()
        looted = [
            c
            for c in self._corpses
            if _tiles_apart(c.tile, self._here) <= 1 and now - c.died_at >= CORPSE_LAND_SECONDS
        ]
        for corpse in looted:
            log.info("looting: corpse at %s,%s,%s pressed for", *corpse.tile)
            self._corpses.remove(corpse)
        self._save_shot(self._ring.point)
        self._pressed_at, self._presses, self._steps = self._clock(), self._presses + 1, 0
        # doc: docs/prs/random-delays.md#spread
        self._wait_seconds = random_delay(self._config.wait_ms / 1000)
        self._ring_confirm_seconds = random_reaction(RING_CONFIRM_SECONDS)
        self._ring = None

    def _save_shot(self, point: tuple[int, int]) -> None:
        """Save this tick's frame with *point* circled in yellow to ``LOOT_SHOTS_DIR``."""
        assert self._frames is not None
        picture = cv2.cvtColor(np.ascontiguousarray(self._frames()), cv2.COLOR_RGB2BGR)
        cv2.circle(picture, point, 40, (0, 255, 255), 2)
        LOOT_SHOTS_DIR.mkdir(parents=True, exist_ok=True)
        now = time.time()
        stamp = time.strftime("%H%M%S", time.localtime(now)) + f"{now % 1:.3f}"[1:]
        path = LOOT_SHOTS_DIR / f"{stamp}_ring.png"
        if not cv2.imwrite(str(path), picture):
            raise OSError(f"could not save the loot screenshot {path}")
        log.info("looting: screenshot: %s", path)
        prune_pictures(LOOT_SHOTS_DIR, KEEP_LOOT_SHOTS)

    def should_loot(self, snap: WorldState) -> bool:
        """True while a ring waits for HP, a press's loot lands, or a far ring waits."""
        return (
            self.loot_first(snap)
            or self._ring is not None
            or self._far_ring is not None
            or self._far_corpse(snap) is not None
        )

    def loot_first(self, snap: WorldState) -> bool:
        """True while a press's rings go and HP allows it: before the next attack.

        (bot.log 2026-11-04: the fight walked off right after the loot, and
        nothing was looted.)
        """
        now = self._clock()
        if snap.selected_target is not None:
            self._target_hp = snap.selected_target.hp_percent
            pc, pr = PLAYER_SLOT
            self._target_near = any(
                max(abs(c - pc), abs(r - pr)) <= 1 for c, r in snap.creature_slots
            )
            self._keep_target_tile(snap)
        elif self._target_hp is not None:
            if self._target_hp <= KILL_HP:
                self._kill_wait_until = now + random_delay(KILL_RING_WAIT)
                self._kill_press = self._target_near
                self._kill_presses = 0
                if self._target_tile is not None:
                    self._corpses.append(Corpse(self._target_tile, now))
                    log.info(
                        "looting: kill at %s,%s,%s, %d tiles away",
                        *self._target_tile,
                        _tiles_apart(self._target_tile, self._player_tile(snap)),
                    )
                    # The corpse is pressed for once it lies (CORPSE_LAND_SECONDS):
                    # one press per kill, not one at the kill and one for the
                    # corpse (owner 2026-12-04: 0.8 s of loot per kill mid-fight).
                    self._kill_press = False
            self._target_hp, self._target_near, self._target_tile = None, False, None
        holding = self._holding(now, snap.position)  # first: a finished loot ends the kill wait
        busy = (
            holding
            or self._ring is not None
            or self._kill_press
            or self._second_press_at is not None
            or self._checking
            or now < self._kill_wait_until
        )
        return busy and not self._hp_too_low(snap) and not self._target_runs(snap)

    def _target_runs(self, snap: WorldState) -> bool:
        """The next target is nearly dead and out of reach: follow it, loot after.

        Owner 2026-12-29: it got 3-4 tiles away while the bot stood at the last
        corpse. The corpse's tile is kept and walked back to after the fight; a
        kill with no known tile is still looted first.
        """
        selected, slot = snap.selected_target, snap.target_square_slot
        if selected is None or slot is None or selected.hp_percent > RUNNING_HP:
            return False
        if self._kill_press or self._second_press_at is not None:
            return False
        return max(abs(slot[0] - PLAYER_SLOT[0]), abs(slot[1] - PLAYER_SLOT[1])) >= 2

    @staticmethod
    def _player_tile(snap: WorldState) -> tuple[int, int, int]:
        return (snap.position.x, snap.position.y, snap.position.z)

    def _keep_target_tile(self, snap: WorldState) -> None:
        """The selected target's map tile: the player's position plus its slot's offset.

        Not while the view slides (mid-step the slots and the position can be a
        tile apart) or the position is lost: the last good tile stays.
        """
        if snap.game_view_sliding or snap.position.x == 0 or snap.position_status == "lost":
            return
        slot = target_slot(snap)
        if slot is None:
            return
        (c, r), (pc, pr) = slot, PLAYER_SLOT
        self._target_tile = (snap.position.x + c - pc, snap.position.y + r - pr, snap.position.z)

    def _corpse_due(self, snap: WorldState, now: float) -> bool:
        """Forget old corpses; True when one lies in the hotkey's reach."""
        here = self._player_tile(snap)
        kept = []
        for corpse in self._corpses:
            if now - corpse.died_at > CORPSE_KEEP_SECONDS:
                log.warning("looting: corpse at %s,%s,%s left, too old", *corpse.tile)
            elif snap.position.x != 0 and _tiles_apart(corpse.tile, here) > FARTHEST_CORPSE:
                log.warning("looting: corpse at %s,%s,%s left, walked away", *corpse.tile)
            else:
                kept.append(corpse)
        self._corpses = kept
        if snap.position.x == 0:
            return False
        return any(
            _tiles_apart(c.tile, here) <= 1 and now - c.died_at >= CORPSE_LAND_SECONDS
            for c in self._corpses
        )

    def _far_corpse(self, snap: WorldState) -> Corpse | None:
        """The nearest corpse 2 to ``CORPSE_WALK_TILES`` tiles away."""
        if snap.position.x == 0 or snap.position_status == "lost":
            return None
        here = self._player_tile(snap)
        far = [c for c in self._corpses if 2 <= _tiles_apart(c.tile, here) <= CORPSE_WALK_TILES]
        return min(far, key=lambda c: _tiles_apart(c.tile, here), default=None)

    def _walk_to_corpse(self, snap: WorldState, now: float) -> bool:
        """One step toward the nearest far corpse; False when there is none."""
        corpse = self._far_corpse(snap)
        if corpse is None:
            self._walk_corpse = None
            return False
        here = self._player_tile(snap)
        if corpse is not self._walk_corpse:
            self._walk_corpse = corpse
            corpse.budget = corpse.steps + _tiles_apart(corpse.tile, here) + CORPSE_EXTRA_STEPS
            if self._walkable is not None:
                # Behind a fence: the path goes the long way round, or there is none
                # (2026-11-29: walked from 4 to 6 tiles away from one, then left it).
                way = next_step(here, corpse.tile, self._walkable)
                if way is None or len(way[2]) > corpse.budget - corpse.steps:
                    log.warning("looting: corpse at %s,%s,%s has no short way, left", *corpse.tile)
                    self._corpses.remove(corpse)
                    self._walk_corpse = None
                    return False
        if corpse.steps >= corpse.budget:
            log.warning("looting: corpse at %s,%s,%s not reached, left", *corpse.tile)
            self._corpses.remove(corpse)
            self._walk_corpse = None
            return True
        moved = self._stepped_from is not None and snap.position != self._stepped_from
        if not moved and now < self._next_step_at:
            return True  # the last step is still under way
        path = next_step(here, corpse.tile, self._walkable) if self._walkable else None
        if path is not None:
            key = WALK_KEYS[path[0]]  # a diagonal only where the map's path takes one
        else:  # no walk map: straight along the longer way
            dx, dy = corpse.tile[0] - here[0], corpse.tile[1] - here[1]
            sx, sy = (dx > 0) - (dx < 0), (dy > 0) - (dy < 0)
            key = WALK_KEYS[(sx, 0) if abs(dx) >= abs(dy) else (0, sy)]
        log.info(
            "looting: corpse at %s,%s,%s %d tiles away: step %s",
            *corpse.tile,
            _tiles_apart(corpse.tile, here),
            key,
        )
        self._input.press_combo(key)
        corpse.steps += 1
        self._stepped_from = snap.position
        self._next_step_at = now + random_delay(CORPSE_STEP_SECONDS)
        return True

    def step(self, snap: WorldState) -> bool:
        """Stand still while the loot lands, else step toward the nearest far ring."""
        if not (snap.client_focused and snap.screen_ok):
            return False
        now = self._clock()
        if (
            self._ring is None
            and not self._holding(now, snap.position)
            and self._walk_to_corpse(snap, now)
        ):
            return True
        if self._ring is None and not self._holding(now, snap.position) and self._far_ring:
            if self._steps >= self._step_budget:
                log.warning("looting: ring at %s not reached, left here", self._far_ring.point)
                self._given_up_at, self._far_ring, self._steps = snap.position, None, 0
                return False
            if now >= self._next_step_at:
                assert self._game_region is not None
                (rx, ry), (px, py) = (
                    self._far_ring.point,
                    slot_ring(self._game_region, PLAYER_SLOT).point,
                )
                # Straight along the longer way: a diagonal walks about 3 times
                # slower (owner 2026-11-28: so many diagonal moves).
                sx, sy = (rx > px) - (rx < px), (ry > py) - (ry < py)
                key = WALK_KEYS[(sx, 0) if abs(rx - px) >= abs(ry - py) else (0, sy)]
                log.info(
                    "looting: ring at %s %d tiles away: step %s",
                    self._far_ring.point,
                    self._far_ring.tiles_away,
                    key,
                )
                self._input.press_combo(key)
                self._next_step_at = now + random_delay(RING_STEP_SECONDS)
                self._steps += 1
            return True
        return self.should_loot(snap)  # stand still: the loot lands, or HP comes back
