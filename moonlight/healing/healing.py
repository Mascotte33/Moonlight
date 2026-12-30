"""Healing rules and cures: which action-bar hotkeys to press this tick.

# doc: docs/prs/healing.md#healing-rules

:class:`HealingDecision` checks the owner's ordered :class:`HealingRule` list
and the :class:`CureRule` per condition, and returns a
:class:`HealingAction` for every one due now. Each rule and cure has its
own cooldown (its hotkey's), so a rule that is cooling down never blocks another.
Potions share one cooldown, as in the client: none is pressed within it of another,
and while a health potion is due it goes first (:meth:`HealingDecision._health_first`).
It never names a spell or a potion, only hotkeys.

``hp_percent`` / ``mp_percent`` of 0.0 mean "unknown": an unknown bar never
triggers a rule, and an unknown MP reading passes the mana floor. The
focus and rate gates are the loop's job. The clock is injectable, so the
module is unit-testable without hardware.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from moonlight.core.random_delay import heal_reaction, random_delay
from moonlight.core.state import WorldState
from moonlight.hardware.input import InputBackend

__all__ = [
    "CONDITIONS",
    "CureRule",
    "HealingAction",
    "HealingConfig",
    "HealingDecision",
    "HealingRule",
]

logger = logging.getLogger("moonlight.healing.healing")

# doc: docs/prs/healing.md#cures
#: Curable conditions (``WorldState.active_status_icons`` names), cure priority order.
CONDITIONS = ("poison", "burn", "electrify", "bleeding", "paralyse")

_SLOTS = ("spell", "potion")

# doc: docs/prs/potion-count.md#usage
#: Potion keys pressed since the bot started, by what they heal (an HP rule
#: presses a health potion, an MP rule a mana potion). The refill check counts
#: down from its last read with them. A press on cooldown or with no potion left
#: counts too: the estimate only runs low (an early refill), never high.
_POTIONS_PRESSED = {"health": 0, "mana": 0}


def potions_pressed() -> dict[str, int]:
    """Health and mana potion keys pressed so far (see ``_POTIONS_PRESSED``)."""
    return dict(_POTIONS_PRESSED)


@dataclass(frozen=True)
class HealingRule:
    """One healing rule: press *hotkey* when HP or MP is at or below its trigger.

    A trigger of 0 is unused.
    """

    kind: str
    """``"spell"`` or ``"potion"``: the slot (and cooldown) the key uses."""
    hotkey: str
    hp_below_percent: float = 0.0
    mp_below_percent: float = 0.0
    #: Mana points the rule needs (a spell's cost); 0 = none. Below it the rule is
    #: skipped and the next one can heal (no pressing a spell with no mana).
    minimum_mana: int = 0


@dataclass(frozen=True)
class CureRule:
    """Press *hotkey* (spell slot) while *condition*'s status icon shows."""

    condition: str
    enabled: bool = False
    hotkey: str = ""


#: Health potions in a row while HP is low before a mana potion may go in between.
_HEALTH_POTIONS_FIRST = 2

_DEFAULT_RULES = (
    HealingRule("spell", "F2", hp_below_percent=50.0),
    HealingRule("spell", "F1", hp_below_percent=85.0),
    HealingRule("potion", "F3", hp_below_percent=40.0),
    HealingRule("potion", "F4", mp_below_percent=30.0),
)
_DEFAULT_CURES = tuple(
    CureRule(condition, False, f"shift+F{number}")
    for number, condition in enumerate(CONDITIONS, start=1)
)


def check_hotkey(hotkey: str, where: str) -> None:
    if not hotkey or any(ch.isspace() for ch in hotkey):
        raise ValueError(f"{where}: hotkey must be a combo without spaces, got {hotkey!r}")


