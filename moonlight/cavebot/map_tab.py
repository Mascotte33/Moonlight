"""Map tab: the whole game map with the Cavebot tab's route on it, editable.

Left drag pans, the wheel zooms, ▲/▼ change the floor. A left click on a
waypoint selects it, a left drag moves it to the sqm dropped on (the floor
shown) and saves the route file. Right click: on an empty sqm
"Add <kind> here" (after the selected waypoint; a kind with a label takes
the Cavebot tab's Label box), on a waypoint its kind or Delete; on (or
next to) a route line also "Add walk between N and M" (other kinds in the
submenu under it; it saves the route file). Edits wait while the cavebot
walks the route. Undo (or
Ctrl+Z) takes back the last map edit. The list on the right shows every
waypoint; a click there selects it and moves the map to it. Monsters shows
the spawn sqm from ``data/spawns.json``, only those whose name holds the
typed text. The route is the Cavebot tab's list itself, so both tabs show
every edit at once; the Cavebot tab's Save writes it.

# doc: docs/prs/map.md#map-tab
# doc: docs/prs/map.md#map-sync
# doc: docs/prs/route-tools.md#map-editing
"""

from __future__ import annotations

import tkinter as tk
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

import customtkinter as ctk
import numpy as np
from PIL import Image, ImageTk

from moonlight.cavebot.recorder import make_waypoint
from moonlight.cavebot.route import ACTIONS, RouteError, Waypoint, has_tile
from moonlight.cavebot.route_map import (
    MapTiles,
    MapView,
    Spot,
    bad_legs,
    leg_near,
    leg_path,
    waypoint_at,
)
from moonlight.cavebot.route_plan import PICTURES_DIR, SPAWNS_FILE, picture_files, spawn_points
from moonlight.core.state import Position
from moonlight.core.wiring import MAP_DIR, walk_map_walkable
from moonlight.gui import theme
from moonlight.gui.tab_base import Label, Row, Tab

if TYPE_CHECKING:  # pragma: no cover
    from moonlight.cavebot.tab import CavebotTab
    from moonlight.core.state import WorldState

__all__ = ["MapTab", "UndoStack", "matching_spawns", "move_waypoint_to"]

#: Shown first without a route or a known position (Thais).
START_SPOT = (32369, 32220, 7)
#: A press that moves less than this many pixels is a click, not a drag.
CLICK_PIXELS = 4
#: Kinds the map adds on a sqm (label, goto, check and deposit have no sqm).
#: ``x y z`` (and an optional note) written here by tools (``find_gaps.py``) to show
#: that sqm: the Map tab centres on it and rings it, without raising the window.
GOTO_FILE = Path(__file__).resolve().parents[2] / "logs" / "map_goto.txt"
MAP_KINDS = tuple(a for a in ACTIONS if a not in ("label", "goto", "check", "deposit"))


def tooltip(index: int, wp: Waypoint) -> str:
    """The hover and list text of waypoint *index* (0-based; shown 1-based like the Cavebot tab)."""
    where = f"  ({wp.x}, {wp.y}, {wp.z})" if has_tile(wp) else ""
    return f"{index + 1}  {wp.action}{where}  {wp.label}".rstrip()


# doc: docs/prs/route-tools.md#monster-pictures
def _load_pictures() -> dict[str, np.ndarray]:
    """Each monster's first gif frame as RGBA, at most 32 px."""
    pictures = {}
    for name, file in picture_files(SPAWNS_FILE, PICTURES_DIR).items():
        with Image.open(file) as gif:
            frame = gif.convert("RGBA")
        frame.thumbnail((32, 32))
        pictures[name] = np.asarray(frame)
    return pictures


def matching_spawns(spawns: dict[Spot, list[str]], typed: str) -> dict[Spot, list[str]]:
    """The spawn sqm with a monster whose name holds *typed* (any case); all when empty."""
    typed = typed.strip().lower()
    if not typed:
        return spawns
    return {spot: names for spot, names in spawns.items()
            if any(typed in name.lower() for name in names)}  # fmt: skip


