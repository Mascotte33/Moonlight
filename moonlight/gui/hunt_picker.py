"""Hunts window: every hunt in one table to find and pick (owner 2026-12-19).

Each row is a hunt: its profile, route, level range, **depot city** (where
the route refills; it starts the hunt from that depot), exp/h, profit/h, free
or premium account and the route's Works mark. Type to keep only the hunts
whose name holds every word; the city and account menus and "Your level"
narrow it more. A click on a heading sorts by it (again: the other way).
A click on a row picks that hunt: on the Dashboard its profile is loaded, on
the Cavebot tab its route is opened.

The depot city comes from the route's first ``finddepo`` waypoint (the city
whose depot is within ``CITY_DEPOT_SQM`` of it). Exp/h, profit/h and the
account come from ``data/hunt_stats.csv`` (knight solo numbers from
TibiaPal/TibiaRoute), keyed by the route name without its level range; a
hunt it lacks shows a dash. A hunt with no account there is premium when its
depot city is a premium city.
"""

from __future__ import annotations

import csv
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

import customtkinter as ctk

from moonlight.cavebot.route_plan import CITY_DEPOT_SQM, nearest_city
from moonlight.gui import theme
from moonlight.gui.loop_factory import CONFIGS_DIR
from moonlight.gui.rotation_tab import STATUS_MARKS
from moonlight.gui.tab_base import Label, Row

__all__ = [
    "ANY",
    "COLUMNS",
    "HUNT_STATS_FILE",
    "HuntPicker",
    "HuntRow",
    "HuntStats",
    "city_label",
    "depot_city",
    "filter_rows",
    "hunt_key",
    "hunt_rows",
    "load_hunt_stats",
    "per_hour",
    "sort_rows",
]

HUNT_STATS_FILE = Path("data") / "hunt_stats.csv"
#: Depots outside ``CITY_DEPOTS`` (no city travel there) that routes still refill at.
OTHER_DEPOTS = {"Targuna": (31946, 31902, 7)}
#: The cities a free account can enter; every other city is premium.
FREE_CITIES = frozenset({"Venore", "Thais", "Carlin", "AbDendriel", "Kazordoon", "Targuna"})
_CITY_NAMES = {
    "AbDendriel": "Ab'Dendriel",
    "PortHope": "Port Hope",
    "LibertyBay": "Liberty Bay",
    "GrayBeach": "Gray Beach",
}
#: :func:`filter_rows`' "no filter" choice.
ANY = "All"
_LEVELS = re.compile(r"\s+(\d+)-(\d+)$")


@dataclass(frozen=True)
class HuntStats:
    """One hunt's numbers from ``data/hunt_stats.csv`` (None: not known)."""

    exp_h: int | None
    profit_h: int | None
    account: str
    source: str


@dataclass(frozen=True)
class HuntRow:
    """One hunt in the table; *profile* is "" for a route no profile uses."""

    name: str
    profile: str
    route: str
    min_level: int
    max_level: int
    city: str
    exp_h: int | None
    profit_h: int | None
    account: str
    status: str


def hunt_key(route: str) -> str:
    """The route name without its level range: ``YalaharDragons 60-100`` -> ``YalaharDragons``."""
    return _LEVELS.sub("", route).strip()


def city_label(city: str) -> str:
    """How a city is written in the table (``PortHope`` -> ``Port Hope``)."""
    return _CITY_NAMES.get(city, city)


def per_hour(value: int | None) -> str:
    """``1_500_000`` -> ``1.5kk``, ``45_000`` -> ``45k``; None -> a dash."""
    if value is None:
        return "\u2014"
    size = abs(value)
    if size >= 1_000_000:
        text = f"{size / 1_000_000:.2f}".rstrip("0").rstrip(".") + "kk"
    elif size >= 1_000:
        text = f"{size / 1_000:.1f}".rstrip("0").rstrip(".") + "k"
    else:
        text = str(size)
    return ("-" if value < 0 else "") + text


