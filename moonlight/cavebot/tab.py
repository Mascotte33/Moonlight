"""Cavebot tab: Waypoints, and a Route / Refill / Settings switch
(T3.F1.K1, T3.F7.K1, T3.F8.K1).

Routes are the bot's own files, ``<routes_dir>/<name>.json``, read by
:class:`RouteFileLoader`. ``cavebot.route`` is saved by
name, so its dropdown holds names. Picking a route loads it into
the editor; waypoints are added by hand or recorded while walking (T3.F9.K1)
and reach the route file only on Save.
"""

from __future__ import annotations

import time
import tkinter as tk
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from tkinter import messagebox, simpledialog
from typing import Any

import customtkinter as ctk
import numpy as np
from PIL import Image

from moonlight.cavebot.cavebot import saved_waypoint
from moonlight.cavebot.recorder import (
    StandTracker,
    cursor_line,
    make_waypoint,
    position_line,
    route_path,
    save_route,
    should_add,
    should_stop_recording,
    stairs_waypoint,
)
from moonlight.cavebot.route import (
    ACTIONS,
    WALK_KEYS,
    Route,
    RouteError,
    RouteFileLoader,
    Waypoint,
    has_tile,
)
from moonlight.cavebot.town import item_names, item_picture
from moonlight.core.config import ECHO_RAID_CHOICES, BotConfig, ConfigError
from moonlight.core.state import Position, WorldState
from moonlight.gui import loop_factory, theme
from moonlight.gui.loop_factory import load_real_config, picked_config
from moonlight.gui.settings_tab import plain_reason
from moonlight.gui.tab_base import (
    Label,
    Option,
    Row,
    Tab,
    module_switch,
    read_option,
    section,
    write_option,
)
from moonlight.refill.refill import LAST_READ
from moonlight.scripts.library import script_names
from moonlight.scripts.scripts import DEFAULT_SCRIPTS_DIR

__all__ = [
    "CAVEBOT_PAGE_OPTIONS",
    "LOOT_OPTIONS",
    "OPTIONS",
    "REFILL_OPTIONS",
    "ROUTE",
    "SWITCH",
    "CavebotTab",
    "apply_cavebot",
    "picked_route",
    "picked_waypoint",
    "refill_now",
    "drop_route",
    "route_names",
    "waypoint_line",
    "move_waypoint",
    "delete_waypoint",
    "waypoint_table",
]

NO_ROUTES = "No routes"
PICK = "Pick a route"
NO_ROUTES_HINT = "No routes yet. Press New, then add waypoints in Route."
#: The cavebot's only on/off switch (Settings has none for it).
SWITCH = Option("Cavebot on", "cavebot.enabled", "switch")
ROUTE = Option("Route", "cavebot.route", "dropdown")
#: Waypoint buttons under a heading each, one tuple per button row.
#: Stairs are walked over like any tile, so they get no button.
KIND_SECTIONS = (
    ("Movement", (ACTIONS[:4],)),
    ("Tools", (ACTIONS[4:7],)),
    ("Route flow", (ACTIONS[8:11],)),
    ("Actions", (ACTIONS[11:14], ACTIONS[14:16])),
    ("Town", (ACTIONS[17:],)),
)
#: Waypoint kinds recording adds every N tiles; "walk" first, the default.
RECORD_AS = ("walk", "node", "stand")
#: Shown under the position while the minimap matches no map tile.
LOST_HINT = "No map match. Use minimap zoom 1 or 2, or explore the area first."
#: Direction pad: (arrow, dx, dy) in 3x3 order. Up is north, y - 1.
DIRECTIONS = (
    ("↖", -1, -1),
    ("↑", 0, -1),
    ("↗", 1, -1),
    ("←", -1, 0),
    ("•", 0, 0),
    ("→", 1, 0),
    ("↙", -1, 1),
    ("↓", 0, 1),
    ("↘", 1, 1),
)
#: No control: the tab gives the highlighted row (1-based, 1 when none);
#: ``cavebot.start_index`` is 0-based.
START = Option("Start from waypoint", "cavebot.start_index", "entry")
OPTIONS = [SWITCH, ROUTE]
#: Cavebot options on the Settings page, kept off the Waypoints card.
CAVEBOT_PAGE_OPTIONS = [
    Option("Rope hotkey", "cavebot.rope_hotkey", "hotkey"),
    Option("Shovel hotkey", "cavebot.shovel_hotkey", "hotkey"),
    Option("NPC channel hotkey", "cavebot.npc_tab_hotkey", "hotkey"),
    # doc: docs/prs/near-targeting.md#skip-passed-waypoints
    Option(
        "Skip waypoints passed in a fight", "cavebot.skip_waypoints_passed_in_fight", "checkbox"
    ),
    # doc: docs/prs/echo-raid.md#setting
    Option("Echo raid", "cavebot.echo_raid", "dropdown", choices=list(ECHO_RAID_CHOICES)),
]
LOOT_OPTIONS = [
    Option("Loot hotkey", "looting.loot_hotkey", "hotkey"),
    Option("Wait after looting (ms)", "looting.wait_ms", "entry"),
    Option("Loot only at HP % or above", "looting.min_hp_to_loot", "entry", min=0, max=100),
    # doc: docs/prs/drop-items.md#drop-items
    Option("Drop the items below every 1-3 min", "looting.drop_items", "checkbox"),
]
REFILL_OPTIONS = [
    Option("cap <", "refill.cap_below", "entry", min=0, off_at_zero=True),
    Option("HP pots <", "refill.health_potions_below", "entry", min=0, off_at_zero=True),
    Option("MP pots <", "refill.mana_potions_below", "entry", min=0, off_at_zero=True),
]


def route_names(routes_dir: Path) -> list[str]:
    """The route names in *routes_dir* (its ``*.json`` file names), sorted."""
    return sorted(p.stem for p in Path(routes_dir).glob("*.json"))


def picked_route(cfg: BotConfig) -> str:
    """The name of *cfg*'s cavebot route, or "" when it has none."""
    route = read_option(cfg, ROUTE.field)
    return route.name if isinstance(route, Route) else ""


def drop_route(cfg: BotConfig, name: str) -> BotConfig:
    """*cfg* without route *name*, so the route file can be deleted.

    A cavebot on *name* moves to the first other route on disk, from its
    first waypoint, or turns off when none is left.
    """
    if picked_route(cfg) != name:
        return cfg
    data = cfg.to_dict()
    modules = data["modules"]
    left = [n for n in route_names(cfg.routes_dir) if n != name]
    if left:
        modules["cavebot"].update(route=left[0], start_index=0)
    else:
        modules["cavebot"] = {"enabled": False}
    return BotConfig.from_dict(data)


