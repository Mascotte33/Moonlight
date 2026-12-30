"""Central bot configuration (T40).

:class:`BotConfig` aggregates everything needed to build the bot: the
calibration profile name, the serial port, the loop parameters and the
per-module decision configs. The module
configs are the existing dataclasses from feature packages (and
:class:`moonlight.core.loop.LoopConfig`); nothing is re-invented here.

A module is **enabled** when its config is not ``None``.

JSON format (``moonlight_config.json``)::

    {
      "serial_port": null,                 # null = auto-detect the Arduino
      "serial_baudrate": 115200,
      "simulation": false,                 # true = FakeInput, no Arduino (F-13)
      "log_commands": false,               # true = every input command goes to the GUI log
      "templates_dir": "data/templates",   # cursor/*.png, loot/*.png
      "routes_dir": "data/waypoints",
      "loop": {"tick_rate": 20.0},         # any LoopConfig field
      "clicker": {"open_loop": false},     # any ClickerConfig field (F-14)
      "monster_name_source": false,        # unused
      "capacity_source": false,            # unused
      "client_options_file": null,         # null = the official client's clientoptions.json
      "client_hotkeys": {"F1": "exura vita"},  # what the Client hotkeys button puts on each key
      "modules": {
        "healing":   {"enabled": true, "potion_cooldown_ms": 1000},
        "targeting": {"enabled": true},
        "alarms":    {"low_hp_threshold": 20},  # no switch, like extras
        "cavebot":   {"enabled": false, "route": "rotworms"},
        "looting":   {"enabled": false},
        "refill":    {"enabled": false},  # follows cavebot; 0 = off
        "scripts":   {"ticked": ["eat"], "pause_ms": {"eat": 60000}},  # no switch
        "extras":    {"food": true, "food_hotkey": "F10"},  # no switch: a ticked extra is on
        "rotation":  {"logout_hotkey": "ctrl+l", "accounts_file": "C:/tibia/accounts.txt"}
      }
    }

Fail closed: ``profile``, ``modules`` and every module's ``enabled`` flag
are required; unknown keys, wrong types, invalid values, a bad hotkey
combo or a missing cavebot route file all raise :class:`ConfigError`.
Fields left out of a module section take the dataclass defaults.

A module that is off keeps its values: ``{"enabled": false, "potion_cooldown_ms":
800}`` is parsed into :attr:`BotConfig.off` and written back the same way, so
turning the module on again restores them. The bot never reads ``off``.

The default profile is ``moonlight_user`` (F-11); the GUI and
``tools/check_setup.py`` use it when no profile is given.
"""

from __future__ import annotations

import json
import logging
import threading
import types
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, Union, get_args, get_origin, get_type_hints

from moonlight.alarms.alarms import AlarmConfig
from moonlight.cavebot.route import Route, RouteError, RouteFileLoader
from moonlight.core.loop import GameLoop, LoopConfig
from moonlight.extras.extras import ExtrasConfig
from moonlight.hardware.clicker import ClickerConfig
from moonlight.healing.healing import HealingConfig, check_hotkey
from moonlight.looting.looting import LootingConfig
from moonlight.refill.refill import RefillConfig
from moonlight.scripts.rotation import RotationConfig
from moonlight.scripts.scripts import ScriptsConfig
from moonlight.targeting.targeting import TargetingConfig

logger = logging.getLogger(__name__)

__all__ = [
    "ALWAYS_ON",
    "DEFAULT_CONFIG_FILE",
    "ECHO_RAID_CHOICES",
    "MODULES",
    "ROUTE_STATUSES",
    "BotConfig",
    "file_stamp",
    "type_hints",
    "CavebotConfig",
    "ConfigError",
]

#: Default config file name (looked up in the current directory).
DEFAULT_CONFIG_FILE = "moonlight_config.json"

