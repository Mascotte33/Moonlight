"""Build the real bot loop for the GUI "Start bot" button (F-13).

The GUI must never run a bare :class:`moonlight.core.loop.GameLoop` with no
``perceive`` — the first tick would see ``screen_ok=False`` and stop (F-13).
Instead the Start action builds the loop through
:func:`moonlight.core.wiring.build_loop`, which wires a **real** screen capture
(frame provider + focus check), the focus gate and every enabled decision
module.

A missing Arduino requires an explicit *simulation* toggle — there is **no**
silent :class:`moonlight.hardware.input.FakeInput` fallback (F-13).

This module deliberately has no GUI (customtkinter) imports so it can be
imported and unit-tested headlessly.
"""

from __future__ import annotations

import logging
import re
import shutil
import sys
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import cv2
import numpy as np

from moonlight import x11
from moonlight.calibration import autofind
from moonlight.calibration.calibrate import CALIBRATION_FILE, REGIONS, data_dir
from moonlight.cavebot.route import Waypoint
from moonlight.core.config import DEFAULT_CONFIG_FILE, PROFILES_DIR, BotConfig, ConfigError
from moonlight.core.pictures import prune_pictures
from moonlight.core.state import WorldState
from moonlight.core.wiring import build_loop, capture_providers, make_perceive
from moonlight.hardware.input import ClickSide, FakeInput, InputBackend
from moonlight.window import WINDOWS

if TYPE_CHECKING:  # pragma: no cover
    from moonlight.calibration.calibrate import CalibrationProfile
    from moonlight.core.loop import GameLoop
    from moonlight.gui.state_bridge import HardwareController
    from moonlight.scripts.rotation import RotationConfig

__all__ = [
    "CONFIGS_DIR",
    "LoggedInput",
    "build_gui_loop",
    "build_position_reader",
    "check_layout",
    "watch_layout",
    "config_names",
    "config_path",
    "delete_config",
    "gui_bot_config",
    "load_profile",
    "load_real_config",
    "make_backend",
    "pick_config",
    "picked_config",
    "save_config_as",
    "window_titles",
]

logger = logging.getLogger(__name__)

#: Named configs live here as ``<name>.json``; ``last.txt`` holds the pick.
CONFIGS_DIR = PROFILES_DIR
_NAME = re.compile(r"[A-Za-z0-9_'+ -]+")


def window_titles() -> list[str]:
    """Titles of the shown windows, sorted."""
    return WINDOWS.titles()


def config_names(configs_dir: str | Path = CONFIGS_DIR) -> list[str]:
    """The names of the saved configs, sorted (what the dropdown lists)."""
    return sorted(p.stem for p in Path(configs_dir).glob("*.json"))


def config_path(name: str, configs_dir: str | Path = CONFIGS_DIR) -> Path:
    """The file for config *name*.

    Raises:
        ConfigError: When *name* is not only letters, digits, spaces, ``'``, ``+``,
            ``-`` and ``_``.
    """
    if not _NAME.fullmatch(name) or name != name.strip():
        raise ConfigError(f"bad profile name {name!r}: use letters, digits, spaces, ' + - and _")
    return Path(configs_dir) / f"{name}.json"


def picked_config(configs_dir: str | Path = CONFIGS_DIR) -> Path:
    """The picked config file, from ``last.txt`` (else the first name).

    On first run (no configs yet) it creates ``default.json`` from
    ``moonlight_config.json``, or from :meth:`BotConfig.default`.
    """
    folder = Path(configs_dir)
    if not config_names(folder):
        folder.mkdir(parents=True, exist_ok=True)
        old = Path(DEFAULT_CONFIG_FILE)
        if old.exists():
            shutil.copyfile(old, folder / "default.json")
        else:
            BotConfig.default().save(folder / "default.json")
    last = folder / "last.txt"
    name = last.read_text(encoding="utf-8").strip() if last.exists() else ""
    names = config_names(folder)
    return folder / f"{name if name in names else names[0]}.json"


def pick_config(name: str, configs_dir: str | Path = CONFIGS_DIR) -> Path:
    """Make config *name* the picked one and remember it in ``last.txt``."""
    path = config_path(name, configs_dir)
    if not path.exists():
        raise ConfigError(f"no config named {name!r}")
    (Path(configs_dir) / "last.txt").write_text(name, encoding="utf-8")
    return path


def delete_config(name: str, configs_dir: str | Path = CONFIGS_DIR) -> Path:
    """Delete config *name*; return the picked config afterwards.

    Raises:
        ConfigError: When *name* is the only config left, or doesn't exist.
    """
    names = config_names(configs_dir)
    if name not in names:
        raise ConfigError(f"no config named {name!r}")
    if len(names) == 1:
        raise ConfigError("the only config can't be deleted")
    config_path(name, configs_dir).unlink()
    if picked_config(configs_dir).stem == name:
        return pick_config(config_names(configs_dir)[0], configs_dir)
    return picked_config(configs_dir)


