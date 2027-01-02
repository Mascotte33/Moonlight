"""Main app shell (T39) — the dark 10-tab customtkinter window.

Run with ``python -m moonlight.gui`` (see :mod:`moonlight.gui.__main__`).
The shell wires the shared :class:`~moonlight.gui.state_bridge.GuiContext`
(live WorldState, config store, hardware controller, log feed) into all ten
tabs and drives a Tk ``after``-based poller that refreshes every tab at
~10 Hz. The bot loop thread is started/stopped through the shared
:class:`~moonlight.gui.state_bridge.BotController` — the GUI itself is a
thin presentation layer and never reimplements bot logic.
"""

from __future__ import annotations

import argparse
import ctypes
import gc
import json
import logging
import logging.handlers
import math
import os
import signal
import sys
import threading
import time
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import Any

import customtkinter as ctk
from PIL import Image

from moonlight import x11
from moonlight.accounts.reward_request import take_request
from moonlight.calibration.tab import CalibrationTab
from moonlight.cavebot.map_tab import MapTab
from moonlight.cavebot.tab import CavebotTab
from moonlight.control.attach import attach
from moonlight.control.endpoints import Endpoints
from moonlight.control.server import ControlServer
from moonlight.control.standby import StandbyServer
from moonlight.core.loop import BotState, GameLoop
from moonlight.core.state import WorldState
from moonlight.core.wiring import sync_client_map
from moonlight.gui import theme, wheel
from moonlight.gui.dashboard_tab import DashboardTab
from moonlight.gui.diagnostics_tab import DiagnosticsTab
from moonlight.gui.extras_tab import AlarmsTab, ExtrasTab
from moonlight.gui.loop_factory import (
    build_gui_loop,
    build_position_reader,
    gui_bot_config,
    picked_config,
)
from moonlight.gui.rewards_runner import RewardsRunner
from moonlight.gui.rotation_tab import RotationTab
from moonlight.gui.settings_tab import SettingsTab
from moonlight.gui.state_bridge import (
    BotController,
    GuiContext,
    HardwareController,
    LogFeed,
    LogFeedHandler,
    topbar_text,
)
from moonlight.gui.status_tab import StatusTab
from moonlight.gui.sysinfo import cpu_percent, cpu_times, memory_text
from moonlight.gui.tab_base import Label, Tab, dot_color, health, set_bar, set_label
from moonlight.hardware.input import NoArduinoFoundError
from moonlight.hardware.tab import HardwareTab
from moonlight.healing.tab import HealingTab
from moonlight.scripts.tab import ScriptsTab
from moonlight.targeting.tab import TargetingTab

#: Poller period in ms (10 Hz — light enough for a low-spec laptop).
POLL_MS = 100
RETRY_S = 5.0  # seconds between tries to start a bot that is down
ARDUINO_RETRY_S = 30.0  # seconds between tries while no Arduino answers
RECALIBRATE_AFTER_S = 15.0  # s a changed layout pauses the bot before it calibrates again
#: The same with monsters near while healing goes on: the restart does not heal (~3 s).
#: Not for ever: until it calibrates again the bot does not fight back.
RECALIBRATE_IN_FIGHT_S = 60.0
#: s between timed recalibrations, done at a calm moment (owner 2026-12-09)
RECALIBRATE_EVERY_S = 300.0
WATCH_S = 0.2  # seconds between position reads while the bot is stopped
_VK_F12 = 0x7B
logger = logging.getLogger("moonlight.gui.app")
_f12_was_down = False


def nav_colors(active: bool) -> dict[str, str]:
    """Sidebar button colors: the shown tab's entry is highlighted."""
    return {
        "fg_color": theme.MANA if active else "transparent",
        "text_color": theme.NIGHT if active else theme.TEXT_DIM,
        "hover_color": theme.MANA_HOVER if active else theme.HOVER,
    }


def f12_pressed() -> bool:
    """True once per F12 press, in any window.

    Windows won't hand F12 to ``RegisterHotKey`` (it is reserved for
    debuggers), so the poller reads the key state instead. Bit 0 means
    "pressed since the last call", which catches taps shorter than a poll.
    X11 has no such bit, so Linux catches the rising edge between polls.
    """
    global _f12_was_down
    if sys.platform == "linux":
        down = x11.vk_down(_VK_F12)
        pressed, _f12_was_down = down and not _f12_was_down, down
        return pressed
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(_VK_F12) & 1)


# doc: docs/prs/gui-log.md#crashes-to-the-log
def log_crashes() -> None:
    """Write an uncaught error of any thread to the log (bot.log and the GUI).

    There is no console window to show a traceback, so nothing is lost.
    """
    crash = logging.getLogger("moonlight.crash")

    def main_thread(kind: Any, error: Any, trace: Any) -> None:
        crash.critical("crash", exc_info=(kind, error, trace))

    def other_thread(args: threading.ExceptHookArgs) -> None:
        name = args.thread.name if args.thread is not None else "?"
        crash.critical("crash in thread %s", name, exc_info=args.exc_value)

    sys.excepthook = main_thread
    threading.excepthook = other_thread