# doc: docs/prs/profiles.md#machine-file
#: One file per hunt: its route and every module's settings (the dropdown).
#: Relative like ``routes_dir``: the bot runs from the repo folder.
PROFILES_DIR = Path("profiles")
#: This PC's settings, shared by every profile: Arduino port, clicks, client
#: hotkeys, account rotation. A profile file never holds them.
MACHINE_FILE = Path("data/machine.json")
#: A :class:`BotConfig` field kept in :data:`MACHINE_FILE` (this PC's, not the profile's).
_MACHINE = {"machine": True}
#: Module sections kept in :data:`MACHINE_FILE`.
MACHINE_MODULES = ("rotation",)


def _is_profile(path: Path) -> bool:
    return path.resolve().parent == PROFILES_DIR.resolve()


#: Modules with no switch: always built, no ``enabled`` key (a missing section = defaults).
ALWAYS_ON = ("alarms", "extras", "scripts")

#: Module section names, in ``modules`` of the JSON file.
MODULES = (
    "healing",
    "targeting",
    "alarms",
    "cavebot",
    "looting",
    "refill",
    "scripts",
    "extras",
    "rotation",
)


#: What the cavebot does with an echo raid trigger (docs/prs/echo-raid.md#setting).
ECHO_RAID_CHOICES = ("avoid", "use")


class ConfigError(ValueError):
    """The bot config is missing, unreadable or invalid."""


@dataclass(frozen=True)
class CavebotConfig:
    """Cavebot settings: the loaded :class:`Route` plus its tool hotkeys."""

    route: Route
    rope_hotkey: str = "F9"
    shovel_hotkey: str = "F10"
    #: Opens the NPCs chat tab in the client (bank and trade talks).
    npc_tab_hotkey: str = "shift+F11"
    #: After a fight, walk on from a later walk/node waypoint the chase got close to.
    skip_waypoints_passed_in_fight: bool = True
    #: 0-based waypoint the route starts at.
    start_index: int = 0
    #: ``avoid``: never walk onto an echo raid trigger; ``use``: walk onto it when safe.
    echo_raid: str = "avoid"


_SHARED = threading.local()


_HINTS: dict[int, tuple[Any, dict[str, Any]]] = {}


def type_hints(cls: Any) -> dict[str, Any]:
    """``get_type_hints(cls)``, worked out once a class: the annotations are text
    (``from __future__ import annotations``) and every config load evaluated them
    again for each section, ~2/3 of a load's time. The dict is shared: read it only."""
    seen = _HINTS.get(id(cls))
    if seen is None or seen[0] is not cls:
        seen = _HINTS[id(cls)] = (cls, get_type_hints(cls))
    return seen[1]


@contextmanager
def shared_loads() -> Iterator[None]:
    """Within the block, :meth:`BotConfig.load` of a file unchanged since it was
    loaded on this thread gives that same config again.

    One saved option told every tab, and each read and checked the file and
    its route again: 38 loads, ~0.25 s a click. The tabs only read it; the
    running bot gets its own (its route's current waypoint moves).
    """
    outer = getattr(_SHARED, "loads", None)
    if outer is None:
        _SHARED.loads = {}
    try:
        yield
    finally:
        if outer is None:
            _SHARED.loads = None


def file_stamp(path: Path) -> object:
    """*path*, and its and the machine file's size and change time."""
    stamps: list[tuple[int, int] | None] = []
    for p in (path, MACHINE_FILE):
        try:
            st = p.stat()
            stamps.append((st.st_size, st.st_mtime_ns))
        except OSError:
            stamps.append(None)
    return (str(path.resolve()), *stamps)


#: A profile's ``route_status`` values (Rotation tab).
ROUTE_STATUSES = ("works", "unknown", "broken")


