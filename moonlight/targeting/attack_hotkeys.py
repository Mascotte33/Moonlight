"""Attack hotkeys: the area rules, then the current target row's hotkey.

Area rules are checked top to bottom; the first that can fire wins. A rule
fires when its ``area`` shape covers at least ``minimum_monsters`` creature
slots and MP is at least ``minimum_mana``:

- ``around me``: the shape is centred on the player.
- ``wave``: the shape is drawn facing up; of the 4 turns the one hitting most
  wins, and the loop presses Ctrl+arrow to face it before the key.
- ``on a tile``: the shape is centred on every screen slot that is not a wall;
  most hits wins, then the slot nearest the player. The loop moves the mouse
  there before the key (client: Use at mouse cursor).
# doc: docs/prs/attack-types.md#area-kinds

Else the target row's ``hotkey`` fires, with its own mana minimum.

Every key shares one ``attack_cooldown_ms``; a new target starts it fresh, so
its first spell goes out as soon as the game takes one (``new_target``). A rule or row may also set
its own ``cooldown_ms`` (spells differ): longer than the shared one, that key waits
it out, new target or not, and the next rule that can fire goes instead. Mana is in points
(``mp_points``); unknown MP (0) is below any mana minimum.

Hurt, healing comes first: at ``NO_ATTACK_HP`` percent or less no key goes unless
``SURROUNDED`` creatures stand next to the player (left alive they kill). Below
``HURT_HP`` an attack must leave the heal spell's mana (``heal_mana``).

The loop calls this only while the selection matches targeting's choice and
never while a lure pulls; focus gating and the rate limit are its job too.
"""

# doc: docs/prs/targeting.md#area-rules

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from moonlight.core.random_delay import random_delay
from moonlight.core.state import WorldState
from moonlight.hardware.input import InputBackend
from moonlight.perception.creatures import PLAYER_SLOT
from moonlight.targeting.targeting import (
    AreaRule,
    MonsterRow,
    TargetingConfig,
    Walkable,
    screen_slots,
    target_slot,
    wall_slots,
)

__all__ = ["WAVE_TURN_KEYS", "AttackHotkeys", "AttackPress", "PremiumAttack", "count_hits"]

logger = logging.getLogger("moonlight.targeting.attack_hotkeys")

Slot = tuple[int, int]

#: HP percent at or below which no attack key goes (2026-12-30: exori went at 19 %
#: and took the mana of the next heal; the character died).
NO_ATTACK_HP = 50.0
#: Creatures next to the player from which it attacks at any HP: 8 to 10 of them did more
#: damage than the heals, with 3 killed in the last 40 s (2026-12-30, twice).
SURROUNDED = 3
#: HP percent below which an attack leaves the heal spell's mana.
HURT_HP = 90.0

#: Seconds the game refuses any attack spell after one, with a little for the way there.
GROUP_SECONDS = 2.05
#: Mana points of "exeta res" (tibia.com spell library, 2026-12-30).
CHALLENGE_MANA = 40
#: Seconds between two of them: it holds a monster for at least 6 s (players' reports).
CHALLENGE_SECONDS = 5.0

#: Ctrl+arrow to face up, then each quarter turn clockwise.
WAVE_TURN_KEYS = ("ctrl+up", "ctrl+right", "ctrl+down", "ctrl+left")


def _turn_clockwise(area: tuple[Slot, ...], quarter_turns: int) -> tuple[Slot, ...]:
    """*area* (drawn facing up) turned clockwise; screen y grows downward."""
    for _ in range(quarter_turns):
        area = tuple((-dy, dx) for dx, dy in area)
    return area


@dataclass(frozen=True)
class AttackPress:
    """One attack: the key, plus a slot to aim the mouse at or a key to turn first."""

    hotkey: str
    aim_slot: Slot | None = None
    turn_key: str = ""


def count_hits(area: tuple[Slot, ...], center: Slot, creature_slots: tuple[Slot, ...]) -> int:
    """Creature slots the *area* offsets cover when centred on *center*."""
    covered = {(center[0] + dx, center[1] + dy) for dx, dy in area}
    return sum(1 for slot in creature_slots if slot in covered)


def _distance(a: Slot, b: Slot) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