@dataclass(frozen=True)
class HealingConfig:
    """Healing rules (checked top to bottom), cures and the cooldown of each kind's keys."""

    rules: tuple[HealingRule, ...] = _DEFAULT_RULES
    cures: tuple[CureRule, ...] = _DEFAULT_CURES
    spell_cooldown_ms: int = 1000
    potion_cooldown_ms: int = 1000

    def validate(self) -> HealingConfig:
        """Check every rule, cure and cooldown; return self.

        Raises:
            ValueError: On the first invalid rule, cure or cooldown.
        """
        for number, rule in enumerate(self.rules, start=1):
            where = f"healing rule {number}"
            if rule.kind not in _SLOTS:
                raise ValueError(f"{where}: kind must be 'spell' or 'potion', got {rule.kind!r}")
            check_hotkey(rule.hotkey, where)
            if isinstance(rule.minimum_mana, bool) or rule.minimum_mana < 0:
                raise ValueError(f"{where}: minimum_mana must be 0 or more mana points")
            for name in ("hp_below_percent", "mp_below_percent"):
                percent = getattr(rule, name)
                if not 0.0 <= percent <= 100.0:
                    raise ValueError(f"{where}: {name} must be 0..100, got {percent}")
            if rule.hp_below_percent == 0.0 and rule.mp_below_percent == 0.0:
                raise ValueError(f"{where}: needs hp_below_percent or mp_below_percent")
        seen: set[str] = set()
        for cure in self.cures:
            if cure.condition not in CONDITIONS:
                raise ValueError(f"cure: unknown condition {cure.condition!r}")
            if cure.condition in seen:
                raise ValueError(f"cure: condition {cure.condition!r} is listed twice")
            seen.add(cure.condition)
            check_hotkey(cure.hotkey, f"cure {cure.condition}")
        if self.spell_cooldown_ms <= 0 or self.potion_cooldown_ms <= 0:
            raise ValueError("spell_cooldown_ms and potion_cooldown_ms must be > 0")
        return self


@dataclass(frozen=True)
class HealingAction:
    """One key to press: its slot (``"spell"`` / ``"potion"``), hotkey and why."""

    slot: str
    hotkey: str
    reason: str


def _rule_reason(rule: HealingRule, hp: float, mp: float) -> str | None:
    """Why *rule* is due at *hp* / *mp*, or None when it is not."""
    if 0.0 < hp <= rule.hp_below_percent:
        return f"hp {hp:.0f}% <= {rule.hp_below_percent:.0f}%"
    if 0.0 < mp <= rule.mp_below_percent:
        return f"mp {mp:.0f}% <= {rule.mp_below_percent:.0f}%"
    return None


def _potion_kind(reason: str) -> str:
    """What a potion pressed for *reason* (:func:`_rule_reason`) heals."""
    return "mana" if reason.startswith("mp") else "health"