def load_hunt_stats(path: Path = HUNT_STATS_FILE) -> dict[str, HuntStats]:
    """Every hunt's numbers by :func:`hunt_key`; {} when the file is missing."""
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return {}
    rows = csv.DictReader(ln for ln in lines if not ln.startswith("#"))

    def number(text: str | None) -> int | None:
        text = (text or "").strip()
        return int(text) if text else None

    return {
        row["hunt"].strip(): HuntStats(
            number(row.get("exp_h")),
            number(row.get("profit_h")),
            (row.get("account") or "").strip(),
            (row.get("source") or "").strip(),
        )
        for row in rows
        if (row.get("hunt") or "").strip()
    }


def depot_city(waypoints: list[dict[str, Any]]) -> str:
    """The city of the route's first ``finddepo`` (or ``depot``) waypoint, "" when none."""
    for wp in waypoints:
        if wp.get("action") not in ("finddepo", "depot") or "x" not in wp:
            continue
        x, y, z = int(wp["x"]), int(wp["y"]), int(wp.get("z", 7))
        city = nearest_city(x, y, z)
        if city is not None:
            return city
        for name, (dx, dy, dz) in OTHER_DEPOTS.items():
            if abs(dz - z) <= 2 and max(abs(dx - x), abs(dy - y)) <= CITY_DEPOT_SQM:
                return name
        return ""
    return ""


#: Route path -> ((size, mtime), its depot city): a route is read once until it changes.
_CITIES: dict[str, tuple[tuple[int, int], str]] = {}