def save_config_as(
    cfg: BotConfig, name: str, configs_dir: str | Path = CONFIGS_DIR, *, overwrite: bool = False
) -> Path:
    """Save *cfg* as config *name* and pick it.

    Raises:
        ConfigError: For a bad name.
        FileExistsError: When *name* exists and *overwrite* is false.
    """
    path = config_path(name, configs_dir)
    if path.exists() and not overwrite:
        raise FileExistsError(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg.save(path)
    return pick_config(name, configs_dir)


def load_real_config(config_path: str | Path | None = None) -> BotConfig:
    """Load the authoritative real :class:`~moonlight.core.config.BotConfig`.

    With no *config_path* it loads the picked config (:func:`picked_config`).
    A missing file gives :meth:`~moonlight.core.config.BotConfig.default`.
    """
    path = Path(config_path) if config_path is not None else picked_config()
    # A missing config file means "use safe defaults" (fresh install); a
    # present-but-malformed file still raises ConfigError (mirrors cli._load_config).
    if not path.exists():
        return BotConfig.default()
    return BotConfig.load(path)


def load_profile(path: Path | None = None) -> CalibrationProfile:
    """Load and validate the saved calibration (``data/calibration.json``)."""
    from moonlight.calibration.calibrate import load_calibration

    return load_calibration(path)


class LoggedInput(InputBackend):
    """Sends every command to *inner* and writes it to *log* as one line."""

    #: True while a password is typed: its keys are not logged.
    quiet = False

    def __init__(self, inner: InputBackend, log: Callable[[str], None]) -> None:
        self.inner = inner
        self._log = log

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    def press_combo(self, combo: str) -> None:
        self._log("input: press (hidden)" if self.quiet else f"input: press {combo}")
        self.inner.press_combo(combo)

    def hold_combo(self, combo: str) -> None:
        self._log(f"input: hold {combo}")
        self.inner.hold_combo(combo)

    def release_combo(self, combo: str) -> None:
        self._log(f"input: release {combo}")
        self.inner.release_combo(combo)

    def mouse_move(self, dx: int, dy: int) -> None:
        self._log(f"input: mouse {dx} {dy}")
        self.inner.mouse_move(dx, dy)

    def mouse_to(self, x: int, y: int) -> None:
        self._log(f"input: mouse to {x} {y}")
        self.inner.mouse_to(x, y)

    def click(self, side: ClickSide) -> None:
        self._log(f"input: click {side.name.lower()}")
        self.inner.click(side)

    def mouse_down(self, side: ClickSide) -> None:
        self._log(f"input: hold {side.name.lower()} button")
        self.inner.mouse_down(side)

    def mouse_up(self, side: ClickSide) -> None:
        self._log(f"input: release {side.name.lower()} button")
        self.inner.mouse_up(side)

    def ping(self) -> bool:
        return self.inner.ping()

    def release_all(self) -> None:
        self._log("input: release all")
        self.inner.release_all()

    def close(self) -> None:
        self.inner.close()


def make_backend(config: BotConfig, hardware: HardwareController) -> InputBackend:
    """Create the input backend for the GUI Start button (F-13).

    * ``config.simulation`` set → a :class:`~moonlight.hardware.input.FakeInput`
      (the operator explicitly opted into simulation).
    * Otherwise a real :class:`~moonlight.hardware.input.ArduinoInput` opened through
      the shared :class:`~moonlight.gui.state_bridge.HardwareController`,
      which re-opens a fresh backend on every call (so a restarted loop
      always gets a live port). When no Arduino is found,
      :class:`~moonlight.hardware.input.NoArduinoFoundError` propagates — the Start
      fails with a clear message instead of silently going fake (F-13).
    """
    backend: InputBackend
    if config.simulation:
        logger.warning("Simulation is on (Hardware tab): no Arduino, no keys are pressed")
        backend = FakeInput()
    else:
        backend = hardware.connect(port=config.serial_port or None, baudrate=config.serial_baudrate)
        if sys.platform == "linux":
            from moonlight.core.wiring import _absolute_screen
            from moonlight.hardware.cursor_chase import CursorChaseInput

            backend = CursorChaseInput(backend, x11.cursor, _absolute_screen())
    if config.log_commands and hardware.log is not None:
        backend = LoggedInput(backend, hardware.log.info)
    return backend


LAYOUT_CHANGED = "Layout changed, recalibrate"
LANDMARK_SLACK = 2  # px the Stop button may drift before it counts as moved
# doc: docs/prs/pause-stop.md#size-slack
#: px the client may grow or shrink: a snapped window flips between 1008 and
#: 1009 px high (2026-11-01), which refused every start and left the Arduino off.
WINDOW_SLACK = 2
GRID_SLACK = 2  # px the game view may differ before it counts as moved


class LayoutChangedError(ValueError):
    """The client no longer fits the calibration. *sure*: one look is enough."""

    def __init__(self, why: str, sure: bool = False) -> None:
        super().__init__(LAYOUT_CHANGED)
        self.why, self.sure = why, sure


# doc: docs/prs/gui-calibration.md#layout-check
def check_layout(
    profile: CalibrationProfile,
    frame: Callable[[], Any],
    log: Callable[[str], None],
    grid: bool = True,
) -> bool:
    """Raise ``ValueError(LAYOUT_CHANGED)`` when the client no longer fits *profile*.

    False when the game view or the battle list was looked for and not seen: no
    proof that it moved, nor that it fits.

    *frame* returns the client as RGB. It is called only when a check runs:
    profiles without ``window_size`` skip the size check, and a missing
    ``stop_button.png`` or an unrecorded landmark skips the Stop button check.
    """
    has_anchor = (autofind.ANCHORS_DIR / "stop_button.png").exists()
    if not has_anchor:
        log("no stop_button.png, Stop button check skipped")
    stop_check = has_anchor and profile.landmark != (0, 0)
    grid_check = grid and "game_grid" in profile.regions
    battle_check = grid and "battle_list" in profile.regions
    if profile.window_size is None and not stop_check and not grid_check and not battle_check:
        return True
    seen = True
    rgb = frame()
    h, w = rgb.shape[:2]
    if profile.window_size is not None:
        cw, ch = profile.window_size
        if max(abs(cw - w), abs(ch - h)) > WINDOW_SLACK:
            raise LayoutChangedError(f"window {cw}x{ch} -> {w}x{h}", sure=True)
    if stop_check:
        at = autofind.find_stop_button(rgb[..., ::-1], profile.ui_scale)
        lx, ly = profile.landmark
        if at is None or max(abs(at[0] - lx), abs(at[1] - ly)) > LANDMARK_SLACK:
            raise LayoutChangedError(f"Stop button at {at}, was at {(lx, ly)}")
    if grid_check:
        # 2026-11-29: the game view shrank in a window of the same size (64 ->
        # 58.7 px tiles); every tile click (rope, ladder) landed a tile off.
        found = autofind.find_game_grid(rgb[..., ::-1])
        seen = found is not None
        saved = profile.get_region("game_grid").to_tuple
        off = None if found is None else max(abs(a - b) for a, b in zip(found, saved, strict=True))
        if off is not None and off > GRID_SLACK:
            log(f"game view moved: {saved} -> {found}")
            raise LayoutChangedError(f"game view {saved} -> {found}")
    if battle_check:
        # 2026-12-07: the battle list moved; its old place showed a backpack,
        # no monster was ever read and the bot walked past them.
        box = autofind.find_battle_list(rgb[..., ::-1])
        seen = seen and box is not None
        bx, by = profile.get_region("battle_list").to_tuple[:2]
        if box is not None and max(abs(box[0] - bx), abs(box[1] - by)) > GRID_SLACK:
            log(f"battle list moved: {(bx, by)} -> {box[:2]}")
            raise LayoutChangedError(f"battle list {(bx, by)} -> {box[:2]}")
    return seen


def start_calibration(
    path: Path,
    frame: Callable[[], Any],
    log: Callable[[str], None],
    in_front: Callable[[], bool] = lambda: True,
    force: bool = False,
) -> CalibrationProfile:
    """The saved calibration while the client still fits it, else a new one.

    *force* searches a new one even when the saved one fits (the GUI's
    timed recalibration, owner 2026-12-09).

    A new one is searched only while the client is in front: the capture reads
    the screen, so a window over the client would be calibrated instead.

    Raises:
        CalibrationMissingError: When an area the bot needs is not on screen.
        RuntimeError: When a new calibration is due but the client is not in front.
    """
    from moonlight.calibration.auto import CalibrationMissingError, calibrate_and_save

    old: CalibrationProfile | None = None
    try:
        old = load_profile(path)
        check_layout(old, frame, log)
        if force:
            log("calibration: timed recalibration, searching again")
        elif all(n in old.regions for n in REGIONS):
            return old
        else:
            log("calibration: an area is missing, searching again")
    except (ValueError, RuntimeError, OSError) as exc:  # none saved, broken or moved
        log(f"calibration: {exc}, searching the client")
    fits = old if force and old is not None and all(n in old.regions for n in REGIONS) else None
    if not in_front():
        if fits is not None:
            # 2026-12-09 12:37: Tibia covered right after the timed stop kept the
            # bot from starting again: the saved calibration still fits.
            log("calibration: Tibia is not in front, keeping the saved calibration")
            return fits
        # 2026-11-29: the bot window over the client failed the layout check
        # and the restart calibrated whatever covered it.
        raise RuntimeError("calibration: Tibia is not in front, waiting to search it")
    try:
        return calibrate_and_save(frame(), path, old, log)
    except CalibrationMissingError:
        if fits is None:
            raise
        log("calibration: the new search missed an area, keeping the saved calibration")
        return fits


#: Starts in a row (5 s apart) that wait for the potions to show on the action bar
#: before the bot starts without them.
PANEL_TRIES = 3
_panel_misses = 0


# doc: docs/prs/auto-calibration.md#side-panel
def require_side_panel(frame: Callable[[], Any], config: BotConfig) -> str | None:
    """Raise while the potions a refill threshold watches are not on the action bar.

    From the ``PANEL_TRIES``-th start in a row on it returns what is missing
    instead, for an alert: a bot that does not start does not heal either
    (2026-12-31: a knight over a minute among gladiators). A count, the Cap box and
    the Skills window only warn when they do not read.
    """
    global _panel_misses
    from moonlight.calibration.auto import CalibrationMissingError, missing_message
    from moonlight.core.potion_tier import PotionTier
    from moonlight.perception.cap import CapReader
    from moonlight.perception.potions import PotionCounter
    from moonlight.perception.stamina import LevelReader

    shot = frame()
    missing = []
    level = LevelReader(lambda: shot).level()
    tier = PotionTier(
        lambda: level,
        config.strong_health_hotkey,
        config.strong_mana_hotkey,
        config.strong_potion_level,
        stock=lambda strong: PotionCounter(lambda: shot, strong=lambda _kind: strong).counts(),
    )
    counter = PotionCounter(lambda: shot, strong=tier.strong_for)
    counts = counter.counts()
    refill = config.refill
    for kind in ("health", "mana"):
        watched = refill is not None and getattr(refill, f"{kind}_potions_below") > 0
        if not watched:
            continue
        # The potion must be on the bar; its number may not read (the Linux
        # client draws the digits in many shapes): refill then waits for it.
        if kind not in counter.crops:
            missing.append("potions")
            break
        if counts.get(kind) is None:
            logger.warning("start: the %s potion count does not read", kind)
    # Cap box and Skills window are not required (owner 2026-12-15: an unread cap
    # refused every start all night): cap and level then read as unknown.
    if CapReader(lambda: shot).cap() is None:
        logger.warning("start: the cap does not read (Cap box closed?), cap unknown")
    if level is None:
        logger.warning("start: the level does not read (Skills window closed?), level unknown")
    if not missing:
        _panel_misses = 0
        return None
    _panel_misses += 1
    if _panel_misses < PANEL_TRIES:
        raise CalibrationMissingError(missing_message(missing))
    return f"{missing_message(missing)}. Started without them"


LAYOUT_EVERY = 5.0  # s between layout checks while the bot runs
GRID_EVERY = 6  # layout checks between game view checks (a look takes ~0.1 s)
#: A picture search that failed is looked at again this soon, and pauses the bot only
#: after this many misses in a row. One miss used to pause it, healing included, for
#: 5 s: he stood among seven monsters and died (2026-12-31 15:06).
LAYOUT_AGAIN = 0.4
LAYOUT_MISSES = 3
#: What the client looked like at each miss that could pause the bot.
LAYOUT_SHOTS_DIR = Path("logs") / "layout_misses"
KEEP_LAYOUT_SHOTS = 40
RAISE_WAIT = 0.5  # s for the window manager to draw the client on top


# doc: docs/prs/gui-calibration.md#layout-check
class LayoutWatch:
    """The loop's focus check: False while the layout no longer fits *profile*.

    The loop pauses while this is False, so a changed layout pauses the bot
    and it resumes when the layout fits again. Checks every ``LAYOUT_EVERY`` s,
    after a miss every ``LAYOUT_AGAIN`` s.
    Window focus is not checked: the bot keeps running in the background.
    :meth:`lost_for` tells the GUI how long it has not fit (it recalibrates).
    """

    def __init__(
        self,
        profile: CalibrationProfile,
        frame: Callable[[], Any],
        log: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
        in_front: Callable[[], bool] = lambda: True,
        background: bool = False,
    ) -> None:
        """*background*: the check runs on a worker (the frame is still grabbed in the
        tick): its game view and battle list search froze a tick ~300 ms every 30 s."""
        self._profile, self._frame, self._log, self._clock = profile, frame, log, clock
        self._in_front = in_front
        self._ok, self._next_at, self._checks = True, clock() + LAYOUT_EVERY, 0
        self._lost_at: float | None = None
        self._pool = ThreadPoolExecutor(1, "layout-check") if background else None
        self._job: Future[LayoutChangedError | bool] | None = None
        self._misses = 0

    def __call__(self) -> bool:
        now = self._clock()
        if self._job is not None and self._job.done():
            job, self._job = self._job, None
            self._take(job.result(), now)
        if now >= self._next_at and self._job is None:
            self._next_at = now + LAYOUT_EVERY
            self._checks += 1
            # After a miss every part is looked at: the one that missed must fit again.
            grid = self._misses > 0 or self._checks % GRID_EVERY == 0
            if self._pool is None:
                self._take(self._miss(self._frame, grid), now)
            else:
                rgb = self._frame()
                self._job = self._pool.submit(self._miss, lambda: rgb, grid)
        return self._ok

    def _miss(self, frame: Callable[[], Any], grid: bool) -> LayoutChangedError | bool:
        """The miss, or :func:`check_layout`'s answer."""
        seen: list[Any] = []

        def look() -> Any:
            seen.append(frame())
            return seen[-1]

        try:
            return check_layout(self._profile, look, lambda _: None, grid=grid)
        except LayoutChangedError as miss:
            if self._ok:  # not every 0.4 s of a long pause: the first ones tell why
                self._save_shot(seen[-1])
            return miss

    def _save_shot(self, rgb: Any) -> None:
        """Save the picture that missed to ``LAYOUT_SHOTS_DIR``; never raises."""
        try:
            LAYOUT_SHOTS_DIR.mkdir(parents=True, exist_ok=True)
            path = LAYOUT_SHOTS_DIR / f"{datetime.now():%Y%m%d-%H%M%S.%f}.png"
            if not cv2.imwrite(str(path), np.ascontiguousarray(rgb[..., ::-1])):
                raise OSError(f"could not write {path}")
            logger.info("layout check: screenshot: %s", path)
            prune_pictures(LAYOUT_SHOTS_DIR, KEEP_LAYOUT_SHOTS)
        except (OSError, cv2.error):
            logger.exception("layout check: screenshot failed")

    def _take(self, answer: LayoutChangedError | bool, now: float) -> None:
        if answer is False and not self._ok:
            # Paused, and not seen this time: a grab mid-redraw (1 in 20 live) is no
            # proof it fits again; it resumed on the wrong layout (2027-01-02).
            self._next_at = now + LAYOUT_AGAIN
            return
        miss = answer if isinstance(answer, LayoutChangedError) else None
        self._misses = 0 if miss is None else self._misses + 1
        if miss is not None:
            self._next_at = now + LAYOUT_AGAIN
            if self._ok:
                logger.warning("layout check: miss %d: %s", self._misses, miss.why)
            if self._ok and not miss.sure and self._misses < LAYOUT_MISSES:
                return
        fits = miss is None
        if fits != self._ok:
            fit_msg = "Layout fits again, resuming"
            self._log(fit_msg if fits else f"{LAYOUT_CHANGED}, bot paused")
            self._lost_at = None if fits else now
        self._ok = fits

    def lost_for(self) -> float:
        """Seconds the layout has not fit with the client in front (0 while it fits).

        A window over the client fails the check too; that is no new layout.
        """
        # Read once: the bot thread clears it between a check and the subtraction
        # (TypeError float - None in the GUI poll, 2026-12-11 11:04).
        lost_at = self._lost_at
        if lost_at is None:
            return 0.0
        if not self._in_front():
            self._lost_at = self._clock()  # counts again from when it is in front
            return 0.0
        return self._clock() - lost_at


def watch_layout(
    profile: CalibrationProfile,
    frame: Callable[[], Any],
    log: Callable[[str], None],
    clock: Callable[[], float] = time.monotonic,
    in_front: Callable[[], bool] = lambda: True,
    background: bool = False,
) -> LayoutWatch:
    """A :class:`LayoutWatch` on *profile*."""
    return LayoutWatch(profile, frame, log, clock, in_front, background)


def editor_route() -> tuple[str, list[Waypoint], list[tuple[str, int]]] | None:
    """(route name, waypoint list, buy list) of the Cavebot tab, saved or not; the tab
    replaces this."""
    return None


def gui_bot_config(config_path: str | Path | None = None) -> BotConfig:
    """The real config as the GUI's bot runs it; live apply compares against this.

    The cavebot runs the Cavebot tab's waypoint and buy lists when it shows
    the picked route, not the route file.
    """
    real_config = load_real_config(config_path)
    shown = editor_route()
    cavebot = real_config.cavebot
    if cavebot is not None and shown is not None and shown[0] == cavebot.route.name and shown[1]:
        route = replace(cavebot.route, waypoints=list(shown[1]), buy=list(shown[2]))
        real_config = replace(real_config, cavebot=replace(cavebot, route=route))
    # F12 is the GUI's Start/Pause key, so the loop's F12 kill switch stays off.
    return replace(real_config, loop=replace(real_config.loop, enable_f12_monitor=False))


def build_gui_loop(
    *,
    hardware: HardwareController,
    state: WorldState,
    config_path: str | Path | None = None,
    calibration_file: Path | None = None,
    raise_client: bool = False,
    login: bool = True,
    recalibrate: bool = False,
) -> GameLoop:
    """Build the real bot loop for the GUI Start button (F-13).

    *raise_client* brings the game window to the front first; only a Start
    the owner clicked does that, never the background retries. Without
    *login* the first account is never typed in (a hold is active).

    Wires a real screen capture (frame provider + focus check) and every
    enabled decision module through :func:`moonlight.core.wiring.build_loop`. Never
    builds a bare ``GameLoop`` with no ``perceive`` (which stops on tick 1).

    Args:
        hardware: The shared hardware controller (owns the Arduino).
        state: The shared :class:`~moonlight.core.state.WorldState` to mutate.
        config_path: Path to the real config file; ``None`` uses the picked one.
        calibration_file: The calibration to use; ``None`` is ``data/calibration.json``.
        recalibrate: Search a new calibration even when the saved one fits.

    Raises:
        ValueError: When an area the bot needs is not on screen
            (:func:`start_calibration`).
        NoArduinoFoundError: When no Arduino is found and ``simulation`` is
            not enabled (F-13: no silent ``FakeInput``).
        ConfigError: When the real config fails validation.
        RuntimeError: When a calibration region is missing for an enabled
            module (raised by :func:`moonlight.core.wiring.build_loop`).
    """
    real_config = gui_bot_config(config_path)
    # Real screen capture: frame provider + focus check (F-13). Imported at
    # call time so importing this module never pulls in mss.
    from moonlight.perception.capture import ScreenCapture, default_backend

    # dxcam's camera is one per screen and shared, so only the bot uses it.
    capture = ScreenCapture(
        backend=default_backend(),
        window_title=real_config.window_title,
        own_picture=sys.platform == "linux",
    )
    try:
        loop = _build_on(
            capture,
            real_config,
            hardware,
            state,
            calibration_file,
            raise_client,
            login,
            recalibrate,
        )
    except BaseException:
        # doc: docs/prs/auto-calibration.md#x-connections
        # Each capture holds an X connection; Start retries every few seconds,
        # and unclosed ones filled the X server ("Maximum number of clients").
        capture.close()
        raise
    loop.on_shutdown.append(capture.close)
    return loop


def _build_on(
    capture: Any,
    real_config: BotConfig,
    hardware: HardwareController,
    state: WorldState,
    calibration_file: Path | None,
    raise_client: bool,
    login: bool = True,
    recalibrate: bool = False,
) -> GameLoop:
    """:func:`build_gui_loop` on an open *capture* (closed by the caller on failure)."""
    from moonlight.perception.capture import focus_window

    log = hardware.log.info if hardware.log is not None else logger.info
    # The capture reads the screen, so the bot's own window (where Start was
    # clicked) would cover the client and fail the layout check.
    if raise_client and focus_window(real_config.window_title):
        time.sleep(RAISE_WAIT)
    backend = None
    rotation = real_config.rotation
    if login and rotation is not None and rotation.accounts_file is not None:
        # doc: docs/prs/stamina-switch.md#login-on-start
        backend = make_backend(real_config, hardware)
        _login_first(real_config, capture, backend, log)
    # doc: docs/prs/auto-calibration.md#on-start
    profile = start_calibration(
        calibration_file or data_dir() / CALIBRATION_FILE,
        capture.get_frame,
        log,
        capture.is_focused,
        force=recalibrate,
    )  # before the Arduino opens
    not_shown = require_side_panel(capture.get_frame, real_config)
    backend = backend or make_backend(real_config, hardware)
    providers = capture_providers(capture, profile, real_config)
    watch = watch_layout(
        profile, capture.get_frame, log, in_front=capture.is_focused, background=True
    )
    providers["focus_check"] = watch
    loop = build_loop(
        real_config,
        profile,
        backend,
        state=state,
        client_is_foreground=capture.is_focused,
        **providers,
    )
    loop.layout_lost_for = watch.lost_for  # the GUI recalibrates on a lasting change
    if not_shown:
        logger.warning("start: %s", not_shown)
        if loop.modules.cavebot is not None:
            loop.modules.cavebot.notice = not_shown  # alerts the owner once
    return loop


def _quiet(backend: Any, on: bool) -> None:
    """Mute (or unmute) every command log in the wrapped *backend* chain."""
    while backend is not None:  # the wire wrappers keep the next one in .backend / .inner
        if "quiet" in vars(type(backend)):
            backend.quiet = on
        backend = vars(backend).get("backend") or vars(backend).get("inner")


def _in_game(capture: Any) -> bool:
    """The game shows: by the client's title, else by its HP bar on screen."""
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE

    by_title = WINDOWS.in_game(TIBIA_WINDOW_TITLE)
    if by_title is not None:
        return by_title
    try:
        return autofind.find_hp_bar(capture.get_frame()[..., ::-1]) is not None
    except Exception:  # noqa: BLE001 - no window yet / mid-redraw
        return False


def log_in(
    rotation: RotationConfig,
    capture: Any,
    backend: Any,
    log: Callable[[str], None],
    account: int | None = None,
) -> None:
    """Open Tibia and log an account's first character in (``login_on_start``).

    *account* is a line index of the accounts file from 0; None is the one
    the rotation left playing. Does nothing while the game shows.
    """
    import subprocess

    from moonlight.accounts.recorder import login_watchers
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE, focus_window
    from moonlight.scripts.rotation import login_on_start

    waiting_list, on_character_list = login_watchers(capture.get_frame)
    login_on_start(
        rotation,
        window_open=lambda: WINDOWS.open(TIBIA_WINDOW_TITLE),
        start_client=lambda exe: subprocess.Popen([str(exe)], cwd=Path(exe).parent),
        focus_client=lambda: focus_window(TIBIA_WINDOW_TITLE),
        in_game=lambda: _in_game(capture),
        press=backend.press_combo,
        quiet=lambda on: _quiet(backend, on),
        log_info=log,
        account=account,
        waiting_list=waiting_list,
        on_character_list=on_character_list,
        front=tibia_in_front,
    )


def tibia_in_front() -> bool:
    """The Tibia client is the window in front."""
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE

    return WINDOWS.focused(TIBIA_WINDOW_TITLE, lambda: WINDOWS.find(TIBIA_WINDOW_TITLE))


def bring_tibia_front(sleep: Callable[[float], None] = time.sleep) -> bool:
    """Focus the Tibia client when another window is in front; True once it is."""
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE, focus_window

    if tibia_in_front():
        return True
    if not focus_window(TIBIA_WINDOW_TITLE):
        return False
    sleep(0.5)
    return tibia_in_front()


# doc: docs/prs/daily-rewards.md#reward-run
def verified_click(
    backend: Any,
    cursor: Callable[[], tuple[int, int] | None],
    screen: tuple[int, int, int, int],
    sleep: Callable[[float], None] = time.sleep,
) -> Callable[[int, int], None]:
    """Click at a screen pixel only once the real cursor stands on it (within
    2 px): the move is retried, and a cursor that never gets there raises
    RuntimeError instead of clicking elsewhere (the calendar's Close was
    missed by 12 px, 2026-12-20)."""
    from moonlight.hardware.input import ABS_MAX

    left, top, width, height = screen

    def click(x: int, y: int) -> None:
        ax = ((x - left) * (ABS_MAX + 1) + width // 2) // width
        ay = ((y - top) * (ABS_MAX + 1) + height // 2) // height
        at: tuple[int, int] | None = None
        for _ in range(CLICK_TRIES):
            backend.mouse_to(ax, ay)
            sleep(0.2)
            at = cursor()
            if at is not None and abs(at[0] - x) <= 2 and abs(at[1] - y) <= 2:
                backend.click(ClickSide.LEFT)
                sleep(0.3)
                return
        raise RuntimeError(f"the cursor stopped at {at}, not on {x},{y}")

    return click


#: Moves before a click gives up on its spot.
CLICK_TRIES = 6


def reward_io(
    cfg: BotConfig,
    hardware: HardwareController,
    log: Callable[[str], None],
    stop: Callable[[], bool],
) -> tuple[Any, Callable[[], None]]:
    """The real :class:`~moonlight.accounts.rewards.RewardIO` (Arduino, screen,
    Tibia) and the call that releases it. The bot must not hold the Arduino.

    Raises:
        ValueError: When no accounts file is picked.
    """
    import mss
    import numpy as np

    from moonlight.accounts.recorder import accounts_path
    from moonlight.accounts.rewards import RewardIO
    from moonlight.core.wiring import _absolute_screen
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE, ScreenCapture
    from moonlight.perception.cursor import screen_cursor
    from moonlight.perception.stamina import StaminaReader
    from moonlight.scripts.rotation import RotationConfig

    path = accounts_path(cfg)
    if path is None:
        raise ValueError("no accounts file: pick one in the Rotation tab")
    kept = cfg.rotation if cfg.rotation is not None else cfg.off.get("rotation")
    rotation = replace(
        kept if isinstance(kept, RotationConfig) else RotationConfig(), accounts_file=path
    )
    screen = _absolute_screen()
    capture = ScreenCapture(window_title=cfg.window_title)
    sct = mss.MSS()
    backend = make_backend(cfg, hardware)
    region = dict(zip(("left", "top", "width", "height"), screen, strict=True))

    def grab() -> Any:
        return np.asarray(sct.grab(region))[..., 2::-1].copy()  # BGRA to RGB

    def close() -> None:
        try:
            backend.release_all()
        finally:
            capture.close()
            sct.close()

    io = RewardIO(
        log_in=lambda index: log_in(rotation, capture, backend, log, account=index),
        grab=grab,
        click=verified_click(backend, screen_cursor, screen),
        press=backend.press_combo,
        in_game=lambda: _in_game(capture),
        client_open=lambda: WINDOWS.open(TIBIA_WINDOW_TITLE),
        front=bring_tibia_front,
        read_stamina=lambda: StaminaReader(capture.get_frame).minutes(),
        logout_hotkey=rotation.logout_hotkey,
        stop=stop,
        log=log,
    )
    return io, close


def _login_first(cfg: BotConfig, capture: Any, backend: Any, log: Callable[[str], None]) -> None:
    """Open Tibia and log the first account in when the game does not show yet."""
    from moonlight.perception.capture import TIBIA_WINDOW_TITLE

    global _login_failed
    if WINDOWS.open(TIBIA_WINDOW_TITLE) and _in_game(
        capture
    ):  # logged in (by hand after a failed login, too)
        _login_failed = False
        return
    if _login_failed:
        raise RuntimeError("login failed before: log in by hand, then Start")
    assert cfg.rotation is not None
    _login_failed = True  # a failed login is never retried by itself (a wrong password)
    try:
        log_in(cfg.rotation, capture, backend, log)
    except ValueError:  # a bad accounts file: nothing was typed, fixing it is enough
        _login_failed = False
        raise
    _login_failed = False
    _take_rewards(cfg, backend, log)


def _take_rewards(cfg: BotConfig, backend: Any, log: Callable[[str], None]) -> None:
    """Take the reward of the calendar the login opened, and close it. A failure
    is only logged: the character is in the game."""
    import mss
    import numpy as np

    from moonlight.accounts.recorder import record_rewards
    from moonlight.core.wiring import _absolute_screen
    from moonlight.perception.cursor import screen_cursor
    from moonlight.scripts.login_calendar import run_now, take_rewards
    from moonlight.scripts.rotation import load_accounts, load_playing

    screen = _absolute_screen()
    click = verified_click(backend, screen_cursor, screen)
    region = dict(zip(("left", "top", "width", "height"), screen, strict=True))
    try:
        with mss.MSS() as sct:
            claimed = run_now(
                take_rewards(
                    lambda: np.asarray(sct.grab(region))[..., 2::-1].copy(),  # BGRA to RGB
                    lambda x, y: [lambda: click(x, y)],
                    lambda key: [lambda: backend.press_combo(key)],
                )
            )
        if claimed and cfg.rotation is not None and cfg.rotation.accounts_file is not None:
            accounts = load_accounts(cfg.rotation.accounts_file, at_least=1)
            record_rewards(accounts[load_playing(len(accounts))].login, claimed)
    except Exception as exc:  # noqa: BLE001 - see the docstring
        log(f"rewards: the calendar after the login failed: {exc!r}")


#: A Start login that failed; the retries do not type the password again.
_login_failed = False


def build_position_reader(
    state: WorldState,
    config_path: str | Path | None = None,
    calibration_file: Path | None = None,
) -> tuple[Callable[[], None], Callable[[], None]]:
    """One screen read into *state* for while the bot is stopped, and its close.

    It only captures the client, so the position stays current; it never
    opens the Arduino or sends input. The next Start searches near it. The
    caller calls the close when it drops the reader (its X connection).
    """
    from moonlight.perception.capture import ScreenCapture

    cfg = load_real_config(config_path)
    profile = load_profile(calibration_file)
    capture = ScreenCapture(window_title=cfg.window_title)
    try:
        return make_perceive(state, profile, capture.get_frame, start=state.position), capture.close
    except BaseException:
        capture.close()
        raise
