"""Rotation tab: every profile's level range and Cavebot Rotate tick, plus account rotation.

``cavebot_rotate`` only picks a ticked profile whose level range holds the
character's level; the Dashboard shows those only for the loaded profile,
so here every profile gets a row (owner 2026-12-03). A change is saved to
that profile's file at once; for the loaded profile the bot takes it live.
The account rotation settings (this PC's) moved here from the Scripts tab.
Under them, every account of the accounts file: tick, order and what the bot
knows of it (:mod:`moonlight.gui.accounts_list`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

from moonlight.accounts.recorder import accounts_path
from moonlight.core.config import MACHINE_FILE, BotConfig, ConfigError, file_stamp
from moonlight.core.state import WorldState
from moonlight.gui import theme
from moonlight.gui.accounts_list import AccountsList
from moonlight.gui.loop_factory import (
    CONFIGS_DIR,
    config_names,
    config_path,
    load_real_config,
    picked_config,
)
from moonlight.gui.settings_tab import ROTATION_OPTIONS
from moonlight.gui.tab_base import Label, Row, Tab, row_button, row_entry, section

__all__ = [
    "NEXT_STATUS",
    "STATUS_MARKS",
    "ProfileRotation",
    "RotationTab",
    "profile_rotations",
    "set_profile_rotation",
]


@dataclass(frozen=True)
class ProfileRotation:
    """One profile's row: its name, level range, Cavebot Rotate tick and route status."""

    name: str
    min_level: int
    max_level: int
    rotate: bool
    status: str = "unknown"


#: Route status -> (mark, colour); a click on the mark goes to the next one.
STATUS_MARKS = {
    "unknown": ("?", theme.AMBER),
    "works": ("\u2714", theme.LIFE),
    "broken": ("\u2718", theme.BLOOD),
}
NEXT_STATUS = {"unknown": "works", "works": "broken", "broken": "unknown"}


#: Profile path -> (its files' stamps when read, its row). Every saved option
#: in any tab refilled the table by loading every profile (~125 ms a click).
_READ: dict[str, tuple[object, ProfileRotation]] = {}
DEFAULT_ROUTES_DIR = "data/waypoints"


def profile_rotations(configs_dir: str | Path = CONFIGS_DIR) -> list[ProfileRotation]:
    """Every profile's row, sorted by name; a broken profile file is left out.

    A profile whose file, the machine file and the routes folder are unchanged
    since it was read keeps that row; a broken one is read again each time.
    """
    rows = []
    routes = _routes_stamp()
    for name in config_names(configs_dir):
        path = config_path(name, configs_dir)
        stamp = (file_stamp(path), routes)
        seen = _READ.get(str(path))
        if seen is not None and seen[0] == stamp:
            rows.append(seen[1])
            continue
        try:
            cfg = BotConfig.load(path)
        except ConfigError:
            continue
        row = ProfileRotation(name, cfg.min_level, cfg.max_level, cfg.rotate, cfg.route_status)
        _READ[str(path)] = (stamp, row)
        rows.append(row)
    return rows


def _routes_stamp() -> object:
    """Each route file's name, size and change time: a profile is broken without
    its route (the routes folder is the machine file's, else the default)."""
    try:
        machine = json.loads(MACHINE_FILE.read_text(encoding="utf-8"))
        folder = Path(machine.get("routes_dir", DEFAULT_ROUTES_DIR))
    except (OSError, ValueError, AttributeError):
        folder = Path(DEFAULT_ROUTES_DIR)
    stamps = []
    for p in folder.glob("*.json"):
        try:
            st = p.stat()
        except OSError:
            continue
        stamps.append((p.name, st.st_size, st.st_mtime_ns))
    return tuple(sorted(stamps))


def set_profile_rotation(row: ProfileRotation, configs_dir: str | Path = CONFIGS_DIR) -> None:
    """Save *row*'s level range, tick and route status into its profile file.

    Raises:
        ConfigError: For a bad range (negative, or min over max); nothing is saved then.
    """
    path = config_path(row.name, configs_dir)
    cfg = replace(
        BotConfig.load(path),
        min_level=row.min_level,
        max_level=row.max_level,
        rotate=row.rotate,
        route_status=row.status,
    ).validate()
    cfg.save(path)