def _outer(page: ctk.CTkFrame | ctk.CTkScrollableFrame) -> tk.Frame:
    """The widget placed in the content area (a scrollable frame sits in a frame)."""
    outer: tk.Frame = getattr(page, "_parent_frame", page)
    return outer


SIDEBAR_WIDTH = 200

#: Top-bar state dot color per state text.
STATE_COLORS = {
    "Running": theme.LIFE,
    "Paused": theme.AMBER,
    "Waiting for game": theme.AMBER,
    "Stopped": theme.TEXT_MUTED,
}

#: The tabs in display order.
# doc: docs/prs/profiles.md#layout
TAB_ORDER = (
    DashboardTab,
    CavebotTab,
    ScriptsTab,
    RotationTab,
    MapTab,
    HealingTab,
    TargetingTab,
    ExtrasTab,
    AlarmsTab,
    HardwareTab,
    SettingsTab,
    StatusTab,
    CalibrationTab,
    DiagnosticsTab,
)

__all__ = [
    "GuiApp",
    "POLL_MS",
    "TAB_ORDER",
    "main",
]


#: The moon-eye logo (owner 2026-11-04): white on clear for the sidebar ...
LOGO = Path(__file__).with_name("logo.png")
#: ... and white on black for the window and taskbar.
ICON = Path(__file__).with_name("icon.ico")