def _route_city(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return ""
    stamp = (st.st_size, st.st_mtime_ns)
    seen = _CITIES.get(str(path))
    if seen is not None and seen[0] == stamp:
        return seen[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        city = depot_city(list(data.get("waypoints", [])))
    except (OSError, ValueError, AttributeError, TypeError):
        city = ""
    _CITIES[str(path)] = (stamp, city)
    return city


def _route_levels(route: str) -> tuple[int, int]:
    found = _LEVELS.search(route)
    return (int(found[1]), int(found[2])) if found else (0, 0)


def hunt_rows(
    configs_dir: str | Path = CONFIGS_DIR,
    routes_dir: str | Path = Path("data/waypoints"),
    stats: dict[str, HuntStats] | None = None,
) -> list[HuntRow]:
    """A row per profile with its route's facts, then one per route no profile uses.

    Sorted by name. An unreadable profile is left out.
    """
    stats = load_hunt_stats() if stats is None else stats
    routes = {p.stem: p for p in Path(routes_dir).glob("*.json")}
    rows: list[HuntRow] = []
    used: set[str] = set()

    def row(name: str, profile: str, route: str, low: int, high: int, status: str) -> HuntRow:
        city = _route_city(routes[route]) if route in routes else ""
        numbers = stats.get(hunt_key(route), HuntStats(None, None, "", ""))
        account = numbers.account or ("premium" if city and city not in FREE_CITIES else "")
        return HuntRow(
            name, profile, route, low, high, city, numbers.exp_h, numbers.profit_h, account, status
        )

    for path in sorted(Path(configs_dir).glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            route = str(data.get("modules", {}).get("cavebot", {}).get("route") or "")
            low, high = int(data.get("min_level", 0)), int(data.get("max_level", 0))
            status = str(data.get("route_status") or "unknown")
        except (OSError, ValueError, AttributeError, TypeError):
            continue
        used.add(route)
        rows.append(row(path.stem, path.stem, route, low, high, status))
    for route in sorted(set(routes) - used):
        rows.append(row(route, "", route, *_route_levels(route), "unknown"))
    return sorted(rows, key=lambda r: r.name.lower())


def filter_rows(
    rows: list[HuntRow],
    query: str = "",
    city: str = ANY,
    account: str = ANY,
    level: int | None = None,
) -> list[HuntRow]:
    """The rows that hold every word of *query* (name, route or city), in *city*,
    for *account* (free hunts also suit premium) and whose range holds *level*."""
    words = query.lower().replace("'", "").split()
    found = []
    for r in rows:
        text = f"{r.name} {r.route} {city_label(r.city)} {r.city}".lower().replace("'", "")
        if not all(w in text for w in words):
            continue
        if city != ANY and city_label(r.city) != city:
            continue
        if account == "free" and r.account != "free":
            continue
        if level is not None and not r.min_level <= level <= (r.max_level or level):
            continue
        found.append(r)
    return found


#: Column key -> (heading, width in px).
COLUMNS: dict[str, tuple[str, int]] = {
    "name": ("Hunt", 230),
    "levels": ("Levels", 72),
    "city": ("Depot city", 104),
    "exp_h": ("Exp/h", 72),
    "profit_h": ("Profit/h", 76),
    "account": ("Account", 76),
    "status": ("Works", 56),
}


def sort_rows(rows: list[HuntRow], key: str, descending: bool = False) -> list[HuntRow]:
    """*rows* by column *key*; a hunt without that value stays at the end either way."""

    def value(r: HuntRow) -> Any:
        if key == "levels":
            return (r.min_level, r.max_level)
        if key == "city":
            return city_label(r.city).lower() or None
        if key == "name":
            return r.name.lower()
        if key == "status":
            return {"works": 0, "unknown": 1, "broken": 2}.get(r.status, 1)
        found = getattr(r, key)
        return found or None if isinstance(found, str) else found

    known = [r for r in rows if value(r) is not None]
    unknown = [r for r in rows if value(r) is None]
    return sorted(known, key=value, reverse=descending) + unknown


def _cell(r: HuntRow, key: str) -> tuple[str, str]:
    """A cell's text and colour."""
    if key == "name":
        return r.name, theme.TEXT
    if key == "levels":
        return f"{r.min_level}-{r.max_level}", theme.TEXT_DIM
    if key == "city":
        return city_label(r.city) or "\u2014", theme.MANA if r.city else theme.TEXT_MUTED
    if key in ("exp_h", "profit_h"):
        value = getattr(r, key)
        colour = theme.TEXT_MUTED if value is None else theme.TEXT
        if key == "profit_h" and value is not None:
            colour = theme.BLOOD if value < 0 else theme.LIFE
        return per_hour(value), colour
    if key == "account":
        colour = {"free": theme.LIFE, "premium": theme.AMBER}.get(r.account, theme.TEXT_MUTED)
        return r.account or "\u2014", colour
    mark, colour = STATUS_MARKS.get(r.status, STATUS_MARKS["unknown"])
    return mark, colour


#: The menus' words for "no filter" and "free account hunts only".
ANY_CITY = "Any city"
ANY_ACCOUNT = "Any account"
FREE_ONLY = "Free account"
#: Quick sort button -> (column, biggest first).
QUICK_SORTS = {
    "Name": ("name", False),
    "Most exp": ("exp_h", True),
    "Most profit": ("profit_h", True),
    "Level": ("levels", False),
}
#: Zebra stripes, the hovered row and the loaded one.
STRIPES = (theme.PANEL, theme.NIGHT)


class HuntPicker(ctk.CTkToplevel):  # type: ignore[misc]  # customtkinter is untyped
    """The Hunts window: a filterable, sortable table; a click on a row picks it."""

    def __init__(
        self,
        master: Any,
        rows: list[HuntRow],
        command: Callable[[HuntRow], None],
        picked: str = "",
        title: str = "Pick a hunt",
        what: str = "Click a hunt to load its profile.",
    ) -> None:
        super().__init__(master)
        self.title(title)
        self.geometry("860x680")
        self.minsize(760, 400)
        self._rows = rows
        self._command = command
        self._picked = picked
        self._sort = ("name", False)
        self._lines: dict[str, tuple[Row, list[Label]]] = {}
        self._base: dict[str, str] = {}
        self._shown: list[HuntRow] | None = None
        self._heads: dict[str, ctk.CTkButton] = {}

        top = Row(self)
        top.pack(fill="x", padx=theme.PAD, pady=(theme.PAD, 0))
        Label(
            top,
            text=title,
            anchor="w",
            text_color=theme.TEXT,
            font=ctk.CTkFont(size=theme.SIZE_HEADING, weight="bold"),
        ).pack(side="left")
        Label(
            top,
            text=f"   {what}",
            anchor="w",
            text_color=theme.TEXT_DIM,
        ).pack(side="left")
        self.count = Label(top, text="", text_color=theme.TEXT_MUTED)
        self.count.pack(side="right")

        bar = Row(self)
        bar.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self.search = ctk.CTkEntry(
            bar, width=230, height=32, placeholder_text="\U0001f50d  Type a hunt or city name"
        )
        self.search.pack(side="left")
        self.search.bind("<KeyRelease>", lambda _e: self.refresh())
        self.search.bind("<Return>", lambda _e: self._pick_first())
        self.search.bind("<Escape>", lambda _e: self.destroy())
        cities = sorted({city_label(r.city) for r in rows if r.city})
        self.city = ctk.CTkOptionMenu(
            bar, values=[ANY_CITY, *cities], width=130, height=32, command=self._changed
        )
        self.city.pack(side="left", padx=(theme.UNIT * 2, 0))
        self.account = ctk.CTkSegmentedButton(
            bar, values=[ANY_ACCOUNT, FREE_ONLY], height=32, command=self._changed
        )
        self.account.set(ANY_ACCOUNT)
        self.account.pack(side="left", padx=(theme.UNIT * 2, 0))
        Label(bar, text="My level", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT * 3, theme.UNIT)
        )
        self.level = ctk.CTkEntry(bar, width=60, height=32, placeholder_text="any")
        self.level.pack(side="left")
        self.level.bind("<KeyRelease>", lambda _e: self.refresh())
        ctk.CTkButton(bar, text="Clear", width=60, height=32, command=self.clear).pack(side="right")

        sorts = Row(self)
        sorts.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT * 2, theme.UNIT))
        Label(sorts, text="Sort by", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(0, theme.UNIT * 2)
        )
        self.quick = ctk.CTkSegmentedButton(
            sorts, values=list(QUICK_SORTS), command=self._quick_sort
        )
        self.quick.set("Name")
        self.quick.pack(side="left")
        Label(
            sorts,
            text="\u2714 works   ? not tested yet   \u2718 broken   \u2014 no numbers yet",
            text_color=theme.TEXT_MUTED,
        ).pack(side="right")

        head = Row(self)
        head.pack(fill="x", padx=(theme.PAD + 6, theme.PAD + 16))
        for col, (key, (text, width)) in enumerate(COLUMNS.items()):
            head.grid_columnconfigure(col, minsize=width)
            button = ctk.CTkButton(
                head,
                text=text,
                width=width - 4,
                height=26,
                anchor="w",
                fg_color="transparent",
                hover_color=theme.HOVER,
                text_color=theme.TEXT_DIM,
                font=ctk.CTkFont(size=theme.SIZE_BODY, weight="bold"),
                command=partial(self._sort_by, key),
            )
            button.grid(row=0, column=col, sticky="w")
            self._heads[key] = button

        self.table = ctk.CTkScrollableFrame(self, fg_color=theme.PANEL)
        self.table.pack(fill="both", expand=True, padx=theme.PAD, pady=(0, theme.UNIT))
        self.empty = Label(
            self.table,
            text="No hunt matches. Press Clear to see them all.",
            text_color=theme.TEXT_DIM,
        )
        Label(
            self,
            text=(
                "Depot city: the town where the route refills (it walks there first, then to"
                " the hunt). Exp/h and profit/h: what a knight makes alone per hour, from"
                " TibiaPal and TibiaRoute; profit is after potions, red means you lose money."
            ),
            anchor="w",
            justify="left",
            wraplength=820,
            text_color=theme.TEXT_MUTED,
        ).pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        for r in rows:
            self._lines[r.name] = self._line(r)
        self.refresh()
        self.after(50, self._show)

    def _show(self) -> None:
        self.lift()
        self.focus_force()
        self.search.focus_set()

    def _line(self, r: HuntRow) -> tuple[Row, list[Label]]:
        line = Row(self.table)
        line.configure(cursor="hand2")
        loaded = r.name == self._picked
        cells = []
        for col, key in enumerate(COLUMNS):
            line.grid_columnconfigure(col, minsize=COLUMNS[key][1])
            text, colour = _cell(r, key)
            if key == "name" and loaded:
                text, colour = f"\u25b6 {text}", theme.MANA
            weight = "bold" if key in ("name", "status") else "normal"
            cell = Label(
                line,
                text=text,
                anchor="w",
                text_color=colour,
                font=ctk.CTkFont(size=theme.SIZE_BODY, weight=weight),
                cursor="hand2",
            )
            cell.grid(row=0, column=col, sticky="w", padx=(6, 0), pady=2)
            cells.append(cell)

        def enter(_event: object) -> None:
            self._paint(r.name, theme.HOVER)

        def leave(_event: object) -> None:
            self._paint(r.name, self._base.get(r.name, theme.PANEL))

        def click(_event: object) -> None:
            self._pick(r)

        for widget in (line, *cells):
            widget.bind("<Enter>", enter)
            widget.bind("<Leave>", leave)
            widget.bind("<Button-1>", click)
        return line, cells

    def _paint(self, name: str, colour: str) -> None:
        line, cells = self._lines[name]
        line.configure(bg=colour)
        for cell in cells:
            cell.configure(bg=colour)

    def _level(self) -> int | None:
        text = self.level.get().strip()
        return int(text) if text.isdigit() else None

    def _changed(self, _value: object = None) -> None:
        self.refresh()

    def clear(self) -> None:
        """Every filter back to "all"."""
        for entry in (self.search, self.level):
            entry.delete(0, "end")
        self.city.set(ANY_CITY)
        self.account.set(ANY_ACCOUNT)
        self.refresh()
        self.search.focus_set()

    def refresh(self) -> None:
        """Show the rows the filters keep, in the picked order."""
        key, descending = self._sort
        city = self.city.get()
        shown = sort_rows(
            filter_rows(
                self._rows,
                self.search.get(),
                ANY if city == ANY_CITY else city,
                "free" if self.account.get() == FREE_ONLY else ANY,
                self._level(),
            ),
            key,
            descending,
        )
        if self._shown is None or [r.name for r in shown] != [r.name for r in self._shown]:
            for line, _cells in self._lines.values():
                line.pack_forget()
            self.empty.pack_forget()
            for i, r in enumerate(shown):
                self._base[r.name] = STRIPES[i % 2]
                self._paint(r.name, STRIPES[i % 2])
                self._lines[r.name][0].pack(fill="x")
            if not shown:
                self.empty.pack(pady=theme.SECTION_GAP)
            self._shown = shown
        self.count.configure(text=f"{len(shown)} of {len(self._rows)} hunts")
        for k, button in self._heads.items():
            arrow = (" \u25bc" if descending else " \u25b2") if k == key else ""
            button.configure(text=COLUMNS[k][0] + arrow)
        quick = next((q for q, s in QUICK_SORTS.items() if s == self._sort), None)
        self.quick.set(quick or "")

    def _quick_sort(self, name: str) -> None:
        self._sort = QUICK_SORTS[name]
        self.refresh()

    def _sort_by(self, key: str) -> None:
        """Sort by *key*; again: the other way. Numbers start biggest first."""
        current, descending = self._sort
        if key == current:
            self._sort = (key, not descending)
        else:
            self._sort = (key, key in ("exp_h", "profit_h"))
        self.refresh()

    def _pick_first(self) -> None:
        if self._shown:
            self._pick(self._shown[0])

    def _pick(self, row: HuntRow) -> None:
        self.destroy()
        self._command(row)