def _level(text: str) -> int:
    text = text.strip()
    if not text:
        return 0
    if not text.isdigit():
        raise ConfigError(f"level {text!r}: type a whole number")
    return int(text)


#: The reward run's button.
CLAIM_TEXT = "Claim daily rewards"


def claim_button_state(ready: bool, running: bool) -> tuple[str, bool, str]:
    """The reward button's (text, enabled, note under it)."""
    if running:
        return "Claiming\u2026", False, "Stop or F12 ends the run after its current step"
    if ready:
        return CLAIM_TEXT, True, ""
    return CLAIM_TEXT, False, "Stop the bot first: the run needs the Arduino"


class RotationTab(Tab):
    """Every profile with its level range and Cavebot Rotate tick; account rotation."""

    title = "Rotation"
    options = ROTATION_OPTIONS

    def build(self, parent: ctk.CTkFrame) -> None:
        switches = section(parent, "Rotation")
        switches.pack(fill="x", padx=10, pady=(10, 4))
        self.build_options(switches)
        for row, field, title in zip(
            [w for w in switches.winfo_children() if isinstance(w, Row)][-2:],
            ("rotation.accounts_file", "rotation.client_exe"),
            ("The accounts text file (login password per line)", "The Tibia program"),
            strict=True,
        ):
            row_button(
                row, "Browse", partial(self._browse_file, field, title), width=80, pack_left=False
            ).pack(side="right", before=row.pack_slaves()[-1])

        # doc: docs/prs/accounts-list.md#accounts-list
        accounts = section(parent, "Accounts")
        accounts.pack(fill="x", padx=10, pady=(4, 4))
        Label(
            accounts,
            text=(
                "Ticked accounts take part in the daily reward run. Move a row with \u25b2 \u25bc"
                " or drag its name: the accounts file is reordered, and the rotation takes"
                " the new order at its next switch. Stamina is the last read plus what"
                " regenerated offline since."
            ),
            anchor="w",
            justify="left",
            wraplength=520,
            text_color=theme.TEXT_DIM,
        ).pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self._accounts = AccountsList(accounts, lambda: accounts_path(load_real_config()))
        self._accounts.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self._accounts.message.pack(fill="x", padx=theme.PAD, pady=(0, theme.UNIT))
        # doc: docs/prs/daily-rewards.md#button
        bar = ctk.CTkFrame(accounts, fg_color="transparent")
        bar.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        self._claim = ctk.CTkButton(
            bar,
            text=CLAIM_TEXT,
            width=180,
            command=self._claim_rewards,
            fg_color=theme.RAISED,
            hover_color=theme.HOVER,
        )
        self._claim.pack(side="left")
        self._claim_note = Label(bar, text="", anchor="w", text_color=theme.TEXT_DIM)
        self._claim_note.pack(side="left", fill="x", expand=True, padx=(theme.PAD, 0))
        self._accounts.refresh(force=True)
        self.ctx.config_listeners.append(lambda: self._accounts.refresh(force=True))

        box = section(parent, "Profiles")
        box.pack(fill="x", padx=10, pady=(4, 10))
        Label(
            box,
            text=(
                "Cavebot rotation picks a ticked profile whose levels hold the character's"
                " level. Max 0: never picked. Works: click the mark to set whether the route"
                " works (green tick), is not tested yet (yellow ?) or does not work (red cross)."
            ),
            anchor="w",
            justify="left",
            wraplength=520,
            text_color=theme.TEXT_DIM,
        ).pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self._table = Row(box)
        self._table.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, theme.PAD))
        self._names: list[str] = []
        self._cells: dict[str, tuple[ctk.CTkEntry, ctk.CTkEntry, ctk.CTkCheckBox]] = {}
        self._marks: dict[str, ctk.CTkButton] = {}
        self._status: dict[str, str] = {}
        self.lbl_msg = Label(box, text="", anchor="w", text_color=theme.BLOOD)
        self.lbl_msg.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        self._fill_profiles()
        self.ctx.config_listeners.append(self._fill_profiles)

    def on_poll(self, snap: WorldState) -> None:
        self._accounts.refresh(in_game=snap.screen_ok)
        text, ready, note = claim_button_state(self.ctx.rewards_ready, self.ctx.rewards_running)
        state = "normal" if ready else "disabled"
        if self._claim.cget("state") != state or self._claim.cget("text") != text:
            self._claim.configure(state=state, text=text)
        if self._claim_note.cget("text") != note:
            self._claim_note.configure(text=note)
        if self.ctx.rewards_running:
            self._accounts.refresh()  # results come in as each account ends

    def _claim_rewards(self) -> None:
        start = self.ctx.claim_rewards
        refused = "the app cannot run it" if start is None else start()
        self._claim_note.configure(text=refused or "")

    def _browse_file(self, field: str, title: str) -> None:
        name = filedialog.askopenfilename(title=title)
        if name:
            self._writers[field](name)
            self.submit()

    def _fill_profiles(self) -> None:
        """Rows for every profile: rebuilt when profiles came or went, else refilled."""
        rows = profile_rotations()
        names = [r.name for r in rows]
        if names != self._names:
            self._build_rows(names)
        focused = str(self._table.focus_get() or "")
        for r in rows:
            low, high, tick = self._cells[r.name]
            for entry, value in ((low, r.min_level), (high, r.max_level)):
                # leave a value being typed; the same value is not written again
                if not focused.startswith(str(entry)) and entry.get() != str(value):
                    entry.delete(0, "end")
                    entry.insert(0, str(value))
            if bool(tick.get()) != r.rotate:  # each tick redraws its box (~6 ms)
                (tick.select if r.rotate else tick.deselect)()
            if self._status.get(r.name) != r.status:
                self._show_status(r.name, r.status)

    def _show_status(self, name: str, status: str) -> None:
        mark, colour = STATUS_MARKS.get(status, STATUS_MARKS["unknown"])
        self._status[name] = status
        self._marks[name].configure(text=mark, text_color=colour)

    def _build_rows(self, names: list[str]) -> None:
        for widget in self._table.winfo_children():
            widget.destroy()
        self._cells.clear()
        self._marks.clear()
        self._status.clear()
        self._names = names
        headings = ("Profile", "Min level", "Max level", "Cavebot Rotate", "Works")
        for col, text in enumerate(headings):
            Label(self._table, text=text, anchor="w", text_color=theme.TEXT_DIM).grid(
                row=0, column=col, sticky="w", padx=(0, theme.PAD), pady=(0, theme.UNIT)
            )
        for i, name in enumerate(names, start=1):
            save = partial(self._save, name)
            Label(self._table, text=name, anchor="w").grid(
                row=i, column=0, sticky="w", padx=(0, theme.PAD)
            )
            low = row_entry(self._table, "", 70, save, pack_left=False)
            high = row_entry(self._table, "", 70, save, pack_left=False)
            low.grid(row=i, column=1, sticky="w", padx=(0, theme.PAD), pady=1)
            high.grid(row=i, column=2, sticky="w", padx=(0, theme.PAD), pady=1)
            tick = ctk.CTkCheckBox(self._table, text="", width=24, command=save)
            tick.grid(row=i, column=3, sticky="w", pady=1)
            mark = ctk.CTkButton(
                self._table,
                text="?",
                width=32,
                fg_color="transparent",
                hover_color=theme.HOVER,
                font=ctk.CTkFont(size=16, weight="bold"),
                command=partial(self._next_status, name),
            )
            mark.grid(row=i, column=4, sticky="w", pady=1)
            self._cells[name] = (low, high, tick)
            self._marks[name] = mark

    def _next_status(self, name: str) -> None:
        self._show_status(name, NEXT_STATUS[self._status.get(name, "unknown")])
        self._save(name)

    def _save(self, name: str) -> None:
        low, high, tick = self._cells[name]
        try:
            row = ProfileRotation(
                name,
                _level(low.get()),
                _level(high.get()),
                bool(tick.get()),
                self._status.get(name, "unknown"),
            )
            set_profile_rotation(row)
        except ConfigError as exc:
            self.lbl_msg.configure(text=f"{name}: {exc}")
            return
        self.lbl_msg.configure(text="")
        if picked_config().stem == name:
            self.ctx.config_changed()  # the loaded profile: the bot and Dashboard take it