def move_waypoint_to(waypoints: list[Waypoint], index: int, sqm: Spot) -> bool:
    """Put waypoint *index* on *sqm* (x, y, z); False when it has no sqm or is there already."""
    wp = waypoints[index]
    if not has_tile(wp) or (wp.x, wp.y, wp.z) == sqm:
        return False
    x, y, z = sqm
    waypoints[index] = replace(wp, x=x, y=y, z=z)
    return True


# doc: docs/prs/route-tools.md#map-editing
class UndoStack:
    """Map edits as (before, after) waypoint lists; Undo restores *before*.

    An edit made elsewhere (the Cavebot tab, loading a route) leaves the list
    unlike the last *after*: then the stack no longer fits and is dropped.
    """

    def __init__(self) -> None:
        self._edits: list[tuple[list[Waypoint], list[Waypoint]]] = []

    def push(self, before: list[Waypoint], after: list[Waypoint]) -> None:
        self._edits.append((before, list(after)))

    def undo(self, waypoints: list[Waypoint]) -> bool:
        """Put the last edit's *before* into *waypoints*; False when there is none that fits."""
        if not self._edits or self._edits[-1][1] != waypoints:
            self._edits.clear()
            return False
        waypoints[:] = self._edits.pop()[0]
        return True


class MapTab(Tab):
    """The map, the route on it and the live character."""

    title = "Map"
    scrolls = False
    #: The Cavebot tab whose route this map shows and edits (set by the app).
    editor: CavebotTab

    def build(self, parent: ctk.CTkFrame) -> None:
        bar = Row(parent)
        bar.pack(fill="x", padx=theme.PAD, pady=(theme.PAD, theme.UNIT))
        for arrow, by in (("▲", -1), ("▼", 1)):
            ctk.CTkButton(
                bar, text=arrow, width=32, fg_color=theme.RAISED, hover_color=theme.HOVER,
                command=lambda by=by: self._floor(by),
            ).pack(side="left", padx=(0, theme.UNIT))  # fmt: skip
        ctk.CTkButton(
            bar, text="Undo", width=56, fg_color=theme.RAISED, hover_color=theme.HOVER,
            command=self._undo_edit,
        ).pack(side="left", padx=(theme.UNIT, 0))  # fmt: skip
        ctk.CTkButton(
            bar, text="Delete selected", width=110, fg_color=theme.RAISED,
            hover_color=theme.HOVER, command=self._delete_selected,
        ).pack(side="left", padx=(theme.UNIT, 0))  # fmt: skip
        self.lbl_where = Label(bar, text="", anchor="w")
        self.lbl_where.pack(side="left", padx=theme.PAD)
        self.chk_follow = ctk.CTkCheckBox(bar, text="Follow me")
        self.chk_follow.pack(side="right")
        self.ent_monster = ctk.CTkEntry(bar, width=120, placeholder_text="monster name")
        self.ent_monster.pack(side="right", padx=theme.UNIT)
        self.ent_monster.bind("<KeyRelease>", lambda _e: self._monsters_changed())
        self.chk_monsters = ctk.CTkCheckBox(bar, text="Monsters", command=self._monsters_changed)
        self.chk_monsters.pack(side="right", padx=theme.UNIT)
        self.lbl_msg = Label(parent, text="", anchor="w", text_color=theme.AMBER)
        self.lbl_msg.pack(fill="x", padx=theme.PAD)

        body = Row(parent)
        body.pack(fill="both", expand=True, padx=theme.PAD, pady=(0, theme.PAD))
        self.lst_waypoints = tk.Listbox(
            body, width=30, bg=theme.PANEL, fg=theme.TEXT, selectbackground=theme.HOVER,
            highlightthickness=0, borderwidth=0, activestyle="none", exportselection=False,
            selectmode="extended",
            font=(theme.MONO, 10),
        )  # fmt: skip
        self.lst_waypoints.pack(side="right", fill="y", padx=(theme.UNIT, 0))
        self.lst_waypoints.bind("<<ListboxSelect>>", self._list_clicked)
        self.lst_waypoints.bind("<Delete>", lambda _e: self._delete_selected())
        self.canvas = tk.Canvas(body, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(side="left", fill="both", expand=True)
        self._image_id = self.canvas.create_image(0, 0, anchor="nw")
        self._photo: ImageTk.PhotoImage | None = None
        self.lbl_tip = tk.Label(self.canvas, bg=theme.PANEL, fg=theme.TEXT, justify="left")

        self.view = MapView(*START_SPOT)
        self._centred = False
        self.tiles = MapTiles(MAP_DIR)
        walkable = walk_map_walkable(MAP_DIR)
        self._path = leg_path(walkable) if walkable is not None else None
        self._me: tuple[int, int, int] | None = None
        self._drawn: object = None
        self._listed: tuple[Waypoint, ...] | None = None
        self._undo = UndoStack()
        #: All spawn sqm (loaded on the first Monsters tick) and those shown.
        self._spawns: dict[Spot, list[str]] | None = None
        self._shown_spawns: dict[Spot, list[str]] = {}
        #: Each monster's RGBA picture (loaded with the spawns).
        self._pictures: dict[str, np.ndarray] = {}
        #: The left press: where, and the waypoint under it (dragged) or None (pan).
        self._press: tuple[int, int] | None = None
        self._view_at_press = (0, 0)
        self._dragging: int | None = None
        self._before_drag: list[Waypoint] = []
        self._moved = False
        #: The sqm GOTO_FILE asked to show, and that file's last change time.
        self._asked: Spot | None = None
        self._goto_mtime = 0.0
        self._ring = c_ring = self.canvas.create_oval(0, 0, 0, 0, outline="#ff2020", width=3)
        self.canvas.itemconfigure(c_ring, state="hidden")

        c = self.canvas
        c.bind("<Configure>", self._resized)
        c.bind("<ButtonPress-1>", self._pressed)
        c.bind("<B1-Motion>", self._dragged)
        c.bind("<ButtonRelease-1>", self._released)
        c.bind("<Button-3>", self._menu)
        c.bind("<Motion>", self._hover)
        c.bind("<Leave>", lambda _e: self.lbl_tip.place_forget())
        c.bind("<Control-z>", lambda _e: self._undo_edit())
        c.bind("<Delete>", lambda _e: self._delete_selected())
        c.bind("<MouseWheel>", lambda e: self._zoom(1 if e.delta > 0 else -1, e))
        c.bind("<Button-4>", lambda e: self._zoom(1, e))  # Linux wheel
        c.bind("<Button-5>", lambda e: self._zoom(-1, e))

    # -- drawing -----------------------------------------------------------

    @property
    def _waypoints(self) -> list[Waypoint]:
        return self.editor.route_waypoints

    def on_poll(self, snap: WorldState) -> None:
        pos = snap.position
        self._me = (pos.x, pos.y, pos.z) if pos.x else None
        if not self._centred:
            self._centre_on_start()
        self._check_goto()
        if self.chk_follow.get() and self._me is not None:
            self.view.x, self.view.y, self.view.z = self._me
        self._draw()
        self._place_ring()

    def _check_goto(self) -> None:
        """Centre on the sqm in GOTO_FILE when the file changed."""
        try:
            mtime = GOTO_FILE.stat().st_mtime
        except OSError:
            return
        if mtime == self._goto_mtime:
            return
        self._goto_mtime = mtime
        parts = GOTO_FILE.read_text(encoding="utf-8").split(maxsplit=3)
        try:
            spot = (int(parts[0]), int(parts[1]), int(parts[2]))
        except (IndexError, ValueError):
            return
        self._asked = spot
        self._centred = True
        self.chk_follow.deselect()
        self.view.x, self.view.y, self.view.z = spot
        note = parts[3].strip() if len(parts) > 3 else ""
        self.lbl_msg.configure(text=f"Asked about the red ring. {note}".strip())

    def _place_ring(self) -> None:
        """The red ring round the asked sqm, when it is on the floor shown."""
        spot, v = self._asked, self.view
        if spot is None or spot[2] != v.z:
            self.canvas.itemconfigure(self._ring, state="hidden")
            return
        x0, y0 = v.origin
        px, py = (spot[0] - x0) * v.scale, (spot[1] - y0) * v.scale
        pad = max(v.scale, 6)
        self.canvas.coords(self._ring, px - pad, py - pad, px + v.scale + pad, py + v.scale + pad)
        self.canvas.itemconfigure(self._ring, state="normal")
        self.canvas.tag_raise(self._ring)

    def _centre_on_start(self) -> None:
        """First look: the route's first waypoint, else the character."""
        spot = next(((wp.x, wp.y, wp.z) for wp in self._waypoints if has_tile(wp)), self._me)
        if spot is not None:
            self.view.x, self.view.y, self.view.z = spot
            self._centred = True

    def _draw(self) -> None:
        v = self.view
        selected = self.editor.selected_waypoint
        waypoints = tuple(self._waypoints)
        self._fill_list(waypoints, selected)
        key = (v.x, v.y, v.z, v.scale, v.width, v.height, waypoints, selected, self._me,
               id(self._shown_spawns))  # fmt: skip
        if key == self._drawn:
            return
        self._drawn = key
        bad = bad_legs(self._waypoints, self._path) if self._path is not None else []
        image = v.render(self.tiles, self._waypoints, bad, selected=selected, me=self._me,
                         path=self._path, monsters=self._shown_spawns,
                         pictures=self._pictures)  # fmt: skip
        self._photo = ImageTk.PhotoImage(Image.fromarray(image))
        self.canvas.itemconfigure(self._image_id, image=self._photo)

    def _fill_list(self, waypoints: tuple[Waypoint, ...], selected: int | None) -> None:
        """The list on the right: every waypoint, the selected one highlighted."""
        lst = self.lst_waypoints
        if waypoints != self._listed:
            self._listed = waypoints
            lst.delete(0, "end")
            for i, wp in enumerate(waypoints):
                lst.insert("end", tooltip(i, wp))
        if self._list_row() != selected and len(self._list_rows()) <= 1:
            lst.selection_clear(0, "end")
            if selected is not None and selected < len(waypoints):
                lst.selection_set(selected)
                lst.see(selected)

    def _list_rows(self) -> list[int]:
        return [int(r) for r in self.lst_waypoints.curselection()]  # type: ignore[no-untyped-call]

    def _list_row(self) -> int | None:
        rows = self.lst_waypoints.curselection()  # type: ignore[no-untyped-call]
        return int(rows[0]) if rows else None

    def _list_clicked(self, _event: tk.Event) -> None:
        i = self._list_row()
        if i is None:
            return
        self.editor.map_selected(i)
        wp = self._waypoints[i]
        if has_tile(wp):
            self.view.x, self.view.y, self.view.z = wp.x, wp.y, wp.z
            self.chk_follow.deselect()
            self._show_where(None)
        self._draw()

    def _monsters_changed(self) -> None:
        if not self.chk_monsters.get():
            self._shown_spawns = {}
        else:
            if self._spawns is None:
                if not SPAWNS_FILE.exists():
                    refresh = "run python tools/map.py refresh"
                    self.lbl_msg.configure(text=f"No {SPAWNS_FILE}: {refresh}")
                    self.chk_monsters.deselect()
                    return
                self._spawns = spawn_points(SPAWNS_FILE)
                if PICTURES_DIR.exists():
                    self._pictures = _load_pictures()
                else:
                    refresh = "run python tools/map.py refresh"
                    self.lbl_msg.configure(text=f"No {PICTURES_DIR}: {refresh}")
            self._shown_spawns = matching_spawns(self._spawns, str(self.ent_monster.get()))
        self._draw()

    def _resized(self, event: tk.Event) -> None:
        self.view.width, self.view.height = max(event.width, 1), max(event.height, 1)
        self._draw()

    def _floor(self, by: int) -> None:
        self.view.z = min(max(self.view.z + by, 0), 15)
        self.chk_follow.deselect()
        self._draw()
        self._show_where(None)

    def _zoom(self, steps: int, event: tk.Event) -> None:
        self.view.zoom(steps, event.x, event.y)
        self._draw()

    # -- mouse -------------------------------------------------------------

    def _sqm(self, event: tk.Event) -> tuple[int, int, int]:
        x, y = self.view.sqm_at(event.x, event.y)
        return x, y, self.view.z

    def _show_where(self, event: tk.Event | None) -> None:
        if event is None:
            text = f"Floor {self.view.z}"
        else:
            x, y, z = self._sqm(event)
            text = f"Floor {z}   sqm ({x}, {y}, {z})"
        self.lbl_where.configure(text=text)

    def _hover(self, event: tk.Event) -> None:
        self._show_where(event)
        sqm = self._sqm(event)
        i = waypoint_at(self._waypoints, *sqm)
        if i is not None:
            text = tooltip(i, self._waypoints[i])
        elif sqm in self._shown_spawns:
            text = ", ".join(self._shown_spawns[sqm])
        else:
            self.lbl_tip.place_forget()
            return
        self.lbl_tip.configure(text=text)
        self.lbl_tip.place(x=event.x + 14, y=event.y + 14)

    def _movable(self) -> bool:
        """Map edits (moves, adds, deletes, Undo) are fine unless the cavebot walks the route.

        The Cavebot switch alone does not stop it: the bot may be waiting to
        start. A walking cavebot runs its own copy, so it is left alone.
        """
        if self.editor.route_walking:
            self.lbl_msg.configure(text="Stop the bot to move waypoints")
            return False
        return True

    def _edited(self, before: list[Waypoint], selected: int | None) -> None:
        """A map edit changed the route from *before*: remember it for Undo, tell the editor."""
        self._undo.push(before, self._waypoints)
        self.editor.map_edited(selected)
        self._draw()

    def _undo_edit(self) -> None:
        if not self._movable():
            return
        saved = not self.editor.unsaved
        if not self._undo.undo(self._waypoints):
            self.lbl_msg.configure(text="Nothing to undo")
            return
        selected = self.editor.selected_waypoint
        if selected is not None and selected >= len(self._waypoints):
            selected = len(self._waypoints) - 1 if self._waypoints else None
        self.editor.map_edited(selected)
        # The file had the route as it was (a drop saves): keep it so.
        self.lbl_msg.configure(text=f"Undone. {self.editor.map_save()}" if saved else "Undone")
        self._draw()

    def _pressed(self, event: tk.Event) -> None:
        self.canvas.focus_set()  # for Ctrl+Z
        self._press = (event.x, event.y)
        self._view_at_press = (self.view.x, self.view.y)
        self._moved = False
        self._dragging = waypoint_at(self._waypoints, *self._sqm(event))
        self._before_drag = list(self._waypoints)

    def _dragged(self, event: tk.Event) -> None:
        if self._press is None:
            return
        px, py = self._press
        if not self._moved and max(abs(event.x - px), abs(event.y - py)) < CLICK_PIXELS:
            return
        self._moved = True
        i = self._dragging
        if i is None or self.editor.route_walking:
            # Pan by the whole drag since the press: per-event moves of a
            # pixel or two round to 0 sqm and a slow drag went nowhere.
            self.view.x, self.view.y = self._view_at_press
            self.view.pan(event.x - px, event.y - py)
            self.chk_follow.deselect()
        else:
            move_waypoint_to(self._waypoints, i, self._sqm(event))
        self._draw()

    def _released(self, _event: tk.Event) -> None:
        if self._press is None:
            return
        self._press = None
        i = self._dragging
        if i is None:
            return  # a pan, or a click on an empty sqm: nothing to do
        if not self._moved:
            self.editor.map_selected(i)
            self._draw()
        elif not self._movable():
            pass  # it panned instead; the message says why
        elif self._waypoints != self._before_drag:
            self._edited(self._before_drag, i)  # the drag moved it
            saved = self.editor.map_save()
            self.lbl_msg.configure(text=f"Moved waypoint {i + 1}. {saved} (Undo takes back)")

    def _add(self, kind: str, sqm: tuple[int, int, int], at: int | None = None) -> None:
        """Add a *kind* waypoint on *sqm* at index *at*, else after the selected one
        (else at the end). One put between two waypoints saves the route file."""
        between = at is not None
        if not self._movable():
            return
        try:
            wp = make_waypoint(kind, self.editor.typed_label(), Position(*sqm))
        except RouteError as exc:
            self.lbl_msg.configure(text=f"{exc} (type it in the Cavebot tab's Label box)")
            return
        before = list(self._waypoints)
        if at is None:
            selected = self.editor.selected_waypoint
            at = len(self._waypoints) if selected is None else selected + 1
        self._waypoints.insert(at, wp)
        self._edited(before, at)
        if between:
            saved = self.editor.map_save()
            self.lbl_msg.configure(text=f"Added {kind} {at + 1}. {saved} (Undo takes back)")
        else:
            self.lbl_msg.configure(text=f"Added {kind} {at + 1}")

    def _menu(self, event: tk.Event) -> None:
        sqm = self._sqm(event)
        i = waypoint_at(self._waypoints, *sqm)
        menu = tk.Menu(self.canvas, tearoff=False)
        if i is None:
            leg = leg_near(self._waypoints, sqm, self._path)
            if leg is not None:
                a, b = leg
                between = f"between {a + 1} and {b + 1}"
                menu.add_command(
                    label=f"Add walk {between}", command=partial(self._add, "walk", sqm, a + 1)
                )
                kinds = tk.Menu(menu, tearoff=False)
                for kind in MAP_KINDS:
                    kinds.add_command(label=kind, command=partial(self._add, kind, sqm, a + 1))
                menu.add_cascade(label=f"Add other {between}", menu=kinds)
                menu.add_separator()
            for kind in MAP_KINDS:
                menu.add_command(label=f"Add {kind} here", command=partial(self._add, kind, sqm))
        else:
            for kind in MAP_KINDS:
                menu.add_command(label=kind, command=partial(self._set_kind, i, kind))
            menu.add_separator()
            menu.add_command(label="Delete", command=partial(self._delete, i))
        menu.tk_popup(event.x_root, event.y_root)

    def _set_kind(self, index: int, kind: str) -> None:
        if not self._movable():
            return
        wp = self._waypoints[index]
        label = wp.label or self.editor.typed_label()
        try:
            new = make_waypoint(kind, label, Position(wp.x, wp.y, wp.z))
        except RouteError as exc:
            self.lbl_msg.configure(text=f"{exc} (type it in the Cavebot tab's Label box)")
            return
        before = list(self._waypoints)
        self._waypoints[index] = new
        self._edited(before, index)

    def _delete(self, index: int) -> None:
        self._delete_rows({index})

    def _delete_selected(self) -> None:
        """Delete the waypoints picked in the list (shift/ctrl click for more)."""
        rows = set(self._list_rows())
        if not rows and self.editor.selected_waypoint is not None:
            rows = {self.editor.selected_waypoint}
        if not rows:
            self.lbl_msg.configure(text="Pick waypoints in the list first")
            return
        self._delete_rows(rows)

    def _delete_rows(self, rows: set[int]) -> None:
        """Delete *rows* when the route still joins up after; else say why."""
        from moonlight.cavebot.route_map import deleting_breaks

        if not self._movable():
            return
        why = deleting_breaks(self._waypoints, rows, self._path)
        if why is not None:
            self.lbl_msg.configure(text=f"Not deleted: {why}")
            return
        before = list(self._waypoints)
        for i in sorted(rows, reverse=True):
            del self._waypoints[i]
        first = min(rows)
        selected = min(first, len(self._waypoints) - 1) if self._waypoints else None
        self.lst_waypoints.selection_clear(0, "end")
        n = len(rows)
        self.lbl_msg.configure(
            text=f"Deleted {n} waypoint{'s' if n > 1 else ''} (Undo brings back)"
        )
        self._edited(before, selected)