class HealingDecision:
    """Decides the heal keys for a tick and tracks each hotkey's cooldown.

    Typical usage (the loop)::

        for action in healer.decide(state.snapshot()):
            healer.send(action, input_backend)

    One decision thread (the loop) drives it; there is no locking.
    """

    def __init__(
        self,
        config: HealingConfig | None = None,
        *,
        clock: Callable[[], float] | None = None,
        potion_key: Callable[[str, str], str] | None = None,
    ) -> None:
        """Create the healer.

        *potion_key* gives the key to press for a potion rule from its kind
        (``health`` / ``mana``) and its own key (:meth:`PotionTier.hotkey`).

        Raises:
            ValueError: If the config is invalid.
        """
        self.config = (config if config is not None else HealingConfig()).validate()
        self._clock = clock if clock is not None else time.monotonic
        self._potion_key = potion_key
        #: Hotkey -> when its cooldown (randomly longer, picked at each press) ends.
        self._ready_at: dict[str, float] = {}
        # doc: docs/prs/human-timing.md#heal-reaction
        #: Slot -> when its due heal may be pressed (a short random reaction).
        self._react_at: dict[str, float] = {}
        #: Health potions pressed in a row while HP is low, with no mana potion between.
        self._health_in_a_row = 0
        #: When the cooldown all potions share ends. A mana potion pressed within it
        #: cost the health potion pressed before: 18 pressed, 12 drunk (2026-12-30).
        self._potion_ready_at = float("-inf")
        hp_triggers = [r.hp_below_percent for r in self.config.rules if r.hp_below_percent > 0]
        #: At or below this HP (the lowest HP rule) a heal is pressed with no reaction wait.
        self._critical_hp = min(hp_triggers, default=0.0)

    def decide(self, state: WorldState) -> list[HealingAction]:
        """The keys to press now: every due rule and cure not cooling down.

        Spell rules first (in list order), then cures, then potion rules. A
        kind's due heals wait a random ``HEAL_REACTION_SECONDS`` first, unless
        HP is critical.
        """
        hp, mp = state.hp_percent, state.mp_percent
        due = {slot: self._due_rules(slot, hp, mp, state.mp_points, ready=True) for slot in _SLOTS}
        due["spell"] += self._due_cures(state, ready=True)
        due["potion"] = self._health_first(due["potion"], hp, state.mp_points)
        critical = 0.0 < hp <= self._critical_hp
        now = self._clock()
        if now < self._potion_ready_at:
            due["potion"] = []
        actions = []
        for slot in _SLOTS:
            if not due[slot]:
                self._react_at.pop(slot, None)
                continue
            react_at = self._react_at.setdefault(slot, now + heal_reaction())
            if not critical and now < react_at:
                continue
            actions += due[slot]
        return actions

    def _health_first(self, due: list[HealingAction], hp: float, mana: int) -> list[HealingAction]:
        """*due* potions with only one kind left while a health potion rule is due.

        The client takes one potion a second, whichever kind: a mana potion pressed
        first cost the health potion its turn, and the character died with 83 left
        (2026-12-30). So mana waits, except after ``_HEALTH_POTIONS_FIRST`` health
        potions with too little mana for the heal spell (or none left to drink:
        2026-11-27).
        """
        health_rules = [r for r in self.config.rules if r.kind == "potion" and r.hp_below_percent]
        if not any(0.0 < hp <= r.hp_below_percent for r in health_rules):
            self._health_in_a_row = 0
            return due
        spell_mana = self.spell_mana
        spell_ready = spell_mana > 0 and mana >= spell_mana
        if self._health_in_a_row >= _HEALTH_POTIONS_FIRST and not spell_ready:
            turn = [a for a in due if _potion_kind(a.reason) == "mana"]
            if turn:
                return turn
        return [a for a in due if _potion_kind(a.reason) == "health"]

    @property
    def spell_mana(self) -> int:
        """Mana points the dearest heal spell rule needs (0: none set)."""
        spells = (r for r in self.config.rules if r.kind == "spell" and r.hp_below_percent)
        return max((r.minimum_mana for r in spells), default=0)

    # doc: docs/prs/near-targeting.md#same-tick
    def heal_needed(self, state: WorldState) -> bool:
        """A rule or cure is due now, even one on cooldown."""
        hp, mp = state.hp_percent, state.mp_percent
        return any(self._due_rules(slot, hp, mp) for slot in _SLOTS) or bool(self._due_cures(state))

    def _due_rules(
        self, slot: str, hp: float, mp: float, mana: int = 0, *, ready: bool = False
    ) -> list[HealingAction]:
        """The rules of *slot* due now; with *ready*, only those not cooling down."""
        due = []
        for rule in self.config.rules:
            if rule.kind != slot or mana < rule.minimum_mana:
                continue
            reason = _rule_reason(rule, hp, mp)
            if reason is None:
                continue
            hotkey = rule.hotkey
            if slot == "potion" and self._potion_key is not None:
                hotkey = self._potion_key(_potion_kind(reason), hotkey)
            if not (ready and self.on_cooldown(hotkey)):
                due.append(HealingAction(slot, hotkey, reason))
        return due

    def _due_cures(self, state: WorldState, *, ready: bool = False) -> list[HealingAction]:
        """The enabled cures for active conditions; with *ready*, only those not cooling down."""
        active = state.active_status_icons
        return [
            HealingAction("spell", cure.hotkey, f"cure {condition}")
            for condition in CONDITIONS
            for cure in self.config.cures
            if cure.condition == condition
            and cure.enabled
            and condition in active
            and not (ready and self.on_cooldown(cure.hotkey))
        ]

    def on_cooldown(self, hotkey: str) -> bool:
        """True while *hotkey* was sent less than its cooldown ago."""
        return self._clock() < self._ready_at.get(hotkey, float("-inf"))

    def send(self, action: HealingAction, backend: InputBackend) -> None:
        """Press *action*'s hotkey and start that hotkey's cooldown."""
        backend.press_combo(action.hotkey)
        self._react_at.pop(action.slot, None)
        cooldown_ms = (
            self.config.spell_cooldown_ms
            if action.slot == "spell"
            else self.config.potion_cooldown_ms
        )
        # doc: docs/prs/random-delays.md#spread
        self._ready_at[action.hotkey] = (
            self._clock() + random_delay(cooldown_ms, only_longer=True) / 1000.0
        )
        logger.info("heal sent: %s %s -- %s", action.slot, action.hotkey, action.reason)
        if action.slot == "potion":
            kind = _potion_kind(action.reason)
            _POTIONS_PRESSED[kind] += 1
            self._health_in_a_row = self._health_in_a_row + 1 if kind == "health" else 0
            self._potion_ready_at = self._ready_at[action.hotkey]
