"""Bot assembly (T40): the one place the bot loop is built.

:func:`build_loop` is the integration seam: it assembles perception ->
WorldState -> decision modules -> :class:`GameLoop` from a
:class:`BotConfig`, a :class:`CalibrationProfile`, any
:class:`InputBackend` and any frame provider -- so a headless test can
drive the real wiring with ``FakeInput`` and synthetic frames.
"""

from __future__ import annotations

import dataclasses
import functools
import logging
import shutil
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from moonlight.calibration.calibrate import OPTIONAL_REGIONS, CalibrationProfile
from moonlight.core.client_hotkeys import OFFICIAL_CLIENT_FILE
from moonlight.core.config import MODULES, BotConfig, LiveConfig
from moonlight.core.death_recovery import DeathRecovery
from moonlight.core.loop import DecisionModules, GameLoop
from moonlight.core.safety import RateLimitedInput, beep_alert
from moonlight.core.state import Monster, Position, WorldState
from moonlight.hardware.input import InputBackend
from moonlight.perception.status_icons import CONDITION_TEMPLATES_DIR
from moonlight.refill.refill import supplies_low
from moonlight.window import WINDOWS

if TYPE_CHECKING:
    from moonlight.hardware.clicker import ClickController
    from moonlight.perception.battle import BattleEntry
    from moonlight.perception.capture import ScreenCapture
    from moonlight.perception.worldmap import WorldMap

__all__ = [
    "MODULE_REGIONS",
    "FrameCache",
    "TickGrabber",
    "build_loop",
    "capture_providers",
    "capture_regions",
    "check_module_regions",
    "make_perceive",
    "walk_map_walkable",
]

FrameProvider = Callable[[], np.ndarray]
Rect = tuple[int, int, int, int]

logger = logging.getLogger(__name__)

#: Calibration regions each enabled decision module needs, derived from the
#: perception readers in :func:`make_perceive` / :func:`build_loop`.
#: ``tools/check_setup.py`` uses this to report per-module readiness (F-11): a
#: module is MISSING when any of its required regions is absent from the
#: profile.
MODULE_REGIONS: dict[str, tuple[str, ...]] = {
    "healing": ("hp_bar", "mp_bar"),
    "targeting": ("battle_list", "game_grid"),
    "cavebot": ("minimap", "floor_indicator", "game_grid"),
    "looting": (),
    "refill": (),
    "scripts": (),
    "rotation": (),
    "extras": (),
    "alarms": (),
}


#: Ticks between reads of the Players window and the condition icons
#: (200 ms at 20 Hz): they change slowly, and skipping them saves ~3 ms a tick.
# doc: docs/prs/tick-speed.md#slow-readers
SLOW_READ_EVERY_TICKS = 4
#: Seconds between two reads of the max mana text (a Tesseract run, about 95 ms).
MAX_MP_READ_SECONDS = 30.0
#: Seconds between two looks for an attacking player's yellow square.
ATTACK_LOOK_SECONDS = 0.25

#: Regions :func:`make_perceive` reads every tick.
_PERCEIVE_REGIONS = (
    "hp_bar",
    "mp_bar",
    "battle_list",
    "minimap",
    "floor_indicator",
)


#: Grabs tried per tick while the bars read as hidden (a mid-redraw grab).
REDRAW_GRABS = 3
#: s between looks for the battle list while the layout does not fit (a look takes ~40 ms).
MOVED_LIST_SECONDS = 0.5


def capture_regions(profile: CalibrationProfile, config: BotConfig) -> list[Rect] | None:
    """The window regions a tick reads, for ``ScreenCapture.get_frame`` (P2).

    ``None`` (grab the full window) when any of them is not calibrated.
    ``game_grid`` is left out unless targeting or the cavebot (walking with
    keys) scans it for creatures, or looting for loot rings; for clicks it is only geometry, and the
    clicker grabs its own small cursor ROI.
    """
    names = set(_PERCEIVE_REGIONS) | {n for n in OPTIONAL_REGIONS if n in profile.regions}
    for module in _enabled_modules(config):
        names.update(MODULE_REGIONS.get(module, ()))
    if not config.walk_keys and config.targeting is None and config.looting is None:
        names.discard("game_grid")
    if any(name not in profile.regions for name in names):
        return None
    return [profile.get_region(name).to_tuple for name in sorted(names)]


class FrameCache:
    """One capture per tick (P1).

    The perceive step calls :meth:`refresh` once per tick; every other
    consumer in the same tick (clicker, looting) calls the cache and gets
    that same frame instead of capturing again.
    """

    def __init__(self, provider: FrameProvider) -> None:
        self._provider = provider
        self._frame: np.ndarray | None = None

    def refresh(self) -> np.ndarray:
        """Capture a new frame (once per tick)."""
        self._frame = self._provider()
        return self._frame

    def __call__(self) -> np.ndarray:
        """This tick's frame (captured now if none was yet)."""
        return self._frame if self._frame is not None else self.refresh()