@dataclass(frozen=True)
class BotConfig:
    """Everything needed to build and run the bot (see the module docstring)."""

    serial_port: str | None = field(default=None, metadata=_MACHINE)
    serial_baudrate: int = field(default=115200, metadata=_MACHINE)
    #: F-13: true runs on a FakeInput instead of the Arduino. A missing
    #: Arduino with this off is a hard error, never a silent fallback.
    simulation: bool = field(default=False, metadata=_MACHINE)
    log_commands: bool = field(default=False, metadata=_MACHINE)
    #: The cavebot walks with arrow keys along a path instead of clicking the minimap.
    walk_keys: bool = field(default=False, metadata=_MACHINE)
    #: The cavebot_rotate waypoint picks the hunt by level (Rotation tab switch).
    cavebot_rotate: bool = field(default=True, metadata=_MACHINE)
    # doc: docs/prs/death-recovery.md#death-recovery
    #: After a death: Ok, this route (``BlessingsFACC``), then the hunt again; empty: stop.
    death_bless_route: str = field(default="", metadata=_MACHINE)
    #: Same as ``perception.capture.TIBIA_WINDOW_TITLE``; not imported, that pulls in mss.
    window_title: str = "Tibia"
    templates_dir: Path = field(default=Path("data/templates"), metadata=_MACHINE)
    routes_dir: Path = field(default=Path("data/waypoints"), metadata=_MACHINE)
    # doc: docs/prs/profiles.md#level-range
    #: Levels this profile's hunt fits, both included; 0 and 0: never picked
    #: by level (``cavebot_rotate`` and each login pick among the others).
    min_level: int = 0
    max_level: int = 0
    #: Ticked ("Cavebot Rotate"): ``cavebot_rotate`` may pick this profile.
    rotate: bool = False
    #: Does the route work: "works", "unknown" (not tested yet) or "broken"
    #: (Rotation tab: green tick, yellow question mark, red cross).
    route_status: str = "unknown"
    loop: LoopConfig = field(default=LoopConfig(), metadata=_MACHINE)
    #: Clicker mode (F-14): closed loop by default; open loop if T33 HIL
    #: shows the rendered cursor cannot be captured.
    clicker: ClickerConfig = field(default=ClickerConfig(), metadata=_MACHINE)
    healing: HealingConfig | None = None
    targeting: TargetingConfig | None = None
    #: HP alarms; always built.
    alarms: AlarmConfig = AlarmConfig()
    cavebot: CavebotConfig | None = None
    looting: LootingConfig | None = None
    refill: RefillConfig | None = None
    #: Ticked scripts and their pauses; always built, ``script`` waypoints always run.
    scripts: ScriptsConfig = ScriptsConfig()
    #: Food, haste, buff potion, ring, amulet, player timer, PM alarm; always built.
    extras: ExtrasConfig = ExtrasConfig()
    #: Accounts played in turn; their logins stay in this gitignored file.
    rotation: RotationConfig | None = None
    #: Unused; kept so saved configs still load (refill without a capacity
    #: reader triggers on Refill now only).
    monster_name_source: bool = field(default=False, metadata=_MACHINE)
    capacity_source: bool = field(default=False, metadata=_MACHINE)
    #: The client's ``conf/clientoptions.json`` for the Client hotkeys button
    #: (docs/prs/client-hotkeys.md#moonlight-set); None = the official client's.
    client_options_file: Path | None = field(default=None, metadata=_MACHINE)
    #: Spell words or item typed per bot combo for that button.
    client_hotkeys: dict[str, str] = field(default_factory=dict, metadata=_MACHINE)
    #: Keys of the strong potions on the action bar. Both set: a character from
    #: ``strong_potion_level`` on drinks, buys and counts strong potions, one below
    #: normal ones (:mod:`moonlight.core.potion_tier`). Empty: potions as the rules say.
    strong_health_hotkey: str = field(default="", metadata=_MACHINE)
    strong_mana_hotkey: str = field(default="", metadata=_MACHINE)
    strong_potion_level: int = field(default=50, metadata=_MACHINE)
    #: The premium characters, "Name, Other Name": they press this key in place of
    #: every "around me" area rule's own, for spells a free account cannot cast.
    premium_characters: str = field(default="", metadata=_MACHINE)
    premium_attack_hotkey: str = field(default="", metadata=_MACHINE)
    #: Mana points it needs, in place of the rule's own.
    premium_attack_mana: int = field(default=115, metadata=_MACHINE)
    #: Kept values of modules that are off, by module name (T0.F1.K4).
    off: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def default(cls) -> BotConfig:
        """Safe defaults: healing and targeting on; the rest off."""
        cfg = cls(
            healing=HealingConfig(),
            targeting=TargetingConfig(),
        )
        cfg.validate()
        return cfg

    @classmethod
    def load(cls, path: str | Path) -> BotConfig:
        """Load and validate a config file.

        Raises:
            ConfigError: If the file is missing, not JSON, or invalid.
        """
        p = Path(path)
        memo: dict[object, BotConfig] | None = getattr(_SHARED, "loads", None)
        key = file_stamp(p) if memo is not None else None
        if memo is not None and key in memo:
            return memo[key]
        cfg = cls._load(p)
        if memo is not None:
            memo[key] = cfg
        return cfg

    @classmethod
    def _load(cls, p: Path) -> BotConfig:
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            machine = (
                json.loads(MACHINE_FILE.read_text(encoding="utf-8"))
                if _is_profile(p) and MACHINE_FILE.exists()
                else None
            )
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigError(f"cannot read config {p}: {exc}") from exc
        if isinstance(raw, dict) and isinstance(machine, dict):
            # doc: docs/prs/profiles.md#machine-file
            raw = {**raw, **{k: v for k, v in machine.items() if k != "modules"}}
            modules = {**raw.get("modules", {}), **machine.get("modules", {})}
            raw["modules"] = modules
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: object) -> BotConfig:
        """Build and validate a config from decoded JSON.

        Raises:
            ConfigError: On any missing, unknown or malformed field.
        """
        data = dict(_require_dict(raw, "config"))
        data.pop("minimap_start", None)  # old files: the map gives the position now
        data.pop("game_map", None)  # old files: only the real Tibia map is used now
        # doc: docs/prs/auto-calibration.md#data-files
        # Old files: one calibration in data/ and any client window now.
        for old in ("profile", "profiles_dir", "window_title"):
            data.pop(old, None)
        _reject_unknown(data, _TOP_KEYS, "config")
        hints = type_hints(cls)
        kwargs: dict[str, Any] = {}
        for key in _SCALAR_KEYS:
            if key in data:
                kwargs[key] = _coerce(data[key], hints[key], key)
        if "loop" in data:
            kwargs["loop"] = _build(LoopConfig, data["loop"], "loop")
        if "clicker" in data:
            kwargs["clicker"] = _build(ClickerConfig, data["clicker"], "clicker")

        modules = _require_dict(data.get("modules"), "modules")
        _reject_unknown(modules, set(MODULES), "modules")
        routes_dir = kwargs.get("routes_dir", Path("data/waypoints"))
        for name in MODULES:
            if name in ("scripts", "alarms", "extras", "rotation") and name not in modules:
                continue  # configs saved before these had a section
            if name not in modules:
                raise ConfigError(f"modules: missing required section {name!r}")
            section = dict(_require_dict(modules[name], f"modules.{name}"))
            enabled = section.pop("enabled", None)
            if name == "scripts" and isinstance(section.get("timers"), str):
                section.update(_old_script_timers(section.pop("timers"), enabled is True))
            if name in ALWAYS_ON:  # old files: the switch is gone
                enabled = True
            elif name == "rotation":  # on when switched on and it has an accounts file
                if section.get("accounts") == []:  # old files: the empty accounts list
                    del section["accounts"]
                has_file = bool(section.get("accounts_file"))
                # files saved before the switch: on when it has an accounts file
                enabled = has_file and enabled is not False
            elif not isinstance(enabled, bool):
                raise ConfigError(f"modules.{name}.enabled must be true or false")
            if name == "refill":  # no switch: on with the cavebot, its 0s turn it off
                cavebot = _require_dict(modules.get("cavebot"), "modules.cavebot")
                enabled = cavebot.get("enabled") is True
            if not enabled and not section:
                continue
            if name == "cavebot":
                old = section.pop("walk_keys", None)  # lived here before it moved to Settings
                if isinstance(old, bool):
                    kwargs.setdefault("walk_keys", old)
                value = _cavebot(section, routes_dir)
            else:
                if name == "looting":  # keys of removed loot rules
                    for key in (
                        "move_all_hotkey",
                        "max_items_per_loot",
                        "min_cap_to_loot",
                        "after_kill",
                        "ringed_corpses",  # looting is by the ring only now
                        "loot_by_right_click",  # the loot hotkey only now
                    ):
                        section.pop(key, None)
                if name == "targeting":
                    _migrate_old_targeting_keys(section)
                if name == "healing":  # the mana floor of a rule, removed
                    for rule in section.get("rules", ()):
                        if isinstance(rule, dict):
                            rule.pop("minimum_mana_percent", None)
                if name == "refill":  # the refill route file's keys, gone with it
                    for key in (
                        "stop_cap",
                        "route_name",
                        "storage_hotkey",
                        "deposit_hotkey",
                        "routes_dir",
                        "trigger_cap",  # used cap %, now the free cap number cap_below
                    ):
                        section.pop(key, None)
                value = _coerce(section, hints[name], f"modules.{name}")
            if enabled:
                kwargs[name] = value
            else:
                kwargs.setdefault("off", {})[name] = value

        cfg = cls(**kwargs)
        cfg.validate()
        return cfg

    def to_dict(self) -> dict[str, Any]:
        """The JSON :meth:`from_dict` reads; cavebot is saved by its route name."""
        data: dict[str, Any] = {
            f.name: getattr(self, f.name)
            for f in fields(self)
            if f.name not in MODULES and f.name not in ("off", "window_title")
        }
        data["loop"] = asdict(self.loop)
        data["clicker"] = asdict(self.clicker)
        modules: dict[str, Any] = {}
        for name in MODULES:
            cfg = getattr(self, name)
            kept = self.off.get(name)
            if name in ALWAYS_ON:
                modules[name] = _section(cfg)
            elif name == "rotation":  # the switch, and the accounts file it needs
                held = cfg if cfg is not None else kept
                section = _section(held) if held is not None else {}
                # no file yet: no switch saved, so picking one turns rotation on
                switch = {"enabled": cfg is not None} if section.get("accounts_file") else {}
                modules[name] = {**switch, **section}
            elif cfg is not None:
                modules[name] = {"enabled": True, **_section(cfg)}
            elif kept is not None:
                modules[name] = {"enabled": False, **_section(kept)}
            else:
                modules[name] = {"enabled": False}
        data["modules"] = modules
        # Round-trip through JSON so Paths become str and tuples become lists.
        result: dict[str, Any] = json.loads(json.dumps(data, default=str))
        return result

    def save(self, path: str | Path) -> None:
        """Write :meth:`to_dict` to *path* as JSON.

        A profile (a file in :data:`PROFILES_DIR`) gets only its hunt's
        settings; this PC's go to :data:`MACHINE_FILE`.
        """
        data = self.to_dict()
        p = Path(path)
        if _is_profile(p):
            modules = data["modules"]
            machine = {k: data.pop(k) for k in MACHINE_KEYS if k in data}
            machine["modules"] = {m: modules.pop(m) for m in MACHINE_MODULES if m in modules}
            MACHINE_FILE.parent.mkdir(parents=True, exist_ok=True)
            MACHINE_FILE.write_text(json.dumps(machine, indent=2), encoding="utf-8")
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def fits_level(self, level: int) -> bool:
        """True when this profile has a level range and *level* is in it."""
        return bool(self.max_level) and self.min_level <= level <= self.max_level

    def validate(self) -> BotConfig:
        """Cross-field checks; return self.

        Raises:
            ConfigError: If a value or module combination is invalid.
        """
        for name in self.off:
            if name not in MODULES or getattr(self, name) is not None:
                raise ConfigError(f"off: {name!r} is not a module that is off")
        if (
            self.min_level < 0
            or self.max_level < 0
            or (self.max_level and self.min_level > self.max_level)
        ):
            raise ConfigError("levels: min must be 0..max (0 and 0: no level range)")
        if self.route_status not in ROUTE_STATUSES:
            raise ConfigError(f"route_status: {self.route_status!r} is not one of {ROUTE_STATUSES}")
        if isinstance(self.strong_potion_level, bool) or self.strong_potion_level < 1:
            raise ConfigError("strong_potion_level must be 1 or more")
        if isinstance(self.premium_attack_mana, bool) or self.premium_attack_mana < 0:
            raise ConfigError("premium_attack_mana must be 0 or more mana points")
        try:
            for name in ("strong_health_hotkey", "strong_mana_hotkey", "premium_attack_hotkey"):
                if getattr(self, name):
                    check_hotkey(getattr(self, name), name)
            GameLoop._validate_config(self.loop)
            sections: tuple[Any, ...] = (
                self.healing,
                self.targeting,
                self.alarms,
                self.scripts,
                self.extras,
                self.rotation,
            )
            for cfg in sections:
                if cfg is not None:
                    cfg.validate()
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if self.cavebot is not None:
            n = len(self.cavebot.route.waypoints)
            if not 0 <= self.cavebot.start_index < n:
                raise ConfigError(
                    f"cavebot start waypoint {self.cavebot.start_index + 1} is outside 1..{n}"
                )
        if self.refill is not None and self.cavebot is None:
            raise ConfigError("refill needs the cavebot module enabled")
        return self