#: Seconds between looks at who is playing (the window's title).
_WHO_EVERY = 5.0


class PremiumAttack:
    """The attack key of the premium characters, whichever profile runs.

    A free account cannot cast every spell, and all characters share one action
    bar: the "around me" rules keep the free key, and a character named in
    *characters* presses *hotkey* instead, from *mana* points on.
    """

    def __init__(
        self,
        playing: Callable[[], str | None] | None,
        characters: str = "",
        hotkey: str = "",
        mana: int = 0,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._playing = playing
        self._names = frozenset(n.strip().lower() for n in characters.split(",") if n.strip())
        self.hotkey = hotkey
        self._mana = mana
        self._clock = clock
        self._look_at = float("-inf")
        self._name: str | None = None
        self._on = False

    def rule(self, rule: AreaRule) -> AreaRule:
        """*rule* as the character playing now uses it."""
        if rule.kind != "around me" or not self._premium():
            return rule
        return replace(rule, hotkey=self.hotkey, minimum_mana=self._mana)

    def _premium(self) -> bool:
        if self._playing is None or not self.hotkey or not self._names:
            return False
        now = self._clock()
        if now >= self._look_at:
            self._look_at = now + _WHO_EVERY
            name = self._playing()
            if name != self._name:
                self._name = name
                self._on = name is not None and name.lower() in self._names
                if self._on:
                    logger.info("attack: %s is premium, area attacks on %s", name, self.hotkey)
        return self._on


class AttackHotkeys:
    """Picks the attack key for one tick and keeps the shared cooldown."""

    def __init__(
        self,
        config: TargetingConfig,
        walkable: Walkable | None = None,
        premium: PremiumAttack | None = None,
        heal_mana: int = 0,
    ) -> None:
        config.validate()
        self.config = config
        #: The walk map: "on a tile" attacks never aim at a wall. None: no walls known.
        self._walkable = walkable
        self._premium = premium or PremiumAttack(None)
        #: Mana points the heal spell needs; 0: none.
        self._heal_mana = heal_mana
        #: When the shared cooldown (randomly longer, picked at each press) ends.
        self._ready_at = float("-inf")
        self._sent_at = float("-inf")
        #: When each hotkey's own cooldown ends (``cooldown_ms``).
        self._key_ready: dict[str, float] = {}
        #: When "exeta res" may go again: a support spell, not on the attack cooldown.
        self._challenge_at = float("-inf")

    def _area_press(self, rule: AreaRule, state: WorldState) -> AttackPress | None:
        """*rule*'s press when its best placement hits enough creatures, else None."""
        creatures = state.creature_slots
        if rule.kind == "around me":
            if count_hits(rule.area, PLAYER_SLOT, creatures) >= rule.minimum_monsters:
                return AttackPress(rule.hotkey)
            return None
        if rule.kind == "wave":
            hits, turn_key = max(
                (count_hits(_turn_clockwise(rule.area, turns), PLAYER_SLOT, creatures), key)
                for turns, key in enumerate(WAVE_TURN_KEYS)
            )
            if hits >= rule.minimum_monsters:
                return AttackPress(rule.hotkey, turn_key=turn_key)
            return None
        walls = wall_slots(state, self._walkable)
        hits, _, slot = max(
            (
                (count_hits(rule.area, s, creatures), -_distance(s, PLAYER_SLOT), s)
                for s in screen_slots()
                if s not in walls
            ),
            default=(0, 0, PLAYER_SLOT),  # all walls: an unmapped area
        )
        if hits >= rule.minimum_monsters:
            return AttackPress(rule.hotkey, aim_slot=slot)
        return None

    def decide(self, state: WorldState, row: MonsterRow, now: float) -> AttackPress | None:
        """The attack to press now for target *row*, or ``None``."""
        if now < self._ready_at:
            return None
        hp = state.hp_percent
        next_to_me = sum(_distance(PLAYER_SLOT, slot) == 1 for slot in state.creature_slots)
        if 0.0 < hp <= NO_ATTACK_HP and next_to_me < SURROUNDED:
            return None
        mana = state.mp_points - (self._heal_mana if 0.0 < hp < HURT_HP else 0)
        for own in self.config.area_rules:
            rule = self._premium.rule(own)
            if rule.enabled and mana >= rule.minimum_mana and self._key_free(rule.hotkey, now):
                press = self._area_press(rule, state)
                if press is not None:
                    return press
        if not row.hotkey or mana < row.minimum_mana or not self._key_free(row.hotkey, now):
            return None
        at = target_slot(state) if row.movement == "follow" else None
        if at is not None and _distance(PLAYER_SLOT, at) > 1:
            return None  # still walking up to it: a melee spell would be wasted
        return AttackPress(row.hotkey)

    def challenge_due(self, state: WorldState, now: float) -> bool:
        """A monster ticked for it stands next to the player, hurt enough to run soon.

        Not only the target: an area spell hurts the others too. The heal
        spell's mana is always left. The battle list has the name, the screen
        the tile: they are matched by HP.
        """
        c = self.config
        if not c.challenge_hotkey or now < self._challenge_at:
            return False
        if state.mp_points < CHALLENGE_MANA + self._heal_mana:
            return False
        hurt = [
            m.hp_percent
            for m in state.monsters
            if 0 < m.hp_percent <= c.challenge_below_hp_percent and c.challenges(m.name)
        ]
        return any(
            _distance(PLAYER_SLOT, slot) == 1 and abs(bar - hp) <= 5
            for slot, bar in zip(state.creature_slots, state.creature_hp_percents, strict=False)
            for hp in hurt
        )

    def send_challenge(self, backend: InputBackend, now: float) -> None:
        """Press the challenge key; the attack cooldown is left alone."""
        dropped = getattr(backend, "dropped", 0)
        backend.press_combo(self.config.challenge_hotkey)
        if getattr(backend, "dropped", 0) != dropped:
            return  # held back by the rate limit: again next tick
        self._challenge_at = now + random_delay(CHALLENGE_SECONDS, only_longer=True)
        logger.info("challenge: %s", self.config.challenge_hotkey)

    def _key_free(self, hotkey: str, now: float) -> bool:
        return now >= self._key_ready.get(hotkey.lower(), float("-inf"))

    def _own_cooldown_ms(self, hotkey: str) -> int:
        """The longest ``cooldown_ms`` set for *hotkey* on a rule or a row."""
        c, key = self.config, hotkey.lower()
        rules = [
            r.cooldown_ms for r in map(self._premium.rule, c.area_rules) if r.hotkey.lower() == key
        ]
        rows = [r.cooldown_ms for r in (c.default_monster, *c.monsters) if r.hotkey.lower() == key]
        return max([*rules, *rows], default=0)

    # doc: docs/prs/first-spell.md#fresh-cooldown
    def new_target(self) -> None:
        """A new target: its first spell waits only as long as the game makes it.

        The cooldown carried over from a quick kill made the next monster wait
        up to 2 s for its first spell (bot.log 2026-10-31: 1.1 s twice in 5 s).
        Sooner than ``GROUP_SECONDS`` the game refuses it, and the key then waited
        out its own 6 s for nothing (F6, 2 of 6 presses, 2026-12-30).
        """
        self._ready_at = min(self._ready_at, self._sent_at + GROUP_SECONDS)

    def send(self, hotkey: str, backend: InputBackend, now: float) -> None:
        """Press *hotkey* and start the shared cooldown."""
        dropped = getattr(backend, "dropped", 0)
        backend.press_combo(hotkey)
        if getattr(backend, "dropped", 0) != dropped:
            # The wire rate limit held it back: no cooldown for a spell never cast,
            # it goes again next tick (a 6 s spell sat idle after a dropped press).
            logger.info("attack hotkey: %s held back by the rate limit, again next tick", hotkey)
            return
        # doc: docs/prs/random-delays.md#spread
        cooldown_ms = random_delay(self.config.attack_cooldown_ms, only_longer=True)
        self._ready_at, self._sent_at = now + cooldown_ms / 1000, now
        own = self._own_cooldown_ms(hotkey)
        # Not longer than the shared one: that covers it. Two random waits side by side
        # sent the single-target key while the area key was late (owner 2026-12-31).
        if own > self.config.attack_cooldown_ms:
            self._key_ready[hotkey.lower()] = now + random_delay(own, only_longer=True) / 1000
        logger.info("attack hotkey: %s", hotkey)