class GuiApp:
    """customtkinter shell hosting the tabs and the state poller."""

    def __init__(
        self,
        start_bot: bool = False,
        log: LogFeed | None = None,
        open_route_on_map: str | None = None,
        control: bool = False,
        pc_silent_after: float | None = None,
        hp_critical_below: float | None = None,
    ) -> None:
        theme.apply()
        self.control = control
        self.pc_silent_after = pc_silent_after
        self.hp_critical_below = hp_critical_below

        self.state = WorldState()
        self.log = log or LogFeed()
        self.hardware = HardwareController(log=self.log)
        self.ctx = GuiContext(
            state=self.state,
            hardware=self.hardware,
            log=self.log,
        )
        self.ctx.on_config_change = self.apply_config

        if sys.platform == "win32":
            # Its own taskbar button with the Moonlight icon, not pythonw's.
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("moonlight.bot")
        self.root = ctk.CTk()
        self.root.title("MOONLIGHT — Tibia automation")
        if sys.platform == "win32":
            self.root.iconbitmap(default=str(ICON))  # also replaces customtkinter's icon
        self.root.geometry("1100x740")
        self.root.minsize(880, 580)

        self._build_topbar()
        self._build_bottombar()

        body = ctk.CTkFrame(self.root, fg_color="transparent", corner_radius=0)
        body.pack(fill="both", expand=True, pady=(6, 0))
        sidebar = ctk.CTkFrame(body, width=SIDEBAR_WIDTH, fg_color=theme.NIGHT, corner_radius=0)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        ctk.CTkFrame(body, width=1, fg_color=theme.RAISED, corner_radius=0).pack(
            side="left", fill="y"
        )
        ctk.CTkLabel(  # a CTkLabel: tab_base.Label shows no picture
            sidebar,
            text=" MOONLIGHT",
            image=ctk.CTkImage(Image.open(LOGO), size=(36, 36)),
            compound="left",
            font=ctk.CTkFont(size=theme.SIZE_HEADING, weight="bold"),
            text_color=theme.TEXT,
        ).pack(anchor="w", padx=theme.PAD, pady=(theme.PAD, theme.GAP))
        content = ctk.CTkFrame(body, fg_color="transparent", corner_radius=0)
        content.pack(side="left", fill="both", expand=True, padx=10, pady=(0, 10))

        self.tabs: dict[str, Tab] = {}
        self._pages: dict[str, ctk.CTkFrame | ctk.CTkScrollableFrame] = {}
        self._nav: dict[str, ctk.CTkButton] = {}
        #: The shown tab; only it is polled (a redraw of a hidden tab is wasted).
        self._current = ""
        for tab_cls in TAB_ORDER:
            tab = tab_cls(self.ctx)
            title = tab.title
            frame = ctk.CTkScrollableFrame if tab.scrolls else ctk.CTkFrame
            page = frame(content, fg_color="transparent")
            page.grid_columnconfigure(0, weight=1)
            page.grid_rowconfigure(0, weight=1)
            tab.build(page)
            self.tabs[title] = tab
            self._pages[title] = page
            self._nav[title] = ctk.CTkButton(
                sidebar,
                text=title,
                anchor="w",
                height=32,
                corner_radius=theme.RADIUS_CONTROL,
                font=ctk.CTkFont(size=theme.SIZE_BODY),
                command=lambda t=title: self.select_tab(t),
                **nav_colors(active=False),
            )
            self._nav[title].pack(fill="x", padx=theme.UNIT * 2, pady=1)
        map_tab, cavebot_tab = self.tabs["Map"], self.tabs["Cavebot"]
        assert isinstance(map_tab, MapTab) and isinstance(cavebot_tab, CavebotTab)
        map_tab.editor = cavebot_tab  # one route, edited from both tabs
        if open_route_on_map is None:
            self.select_tab(next(iter(self.tabs)))
        else:
            cavebot_tab.open_route(open_route_on_map)
            self.select_tab("Map")
        self._size = (0, 0)
        self.root.bind("<Configure>", self._resized, add="+")
        # doc: docs/prs/gui-smooth.md#linux-wheel
        wheel.install(self.root)  # every scrollable list, pop-ups included

        # doc: docs/prs/pause-stop.md#stop-reads-only
        #: Stop or the kill switch: the bot only reads the screen until Start.
        self._held = control or not start_bot
        #: Pause: the bot runs without cavebot and targeting until Start.
        self._retry_at = 0.0
        #: A profile the bot thread asked for (cavebot_rotate); the poll applies it.
        self._profile_request: str | None = None
        self._start_error = ""
        #: When the running bot last calibrated; the next start searches anew when due.
        self._calibrated_at = time.monotonic()
        self._recalibrate = False
        self._standby = self._serve_standby()
        # doc: docs/prs/daily-rewards.md#button
        self.rewards = RewardsRunner(self._reward_work)
        self.ctx.claim_rewards = self.claim_rewards
        take_request()  # a request left before the app opened is stale
        f12_pressed()  # drop a press from before the app opened
        self._closing = threading.Event()
        threading.Thread(target=self._watch_position, name="position", daemon=True).start()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(POLL_MS, self._poll)

    def select_tab(self, title: str) -> None:
        """Raise ``title``'s page, highlight its sidebar entry and refresh it.

        Only the two sidebar buttons that change are restyled (a button
        redraw is slow; all nine cost about 50 ms a switch).
        """
        if title == self._current:
            return
        # Pages stay stacked (a switch is a lift), until the window is resized:
        # then the hidden ones are taken out, so a resize redraws one tab, not
        # ten (2.2 s a resize step with ten, 0.4-0.6 s with one; 2026-10-31).
        page = self._pages[title]
        tk.Place.place_configure(_outer(page), x=0, y=0, relwidth=1, relheight=1)
        page.lift()
        if self._current:
            self._nav[self._current].configure(**nav_colors(active=False))
        self._nav[title].configure(**nav_colors(active=True))
        self._current = title
        try:
            self.tabs[title].on_poll(self.ctx.state.snapshot())
        except Exception as exc:  # noqa: BLE001 - a bad tab must not block the switch
            self.log.warn(f"poll error: {exc!r}")

    # doc: docs/prs/gui-log.md#resize-one-tab
    def _resized(self, event: tk.Event) -> None:
        """The window changed size: take the hidden pages out until shown again."""
        if event.widget is not self.root or (event.width, event.height) == self._size:
            return
        self._size = (event.width, event.height)
        for title, page in self._pages.items():
            if title != self._current:
                tk.Place.place_forget(_outer(page))

    # -- header / bot control ----------------------------------------------

    def _build_topbar(self) -> None:
        bar = ctk.CTkFrame(self.root, corner_radius=0, fg_color=theme.PANEL)
        bar.pack(fill="x")
        ctk.CTkFrame(self.root, height=1, fg_color=theme.RAISED, corner_radius=0).pack(fill="x")
        mono = ctk.CTkFont(family=theme.MONO, size=theme.SIZE_BODY)
        pad = theme.PAD

        def vital(name: str, color: str) -> tuple[ctk.CTkProgressBar, ctk.CTkLabel]:
            Label(bar, text=name, font=mono).pack(side="left", padx=(pad, theme.UNIT), pady=pad)
            progress = ctk.CTkProgressBar(bar, width=120, progress_color=color)
            progress.set(0)
            progress.pack(side="left")
            pct = ctk.CTkLabel(bar, text="0%", width=40, font=mono)
            pct.pack(side="left", padx=(theme.UNIT, theme.GAP))
            return progress, pct

        self.bar_hp, self.lbl_hp = vital("HP", theme.LIFE)
        self.bar_mp, self.lbl_mp = vital("MP", theme.MANA)

        buttons = (
            ("■ Stop", self.stop_bot, theme.BLOOD, theme.BLOOD_HOVER),
            ("⏸ Pause", self.pause_bot, theme.AMBER, theme.AMBER_HOVER),
            ("▶ Start", self.resume_bot, theme.LIFE, theme.LIFE_HOVER),
        )
        made: list[ctk.CTkButton] = []
        self._btn_colors: dict[ctk.CTkButton, tuple[str, str]] = {}
        for text, command, color, hover in buttons:
            btn = ctk.CTkButton(
                bar,
                text=text,
                command=command,
                width=90,
                fg_color=color,
                hover_color=hover,
                text_color=theme.NIGHT,
            )
            btn.pack(side="right", padx=(0, theme.UNIT if made else theme.GAP))
            self._btn_colors[btn] = (color, hover)
            made.append(btn)
        self.btn_stop, self.btn_pause, self.btn_start = made
        self.lbl_state = Label(bar, text="Stopped", font=mono)
        self.lbl_state.pack(side="right", padx=(theme.UNIT, pad))
        self.lbl_dot = Label(bar, text="●", text_color=theme.TEXT_MUTED)
        self.lbl_dot.pack(side="right")

    def _build_bottombar(self) -> None:
        bar = ctk.CTkFrame(self.root, corner_radius=0, fg_color=theme.PANEL)
        bar.pack(side="bottom", fill="x")
        ctk.CTkFrame(self.root, height=1, fg_color=theme.RAISED, corner_radius=0).pack(
            side="bottom", fill="x"
        )
        mono = ctk.CTkFont(family=theme.MONO, size=theme.SIZE_TITLE)
        self._dots: dict[str, Label] = {}
        for name, _ in health(WorldState(), False, False):
            self._dots[name] = Label(bar, text=f"● {name}", font=mono, text_color=theme.TEXT_MUTED)
            self._dots[name].pack(side="left", padx=(theme.PAD, 0), pady=theme.UNIT)
        self.lbl_mem = Label(bar, text="MEM —", font=mono)
        self.lbl_mem.pack(side="right", padx=theme.PAD)
        self.lbl_cpu = Label(bar, text="CPU 0%", font=mono)
        self.lbl_cpu.pack(side="right")
        self._res_t = time.monotonic()
        self._cpu = cpu_times()

    def _update_bottombar(self) -> None:
        snap = self.ctx.state.snapshot()
        for name, ok in health(snap, self.hardware.backend is not None, self.ctx.bot_running()):
            set_label(self._dots[name], color=dot_color(ok))
        now = time.monotonic()
        if now - self._res_t >= 1.0:  # CPU/MEM refresh about once a second
            cpu = cpu_times()
            text = (
                "—" if cpu is None or self._cpu is None else (f"{cpu_percent(self._cpu, cpu):.0f}%")
            )
            self.lbl_cpu.configure(text=f"CPU {text}")
            self.lbl_mem.configure(text=f"MEM {memory_text()}")
            self._res_t, self._cpu = now, cpu

    def pause_bot(self) -> None:
        """Pause: cavebot and targeting stop; refill, healing, spells and alarms go on.

        With ``--control`` it turns live mode off instead: nothing is pressed until Start.
        """
        logger.info("Pause on (Pause button or F12)")
        self.ctx.paused = True
        ctrl = self.ctx.controller
        if ctrl is not None:
            ctrl.loop.paused = True
            if ctrl.server is not None:
                ctrl.loop.end_live_mode("Pause in the bot window")
        self._update_topbar()

    def resume_bot(self) -> None:
        """Start button and F12: undo the last Pause or Stop; heals only under ``hp_critical``.

        The only place that turns live mode on: a person at the machine pressed it.
        """
        if self.rewards.running:
            logger.warning("Start refused: the daily reward run is going (Stop ends it)")
            return
        ctrl = self.ctx.controller
        if ctrl is None or not self.ctx.bot_running():
            self._held = self.ctx.paused = False
            self.start_bot(resume=ctrl is not None, raise_client=True)
            return
        refused = ctrl.server.rules.refusal() if ctrl.server is not None else None
        if refused is not None:
            logger.warning("Start refused: %s", refused)
            return
        was_stopped = self._held
        self.apply_config()  # waypoints edited while paused take effect
        ctrl = self.ctx.controller or ctrl
        if ctrl.server is not None:
            ctrl.loop.live_mode = True
            refused = ctrl.server.rules.resume(ctrl.loop)
            if refused is not None:
                ctrl.loop.end_live_mode("Start refused")
                logger.warning("Start refused: %s", refused)
                return
        else:
            ctrl.loop.healing_only = False
            ctrl.loop.stopped = False
        self._held = self.ctx.paused = False
        cavebot = ctrl.loop.all_modules.cavebot
        if was_stopped and cavebot is not None:
            cavebot.start(nearest=True)  # the character may have moved meanwhile
        ctrl.loop.paused = False
        self._update_topbar()

    def apply_config(self, restart: bool = False) -> None:
        """Hand the picked config to the running bot (live apply).

        Module settings swap in place; anything else (port, window, tick
        rate, a module switched on or off, or *restart*) restarts the bot,
        which releases all keys first. A refused config is logged and the
        bot keeps going.
        """
        # doc: docs/prs/gui-calibration.md#live-apply
        ctrl = self.ctx.controller
        if ctrl is None or not self.ctx.bot_running() or ctrl.loop.reconfigure is None:
            return
        try:
            if not restart and ctrl.loop.reconfigure(gui_bot_config()):
                return
        except Exception as exc:  # noqa: BLE001 - keep the last good modules
            self.log.error(f"settings not applied: {exc!r}")
            return
        self.log.info("settings changed, restarting the bot")
        ctrl.stop("calibration saved" if restart else "settings need a restart")
        self.start_bot(resume=True)

    def start_bot(self, *, resume: bool = False, raise_client: bool = False) -> None:
        """Start the real bot loop through :mod:`moonlight.core.wiring` (F-13).

        Builds the loop via :func:`moonlight.gui.loop_factory.build_gui_loop`,
        which wires a real screen capture (frame provider + focus check) and
        every enabled decision module — never a bare :class:`GameLoop`
        without ``perceive`` (which would stop on the first tick). It reads only
        ``moonlight_config.json``; a missing Arduino requires its explicit
        ``simulation`` flag. There is no silent :class:`FakeInput` fallback (F-13).
        While Stop holds the bot, it starts stopped: reading only.
        """
        if self.ctx.bot_running():
            return
        if raise_client and self._standby is not None:
            self._standby.stop_command = None
        self._retry_at = time.monotonic() + RETRY_S
        try:
            loop = build_gui_loop(
                hardware=self.hardware,
                state=self.state,
                raise_client=raise_client,
                login=not self._held and (raise_client or not self.control),
                recalibrate=self._recalibrate,
            )
        except Exception as exc:  # noqa: BLE001 - report, don't crash the app
            if self._recalibrate:
                # The timed one is optional: the saved calibration still works
                # (owner 2026-12-15: an unread cap stopped the bot all night).
                logger.warning("timed recalibration failed (%r): starting on the saved one", exc)
                self._recalibrate = False
                self.start_bot(resume=resume, raise_client=raise_client)
                return
            if isinstance(exc, NoArduinoFoundError):
                self._retry_at = time.monotonic() + ARDUINO_RETRY_S
            if repr(exc) != self._start_error:  # the retry repeats it every few seconds
                logger.error("could not start bot: %r", exc)  # the GUI log and bot.log
                if isinstance(exc, NoArduinoFoundError):
                    logger.info("trying the Arduino again every %.0f s", ARDUINO_RETRY_S)
            self._start_error = repr(exc)
            return
        self._start_error = ""
        self._calibrated_at, self._recalibrate = time.monotonic(), False
        if loop.modules.cavebot is not None:
            # doc: docs/prs/profiles.md#resume-place
            # Every start goes on where the bot was; a fresh one began at
            # waypoint 0 and skipped the lap's refill check.
            loop.modules.cavebot.start(nearest=True)
            # A pressed Refill now outlives a restart (timed recalibration, 2026-12-09).
            old_cavebot = (
                None if self.ctx.controller is None else self.ctx.controller.loop.modules.cavebot
            )
            if self.ctx.refill_pending or (old_cavebot is not None and old_cavebot.refill_now):
                loop.modules.cavebot.refill_now = True
            self.ctx.refill_pending = False
        # doc: docs/prs/profiles.md#level-pick
        scripts = loop.modules.scripts
        if scripts is not None:
            scripts.profile_name = lambda: picked_config().stem
            scripts.switch_profile = self._ask_profile
        if self.ctx.controller is not None:  # a restart keeps the time stood in one place
            loop.stuck_watch = self.ctx.controller.loop.stuck_watch
        loop.paused = self.ctx.paused  # a restart keeps a Pause
        loop.stopped = self._held  # and a Stop
        old = self.ctx.controller
        if old is not None and old.server is not None:
            old.server.close()
        standby, self._standby = self._standby, None
        if standby is not None:
            standby.close()
        self.ctx.controller = BotController(loop, log=self.log, server=self._control(loop))
        try:
            self.ctx.controller.start()
        except RuntimeError as exc:
            logger.error("could not start the control server: %s", exc)
            return
        server = self.ctx.controller.server
        if standby is not None and standby.stop_command is not None and server is not None:
            server.handle(
                json.dumps(
                    {"schema_version": 1, "id": "standby", "cmd": standby.stop_command}
                ).encode()
            )
        self._update_topbar()

    def _serve_standby(self) -> StandbyServer | None:
        """With ``--control``, the control socket and READY=1 before the first calibration."""
        if not self.control:
            return None
        standby = StandbyServer(Endpoints.default(), self.hardware.release_all)
        try:
            standby.start()
        except RuntimeError as exc:
            logger.error("could not start the control server: %s", exc)
            return None
        return standby

    def _control(self, loop: GameLoop) -> ControlServer | None:
        """The control server when ``--control`` is on; it starts the bot held."""
        if not self.control:
            return None

        def reload() -> bool:
            return loop.reconfigure is not None and loop.reconfigure(gui_bot_config())

        return attach(
            loop,
            pc_silent_after=self.pc_silent_after,
            hp_critical_below=self.hp_critical_below,
            reload=reload,
            other_input=lambda: self.rewards.running,
        )

    # doc: docs/prs/daily-rewards.md#button
    def claim_rewards(self) -> str | None:
        """Start the daily reward run; why not, when it cannot start.

        Only while Stop holds the bot: the bot is stopped to free the Arduino
        and starts again, still stopped, once the run ends.
        """
        if self.rewards.running:
            return "the reward run is going already"
        if not self._held or self.ctx.paused:
            return "press Stop first: the bot is hunting"
        ctrl = self.ctx.controller
        if ctrl is not None and self.ctx.bot_running():
            ctrl.stop("daily rewards")
        self.log.info("rewards: starting the daily reward run")
        self.rewards.start(self._reward_log)
        self._update_topbar()
        return None

    def _reward_log(self, line: str) -> None:
        logger.info("%s", line)
        self.log.info(line)

    def _reward_work(self, stop: Callable[[], bool], log_line: Callable[[str], None]) -> None:
        """The run itself, on the rewards thread; it owns the Arduino meanwhile."""
        from moonlight.accounts.recorder import accounts_path
        from moonlight.accounts.rewards import run_rewards
        from moonlight.gui.loop_factory import load_real_config, reward_io

        cfg = load_real_config()
        try:
            io, close = reward_io(cfg, self.hardware, log_line, stop)
        except (ValueError, RuntimeError) as exc:
            log_line(f"rewards: could not start: {exc}")
            return
        try:
            path = accounts_path(cfg)
            assert path is not None  # reward_io checked it
            run_rewards(io, path)
        finally:
            close()
            self._retry_at = 0.0  # the bot comes back (stopped) at once

    def _ask_profile(self, name: str) -> None:
        """From the bot thread: switch to profile *name* on the next poll."""
        self._profile_request = name

    def stop_bot(self) -> None:
        """Stop: nothing is pressed (healing, spells, alarms too) until Start.

        The bot keeps reading the screen and the Arduino stays connected.
        A reward run going is ended (it logs out and closes Tibia first).
        """
        self.rewards.stop()
        self._held = True
        self.ctx.paused = False
        ctrl = self.ctx.controller
        if ctrl is not None:
            ctrl.loop.paused = False
            if ctrl.server is not None:
                ctrl.loop.hold("Stop in the bot window")
            else:
                ctrl.loop.stopped = True
        self._update_topbar()

    def _update_topbar(self) -> None:
        ctrl = self.ctx.controller
        running = self.ctx.bot_running() and not self._held
        snap = self.ctx.state.snapshot()
        hp, mp, state = topbar_text(
            snap, running, ctrl.state if ctrl is not None else None, self.ctx.paused
        )
        set_bar(self.bar_hp, snap.hp_percent / 100)
        set_bar(self.bar_mp, snap.mp_percent / 100)
        set_label(self.lbl_hp, hp)
        set_label(self.lbl_mp, mp)
        set_label(self.lbl_state, state)
        set_label(self.lbl_dot, color=STATE_COLORS[state])
        rewards = self.rewards.running
        self.ctx.rewards_running = rewards
        self.ctx.rewards_ready = self._held and not self.ctx.paused and not rewards
        enabled = {
            self.btn_start: (not running or self.ctx.paused or self._live_mode_off())
            and not rewards,
            self.btn_pause: running and not self.ctx.paused,
            self.btn_stop: running or rewards,
        }
        for btn, on in enabled.items():
            btn_state = "normal" if on else "disabled"
            if btn.cget("state") != btn_state:  # a button redraw is the slowest part
                btn.configure(state=btn_state, **theme.button_colors(on, *self._btn_colors[btn]))

    def _live_mode_off(self) -> bool:
        """A remote resume runs the bot without input: Start must stay clickable."""
        ctrl = self.ctx.controller
        return ctrl is not None and ctrl.server is not None and not ctrl.loop.live_mode

    # -- poll loop -----------------------------------------------------------

    def _poll(self) -> None:
        """One poller pass: snapshot the state and refresh every tab."""
        try:
            self._follow_remote()
            if f12_pressed():
                logger.info("F12 pressed")
                if self.rewards.running:
                    self.rewards.stop()
                else:
                    self.resume_bot() if self._held or self.ctx.paused else self.pause_bot()
            if take_request():
                # doc: docs/prs/daily-rewards.md#ask-claude
                refused = self.claim_rewards()
                if refused is not None:
                    self.log.warn(f"rewards: not started: {refused}")
            name, self._profile_request = self._profile_request, None
            if name is not None:
                logger.info("profile: switching to %s", name)
                self.log.info(f"profile: switching to {name}")
                self.ctx.pick_config(name)  # applies it to the running bot
            self._keep_running()
            snap = self.ctx.state.snapshot()
            for title, tab in self.tabs.items():
                if title == self._current or tab.polls_hidden:
                    tab.on_poll(snap)
            self._update_topbar()
            self._update_bottombar()
        except Exception as exc:  # noqa: BLE001 - the poller must survive
            logger.warning("poll error: %r", exc, exc_info=True)
            self.log.warn(f"poll error: {exc!r}")
        finally:
            try:
                self.root.after(POLL_MS, self._poll)
            except ctk.TclError:  # window destroyed mid-schedule
                pass

    def _follow_remote(self) -> None:
        """With ``--control``, Stop and Start follow the loop a remote command changed."""
        ctrl = self.ctx.controller
        if self.control and ctrl is not None and self.ctx.bot_running():
            self._held = ctrl.loop.stopped

    def _keep_running(self) -> None:
        """Start the bot when it is down: active, or reading only while Stop holds it.

        A remote stop or estop sticks: only the owner's Start builds the bot again.
        """
        if self.rewards.running:
            return  # it holds the Arduino; the bot starts again after it
        ctrl = self.ctx.controller
        if ctrl is not None and ctrl.server is not None and ctrl.server.stop_commanded:
            self._held = True
            return
        if self._standby is not None and self._standby.stop_commanded:
            self._held = True
            return
        if ctrl is not None and (ctrl.loop.kill_switch_active or ctrl.loop.died):
            self._held = True  # restart reading only; Start hunts again
        if ctrl is not None and self.ctx.bot_running() and ctrl.loop.paused:
            self.ctx.paused = True  # stuck: the loop paused itself
        if (
            ctrl is not None
            and self.ctx.bot_running()
            and self._layout_lost(ctrl.loop)
            and not self._fight_waits(ctrl.loop, self.ctx.state.snapshot())
        ):
            # A start calibrates again when the client no longer fits the saved one.
            self.log.info("layout changed, calibrating again")
            ctrl.stop("layout changed")
            self._retry_at = 0.0
        elif ctrl is not None and self.ctx.bot_running() and self._recalibration_due(ctrl.loop):
            # doc: docs/prs/auto-calibration.md#timed-recalibration
            self.log.info("timed recalibration, calibrating again")
            ctrl.stop("timed recalibration")
            self._recalibrate, self._retry_at = True, 0.0
        if self.ctx.bot_running() or time.monotonic() < self._retry_at:
            return
        self.start_bot(resume=ctrl is not None)

    def _recalibration_due(self, loop: Any) -> bool:
        """Five minutes since the last calibration, at a calm moment: hunting or
        walking, no monster on screen, no script, on a plain walk waypoint
        (never in a depot, an NPC talk or a fight) and Tibia in front (owner
        2026-12-14: the restart raised Tibia and closed the GUI's route list)."""
        if time.monotonic() - self._calibrated_at < RECALIBRATE_EVERY_S:
            return False
        if loop.paused or loop.stopped:
            return False
        if loop.current_state not in (BotState.MOVE, BotState.IDLE):
            return False
        snap = self.ctx.state.snapshot()
        if snap.monsters:
            return False
        if not snap.client_focused:
            return False  # the owner is in another window: the restart would raise Tibia over it
        scripts, cavebot = loop.modules.scripts, loop.modules.cavebot
        if scripts is not None and scripts.running is not None:
            return False
        if cavebot is None:
            return True
        wps = cavebot.route.waypoints
        return bool(
            0 <= cavebot.route.current < len(wps)
            and wps[cavebot.route.current].action in ("walk", "node")
        )

    @staticmethod
    def _layout_lost(loop: Any) -> bool:
        """The layout has not fit for a while, outside an account switch (login screens)."""
        scripts = loop.modules.scripts
        if scripts is not None and scripts.switching_account:
            return False
        return bool(loop.layout_lost_for() >= RECALIBRATE_AFTER_S)

    @staticmethod
    def _fight_waits(loop: Any, snap: Any) -> bool:
        """Monsters were near when the layout was lost and healing goes on: not now."""
        healing = snap.bars_ok and loop.modules.healing is not None
        return bool(healing and snap.monsters and loop.layout_lost_for() < RECALIBRATE_IN_FIGHT_S)

    def _watch_position(self) -> None:
        """Keep reading the position while the bot is stopped (screen only)."""
        perceive: Callable[[], None] | None = None
        close: Callable[[], None] = lambda: None  # noqa: E731
        retry_at = 0.0
        while not self._closing.wait(WATCH_S):
            if self.ctx.bot_running():
                if perceive is not None:  # the next stop starts from the bot's last position
                    close()  # doc: docs/prs/auto-calibration.md#x-connections
                    perceive = None
                continue
            if perceive is None:
                if time.monotonic() < retry_at:
                    continue
                try:
                    perceive, close = build_position_reader(self.state)
                except Exception:  # noqa: BLE001 - no profile or window yet; try again
                    retry_at = time.monotonic() + RETRY_S
                    continue
            perceive()
        close()

    def on_close(self) -> None:
        """Window close: stop the bot and close hardware."""
        self._closing.set()
        if self.rewards.running:
            self.rewards.stop()
            self.rewards.join(timeout=60)  # it logs out and closes Tibia first
        try:
            if self._standby is not None:
                self._standby.close()
            if self.ctx.controller is not None:
                self.ctx.controller.stop("window closed")
            self.hardware.disconnect()
        finally:
            self.root.destroy()


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """The GUI's command line options."""
    parser = argparse.ArgumentParser(
        prog="python -m moonlight.gui",
        description=(
            "MOONLIGHT Tibia bot GUI — dark 10-tab customtkinter control "
            "panel (dashboard, settings, cavebot, healing, targeting, "
            "spell attack, hardware, recorder, status, diagnostics)."
        ),
    )
    parser.add_argument(
        "--start",
        action="store_true",
        help="start the bot loop right away (by default the GUI opens Stopped)",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="open minimized, so the window does not cover the client",
    )
    parser.add_argument(
        "--route",
        dest="open_route_on_map",
        metavar="NAME",
        help="make route NAME the cavebot route and open the Map tab on it",
    )
    parser.add_argument(
        "--control",
        action="store_true",
        help="serve the control socket for Moonlight Control; the bot starts held and "
        "presses nothing until Start in this window",
    )
    parser.add_argument(
        "--pc-silent-after",
        type=_positive,
        metavar="S",
        help="with --control: hold the bot when no command arrived for S seconds",
    )
    parser.add_argument(
        "--hp-critical-below",
        type=_percent,
        metavar="PCT",
        help="with --control: below PCT %% HP only heal (no attack, no walking)",
    )
    args = parser.parse_args(argv)
    if not args.control and (args.pc_silent_after or args.hp_critical_below):
        parser.error("--pc-silent-after and --hp-critical-below need --control")
    return args