# -- parsing helpers ----------------------------------------------------------


class LiveConfig:
    """The running :class:`BotConfig`, one object for the bot's life.

    A settings change replaces :attr:`current`; a module that holds this
    reads the new values on its next tick (no copies to keep in sync).
    """

    def __init__(self, current: BotConfig) -> None:
        self.current = current


#: Top-level keys kept in :data:`MACHINE_FILE`: the fields tagged ``_MACHINE``.
MACHINE_KEYS = tuple(f.name for f in fields(BotConfig) if f.metadata.get("machine"))
#: Plain top-level values; the loader coerces each by its type hint.
_SCALAR_KEYS = tuple(
    f.name
    for f in fields(BotConfig)
    if f.name not in (*MODULES, "loop", "clicker", "window_title", "off")
)
_TOP_KEYS = {*_SCALAR_KEYS, "loop", "clicker", "modules"}


def _require_dict(value: object, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: must be a JSON object")
    return value


def _migrate_old_targeting_keys(targeting: dict[str, Any]) -> None:
    """Old files: a percent mana floor is dropped (with a warning);
    minimum_adjacent_monsters is renamed minimum_monsters; the monster named for
    "exeta res" (challenge_monster) is a tick in its row.
    """
    named = str(targeting.pop("challenge_monster", ""))
    for name in filter(None, (part.strip() for part in named.split(","))):
        monsters = [r for r in targeting.get("monsters", ()) if isinstance(r, dict)]
        row = next((r for r in monsters if str(r.get("name", "")).lower() == name.lower()), None)
        if row is None and targeting.get("challenge_hotkey"):
            row = {**(targeting.get("default_monster") or {}), "name": name}
            targeting.setdefault("monsters", []).append(row)
        if row is not None:
            row.setdefault("challenge", True)
    rows = [
        targeting.get("default_monster"),
        *targeting.get("monsters", ()),
        *targeting.get("area_rules", ()),
    ]
    for row in rows:
        if isinstance(row, dict) and row.pop("minimum_mana_percent", 0):
            logger.warning(
                "targeting: a min mana %% was dropped (it is mana points now): set it again"
            )
    # doc: docs/prs/attack-types.md#area-kinds
    for rule in targeting.get("area_rules", ()):
        if isinstance(rule, dict) and "minimum_adjacent_monsters" in rule:
            rule["minimum_monsters"] = rule.pop("minimum_adjacent_monsters")


def _reject_unknown(data: dict[str, Any], known: set[str], where: str) -> None:
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s) {unknown}")