def picked_waypoint(line: int, count: int) -> int | None:
    """The waypoint (0-based) on *line* of :func:`waypoint_table`; line 1 is the header."""
    return line - 2 if 2 <= line < count + 2 else None


# doc: docs/prs/potion-count.md#waypoint-order
def move_waypoint(waypoints: list[Waypoint], index: int, by: int) -> int:
    """Swap waypoint *index* with its neighbour *by* (-1 up, +1 down); its new index."""
    to = index + by
    if not 0 <= to < len(waypoints):
        return index
    waypoints[index], waypoints[to] = waypoints[to], waypoints[index]
    return to


# doc: docs/prs/echo-click.md#delete-waypoint
def delete_waypoint(waypoints: list[Waypoint], index: int) -> int | None:
    """Remove waypoint *index*; the one now selected (the row below, else above), or None."""
    del waypoints[index]
    return min(index, len(waypoints) - 1) if waypoints else None


#: After the label of a ``script`` waypoint whose script is broken or missing.
BROKEN_MARK = "  (broken script)"


def waypoint_table(
    route: Route | None, current: int | None = None, runs_badly: Callable[[str], bool] = bool
) -> str:
    """*route*'s waypoints as a text table, row *current* (0-based) marked ``>``.

    A ``script`` waypoint whose label *runs_badly* gets ``BROKEN_MARK``.
    """
    if route is None or not route.waypoints:
        return "No waypoints loaded"
    lines = [f" {'#':>3}  {'Type':<7} {'Coordinates':<19} Label"]
    for i, wp in enumerate(route.waypoints):
        mark = POINTER if i == current else " "
        where = f"({wp.x}, {wp.y}, {wp.z})" if has_tile(wp) else ""
        broken = BROKEN_MARK if wp.action == "script" and runs_badly(wp.label) else ""
        lines.append(f"{mark}{i + 1:>3}  {wp.action:<7} {where:<19} {wp.label}{broken}".rstrip())
    return "\n".join(lines)


def renamed_script(waypoints: list[Waypoint], old: str, new: str | None) -> list[Waypoint]:
    """*waypoints* with script *old*'s waypoints run *new*, or dropped when it is None."""
    if new is None:
        return [wp for wp in waypoints if not (wp.action == "script" and wp.label == old)]
    return [
        replace(wp, label=new) if wp.action == "script" and wp.label == old else wp
        for wp in waypoints
    ]


POINTER = "►"  # the current waypoint's row, cavebot on or off


def skip_depo_break() -> str:
    """Skip the running depot break, or the next one; the message to show."""
    (DEFAULT_SCRIPTS_DIR / "skip_depo_break").touch()
    return "Depot break skipped (the running one, else the next)"


def waypoint_line(current: int | None, total: int) -> str:
    """ "Waypoint N of M" for 0-based *current*, or "Not running" for None."""
    return "Not running" if current is None else f"Waypoint {current + 1} of {total}"


def apply_cavebot(cfg: BotConfig, values: dict[str, object]) -> BotConfig:
    """*cfg* with the cavebot, loot, refill and script option *values*.

    The cavebot route is written first. With no route on disk picked the
    cavebot options are skipped, so Save still works for an off cavebot
    without routes. A blank cavebot hotkey keeps its default. The start
    waypoint is given 1-based. The switch
    goes after the route, so turning the cavebot on with no route is refused.

    Raises:
        ConfigError: For a refused value.
    """
    if values.get(ROUTE.field) in route_names(cfg.routes_dir):
        start = values.get(START.field, "")
        if start != "":
            try:
                values = {**values, START.field: int(str(start)) - 1}
            except ValueError:
                raise ConfigError(f"start waypoint {start!r} is not a whole number") from None
        route_options = OPTIONS + [START] + CAVEBOT_PAGE_OPTIONS
        for option in sorted(route_options, key=lambda o: o is not ROUTE):
            if option is not SWITCH and values.get(option.field, "") != "":
                cfg = write_option(cfg, option, values[option.field])
    if SWITCH.field in values:
        cfg = write_option(cfg, SWITCH, values[SWITCH.field])
    for option in LOOT_OPTIONS + REFILL_OPTIONS:
        if option.field in values:
            cfg = write_option(cfg, option, values[option.field])
    return cfg


#: Widgets ``_lock`` grays out while Cavebot is on.
CONTROLS = (
    ctk.CTkButton,
    ctk.CTkCheckBox,
    ctk.CTkComboBox,
    ctk.CTkEntry,
    ctk.CTkOptionMenu,
    ctk.CTkSlider,
    ctk.CTkSwitch,
)


def _menu(box: ctk.CTkFrame, options: list[Option], option: Option) -> ctk.CTkOptionMenu:
    """The dropdown :meth:`Tab.build_options` made for *option* in *box*."""
    return next(w for w in _row(box, options, option) if isinstance(w, ctk.CTkOptionMenu))


def _row(box: ctk.CTkFrame, options: list[Option], option: Option) -> list[object]:
    """The widgets in the row :meth:`Tab.build_options` made for *option*."""
    rows = [w for w in box.winfo_children() if isinstance(w, Row)]
    return list(rows[options.index(option)].winfo_children())


def _entry(parent: ctk.CTkFrame, hint: str, width: int) -> ctk.CTkEntry:
    entry = ctk.CTkEntry(
        parent, width=width, placeholder_text=hint, fg_color=theme.NIGHT, border_color=theme.RAISED
    )
    entry.pack(side="left", padx=(theme.UNIT, 0))
    return entry


def _kind_heading(parent: ctk.CTkFrame, text: str) -> None:
    """A small heading over a group of widgets on the right card."""
    Label(
        parent,
        text=text,
        anchor="w",
        text_color=theme.TEXT_DIM,
        font=ctk.CTkFont(size=theme.SIZE_TITLE, weight="bold"),
    ).pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))


def _backpack_path() -> Path:
    """The loot backpack picture ``Pick backpack`` saves and ``deposit`` drags."""
    from moonlight.calibration.calibrate import data_dir
    from moonlight.cavebot.town import BACKPACK_FILE

    return data_dir() / BACKPACK_FILE


def _drop_items_dir() -> Path:
    """The item pictures "+" saves and drop items looks for (profiles folder)."""
    from moonlight.calibration.calibrate import data_dir
    from moonlight.looting.drop_items import DROP_ITEMS_DIR

    return data_dir() / DROP_ITEMS_DIR


def _button(parent: ctk.CTkFrame, text: str, command: Callable[[], None]) -> ctk.CTkButton:
    return ctk.CTkButton(
        parent, text=text, width=90, command=command, fg_color=theme.RAISED, hover_color=theme.HOVER
    )