def _positive(text: str) -> float:
    value = float(text)
    if not (math.isfinite(value) and value > 0):
        raise argparse.ArgumentTypeError(f"{text} is not a number > 0")
    return value


def _percent(text: str) -> float:
    value = _positive(text)
    if value > 100:
        raise argparse.ArgumentTypeError(f"{text} is not a percent in (0, 100]")
    return value


GC_EVERY_MS = 1000  # the GUI thread's garbage collection turn


def collect_on_gui_thread(root: Any) -> None:
    """Run Python's garbage collection on the GUI thread only.

    A collection on the bot thread freed a Tk font there; ``Font.__del__``
    waits for the GUI thread, which waited for the state lock the bot thread
    held: the bot froze for 20 min (owner 2026-12-13). Automatic collection
    is off; the GUI collects every ``GC_EVERY_MS`` instead.
    """
    gc.disable()

    def collect() -> None:
        gc.collect()
        root.after(GC_EVERY_MS, collect)

    root.after(GC_EVERY_MS, collect)


def close_on_sigterm(app: Any) -> None:
    """SIGTERM (systemd stop) closes the window: the bot stops and releases every input."""

    def on_sigterm(_signum: int, _frame: object) -> None:
        app.root.after(0, app.on_close)

    signal.signal(signal.SIGTERM, on_sigterm)


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m moonlight`` / ``python -m moonlight.gui``.

    ``--help`` prints usage and exits 0 without creating any window.
    """
    args = parse_args(argv)

    # doc: docs/prs/gui-log.md#bot-log-in-the-gui
    # No console window: the lines it showed go to the GUI's log (debug only to the file).
    feed = LogFeed()
    logging.getLogger().addHandler(LogFeedHandler(feed))
    log_crashes()
    # Keys sent or dropped and why the cavebot attacks, for diagnosing in game.
    Path("logs").mkdir(exist_ok=True)
    # Rotating, so the log of the run before a restart is still there.
    file = logging.handlers.RotatingFileHandler(
        "logs/bot.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8"
    )
    file.setFormatter(logging.Formatter("%(asctime)s %(name)s %(message)s"))
    logging.getLogger("moonlight").addHandler(file)
    logging.getLogger("moonlight").setLevel(logging.INFO)  # state changes, restarts
    logging.getLogger("moonlight.core.safety").setLevel(logging.DEBUG)
    logging.getLogger("moonlight.cavebot.cavebot").setLevel(logging.DEBUG)
    # The bot thread shares the GIL with the GUI. At the default 5 ms switch
    # interval a busy GUI (a row redraw) made a numpy/cv2 tick 6.6x slower;
    # at 0.5 ms 1.2x (measured).
    sys.setswitchinterval(0.0005)
    if sys.platform == "linux":
        # Tk asks the ibus input method about every widget over XIM: the window
        # took 73 s to open instead of 1.5 s and ibus ate 20 % CPU. Must be set before Tk starts.
        os.environ["XMODIFIERS"] = "@im=none"
    copied = sync_client_map()
    logging.getLogger("moonlight.gui.app").info(f"map: {copied} new tiles from the client")
    try:
        app = GuiApp(
            start_bot=args.start,
            log=feed,
            open_route_on_map=args.open_route_on_map,
            control=args.control,
            pc_silent_after=args.pc_silent_after,
            hp_critical_below=args.hp_critical_below,
        )
    except Exception as exc:
        logging.getLogger("moonlight.crash").critical("GUI did not start", exc_info=True)
        show_start_error(exc)
        return 1
    app.root.report_callback_exception = lambda kind, error, trace: logging.getLogger(
        "moonlight.crash"
    ).error("GUI error", exc_info=(kind, error, trace))
    close_on_sigterm(app)
    collect_on_gui_thread(app.root)
    if args.minimized:
        app.root.after(300, app.root.iconify)  # once the window is drawn
    app.root.mainloop()
    return 0


def show_start_error(exc: Exception) -> None:
    """A message box with why the GUI did not start (no console shows it)."""
    import tkinter
    from tkinter import messagebox

    root = tkinter.Tk()
    root.withdraw()
    details = f"{type(exc).__name__}: {exc}\n\nThe details are in logs/bot.log."
    messagebox.showerror("MOONLIGHT did not start", details)
    root.destroy()