def _section(cfg: Any) -> dict[str, Any]:
    """A module config as its JSON section, without ``enabled``."""
    if isinstance(cfg, CavebotConfig):
        return {
            "route": cfg.route.name,
            "rope_hotkey": cfg.rope_hotkey,
            "shovel_hotkey": cfg.shovel_hotkey,
            "npc_tab_hotkey": cfg.npc_tab_hotkey,
            "skip_waypoints_passed_in_fight": cfg.skip_waypoints_passed_in_fight,
            "start_index": cfg.start_index,
            "echo_raid": cfg.echo_raid,
        }
    return asdict(cfg)


def _cavebot(section: dict[str, Any], routes_dir: Path) -> CavebotConfig:
    name = section.pop("route", None)
    if not isinstance(name, str) or not name:
        raise ConfigError("modules.cavebot.route must be a non-empty route name")
    try:
        route = RouteFileLoader.load(routes_dir / f"{name}.json")
    except RouteError as exc:
        raise ConfigError(f"modules.cavebot: {exc}") from exc
    kinds = {
        "start_index": int,
        "rope_hotkey": str,
        "shovel_hotkey": str,
        "npc_tab_hotkey": str,
        "skip_waypoints_passed_in_fight": bool,
        "echo_raid": str,
    }
    _reject_unknown(section, set(kinds), "modules.cavebot")
    keys = {k: _coerce(v, kinds[k], f"modules.cavebot.{k}") for k, v in section.items()}
    if keys.get("echo_raid", "avoid") not in ECHO_RAID_CHOICES:
        raise ConfigError(f"modules.cavebot.echo_raid must be one of {ECHO_RAID_CHOICES}")
    return CavebotConfig(route=route, **keys)