def refill_now(cavebot: Any) -> str:
    """Send the running *cavebot* to town at its next ``check``; the message to show."""
    if cavebot is None:
        return "Start the bot with Cavebot on first"
    cavebot.refill_now = True
    return "Refill at the next check waypoint"


class CavebotTab(Tab):
    """Waypoints card beside one card switching Route, Refill and Settings."""

    title = "Cavebot"
    options = OPTIONS + CAVEBOT_PAGE_OPTIONS + LOOT_OPTIONS + REFILL_OPTIONS
    polls_hidden = True  # recording adds waypoints on each poll

    def build(self, parent: ctk.CTkFrame) -> None:
        root = Row(parent)
        root.pack(fill="both", expand=True, padx=10, pady=10)
        for col, weight in enumerate((3, 2)):
            root.grid_columnconfigure(col, weight=weight, uniform="cards")
        root.grid_rowconfigure(0, weight=1)
        self._root, self._locked = root, False
        self._last_read: dict[str, tuple[Label, ctk.CTkLabel]] = {}
        self._shown_read: dict[str, object] = {}

        box = section(root, "Waypoints")
        box.grid(row=0, column=0, sticky="nsew", padx=(0, theme.GAP))
        self.build_options(box, OPTIONS)
        # doc: docs/prs/profiles.md#module-switches
        more = Row(box)
        more.pack(fill="x", padx=theme.PAD)
        # Looting and Refill switch any time, like on the Dashboard.
        self._free = [
            module_switch(self.ctx, more, "looting", "Looting on"),
            module_switch(self.ctx, more, "refill", "Refill on"),
        ]
        self.menu_route = _menu(box, OPTIONS, ROUTE)
        self.menu_route.configure(command=self._pick_route)
        self._switches[SWITCH.field].configure(command=self._turn)
        for text, command in (("Delete", self._delete), ("Save", self._save), ("New", self._new)):
            button = _button(self.menu_route.master, text, command)
            button.configure(width=60)
            button.pack(side="right", padx=(theme.UNIT, 0))
            if text == "Save":
                self.btn_save = button
        self.lbl_pos = Label(
            box,
            text=position_line(Position(0, 0, 0)),
            anchor="w",
            font=ctk.CTkFont(family=theme.MONO, size=theme.SIZE_HEADING),
        )
        self.lbl_pos.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self.lbl_hint = Label(
            box, text="", anchor="w", justify="left", wraplength=420, text_color=theme.TEXT_DIM
        )
        self.lbl_hint.pack(fill="x", padx=theme.PAD)
        self.wp_list = ctk.CTkTextbox(
            box, height=440, wrap="none", font=ctk.CTkFont(family=theme.MONO)
        )
        self.wp_list.pack(fill="both", expand=True, padx=theme.PAD, pady=(theme.UNIT, 0))
        self.wp_list.tag_config("current", foreground=theme.LIFE, background=theme.RAISED)
        self.wp_list.tag_config("broken", foreground=theme.BLOOD)
        self.wp_list.tag_config("selected", background=theme.HOVER)
        self.wp_list.bind("<Button-1>", self._select_waypoint)
        self.wp_list.bind("<Double-Button-1>", self._pick_waypoint)
        self.wp_list.bind("<Delete>", self._delete_key)
        moves = Row(box)
        moves.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0), before=self.wp_list)
        for arrow, by in (("▲", -1), ("▼", 1)):
            button = _button(moves, arrow, partial(self._move, by))
            button.configure(width=32)
            button.pack(side="left", padx=(0, theme.UNIT))
        button = _button(moves, "✕", self._delete_waypoint)
        button.configure(width=32)
        button.pack(side="left", padx=(0, theme.UNIT))
        _button(moves, "Clear", self._clear).pack(side="left", padx=(0, theme.UNIT))
        self.btn_skip_break = _button(moves, "Skip depot break", self._skip_break)
        self.btn_skip_break.configure(width=130)
        self.btn_skip_break.pack(side="right")
        self.lbl_current = Label(box, text="Not running", anchor="w")
        self.lbl_current.pack(fill="x", padx=theme.PAD)
        self.lbl_msg = Label(box, text="", anchor="w", text_color=theme.AMBER)
        self.lbl_msg.pack(fill="x", padx=theme.PAD, pady=(0, theme.UNIT))

        side = section(root, "Route / Refill / Settings")
        side.grid(row=0, column=1, sticky="nsew")
        pages = {name: Row(side) for name in ("Route", "Refill", "Settings")}

        def show(name: str) -> None:
            for key, page in pages.items():
                page.pack_forget() if key != name else page.pack(fill="x")

        switch = ctk.CTkSegmentedButton(
            side,
            values=list(pages),
            command=show,
            selected_color=theme.HOVER,
            selected_hover_color=theme.HOVER,
        )
        switch.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        switch.set("Route")
        refill = pages["Refill"]
        Label(
            refill,
            text=(
                "Add 'check' with label 'town' on the tile where the bot should decide."
                " There it jumps to label 'town' when free cap or potions are under these"
                " numbers, or Refill now was pressed; else it goes on. Put the town trip"
                " after label 'town' and end it with a 'goto' back to the hunt."
            ),
            anchor="w",
            justify="left",
            wraplength=260,
            text_color=theme.TEXT_DIM,
        ).pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self.build_options(refill, REFILL_OPTIONS)
        # doc: docs/prs/potion-count.md#last-read
        rows = [w for w in refill.winfo_children() if isinstance(w, Row)]
        for option, row in zip(REFILL_OPTIONS, rows, strict=True):
            last_read_text = Label(row, text="last read: —", text_color=theme.TEXT_MUTED)
            last_read_text.pack(side="left", padx=(theme.UNIT, 0))
            picture = ctk.CTkLabel(row, text="")
            picture.pack(side="left", padx=(theme.UNIT, 0))
            self._last_read[option.field] = (last_read_text, picture)
        self.btn_refill_now = _button(refill, "Refill now", self._refill_now)
        self.btn_refill_now.pack(anchor="w", padx=theme.PAD, pady=(theme.UNIT, 0))
        # doc: docs/prs/depot.md#deposit-waypoint
        pick = Row(refill)
        pick.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        _button(pick, "Pick backpack", self._pick_backpack).pack(side="left")
        self.lbl_backpack = ctk.CTkLabel(pick, text="")
        self.lbl_backpack.pack(side="left", padx=(theme.UNIT, 0))
        self._show_saved_backpack()
        # doc: docs/prs/depot.md#trade-waypoint
        Label(
            refill,
            text="Buy at a 'trade' waypoint: the bot types each item's name and clicks the row"
            " with its picture. % moves the amount slider. Saved with the route (Save in Route).",
            anchor="w",
            justify="left",
            wraplength=260,
            text_color=theme.TEXT_DIM,
        ).pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self.buy_rows = ctk.CTkFrame(refill, fg_color="transparent")
        self.buy_rows.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        ctk.CTkButton(refill, text="+", width=32, command=self._toggle_buy_picker).pack(
            anchor="w", padx=theme.PAD, pady=(theme.UNIT, 0)
        )
        # doc: docs/prs/depot.md#trade-waypoint
        self.buy_picker = ctk.CTkFrame(refill, fg_color="transparent")
        for n, name in enumerate(item_names()):
            ctk.CTkButton(
                self.buy_picker,
                text="",
                image=_item_image(name),
                width=40,
                height=40,
                fg_color="transparent",
                command=partial(self._add_buy, name),
            ).grid(row=n // 6, column=n % 6, padx=1, pady=1)
        self.build_options(pages["Settings"], CAVEBOT_PAGE_OPTIONS)
        _kind_heading(pages["Settings"], "Loot")
        self.build_options(pages["Settings"], LOOT_OPTIONS)
        self._build_drop_items(pages["Settings"])
        show("Route")

        edit = pages["Route"]
        add = Row(edit)
        add.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        Label(add, text="Label / script").pack(side="left")
        # doc: docs/prs/scripts-page.md#script-dropdown
        # The label, typed or a script picked for a script waypoint.
        self.ent_label = ctk.CTkComboBox(
            add,
            width=130,
            values=script_names(DEFAULT_SCRIPTS_DIR),
            fg_color=theme.NIGHT,
            border_color=theme.RAISED,
        )
        self.ent_label.set("")
        self.ent_label.pack(side="left", padx=(theme.UNIT, 0))
        self.ctx.script_listeners.append(self._script_changed)
        # doc: docs/prs/refill.md#drag-waypoint
        self.lbl_cursor = Label(edit, text="", anchor="w", font=ctk.CTkFont(family=theme.MONO))
        self.lbl_cursor.pack(fill="x", padx=theme.PAD)
        self._capture: Any = None  # ScreenCapture, made on the first draw
        self._capture_title = ""
        # T3.F9.K2: one button per waypoint type, at the bot's position.
        for heading, button_rows in KIND_SECTIONS:
            _kind_heading(edit, heading)
            kinds = Row(edit)
            kinds.pack(anchor="w", padx=theme.PAD)
            for grid_row, group in enumerate(button_rows):
                for col, action in enumerate(group):
                    button = _button(kinds, action.capitalize(), partial(self._add_action, action))
                    button.configure(width=64)
                    button.grid(
                        row=grid_row, column=col, padx=(0, theme.UNIT), pady=(0, theme.UNIT)
                    )
        # doc: docs/prs/steps.md#step-waypoint
        # A step waypoint on X, Y, Z or the bot's sqm: one key press that way; the middle stands.
        _kind_heading(edit, "Step (one key)")
        pad = Row(edit)
        pad.pack(anchor="w", padx=theme.PAD)
        # Segoe UI lacks ↖ and ↘, so Windows drew those two from another font.
        arrow_font = ctk.CTkFont(family="Segoe UI Symbol", size=theme.SIZE_BODY)
        for i, (arrow, dx, dy) in enumerate(DIRECTIONS):
            button = _button(pad, arrow, partial(self._add_step, dx, dy))
            button.configure(width=32, font=arrow_font)
            button.grid(row=i // 3, column=i % 3, padx=1, pady=1)

        # doc: docs/prs/GUI_visual_changes.md#record-as
        rec = Row(edit)
        rec.pack(fill="x", padx=theme.PAD, pady=(theme.PAD, 0))
        Label(rec, text="Record").pack(side="left")
        self.menu_record_as = ctk.CTkOptionMenu(
            rec,
            values=list(RECORD_AS),
            width=80,
            fg_color=theme.RAISED,
            button_color=theme.RAISED,
            button_hover_color=theme.HOVER,
        )
        self.menu_record_as.pack(side="left", padx=(theme.UNIT, 0))
        Label(rec, text="every").pack(side="left", padx=(theme.UNIT, 0))
        self.ent_tiles = _entry(rec, "", 36)
        self.ent_tiles.insert(0, "5")
        Label(rec, text="tiles").pack(side="left", padx=theme.UNIT)
        self.btn_record = _button(edit, "Start recording", self._toggle)
        self.btn_record.configure(width=130)
        self.btn_record.pack(anchor="w", padx=theme.PAD, pady=theme.PAD)

        self._pos = Position(0, 0, 0)
        #: The last position read, shown while the reader is lost.
        self._last = Position(0, 0, 0)
        self._status = ""
        self._routes_dir = Path()
        #: The route the editor saves to ("" until New or a pick).
        self._name = ""
        self._waypoints: list[Waypoint] = []
        self._buy: list[tuple[str, int]] = []  # the Refill page's buy list
        #: The editor has edits its route file does not.
        self._dirty = False
        self._error = ""
        self._text = ""
        #: The waypoint clicked once (highlighted; the arrows move it).
        self._selected: int | None = None
        self._recording = False
        self._stand = StandTracker()
        self._stood_before: Position | None = None  # for the stairs walked over
        # The cavebot runs this list, saved or not.
        loop_factory.editor_route = lambda: (self._name, self._waypoints, self._buy)
        self._reload()

    def _refresh_names(self) -> list[str]:
        """Fill the route dropdowns from disk; a new route with no waypoints is listed too."""
        names = route_names(self._routes_dir)
        listed = names if not self._name or self._name in names else [*names, self._name]
        self.menu_route.configure(values=listed or [NO_ROUTES])
        return names

    def _reload(self) -> None:
        cfg = load_real_config()
        self._routes_dir = Path(cfg.routes_dir)
        names = self._refresh_names()
        picked = picked_route(cfg)
        self.menu_route.set(picked if picked in names else (PICK if names else NO_ROUTES))
        if self.menu_route.get() != self._name:  # the open route keeps its edits
            self._show_route(self.menu_route.get())

    def _discard_ok(self) -> bool:
        """True when there are no unsaved edits, or the user lets them go."""
        return not self._dirty or messagebox.askyesno("Unsaved changes", "Discard unsaved changes?")

    # doc: docs/prs/make-route.md#open-route
    def open_route(self, name: str) -> None:
        """Pick route *name* as if from the dropdown (``python -m moonlight --route``).

        Raises:
            RouteError: For a name with no route file.
        """
        if name not in route_names(self._routes_dir):
            raise RouteError(f"no route {name!r} in {self._routes_dir}")
        self.menu_route.set(name)
        self._pick_route(name)

    def _pick_route(self, name: str) -> None:
        """Load route *name* into the editor and make it the cavebot's route."""
        if name == self._name:
            return
        if not self._discard_ok():
            self.menu_route.set(self._name or PICK)
            return
        self._show_route(name)
        self.submit()

    def _turn(self) -> None:
        """Save the switch; flip it back with the reason when it is refused."""
        try:
            self.apply()
        except ConfigError as exc:
            self._writers[SWITCH.field](False)
            self.lbl_hint.configure(text=plain_reason(str(exc)))
            return
        self.lbl_hint.configure(text="")
        self.ctx.config_changed()

    # doc: docs/prs/cavebot-rotate.md#tab-follows-rotate
    def _follow_rotated_route(self, name: str) -> None:
        """``cavebot_rotate`` switched the running route: show it here and on the Map tab.

        The editor is locked while the cavebot runs, so no edits are lost.
        """
        self._show_route(name)
        self.menu_route.set(name)
        self._text = ""  # redraw the list
        self.lbl_msg.configure(text=f"Cavebot rotate switched to {name}")

    def _show_route(self, name: str) -> None:
        """Load route *name* into the editor; unsaved edits are dropped."""
        self._waypoints = []
        self._buy = []
        self._selected = None
        self._error = ""
        self._name = ""
        if name not in (NO_ROUTES, PICK):
            self._name = name
            try:
                route = RouteFileLoader.load(self._routes_dir / f"{name}.json")
                self._waypoints, self._buy = list(route.waypoints), route.buy
            except RouteError as exc:
                self._error = str(exc)
        self._show_buy()
        self._set_dirty(False)

    # -- buy list: one row per item, picked by its picture ---------------------

    def _show_buy(self) -> None:
        for child in self.buy_rows.winfo_children():
            child.destroy()
        for n, (item, percent) in enumerate(self._buy):
            row = ctk.CTkFrame(self.buy_rows, fg_color="transparent")
            row.pack(fill="x")
            ctk.CTkLabel(row, text="", image=_item_image(item), width=34).pack(side="left")
            Label(row, text=item, anchor="w").pack(side="left", fill="x", expand=True)
            ctk.CTkButton(row, text="−", width=28, command=partial(self._remove_buy, n)).pack(
                side="right"
            )
            entry = ctk.CTkEntry(row, width=44)
            entry.insert(0, str(percent))
            entry.bind("<KeyRelease>", partial(self._buy_percent, n, entry))
            entry.pack(side="right")
            Label(row, text="%", text_color=theme.TEXT_DIM).pack(side="right", padx=(0, 2))

    def _toggle_buy_picker(self) -> None:
        if self.buy_picker.winfo_ismapped():
            self.buy_picker.pack_forget()
        else:
            self.buy_picker.pack(anchor="w", padx=theme.PAD, after=self.buy_rows)

    def _add_buy(self, item: str) -> None:
        self._buy = [*self._buy, (item, 80)]
        self.buy_picker.pack_forget()
        self._show_buy()
        self._save_buy()

    def _remove_buy(self, n: int) -> None:
        self._buy = [row for i, row in enumerate(self._buy) if i != n]
        self._show_buy()
        self._save_buy()

    def _buy_percent(self, n: int, entry: ctk.CTkEntry, _event: object = None) -> None:
        """Take a typed 0..100; anything else keeps the last good value."""
        text = entry.get().strip()
        if text.isdigit() and int(text) <= 100 and int(text) != self._buy[n][1]:
            self._buy = [
                (item, int(text)) if i == n else (item, p) for i, (item, p) in enumerate(self._buy)
            ]
            self._save_buy()

    # doc: docs/prs/profiles.md#buy-list
    def _save_buy(self) -> None:
        """Write the buy list into the route file now, like every other setting.

        Only the buy list: the waypoints on disk stay, so unsaved waypoint
        edits still wait for Save. It waited for Save before, and any other
        setting saved meanwhile reloaded the route and dropped it.
        """
        if not self._name:
            return
        try:
            on_disk = RouteFileLoader.load(self._routes_dir / f"{self._name}.json").waypoints
            save_route(self._routes_dir, self._name, list(on_disk), self._buy)
        except (RouteError, OSError) as exc:
            self.lbl_msg.configure(text=f"Buy list not saved: {exc}")
            return
        self.lbl_msg.configure(text="Buy list saved")
        self.ctx.config_changed()  # the running bot takes the new list

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.btn_save.configure(text="Save*" if dirty else "Save")
        self._draw()

    def _lock(self, locked: bool) -> None:
        """Gray out every control while Cavebot is on; the switch, Refill now,
        the Looting and Refill switches and the card pickers stay."""
        self._locked = locked
        state = "disabled" if locked else "normal"
        stack = list(self._root.winfo_children())
        while stack:
            widget = stack.pop()
            keep = (self._switches[SWITCH.field], self.btn_refill_now, self.btn_skip_break)
            if widget in (*keep, *self._free):
                continue
            if isinstance(widget, CONTROLS):
                widget.configure(state=state)
            elif not isinstance(widget, ctk.CTkSegmentedButton):
                stack.extend(widget.winfo_children())

    def _draw(self) -> None:
        live = self.ctx.live_route()
        on = bool(self._switches[SWITCH.field].get())
        if on != self._locked:
            self._lock(on)
        if self._locked and live is not None and live.name != self._name:
            self._follow_rotated_route(live.name)
        current = live.current if live is not None and live.name == self._name else None
        stopped = live is None and bool(self._name)
        if stopped:  # off: where it stopped, where it goes on from
            current = saved_waypoint(self._name)
            if current is not None and current >= len(self._waypoints):
                current = None
        route = Route("editor", waypoints=self._waypoints)
        text = self._error or waypoint_table(route, current, self._runs_badly)
        running = "Not running"
        if live:
            running = f"Current: {waypoint_line(live.current, len(live.waypoints))}"
        elif current is not None:
            running = f"Stopped at: {waypoint_line(current, len(self._waypoints))}"
        lost = self._status == "lost"
        hint = LOST_HINT if lost else ("" if self._waypoints or self._name else NO_ROUTES_HINT)
        for label, value in (
            (self.lbl_current, running),
            (self.lbl_pos, position_line(self._last if lost else self._pos, self._status)),
            (self.lbl_hint, hint),
            (self.lbl_cursor, self._cursor_text()),
        ):
            if label.cget("text") != value:
                label.configure(text=value)
        if self._selected is not None and self._selected >= len(self._waypoints):
            self._selected = None
        if text == self._text:
            return
        self._text = text
        top = self.wp_list.yview()[0]
        self.wp_list.configure(state="normal")
        self.wp_list.delete("1.0", "end")
        self.wp_list.insert("1.0", text)
        self.wp_list.yview_moveto(top)  # keep the scroll where it was
        for line, row in enumerate(text.split("\n"), 1):
            if row.endswith(BROKEN_MARK):
                self.wp_list.tag_add("broken", f"{line}.0", f"{line}.end")
        if current is not None and not self._error:  # line 1 is the header
            self.wp_list.tag_add("current", f"{current + 2}.0", f"{current + 2}.end")
            self.wp_list.see(f"{current + 2}.0")
        self._mark_selected()
        self.wp_list.configure(state="disabled")

    def _runs_badly(self, script: str) -> bool:
        """Script *script* is broken, failed or has no file."""
        return (
            script in self.ctx.broken_scripts or not (DEFAULT_SCRIPTS_DIR / f"{script}.py").exists()
        )

    # doc: docs/prs/scripts-page.md#scripts-tab
    def _script_changed(self, old: str | None, new: str | None) -> None:
        """A script was made, renamed or deleted: follow it in the editor's route."""
        self.ent_label.configure(values=script_names(DEFAULT_SCRIPTS_DIR))
        if old is not None:
            self._waypoints = renamed_script(self._waypoints, old, new)
        self._text = ""  # redraw: a mark may have changed

    def _mark_selected(self) -> None:
        self.wp_list.tag_remove("selected", "1.0", "end")
        if self._selected is not None and not self._error:
            line = self._selected + 2
            self.wp_list.tag_add("selected", f"{line}.0", f"{line}.end+1c")

    def _select_waypoint(self, event: tk.Event) -> None:
        """One click: highlight that waypoint for the arrows."""
        line = int(str(self.wp_list.index(f"@{event.x},{event.y}")).split(".")[0])
        self._selected = None if self._error else picked_waypoint(line, len(self._waypoints))
        self._mark_selected()
        self.wp_list.focus_set()  # for the Delete key
        if self.ctx.live_cavebot() is None:  # a running cavebot would re-pick its waypoint
            self.submit()  # the cavebot starts from the highlighted row

    def _move(self, by: int) -> None:
        """Move the selected waypoint one row up (-1) or down (+1)."""
        if self._selected is None:
            self.lbl_msg.configure(text="Click a waypoint first")
            return
        to = move_waypoint(self._waypoints, self._selected, by)
        if to != self._selected:
            self._selected = to
            self._changed()
            self.wp_list.see(f"{to + 2}.0")

    def _delete_waypoint(self) -> None:
        """Delete the selected waypoint (the ✕ button), no popup."""
        if self._selected is None:
            self.lbl_msg.configure(text="Click a waypoint first")
            return
        self._selected = delete_waypoint(self._waypoints, self._selected)
        self._changed()

    def _delete_key(self, _event: tk.Event) -> str:
        """The Delete key on the list: like ✕, which is grayed out while Cavebot is on."""
        if not self._locked:
            self._delete_waypoint()
        return "break"

    def _skip_break(self) -> None:
        self.lbl_msg.configure(text=skip_depo_break())

    def _refill_now(self) -> None:
        self.lbl_msg.configure(text=refill_now(self.ctx.live_cavebot()))

    def _pick_backpack(self) -> None:
        """In 3 s, grab the client; the owner drags a box around the loot
        backpack ``deposit`` drags (Enter saves, Esc cancels)."""
        self.lbl_msg.configure(text="Show the client with the loot backpack (3 s)")
        self._root.after(3000, self._cut_backpack)

    def _cut_from_client(self, what: str) -> np.ndarray | None:
        """A box the owner drags around *what* in a client screenshot (frame RGB), or None."""
        import cv2

        from moonlight.gui.loop_factory import RAISE_WAIT
        from moonlight.perception.capture import ScreenCapture, focus_window

        title_cfg = load_real_config().window_title
        if self._capture is None or self._capture_title != title_cfg:
            # Rebuilt when Settings' game window changed (another character).
            self._capture = ScreenCapture(window_title=title_cfg)
            self._capture_title = title_cfg
        # The capture reads the screen: bring the client over this window first.
        if focus_window(title_cfg):
            self._root.update()
            time.sleep(RAISE_WAIT)
        frame = self._capture.get_frame()
        title = f"Drag a box around {what}, then Enter (Esc cancels)"
        cv2.namedWindow(title, cv2.WINDOW_NORMAL)
        # Fullscreen and on top: the client has the focus, the box opened behind it.
        cv2.setWindowProperty(title, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
        cv2.setWindowProperty(title, cv2.WND_PROP_TOPMOST, 1)
        x, y, w, h = cv2.selectROI(title, cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
        cv2.destroyWindow(title)
        if w == 0 or h == 0:
            return None
        return np.ascontiguousarray(frame[y : y + h, x : x + w])

    def _cut_backpack(self) -> None:
        import cv2

        pic = self._cut_from_client("the loot backpack")
        if pic is None:
            self.lbl_msg.configure(text="Pick backpack: cancelled")
            return
        cv2.imwrite(str(_backpack_path()), pic)
        self._show_backpack(pic)
        self.lbl_msg.configure(text="Saved the loot backpack")

    # doc: docs/prs/drop-items.md#drop-list
    def _build_drop_items(self, parent: ctk.CTkFrame) -> None:
        """The drop list (picture and name per item) and the saved pictures to pick from.

        "+" clips a new item into the saved pictures and the list; the dropdown
        and "Add" put a saved item back on the list; "-" takes the selected row
        off the list (its picture stays); "Delete" removes the dropdown's item
        from the saved pictures.
        """
        _kind_heading(parent, "Drop these items")
        buttons = Row(parent)
        buttons.pack(fill="x", padx=theme.PAD)
        for text, command in (("+", self._add_drop_item), ("-", self._remove_drop_item)):
            button = _button(buttons, text, command)
            button.configure(width=32)
            button.pack(side="left", padx=(0, theme.UNIT))
        saved = Row(parent)
        saved.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self.menu_saved_items = ctk.CTkOptionMenu(saved, values=[""], width=150)
        self.menu_saved_items.pack(side="left", padx=(0, theme.UNIT))
        _button(saved, "Add", self._add_saved_item).pack(side="left", padx=(0, theme.UNIT))
        _button(saved, "Delete", self._delete_saved_item).pack(side="left")
        self.frm_drop = Row(parent)
        self.frm_drop.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self._drop_selected: Path | None = None
        self._show_drop_items()

    def _show_drop_items(self) -> None:
        """Redraw the list and the saved-item dropdown from disk; a click selects a row."""
        import cv2

        from moonlight.looting.drop_items import drop_pictures, saved_pictures

        names = [p.stem for p in saved_pictures(_drop_items_dir())]
        self.menu_saved_items.configure(values=names or [""])
        if self.menu_saved_items.get() not in names:
            self.menu_saved_items.set(names[0] if names else "")
        for row in self.frm_drop.winfo_children():
            row.destroy()
        for path in drop_pictures(_drop_items_dir()):
            pic = cv2.imread(str(path))  # the file holds the frame's RGB as is
            if pic is None:
                continue
            image = Image.fromarray(pic)
            row = ctk.CTkButton(
                self.frm_drop,
                text=path.stem,
                image=ctk.CTkImage(image, size=image.size),
                anchor="w",
                fg_color=theme.HOVER if path == self._drop_selected else "transparent",
                hover_color=theme.HOVER,
                command=partial(self._select_drop_item, path),
            )
            row.pack(fill="x")

    def _select_drop_item(self, path: Path) -> None:
        self._drop_selected = path
        self._show_drop_items()

    def _add_saved_item(self) -> None:
        """Put the dropdown's saved item on the drop list."""
        from moonlight.looting.drop_items import dropping, set_dropping

        name = self.menu_saved_items.get()
        if not name:
            self.lbl_msg.configure(text="No saved items yet: clip one with +")
            return
        set_dropping(_drop_items_dir(), [*dropping(_drop_items_dir()), name])
        self._show_drop_items()
        self.lbl_msg.configure(text=f"Will drop {name}")

    def _delete_saved_item(self) -> None:
        """Delete the dropdown's item: its picture and its place on the list."""
        from moonlight.looting.drop_items import dropping, set_dropping

        name = self.menu_saved_items.get()
        if not name or not messagebox.askyesno("Delete", f"Delete the saved picture of {name}?"):
            return
        folder = _drop_items_dir()
        (folder / f"{name}.png").unlink(missing_ok=True)
        set_dropping(folder, [n for n in dropping(folder) if n != name])
        self._drop_selected = None
        self._show_drop_items()
        self.lbl_msg.configure(text=f"Deleted {name}")

    def _add_drop_item(self) -> None:
        """Grab the client at once; the owner boxes the item, then names it."""
        self._cut_drop_item()

    def _cut_drop_item(self) -> None:
        import cv2

        from moonlight.looting.drop_items import drop_picture_path, dropping, set_dropping

        pic = self._cut_from_client("the item (leave out its count)")
        if pic is None:
            self.lbl_msg.configure(text="Add item: cancelled")
            return
        # Tk's own prompt: customtkinter's dialog could not be closed on Linux.
        self._root.lift()
        name = simpledialog.askstring(
            "Add item", "Item name (e.g. leather boots):", parent=self._root
        )
        try:
            path = drop_picture_path(_drop_items_dir(), name or "")
        except ValueError as error:
            self.lbl_msg.configure(text=str(error))
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(path), pic)
        set_dropping(path.parent, [*dropping(path.parent), path.stem])
        self._drop_selected = path
        self._show_drop_items()
        self.lbl_msg.configure(text=f"Will drop {path.stem}")

    def _remove_drop_item(self) -> None:
        if self._drop_selected is None:
            self.lbl_msg.configure(text="Click an item first")
            return
        from moonlight.looting.drop_items import dropping, set_dropping

        folder, name = self._drop_selected.parent, self._drop_selected.stem
        set_dropping(folder, [n for n in dropping(folder) if n != name])  # the picture stays
        self.lbl_msg.configure(text=f"Will not drop {name} (still in the saved items)")
        self._drop_selected = None
        self._show_drop_items()

    def _show_saved_backpack(self) -> None:
        """Show the backpack picked earlier (saved in the profiles folder)."""
        import cv2

        pic = cv2.imread(str(_backpack_path()))  # the file holds the frame's RGB as is
        if pic is not None:
            self._show_backpack(pic)

    def _show_backpack(self, pic: np.ndarray) -> None:
        image = Image.fromarray(pic)
        self.lbl_backpack.configure(image=ctk.CTkImage(image, size=image.size))

    def _cursor_text(self) -> str:
        from moonlight.perception.capture import ScreenCapture
        from moonlight.perception.cursor import screen_cursor

        title = load_real_config().window_title
        if self._capture is None or self._capture_title != title:
            self._capture, self._capture_title = ScreenCapture(window_title=title), title
        return cursor_line(screen_cursor(), self._capture.get_window_rect())

    def _pick_waypoint(self, event: tk.Event) -> str:
        """Double-click: the running bot walks to that waypoint next, else starts there."""
        line = int(str(self.wp_list.index(f"@{event.x},{event.y}")).split(".")[0])
        i = None if self._error else picked_waypoint(line, len(self._waypoints))
        if i is None:
            return "break"
        self._selected = i
        self._mark_selected()
        cavebot = self.ctx.live_cavebot()
        if cavebot is not None and cavebot.route.name == self._name:
            cavebot.go_to(i)
            self._text = ""  # redraw the highlight
            self._draw()
            self.lbl_msg.configure(text=f"Walking to waypoint {i + 1}")
        elif not self.ctx.bot_running():
            self.submit()
            self.lbl_msg.configure(text=f"The bot starts at waypoint {i + 1}")
        else:
            self.lbl_msg.configure(text="The bot runs another route; stop it to start this one")
        return "break"

    def start_waypoint(self) -> int:
        """Where the Cavebot switch starts (0-based): the picked row, else the
        pointer (where the cavebot stopped), else the first waypoint.

        2026-12-01: with no row picked it began at waypoint 1 mid-cave, which
        turned targeting off and ran go_to_city.
        """
        if self._selected is not None:
            return self._selected
        saved = saved_waypoint(self._name) if self._name else None
        return saved if saved is not None and 0 <= saved < len(self._waypoints) else 0

    # doc: docs/prs/map.md#map-sync
    @property
    def route_waypoints(self) -> list[Waypoint]:
        """The editor's waypoints; the Map tab edits this list in place."""
        return self._waypoints

    @property
    def selected_waypoint(self) -> int | None:
        return self._selected

    @property
    def edit_locked(self) -> bool:
        """True while Cavebot is on (the editor is grayed out)."""
        return self._locked

    def typed_label(self) -> str:
        """The Label box, for a kind the Map tab adds that needs one."""
        return str(self.ent_label.get())

    def map_selected(self, index: int | None) -> None:
        """The Map tab picked waypoint *index*: highlight it here too."""
        self._selected = index
        self._mark_selected()
        if index is not None:
            self.wp_list.see(f"{index + 2}.0")

    def map_edited(self, selected: int | None) -> None:
        """The Map tab changed the waypoints: unsaved, redraw, select *selected*."""
        self._changed()
        self.map_selected(selected)

    def _changed(self) -> None:
        """Mark the editor unsaved and redraw; Save writes the route file."""
        self._error = ""
        self._set_dirty(True)

    def _save(self) -> None:
        """Write the editor to its route file; a new route becomes the cavebot's route."""
        if not self._name:
            self.lbl_msg.configure(text="Not saved: press New to name the route")
            return
        if not self._waypoints:
            self.lbl_msg.configure(text="Not saved: add a waypoint first")
            return
        first = self._name not in route_names(self._routes_dir)
        try:
            save_route(self._routes_dir, self._name, self._waypoints, self._buy)
        except (OSError, RouteError) as exc:
            self.lbl_msg.configure(text=f"Not saved: {exc}")
            return
        self._set_dirty(False)
        self.lbl_msg.configure(text=f"Saved {self._name}")
        if first:
            self._refresh_names()
            self.menu_route.set(self._name)
            self.submit()

    def _add_action(self, action: str) -> None:
        """Add *action* on the character's tile."""
        at = self._stand.stood if self._recording else None
        try:
            wp = make_waypoint(action, self.ent_label.get(), at or self._pos)
        except RouteError as exc:
            self.lbl_msg.configure(text=str(exc))
            return
        self._waypoints.append(wp)
        self.lbl_msg.configure(text=f"Added {wp.action} ({len(self._waypoints)} waypoints)")
        self._changed()
        self.wp_list.see("end")

    def _add_step(self, dx: int, dy: int) -> None:
        """Add a step (one walk key *dx*, *dy*) on the bot's sqm; 0, 0: a stand."""
        count = len(self._waypoints)
        self._add_action("stand")
        if (dx, dy) != (0, 0) and len(self._waypoints) > count:
            wp = replace(self._waypoints[-1], action="step", label=WALK_KEYS[dx, dy])
            self._waypoints[-1] = wp
            self.lbl_msg.configure(text=f"Added step {wp.label} ({len(self._waypoints)} waypoints)")
            self._changed()

    def _clear(self) -> None:
        """Empty the editor, after confirming; the route file keeps its waypoints until Save."""
        if self._waypoints and messagebox.askyesno("Clear", "Remove every waypoint?"):
            self._waypoints.clear()
            self._changed()

    def _new(self) -> None:
        """Ask for a name and start that route; unnamed editor waypoints go into it."""
        if not self._discard_ok():
            return
        name = (simpledialog.askstring("New route", "Route name", parent=self._root) or "").strip()
        if not name:
            return
        try:
            exists = route_path(self._routes_dir, name).exists()
        except RouteError as exc:
            self.lbl_msg.configure(text=str(exc))
            return
        if exists:
            self.lbl_msg.configure(text=f"Route {name} already exists. Pick it instead.")
            return
        if self._name:
            self._waypoints = []
        self._name = name
        self._refresh_names()
        self.menu_route.set(name)
        self._changed()
        self.lbl_msg.configure(text=f"New route {name}. Press Save to keep it.")

    def _delete(self) -> None:
        """Delete the dropdown's route, after confirming; the cavebot moves off it first."""
        name = self.menu_route.get()
        if name not in route_names(self._routes_dir):
            self.lbl_msg.configure(text="Pick a route to delete")
            return
        if not messagebox.askyesno("Delete route", f"Delete route {name}?"):
            return
        path = picked_config()
        try:
            drop_route(load_real_config(path), name).save(path)
        except ConfigError as exc:
            self.lbl_msg.configure(text=f"Not deleted: {plain_reason(str(exc))}")
            return
        route_path(self._routes_dir, name).unlink()
        self.ctx.config_changed()
        self._reload()
        self.lbl_msg.configure(text=f"Deleted {name}")

    def _toggle(self) -> None:
        if self._recording:
            self._stop_recording()
            return
        self._recording = True
        self._stand = StandTracker()
        self._stood_before = None
        self.btn_record.configure(text="Stop recording")
        self._draw()

    def _stop_recording(self) -> None:
        self._recording = False
        self.btn_record.configure(text="Start recording")
        self._draw()

    def _auto_stop_recording(self) -> None:
        """The cavebot started: stop recording and save what was recorded."""
        self._stop_recording()
        if self._dirty:
            self._save()
        saved = self.lbl_msg.cget("text")
        self.lbl_msg.configure(text=f"Cavebot started, recording stopped. {saved}")

    def on_poll(self, snap: WorldState) -> None:
        for field, read in LAST_READ.items():
            if field in self._last_read and self._shown_read.get(field) is not read:
                self._shown_read[field] = read
                self._show_read(field, *read)
        self._pos = pos = snap.position
        self._status = snap.position_status
        if pos != Position(0, 0, 0):
            self._last = pos
        cavebot_on = bool(self._switches[SWITCH.field].get()) or self.ctx.live_cavebot() is not None
        if should_stop_recording(self._recording, cavebot_on):
            self._auto_stop_recording()
        if self._recording:
            self._stand.update(pos)
            # The tile stood on, never the one being walked to.
            stood = self._stand.stood
            try:
                tiles = max(1, int(self.ent_tiles.get()))
            except ValueError:
                tiles = 5
            if stood is not None and self._stood_before is not None:
                stairs = stairs_waypoint(self._waypoints, self._stood_before, stood)
                if stairs is not None:
                    self._waypoints.append(stairs)
            self._stood_before = stood or self._stood_before
            if stood is not None and should_add(self._waypoints, stood, tiles):
                self._waypoints.append(
                    Waypoint(stood.x, stood.y, stood.z, self.menu_record_as.get())
                )
                self._changed()
        self._draw()

    def _show_read(self, field: str, n: int | None, pixels: np.ndarray | None) -> None:
        text, picture = self._last_read[field]
        text.configure(text=f"last read: {'?' if n is None else n}")
        # Not found: a 1x1 dark dot (customtkinter keeps the old picture on image=None).
        pixels = np.zeros((1, 1, 3), np.uint8) if pixels is None else pixels
        image = Image.fromarray(np.ascontiguousarray(pixels))
        picture.configure(image=ctk.CTkImage(image, size=image.size))

    def reload_options(self) -> None:
        super().reload_options()
        self._reload()

    def apply(self) -> BotConfig:
        path = picked_config()
        values = {field: read() for field, read in self._readers.items()}
        # doc: docs/prs/GUI_visual_changes.md#start-from-selected
        values[START.field] = self.start_waypoint() + 1
        cfg = apply_cavebot(load_real_config(path), values)
        cfg.save(path)
        return cfg


def _item_image(item: str) -> ctk.CTkImage | None:
    """*item*'s sprite for a button or label; None when it has none."""
    path = item_picture(item)
    if not path.exists():
        return None
    image = Image.open(path)
    return ctk.CTkImage(image, size=image.size)