class TickGrabber:
    """Production capture: ONE screen grab per tick (P2 + P5).

    Every mss grab costs a ~17 ms fixed sync whatever its size, so a
    separate cursor-ROI grab would double a clicking tick. The tick grab
    therefore also covers the region the clicker's next step reads
    (:meth:`ClickController.next_read`), taken no sooner than
    ``settle_ms`` after its last move; :meth:`roi` then serves that frame
    and only grabs again when the region was not covered.
    """

    def __init__(
        self,
        capture: ScreenCapture,
        regions: list[Rect] | None,
        settle_ms: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self._capture = capture
        self._regions = regions
        self._settle = settle_ms / 1000.0
        self._clock = clock
        self._sleep = sleep_fn
        self._next_read: Callable[[], tuple[Rect, float] | None] | None = None
        self._frame: np.ndarray | None = None
        self._covered: Rect | None = None

    def attach(self, clicker: ClickController) -> None:
        """Fold *clicker*'s next cursor read into each tick grab."""
        self._next_read = clicker.next_read

    def frame(self) -> np.ndarray:
        """The tick grab: the tick regions plus the clicker's next read."""
        read = self._next_read() if self._next_read is not None else None
        self._covered = None
        regions = self._regions
        if read is not None:
            region, last_move = read
            wait = last_move + self._settle - self._clock()
            if wait > 0:
                self._sleep(wait)
            self._covered = region
            if regions is not None:
                regions = [*regions, region]
        self._frame = self._capture.get_frame(regions)
        return self._frame

    def roi(self, region: Rect) -> np.ndarray:
        """The clicker's cursor read: this tick's frame when it covers it."""
        if region == self._covered and self._frame is not None:
            self._covered = None  # a second read in the same tick grabs fresh
            return self._frame
        return self._capture.get_frame([region])


def _enabled_modules(config: BotConfig) -> list[str]:
    """Names of the decision modules enabled in *config*, in MODULES order."""
    return [name for name in MODULES if getattr(config, name) is not None]


def check_module_regions(profile: CalibrationProfile, config: BotConfig) -> dict[str, list[str]]:
    """Missing calibration regions per enabled module (F-11).

    Returns a mapping from each enabled module name to the list of its
    required regions absent from *profile* (empty when the module is ready).
    Only enabled modules appear in the result.
    """
    report: dict[str, list[str]] = {}
    for name in _enabled_modules(config):
        required = MODULE_REGIONS.get(name, ())
        report[name] = [r for r in required if r not in profile.regions]
    return report


# -- integration seam ---------------------------------------------------------


#: ``x,y,z`` near the player, written by ``tools/restart.py --near`` when the
#: whole-map search picks a wrong spot (a little explored island): read once.
POSITION_HINT_FILE = Path("data") / "position_hint.txt"


def read_position_hint(path: Path = POSITION_HINT_FILE) -> Position | None:
    """The one-time start position hint, deleted once read; None when absent or bad."""
    try:
        text = path.read_text(encoding="utf-8")
        path.unlink()
        x, y, z = (int(v) for v in text.strip().split(","))
    except (OSError, ValueError):
        return None
    return Position(x, y, z)


#: The real Tibia map: the client's minimap tiles, ``{x}_{y}_{z}.png``, and ``cost/``.
MAP_DIR = Path("data/maps/tibia")
#: Where the official client saves the map as you explore.
CLIENT_MINIMAP_DIR = OFFICIAL_CLIENT_FILE.parents[1] / "minimap"
_CLIENT_TILES = (("Minimap_Color_", ""), ("Minimap_WaypointCost_", "cost"))


def sync_client_map(src: Path = CLIENT_MINIMAP_DIR, dst: Path = MAP_DIR) -> int:
    """Copy the client's new or changed map tiles into *dst*; return how many."""
    copied = 0
    for prefix, sub in _CLIENT_TILES:
        out = dst / sub
        for tile in src.glob(f"{prefix}*.png"):
            target = out / tile.name.removeprefix(prefix)
            if target.exists() and target.stat().st_mtime >= tile.stat().st_mtime:
                continue
            out.mkdir(parents=True, exist_ok=True)
            shutil.copy2(tile, target)
            copied += 1
    return copied


@functools.lru_cache(maxsize=2)
def _world_map(directory: Path, zooms: tuple[int, ...]) -> WorldMap:
    """One stitched map per process: floors load once, not on every Start."""
    from moonlight.perception.worldmap import WorldMap

    world = WorldMap(directory, zooms=zooms)
    if world.empty:
        logger.warning("no map tiles in %s: the position stays unknown", directory)
    return world


def make_perceive(
    state: WorldState,
    profile: CalibrationProfile,
    frame_provider: FrameProvider,
    focus_check: Callable[[], bool] | None = None,
    start: Position | None = None,
    map_dir: Path = MAP_DIR,
    conditions_dir: Path = CONDITION_TEMPLATES_DIR,
    creature_grid: Rect | None = None,
    client_is_foreground: Callable[[], bool] | None = None,
) -> Callable[[], None]:
    """Return a callback doing one capture -> perception -> WorldState pass.

    Fail closed: an unfocused client or any perception error sets
    ``screen_ok = False``, which gates every input in the loop.

    The position comes from matching the radar on the map in *map_dir*;
    *start* is the last known position, searched first. With
    *creature_grid* (the ``game_grid`` region) the creature slots are scanned
    into ``creature_slots``.
    """
    from moonlight.calibration.autofind import (
        ANCHORS_DIR,
        PLAYERS_HEADER,
        PlayerListFollower,
        find_battle_list,
    )
    from moonlight.perception.attack_square import attacked_by_player
    from moonlight.perception.battle import BattleReader, entries_to_state
    from moonlight.perception.chase_mode import read_chase_mode
    from moonlight.perception.creatures import CreatureTracker
    from moonlight.perception.echo_raid import find_echo_raids
    from moonlight.perception.floor import FloorReader
    from moonlight.perception.minimap import MinimapReader
    from moonlight.perception.popup import PopupFinder, PopupOpenError
    from moonlight.perception.status_icons import StatusIconReader
    from moonlight.perception.vitals import BarHiddenError, HpBarCoveredError, VitalsReader

    vitals = VitalsReader(profile)
    creatures = CreatureTracker()
    from moonlight.perception.monster_names import MonsterNames

    battle = BattleReader(profile, seen_monsters=MonsterNames())
    # doc: docs/prs/player-list.md#players-window
    players_window = PlayerListFollower()
    player_list = BattleReader(profile)
    if not (ANCHORS_DIR / f"{PLAYERS_HEADER}.png").exists():
        logger.warning("no %s.png: the Players window is never found", PLAYERS_HEADER)
    calibrated_box = (
        profile.get_region("player_list").to_tuple if "player_list" in profile.regions else None
    )
    player_box: Rect | None = None
    attacked, attack_looked_at = False, float("-inf")
    last_failure = ""
    popups = (
        PopupFinder(profile.get_region("game_grid").to_tuple)
        if "game_grid" in profile.regions
        else None
    )
    popup_shown = False
    popup_button: tuple[int, int] | None = None
    # The slow-read look runs on a worker: over grass it searched the whole game
    # view (~5 ms, Forest Fury 2026-12-11). Its answer is taken the tick it is
    # done; an open popup is then looked for in every tick until it closes.
    popup_pool = ThreadPoolExecutor(1, "popup-look")
    popup_job: Future[tuple[int, int] | None] | None = None
    floor = FloorReader(profile)
    status_icons: StatusIconReader | None = None
    if "status_icons" in profile.regions:
        status_icons = StatusIconReader(profile, conditions_dir)
    else:
        logger.warning("no status_icons region: condition icons are not read")
    chase_buttons: Rect | None = None
    if "chase_buttons" in profile.regions:
        chase_buttons = profile.get_region("chase_buttons").to_tuple
    else:
        logger.warning("no chase_buttons region: the chase mode is not set")
    # At 100% the radar draws 1 or 2 px per tile, by the player's minimap zoom.
    unit = max(1, round(profile.ui_scale))
    minimap = MinimapReader(
        profile,
        floor_reader=floor,
        map_matcher=_world_map(map_dir, (unit, 2 * unit)),
        initial_position=start,
        px_per_sqm=unit,
    )
    hint = read_position_hint()
    if hint is not None:
        with state.lock():
            state.position_hint = hint

    ticks_until_slow_read = 0
    max_mp: int | None = None
    max_mp_read_at = float("-inf")
    # The Tesseract read took ~400 ms live, a freeze every 30 s: it runs on a worker
    # (a subprocess, so no GIL held) and its number is taken the tick it is done.
    max_mp_pool = ThreadPoolExecutor(1, "max-mana")
    max_mp_job: Future[int | None] | None = None
    names: list[BattleEntry] = []
    conditions: frozenset[str] = frozenset()

    def read_bars() -> tuple[float, float, np.ndarray] | None:
        """HP and MP while the layout does not fit, or None: not in front or not readable.

        2026-12-31 15:06: a layout pause stopped healing too, and he died in it.
        """
        if client_is_foreground is not None and not client_is_foreground():
            return None  # the keys would go to another window
        for _ in range(REDRAW_GRABS):
            try:
                frame = frame_provider()
                hp, mp = vitals.read_vitals(frame)
            except BarHiddenError:
                continue
            except Exception:  # noqa: BLE001 - no bars, no healing: the pause stays a pause
                return None
            return (float(hp), float(mp), frame) if hp > 0.0 else None
        return None

    def set_bars(hp: float, mp: float) -> None:
        state.hp_percent, state.mp_percent = hp, mp
        state.mp_points = round(mp * max_mp / 100) if max_mp else 0

    def refresh_bars() -> bool:
        """Only HP and MP, for a heal in the middle of a long tick; False when not read."""
        try:
            hp, mp = vitals.read_vitals(frame_provider())
        except Exception:  # noqa: BLE001 - the next tick reads everything again
            return False
        if hp <= 0.0:
            return False
        with state.lock():
            set_bars(float(hp), float(mp))
        return True

    moved_list: Rect | None = None
    moved_list_looked_at = float("-inf")

    def read_moved_battle_list(
        frame: np.ndarray,
    ) -> tuple[list[Monster], Monster | None, int] | None:
        """The battle list wherever it is now, or None when it is not seen."""
        nonlocal moved_list, moved_list_looked_at
        try:
            if time.monotonic() - moved_list_looked_at >= MOVED_LIST_SECONDS:
                moved_list_looked_at = time.monotonic()
                moved_list = find_battle_list(frame[..., ::-1])
            if moved_list is None:
                return None
            return entries_to_state(battle.read_battle_list(frame, moved_list))
        except Exception:  # noqa: BLE001 - no list, no attack: healing goes on
            logger.exception("battle list not read in a layout pause")
            return None

    def perceive() -> None:
        nonlocal player_box, ticks_until_slow_read, names, conditions, last_failure
        nonlocal attacked, attack_looked_at
        nonlocal max_mp, max_mp_read_at, max_mp_job, popup_shown, popup_button, popup_job
        focused = focus_check() if focus_check is not None else True
        try:
            if not focused:
                raise RuntimeError("the client does not fit the calibration, or is not in front")
            # doc: docs/prs/covered-hp-bar.md#covered-bar
            # A grab mid-redraw misses the client's top strip (bars included);
            # grab again rather than pause, which drops the target being picked.
            for attempt in range(REDRAW_GRABS):
                frame = frame_provider()
                try:
                    hp, mp = vitals.read_vitals(frame)
                    break
                except BarHiddenError:
                    if attempt == REDRAW_GRABS - 1:
                        raise
            # doc: docs/prs/client-hotkeys.md#mana-points
            if max_mp_job is not None and max_mp_job.done():
                job, max_mp_job = max_mp_job, None
                try:
                    read_max = job.result()
                except Exception:  # noqa: BLE001 - an unread max is read again later
                    logger.exception("max mana read failed")
                    read_max = None
                if read_max != max_mp:
                    logger.info("max mana: %s", read_max)
                max_mp = read_max or max_mp
            if max_mp_job is None and time.monotonic() - max_mp_read_at >= (
                MAX_MP_READ_SECONDS if max_mp else 1.0
            ):
                max_mp_read_at = time.monotonic()
                max_mp_job = max_mp_pool.submit(vitals.read_max_mp, frame)
            # Slow reads look for a tutorial popup; once seen, every tick until it closes.
            if popups is not None and popup_shown:
                popup_button = popups.find(frame)
                popup_shown = popup_button is not None
            elif popups is not None:
                if popup_job is not None and popup_job.done():
                    looked, popup_job = popup_job, None
                    try:
                        popup_button = looked.result()
                    except Exception:  # noqa: BLE001 - looked for again at the next slow read
                        logger.exception("popup look failed")
                        popup_button = None
                    popup_shown = popup_button is not None
                if ticks_until_slow_read == 0 and popup_job is None and not popup_shown:
                    popup_job = popup_pool.submit(popups.find, frame)
            if popup_shown:
                raise PopupOpenError("a popup window is open over the game view", popup_button)
            monsters, selected, players = entries_to_state(battle.read_battle_list(frame))
            if ticks_until_slow_read == 0:
                ticks_until_slow_read = SLOW_READ_EVERY_TICKS
                found = players_window.find(frame[..., ::-1])
                box = found or calibrated_box
                if box != player_box:
                    if found:
                        logger.info("Players window at %s", box)
                    elif box:
                        logger.info(
                            "Players window title not found, reading the calibrated %s", box
                        )
                    else:
                        logger.info("Players window not found")
                    player_box = box
                names = player_list.read_battle_list(frame, box) if box else []
                conditions = (
                    status_icons.read_active_conditions(frame) if status_icons else frozenset()
                )
            ticks_until_slow_read -= 1
            bars = creatures.read(frame, creature_grid) if creature_grid else {}
            slots = tuple(sorted(bars))
            if creature_grid and time.monotonic() - attack_looked_at >= ATTACK_LOOK_SECONDS:
                attack_looked_at = time.monotonic()
                attacked = attacked_by_player(frame, creature_grid)
            echo_raids = tuple(find_echo_raids(frame, creature_grid)) if creature_grid else ()
            square = (
                creatures.target_slot(frame, creature_grid)
                if creature_grid and selected is not None
                else None
            )
            with state.lock():
                hint, state.position_hint = state.position_hint, None
            if hint is not None:
                logger.info("minimap: re-anchored at %d,%d,%d", hint.x, hint.y, hint.z)
                minimap.reset(hint)
            position = minimap.read_position(frame)
            z = floor.read_floor(frame)
            chase_mode = read_chase_mode(frame, chase_buttons) if chase_buttons else None
        except Exception as error:  # noqa: BLE001 - any perception failure = screen not ok
            # One line per new reason, not one per tick (e.g. "HP bar covered").
            if str(error) != last_failure:
                logger.warning("perception failed: %s", error)
                last_failure = str(error)
            vital_bars = None if focused else read_bars()
            fight = None if vital_bars is None else read_moved_battle_list(vital_bars[2])
            with state.lock():
                state.client_focused = focused
                state.screen_ok = False
                state.bars_ok = vital_bars is not None
                state.battle_ok = fight is not None
                if vital_bars is not None:
                    set_bars(*vital_bars[:2])
                if fight is not None:
                    state.monsters, state.selected_target, state.players_on_screen = fight
                    # Read by their place in the client, which is not known now.
                    state.creature_slots, state.creature_hp_percents = (), ()
                    state.target_square_slot = state.chase_mode = None
                popup = isinstance(error, (HpBarCoveredError, PopupOpenError))
                # Only Tibia's own popup: the bot's Esc goes to the window in front
                # (owner 2026-12-14: it closed the GUI's route list).
                in_front = client_is_foreground is None or client_is_foreground()
                state.popup_open = focused and popup and in_front
                state.popup_button = error.button if isinstance(error, PopupOpenError) else None
                if isinstance(error, PopupOpenError) and hp is not None:
                    # Read before the popup was looked at: "You are dead" shows an empty bar.
                    state.hp_percent = float(hp)
            return
        last_failure = ""
        with state.lock():
            state.client_focused = True
            state.screen_ok = state.bars_ok = state.battle_ok = True
            state.popup_open = False
            state.popup_button = None
            state.hp_percent = float(hp) if hp is not None else 0.0
            state.mp_percent = float(mp) if mp is not None else 0.0
            state.mp_points = round(state.mp_percent * max_mp / 100) if max_mp else 0
            state.monsters = monsters
            state.selected_target = selected
            state.players_on_screen = players
            state.attacked_by_player = attacked
            state.players = tuple(entry.name_hash for entry in names)
            state.creature_slots = slots
            state.creature_hp_percents = tuple(bars[slot] for slot in slots)
            state.target_square_slot = square
            state.game_view_sliding = creatures.view_sliding
            state.echo_raid_slots = echo_raids
            state.active_status_icons = conditions
            state.chase_mode = chase_mode
            state.position_status = "lost" if minimap.lost else minimap.source
            if minimap.lost:
                # F-17: unknown until the next map match; the cavebot reads
                # (0,0,0) as "no position" and halts instead of walking blind.
                state.position = Position(0, 0, 0)
            else:
                if position is not None:
                    state.position = position
                if z is not None:
                    state.position = replace(state.position, z=int(z))
            state.last_update = time.monotonic()

    perceive.refresh_bars = refresh_bars  # type: ignore[attr-defined]
    return perceive


def _templates(directory: Path) -> dict[str, np.ndarray]:
    """Grayscale ``*.png`` templates in *directory* keyed by stem ({} if none)."""
    import cv2

    out: dict[str, np.ndarray] = {}
    for path in sorted(directory.glob("*.png")) if directory.is_dir() else []:
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is not None:
            out[path.stem] = image
    return out


def _absolute_screen() -> tuple[int, int, int, int]:
    """The screen rect the HID absolute pointer spans.

    Windows maps it to the primary monitor, X11 to the whole desktop.
    """
    import sys

    import mss

    with mss.MSS() as sct:
        mon = sct.monitors[1 if sys.platform == "win32" else 0]
    return (mon["left"], mon["top"], mon["width"], mon["height"])


# doc: docs/prs/near-targeting.md#park-cursor
def _park_point(profile: CalibrationProfile) -> tuple[int, int] | None:
    """Where the cursor rests after a minimap or battle-list click: just left of the minimap."""
    if "minimap" not in profile.regions:
        return None
    mx, my, _mw, mh = profile.regions["minimap"].to_tuple
    # ponytail: 16 px left of the minimap is the game view's right edge in the
    # default layout; make it a config knob if a layout puts something
    # hover-sensitive there.
    return (mx - 16, my + mh // 2)


def _pointer_screen(
    window_origin: Callable[[], tuple[int, int]] | None,
) -> tuple[int, int, int, int] | None:
    """The absolute pointer's screen, or None (relative moves) when it can't reach the client.

    # doc: docs/prs/client-hotkeys.md#second-monitor
    """
    if window_origin is None:
        return None
    left, top, width, height = screen = _absolute_screen()
    x, y = window_origin()
    if left <= x < left + width and top <= y < top + height:
        return screen
    logger.warning(
        "client is not on the main monitor: the mouse moves step by step (slower)."
        " Move the client to the main monitor for fast clicks"
    )
    return None


def build_loop(
    config: BotConfig,
    profile: CalibrationProfile,
    backend: InputBackend,
    *,
    frame_provider: FrameProvider,
    focus_check: Callable[[], bool] | None = None,
    client_is_foreground: Callable[[], bool] | None = None,
    state: WorldState | None = None,
    clock: Callable[[], float] | None = None,
    sleep_fn: Callable[[float], None] | None = None,
    alert: Callable[[str], None] | None = beep_alert,
    roi_provider: Callable[[Rect], np.ndarray] | None = None,
    window_origin: Callable[[], tuple[int, int]] | None = None,
    on_clicker: Callable[[ClickController], None] | None = None,
    screen_grab: Callable[[], np.ndarray] | None = None,
) -> GameLoop:
    """Assemble the bot: perception + the enabled decision modules + loop.

    *frame_provider* is called exactly once per tick (P1, via
    :class:`FrameCache`). *roi_provider* / *window_origin* feed the
    clicker's small cursor-ROI grabs and open-loop mode (F-14); without
    them the clicker reads the cached tick frame. *on_clicker* receives
    the click controller once built (:class:`TickGrabber.attach`).
    *screen_grab* is a full client-window grab for the scripts' ``bot.find``.

    Raises:
        ValueError: If an enabled module cannot be built from *profile*
            (e.g. cavebot without a minimap/game_grid region).
    """
    state = state if state is not None else WorldState()
    frames = FrameCache(frame_provider)
    # F-20: one wire limiter shared by the loop and every module that sends
    # (clicker, cavebot, looting, refill), so the 10/s cap counts serial
    # commands, not actions.
    backend = RateLimitedInput.wrap(backend, config.loop.max_actions_per_second, clock)

    def modules(cfg: BotConfig, old: tuple[BotConfig, DecisionModules] | None) -> DecisionModules:
        return build_modules(
            cfg,
            profile,
            backend,
            state,
            frames,
            old=old,
            clock=clock,
            roi_provider=roi_provider,
            window_origin=window_origin,
            on_clicker=on_clicker,
            screen_grab=screen_grab,
            live=live,
        )

    live = LiveConfig(config)
    current = config
    m = modules(config, None)
    loop = GameLoop(
        state,
        backend,
        config.loop,
        modules=m,
        perceive=make_perceive(
            state,
            profile,
            frames.refresh,
            focus_check,
            # Search near where the last loop or the stopped-bot reader was.
            start=state.position,
            map_dir=MAP_DIR,
            creature_grid=(
                profile.get_region("game_grid").to_tuple
                if config.targeting is not None or config.walk_keys
                else None
            ),
            client_is_foreground=client_is_foreground,
        ),
        clock=clock,
        sleep_fn=sleep_fn,
        alert=alert,
    )

    # doc: docs/prs/death-recovery.md#death-recovery
    recovery = DeathRecovery(
        config.death_bless_route,
        config.routes_dir,
        clock or time.monotonic,
        lambda: loop.all_modules.cavebot,
    )
    loop.death_recovery = recovery
    loop.title_in_game = lambda: WINDOWS.in_game(config.window_title)
    if config.rotation is not None:
        loop.logout_hotkey = config.rotation.logout_hotkey

    def hand_scripts_the_recovery() -> None:
        for bundle in (loop.modules, loop.all_modules):
            if bundle.scripts is not None:
                bundle.scripts.death_recovery = recovery

    hand_scripts_the_recovery()

    def reconfigure(new: BotConfig) -> bool:
        nonlocal current
        if needs_restart(current, new):
            return False
        live.current = new
        loop.modules = modules(new, (current, loop.all_modules))
        recovery.bless_route = new.death_bless_route
        hand_scripts_the_recovery()
        current = new
        return True

    def close_chat() -> None:
        if loop.all_modules.chat is not None:
            loop.all_modules.chat.close()

    loop.on_shutdown.append(close_chat)
    loop.reconfigure = reconfigure
    loop.screen_grab = screen_grab
    if client_is_foreground is not None and loop.all_modules.scripts is not None:
        loop.all_modules.scripts.client_is_foreground = client_is_foreground
    return loop


#: BotConfig fields a running bot takes without a rebuild (live apply).
LIVE_FIELDS = (*MODULES, "clicker", "templates_dir", "routes_dir", "off")


def needs_restart(old: BotConfig, new: BotConfig) -> bool:
    """True when *new* changes something only a fresh bot can take.

    That is any field outside :data:`LIVE_FIELDS` (port, window, tick
    rate...), or a module switched on that reads a screen region the
    running bot does not capture. Switching a module off never restarts.
    """
    # doc: docs/prs/gui-calibration.md#live-apply
    names = [f.name for f in fields(old) if f.name not in LIVE_FIELDS]
    changed = [n for n in names if getattr(old, n) != getattr(new, n)]
    if changed:
        logger.info("bot restarts: changed %s", ", ".join(changed))
        return True

    def regions(cfg: BotConfig) -> set[str]:
        return {r for m in _enabled_modules(cfg) for r in MODULE_REGIONS[m]}

    missing = regions(new) - regions(old) - set(_PERCEIVE_REGIONS) - {"game_grid"}
    if missing:
        logger.info("bot restarts: a module now reads %s", ", ".join(sorted(missing)))
    return bool(missing)


# doc: docs/prs/attack-types.md#keep-distance
def walk_map_walkable(map_dir: Path) -> Callable[[int, int, int], bool] | None:
    """Walk-map tiles a fight may step on or aim at; None without a walk map."""
    from moonlight.cavebot.pathing import CostMap

    cost_map = CostMap(map_dir / "cost")
    if cost_map.empty:
        return None
    return lambda x, y, z: cost_map.walkable(x, y, z) and not cost_map.floor_change(x, y, z)


def walk_map_wall(map_dir: Path) -> Callable[[int, int, int], bool] | None:
    """Walk-map tiles known to be walls, water or floor changes; None without a walk map."""
    from moonlight.cavebot.pathing import CostMap

    cost_map = CostMap(map_dir / "cost")
    if cost_map.empty:
        return None
    return cost_map.known_wall


def _wire_chat(m: DecisionModules, prev: DecisionModules | None, on: bool) -> None:
    """The chat log, kept over a settings change, fed by the extras' frames."""
    from moonlight.chat.log import ChatLog

    m.chat = prev.chat if prev is not None else None
    if not on and m.chat is not None:
        m.chat.close()
        m.chat = None
    if on and m.chat is None:
        try:
            m.chat = ChatLog(character=_character)
        except OSError as exc:
            logger.warning("chat log off: %s", exc)  # no picture cut for this OS
    if m.extras is not None:
        m.extras.on_frame = m.chat.look if m.chat is not None else None


def _character() -> str:
    """The character in game, from the client's window title ("" when it has none)."""
    from moonlight.window import WINDOWS

    title = next((t for t in WINDOWS.titles() if t.startswith("Tibia - ")), "")
    return title.removeprefix("Tibia - ")


def build_modules(
    config: BotConfig,
    profile: CalibrationProfile,
    backend: InputBackend,
    state: WorldState,
    frames: FrameCache,
    *,
    old: tuple[BotConfig, DecisionModules] | None = None,
    clock: Callable[[], float] | None = None,
    roi_provider: Callable[[Rect], np.ndarray] | None = None,
    window_origin: Callable[[], tuple[int, int]] | None = None,
    on_clicker: Callable[[ClickController], None] | None = None,
    screen_grab: Callable[[], np.ndarray] | None = None,
    live: LiveConfig | None = None,
) -> DecisionModules:
    """The enabled decision modules for *config*.

    *live* is the running settings the kept modules read (None: *config* alone).

    With *old* (the running config and its modules) a module whose settings
    did not change is kept as is, so its cooldowns and route position
    survive; a rebuilt cavebot walks to the nearest waypoint of its route.
    """
    from moonlight.alarms.alarms import AlarmDecision
    from moonlight.healing.healing import HealingDecision
    from moonlight.targeting.attack_hotkeys import AttackHotkeys, PremiumAttack
    from moonlight.targeting.targeting import TargetingConfig, TargetingDecision

    m = DecisionModules()
    prev_cfg, prev = old if old is not None else (None, None)

    def same(*names: str) -> bool:
        return prev_cfg is not None and all(
            getattr(prev_cfg, n) == getattr(config, n) for n in names
        )

    premium_keys = ("premium_characters", "premium_attack_hotkey", "premium_attack_mana")
    tier_keys = ("strong_health_hotkey", "strong_mana_hotkey", "strong_potion_level")
    if prev is not None and same(*tier_keys):
        m.potion_tier = prev.potion_tier  # keeps the level it read
    if m.potion_tier is None:
        from moonlight.core.potion_tier import PotionTier
        from moonlight.perception.potions import PotionCounter
        from moonlight.perception.stamina import LevelReader

        def stock(strong: bool) -> dict[str, int | None]:
            assert screen_grab is not None  # without one the level never reads
            return PotionCounter(screen_grab, strong=lambda _kind: strong).counts()

        m.potion_tier = PotionTier(
            None if screen_grab is None else LevelReader(screen_grab).level,
            config.strong_health_hotkey,
            config.strong_mana_hotkey,
            config.strong_potion_level,
            clock=clock or time.monotonic,
            stock=stock,
        )
        m.potion_tier.pick_ahead()
    tier = m.potion_tier
    if prev is not None:
        for name, keys in (
            ("healing", ("healing", *tier_keys)),
            ("targeting", ("targeting", "alarms")),
            ("stuck_targeting", ("targeting", "off", "walk_keys", "cavebot", "alarms")),
            ("attack_hotkeys", ("targeting", "off", "healing", *premium_keys)),
            ("alarms", ("alarms",)),
        ):
            if same(*keys):
                setattr(m, name, getattr(prev, name))
        walk = ("cavebot", "looting", "refill", "clicker", "templates_dir", "routes_dir")
        if same(*walk, *tier_keys):
            m.cavebot, m.looting, m.drop_items = prev.cavebot, prev.looting, prev.drop_items
    if config.healing is not None and m.healing is None:
        m.healing = HealingDecision(config.healing, clock=clock, potion_key=tier.hotkey)
    walkable = walk_map_walkable(MAP_DIR)
    if config.targeting is not None and m.targeting is None:
        m.targeting = TargetingDecision(
            config.targeting,
            profile.get_region("battle_list").to_tuple,
            profile.ui_scale,
            game_grid_region=profile.get_region("game_grid").to_tuple,
            walkable=walkable,
            wall=walk_map_wall(MAP_DIR),
            alarms=config.alarms,
        )
    # doc: docs/prs/targeting.md#stuck-targeting
    # The owner's rows (kept while targeting is off) with every row attacking.
    rows = config.targeting or config.off.get("targeting") or TargetingConfig()
    if config.walk_keys and config.cavebot is not None and m.stuck_targeting is None:
        m.stuck_targeting = TargetingDecision(
            replace(
                rows,
                monsters=tuple(replace(row, ignore=False) for row in rows.monsters),
                default_monster=replace(rows.default_monster, ignore=False),
            ),
            profile.get_region("battle_list").to_tuple,
            profile.ui_scale,
            attack_top_row_first=True,
            game_grid_region=profile.get_region("game_grid").to_tuple,
            walkable=walkable,
            alarms=config.alarms,
        )
    if (config.targeting is not None or m.stuck_targeting) and m.attack_hotkeys is None:
        premium = PremiumAttack(
            _character,
            config.premium_characters,
            config.premium_attack_hotkey,
            config.premium_attack_mana,
        )
        m.attack_hotkeys = AttackHotkeys(
            rows, walkable, premium, heal_mana=m.healing.spell_mana if m.healing else 0
        )
    if m.alarms is None:
        m.alarms = AlarmDecision(config.alarms, clock=clock)

    # One clicker (one mouse) for every module that clicks.
    clicks = any(c is not None for c in (config.cavebot, config.looting, config.targeting))
    if clicks and prev is not None and same("clicker", "templates_dir"):
        m.clicker = prev.clicker
    if clicks and m.clicker is None:
        from moonlight.hardware.clicker import ClickController
        from moonlight.perception.cursor import CursorReader, OsCursorReader

        cursor = list(_templates(config.templates_dir / "cursor").values())
        # Captures leave the cursor out: without templates ask Windows where it is.
        cursor_reader = (
            OsCursorReader(window_origin)
            if not cursor and window_origin is not None
            else CursorReader(profile, cursor_templates=cursor or None)
        )
        m.clicker = ClickController(
            backend,
            cursor_reader,
            frames,
            config=config.clicker,
            roi_provider=roi_provider,
            window_origin=window_origin,
            screen=_pointer_screen(window_origin) if config.clicker.absolute else None,
            park_point=_park_point(profile),
            park_after_clicks_in=tuple(
                profile.regions[name].to_tuple
                for name in ("minimap", "battle_list")
                if name in profile.regions
            ),
        )
        if on_clicker is not None:
            on_clicker(m.clicker)
    # One runner for the bot's life: a kept cavebot starts its scripts in it.
    from moonlight.scripts.scripts import ScriptReaders, ScriptRunner

    if prev is not None and prev.scripts is not None:
        m.scripts = prev.scripts
    else:
        game_grid = (
            profile.regions["game_grid"].to_tuple if "game_grid" in profile.regions else None
        )
        readers = ScriptReaders(game_grid=game_grid)
        if screen_grab is not None:
            from moonlight.perception.cap import CapReader
            from moonlight.perception.potions import PotionCounter
            from moonlight.perception.stamina import LevelReader, StaminaReader

            readers = ScriptReaders(
                potion_counts=PotionCounter(screen_grab, strong=tier.strong_for).counts,
                stamina=StaminaReader(screen_grab).minutes,
                level=LevelReader(screen_grab).level,
                free_cap=CapReader(screen_grab).cap,
                game_grid=game_grid,
            )
        m.scripts = ScriptRunner(
            grab=screen_grab, clock=clock or time.monotonic, readers=readers, clicker=m.clicker
        )
        m.scripts.settings = live
    m.scripts.timers = config.scripts.timers()
    from moonlight.accounts.recorder import accounts_path, stamina_recorder

    accounts = accounts_path(config)
    m.scripts.record_stamina = stamina_recorder(lambda: accounts)
    if config.rotation is None:
        m.scripts.rotation = None
    elif m.scripts.rotation is None or not same("rotation"):
        from moonlight.scripts.rotation import Rotation

        m.scripts.rotation = Rotation(
            config.rotation, clock=clock or time.monotonic, window_title=config.window_title
        )
        if screen_grab is not None:
            from moonlight.accounts.recorder import login_watchers, record_rewards

            rotation = m.scripts.rotation
            rotation.on_rewards = record_rewards
            rotation.waiting_list, rotation.on_character_list = login_watchers(screen_grab)
    from moonlight.extras.extras import Extras, forget_ring, remembered_ring

    if prev is not None and prev.extras is not None and same("extras"):
        m.extras = prev.extras  # keeps the player timers
    else:
        extras_config = config.extras
        ring = remembered_ring()
        if prev is None and ring is not None and extras_config.ring_hotkey:
            extras_config = dataclasses.replace(extras_config, ring=ring)  # a restart mid-hunt
            logger.info("extras: ring %s, as the last ring script left it", "on" if ring else "off")
        elif prev is not None:
            forget_ring()  # changed in the Extras tab: the tab decides
        m.extras = Extras(
            extras_config, grab=screen_grab, clock=clock or time.monotonic, background=True
        )
        was = prev.extras if prev is not None else None
        if was is not None and was.ring_off_pending:
            m.extras.take_ring_off(was.ring_off_pending)  # a ring_off still pressing
        elif (
            was is not None
            and was.config.ring
            and not config.extras.ring
            and "ring_empty" not in was.icons
        ):
            # Switched off in Extras: take the worn ring off, as ring_off does
            # (owner 2026-11-28: off, but the ring stayed on).
            m.extras.take_ring_off(was.config.ring_hotkey)
    if screen_grab is not None:
        _wire_chat(m, prev, config.extras.chat_log)
    walkers = config.cavebot is not None or config.looting is not None
    if walkers and m.cavebot is None and m.looting is None:
        assert m.clicker is not None
        clicker = m.clicker
        if config.cavebot is not None:
            from moonlight.calibration.calibrate import data_dir
            from moonlight.cavebot.cavebot import Cavebot
            from moonlight.cavebot.pathing import CostMap
            from moonlight.looting.drop_items import DROP_ITEMS_DIR, deposit_pictures
            from moonlight.perception.cap import CapReader
            from moonlight.perception.gear import GearReader
            from moonlight.perception.potions import PotionCounter

            cb = config.cavebot
            m.cavebot = Cavebot(
                cb.route,
                profile.get_region("minimap").to_tuple,
                clicker,
                state,
                game_region=profile.get_region("game_grid").to_tuple,
                input_backend=backend,
                rope_hotkey=cb.rope_hotkey,
                shovel_hotkey=cb.shovel_hotkey,
                npc_tab_hotkey=cb.npc_tab_hotkey,
                skip_waypoints_passed_in_fight=cb.skip_waypoints_passed_in_fight,
                trigger_echo_raids=cb.echo_raid == "use",
                walk_keys=config.walk_keys,
                cost_map=CostMap(MAP_DIR / "cost") if config.walk_keys else None,
                frames=frames,
                screen=screen_grab,
                clock=clock,
                scripts=m.scripts,
                supplies_low=supplies_low(config.refill, screen_grab, tier=tier),
                deposit_pictures=lambda: deposit_pictures(
                    _profile_lists(data_dir() / DROP_ITEMS_DIR)
                ),
                potion_counts=None
                if screen_grab is None
                else PotionCounter(screen_grab, strong=tier.strong_for).counts,
                potions_needed=None
                if config.refill is None
                else {
                    "health": config.refill.health_potions_below,
                    "mana": config.refill.mana_potions_below,
                },
                free_cap=None if screen_grab is None else CapReader(screen_grab).cap,
                empty_slots=None if screen_grab is None else GearReader(screen_grab).empty,
                potion_tier=tier,
                background=True,
            )
            if prev is None or prev.cavebot is None:
                m.cavebot.start_at(cb.start_index)
            else:
                # an account switch's new character starts the new route at point 0
                m.cavebot.start(nearest=not m.scripts.from_start)
                m.scripts.from_start = False
        if config.looting is not None:
            from moonlight.looting.looting import Looting

            m.looting = Looting(
                backend,
                config.looting,
                clock=clock or time.monotonic,
                frames=frames,
                game_region=profile.get_region("game_grid").to_tuple,
                walkable=walk_map_walkable(MAP_DIR),  # the path to a far kill tile
            )
            # doc: docs/prs/drop-items.md#drop-items
            if config.looting.drop_items and screen_grab is not None:
                from moonlight.calibration.calibrate import data_dir
                from moonlight.looting.drop_items import DROP_ITEMS_DIR, DropItems, drop_pictures
                from moonlight.perception.cap import CapReader

                if not clicker.absolute:
                    raise ValueError("drop items needs the absolute clicker (it drags)")
                m.drop_items = DropItems(
                    backend,
                    clicker.to_wire,
                    screen_grab,
                    profile.get_region("game_grid").to_tuple,
                    lambda: drop_pictures(_profile_lists(data_dir() / DROP_ITEMS_DIR)),
                    walkable,
                    clock=clock or time.monotonic,
                    background=True,
                    free_cap=CapReader(screen_grab).cap,
                )
    return m


def capture_providers(
    capture: ScreenCapture, profile: CalibrationProfile, config: BotConfig
) -> dict[str, Any]:
    """:func:`build_loop` keyword arguments backed by a real *capture*."""
    regions = capture_regions(profile, config)
    if regions is None:
        logger.warning("uncalibrated regions: capturing the full window every tick")

    def origin() -> tuple[int, int]:
        rect = capture.get_window_rect()
        return (rect[0], rect[1]) if rect is not None else (0, 0)

    grabber = TickGrabber(capture, regions, config.clicker.settle_ms)
    return {
        "frame_provider": grabber.frame,
        "roi_provider": grabber.roi,
        "window_origin": origin,
        "on_clicker": grabber.attach,
        "screen_grab": capture.get_frame,
    }


def _profile_lists(base: Path) -> Path:
    """The picked profile's drop and deposit lists, read again each time (a profile
    switch takes effect at once)."""
    from moonlight.gui.loop_factory import picked_config
    from moonlight.looting.drop_items import profile_lists_dir

    return profile_lists_dir(base, picked_config().stem)