def _build(cls: Any, raw: object, where: str) -> Any:
    """Instantiate dataclass *cls* from *raw*, type-checking every given field."""
    data = _require_dict(raw, where)
    names = {f.name for f in fields(cls)}
    _reject_unknown(data, names, where)
    hints = type_hints(cls)
    kwargs = {k: _coerce(v, hints[k], f"{where}.{k}") for k, v in data.items()}
    try:
        obj = cls(**kwargs)
        validate = getattr(obj, "validate", None)
        if validate is not None:
            validate()
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"{where}: {exc}") from exc
    return obj


# doc: docs/prs/scripts-page.md#ticked-scripts
def _old_script_timers(text: str, enabled: bool) -> dict[str, Any]:
    """The old timer box (``"eat 60"``, on with the Scripts switch) as ticks and pauses."""
    from moonlight.scripts.scripts import parse_timers

    try:
        timers = parse_timers(text)
    except ValueError as exc:
        raise ConfigError(f"modules.scripts.timers: {exc}") from exc
    return {
        "ticked": [name for name, _ in timers] if enabled else [],
        "pause_ms": {name: round(seconds * 1000) for name, seconds in timers},
    }


def _coerce(value: object, hint: Any, where: str) -> Any:
    """Check *value* against type *hint* (JSON -> Python), or raise ConfigError."""
    origin = get_origin(hint)
    args = get_args(hint)
    if origin in (Union, types.UnionType):
        if value is None and type(None) in args:
            return None
        (inner,) = [a for a in args if a is not type(None)]
        return _coerce(value, inner, where)
    if hint is float and isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if hint in (int, str, bool):
        if isinstance(value, hint) and (hint is bool or not isinstance(value, bool)):
            return value
    elif hint is Path and isinstance(value, str):
        return Path(value)
    elif origin in (list, tuple) and isinstance(value, list):
        items = [_coerce(v, args[0], f"{where}[{i}]") for i, v in enumerate(value)]
        return items if origin is list else tuple(items)
    elif origin is dict and isinstance(value, dict):
        return {
            _coerce(k, args[0], where): _coerce(v, args[1], f"{where}.{k}")
            for k, v in value.items()
        }
    elif is_dataclass(hint) and isinstance(value, dict):
        return _build(hint, value, where)
    raise ConfigError(f"{where}: expected {getattr(hint, '__name__', hint)}, got {value!r}")
