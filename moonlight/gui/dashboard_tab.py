"""Dashboard tab: stat cards, bot health, battle list and log tail (T1).

Five stat cards (Uptime, Ticks, Creatures, HP, Stamina) show hero-size values from
the loop's stats and the live :class:`WorldState`. The Profile box picks
the hunt profile (New copies it, Delete removes it), its level range and
the module switches, which each module's tab shows too
(docs/prs/profiles.md#layout). A Machine line shows the HWID and the public IP.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
import uuid
from dataclasses import replace
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from moonlight.core.config import ConfigError
from moonlight.core.state import WorldState
from moonlight.gui import theme
from moonlight.gui.loop_factory import (
    CONFIGS_DIR,
    config_names,
    delete_config,
    load_real_config,
    picked_config,
    save_config_as,
)
from moonlight.gui.settings_tab import PROFILE_OPTIONS
from moonlight.gui.state_bridge import LogFeed
from moonlight.gui.tab_base import (
    Label,
    Row,
    Tab,
    dot_color,
    health,
    module_switch,
    section,
    set_label,
    stat_num,
)

__all__ = [
    "CARDS",
    "DashboardTab",
    "card_values",
    "hardware_id",
    "public_ip",
    "recent_errors",
    "uptime_text",
]

log = logging.getLogger(__name__)

CARDS = ("Uptime", "Ticks", "Creatures", "HP", "Stamina")
#: Modules with an on/off switch, as the Dashboard shows them.
MODULE_SWITCHES = (
    ("healing", "Healing"),
    ("targeting", "Targeting"),
    ("cavebot", "Cavebot"),
    ("looting", "Looting"),
    ("refill", "Refill"),
)
#: Seconds between public IP lookups (a VPN or router restart changes it).
PUBLIC_IP_REFRESH_SECONDS = 300


# doc: docs/prs/near-targeting.md#machine-line
def hardware_id(node: int | None = None) -> str:
    """The network card's hardware (MAC) address, ``aa:bb:cc:dd:ee:ff``, on any OS.

    # ponytail: the MAC changes with a new network card; read the OS machine ID if that matters.
    """
    node = uuid.getnode() if node is None else node
    if node >> 40 & 1:  # Python made a random one up: no network card found
        raise OSError("no network card hardware address found")
    return ":".join(f"{node >> shift & 0xFF:02x}" for shift in range(40, -1, -8))


def public_ip() -> str:
    """This PC's public IP address, asked from api.ipify.org."""
    with urllib.request.urlopen("https://api.ipify.org", timeout=10) as reply:
        return str(reply.read().decode()).strip()


def uptime_text(stats: dict[str, object]) -> str:
    """``h:mm:ss`` from the loop's ``uptime_seconds``; ``—`` when stopped."""
    if "uptime_seconds" not in stats:
        return "—"
    secs = int(stat_num(stats, "uptime_seconds"))
    return f"{secs // 3600}:{secs // 60 % 60:02d}:{secs % 60:02d}"


def card_values(stats: dict[str, object], snap: WorldState) -> dict[str, str]:
    """The text of each stat card."""
    stamina = stats.get("stamina_minutes")  # doc: docs/prs/client-hotkeys.md#stamina
    return {
        "Uptime": uptime_text(stats),
        "Ticks": str(int(stat_num(stats, "tick_count"))) if stats else "—",
        "Creatures": str(len(snap.monsters)),
        "HP": f"{snap.hp_percent:.0f}%",
        "Stamina": f"{stamina // 60}:{stamina % 60:02d}" if isinstance(stamina, int) else "—",
    }


# doc: docs/prs/gui-log.md#one-log-each
def profile_levels(configs_dir: str | Path = CONFIGS_DIR) -> dict[str, tuple[int, int]]:
    """Each saved profile's level range (0, 0 when unreadable)."""
    levels = {}
    for path in Path(configs_dir).glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            levels[path.stem] = (int(data.get("min_level", 0)), int(data.get("max_level", 0)))
        except (OSError, ValueError, AttributeError):
            levels[path.stem] = (0, 0)
    return levels


def matching_profiles(
    names: list[str], query: str, levels: dict[str, tuple[int, int]] | None = None
) -> list[str]:
    """The profiles the search box *query* finds, in *names* order.

    Every word must match: a number is a level the profile's range holds
    ("crimson 20"), any other word a piece of the name, case and ``'`` ignored.
    """
    words = query.lower().replace("'", "").split()
    found = []
    for name in names:
        plain = name.lower().replace("'", "")
        low, high = (levels or {}).get(name, (0, 0))
        if all((low <= int(w) <= high) if w.isdigit() else w in plain for w in words):
            found.append(name)
    return found


def recent_errors(log: LogFeed) -> str:
    """The last 20 warning and error lines, newest first, or "No errors"."""
    lines = log.text(20, levels=("warn", "error")).splitlines()
    return "\n".join(reversed(lines)) or "No errors"


class DashboardTab(Tab):
    """Stat cards, battle list and event log."""

    title = "Dashboard"
    options = PROFILE_OPTIONS

    def build(self, parent: ctk.CTkFrame) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(2, weight=1)

        self._build_profile(parent)
        cards = Row(parent)
        cards.grid(row=1, column=0, sticky="ew", padx=10, pady=(theme.UNIT, 0))
        self.lbl_task = Label(
            cards,
            text="Current task: Idle",
            anchor="w",
            font=ctk.CTkFont(size=theme.SIZE_HERO, weight="bold"),
            text_color=theme.TEXT,
        )
        self.lbl_task.grid(row=0, column=0, columnspan=len(CARDS), sticky="ew", pady=(0, theme.PAD))
        self._cards: dict[str, Label] = {}
        for col, name in enumerate(CARDS):
            cards.grid_columnconfigure(col, weight=1, uniform="card")
            box = section(cards, name)
            box.grid(row=1, column=col, sticky="ew", padx=(0 if col == 0 else theme.UNIT, 0))
            value = Label(
                box,
                text="—",
                anchor="w",
                font=ctk.CTkFont(family=theme.MONO, size=theme.SIZE_HERO, weight="bold"),
                text_color=theme.TEXT,
            )
            value.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
            self._cards[name] = value

        box = section(cards, "Bot health")
        box.grid(row=2, column=0, columnspan=len(CARDS), sticky="ew", pady=(theme.UNIT, 0))
        dots = Row(box)
        dots.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        self._dots: dict[str, Label] = {}
        for name, _ in health(WorldState(), False, False):
            self._dots[name] = Label(dots, text=f"● {name}", text_color=theme.TEXT_MUTED)
            self._dots[name].pack(side="left", padx=(0, theme.PAD))

        # doc: docs/prs/near-targeting.md#machine-line
        box = section(cards, "Machine")
        box.grid(row=3, column=0, columnspan=len(CARDS), sticky="ew", pady=(theme.UNIT, 0))
        try:
            self._hardware_id = hardware_id()
        except OSError as exc:
            log.warning("dashboard: cannot read the HWID: %s", exc)
            self._hardware_id = "unknown"
        self._public_ip = "looking up..."
        self.lbl_machine = Label(
            box, text="", anchor="w", font=ctk.CTkFont(family=theme.MONO), text_color=theme.TEXT
        )
        self.lbl_machine.pack(fill="x", padx=theme.PAD, pady=(0, theme.PAD))
        threading.Thread(target=self._keep_public_ip, daemon=True, name="public-ip").start()

        body = Row(parent)
        body.grid(row=2, column=0, sticky="nsew", padx=10, pady=10)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(1, weight=3)
        body.grid_rowconfigure(2, weight=2)

        self.battle_box = section(body, "Battle list")
        self.battle_box.grid(row=1, column=0, sticky="nsew", pady=(0, 8))
        self.battle_list = ctk.CTkTextbox(self.battle_box, height=120, wrap="word")
        self.battle_list.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.battle_list.configure(state="disabled")

        self.log_box = section(body, "Warnings and errors (all lines: Diagnostics)")
        self.log_box.grid(row=2, column=0, sticky="nsew")
        self.log_view = ctk.CTkTextbox(self.log_box, height=100, wrap="none")
        self.log_view.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.log_view.configure(state="disabled")
        self._last_log: str = ""
        self._last_battle: str = ""

    def _keep_public_ip(self) -> None:
        """Look the public IP up now and every few minutes (thread: never blocks the GUI)."""
        while True:
            try:
                self._public_ip = public_ip()
            except OSError as exc:
                log.warning("dashboard: public IP lookup failed: %s", exc)
                self._public_ip = "unknown (no internet?)"
            time.sleep(PUBLIC_IP_REFRESH_SECONDS)

    def _set_text(self, box: ctk.CTkTextbox, text: str) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", text)
        box.configure(state="disabled")

    def _loop_stats(self) -> dict[str, object]:
        ctrl = self.ctx.controller
        if ctrl is None:
            return {}
        try:
            return ctrl.loop.get_stats()
        except Exception:  # noqa: BLE001 - display only
            return {}

    # -- profile -----------------------------------------------------------
    # doc: docs/prs/profiles.md#layout

    def _build_profile(self, parent: ctk.CTkFrame) -> None:
        box = section(parent, "Profile")
        box.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 0))
        find = Row(box)
        find.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self.ent_search = ctk.CTkEntry(
            find, width=240, placeholder_text="Search: name or level (crimson 20)"
        )
        self.ent_search.pack(side="left")
        self.ent_search.bind("<KeyRelease>", self._on_search)
        self.ent_search.bind("<Return>", self._on_search_enter)
        self.lbl_found = Label(find, text="", anchor="w", text_color=theme.TEXT_DIM)
        self.lbl_found.pack(side="left", padx=theme.PAD)
        row = Row(box)
        row.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        self.menu_profile = ctk.CTkOptionMenu(
            row,
            values=config_names() or [picked_config().stem],
            command=self._on_pick,
            width=240,
            fg_color=theme.RAISED,
            button_color=theme.RAISED,
            button_hover_color=theme.HOVER,
        )
        self.menu_profile.set(picked_config().stem)
        self.menu_profile.pack(side="left")
        for text, command, color, hover in (
            ("New", self._on_new, theme.RAISED, theme.HOVER),
            ("Delete", self._on_delete, theme.BLOOD, theme.BLOOD_HOVER),
        ):
            ctk.CTkButton(
                row, text=text, width=80, command=command, fg_color=color, hover_color=hover
            ).pack(side="left", padx=(theme.UNIT, 0))
        self.lbl_profile = Label(row, text="", anchor="w", text_color=theme.TEXT_DIM)
        self.lbl_profile.pack(side="left", padx=theme.PAD)
        switches = Row(box)
        switches.pack(fill="x", padx=theme.PAD)
        for module, label in MODULE_SWITCHES:
            module_switch(self.ctx, switches, module, label)
        self.build_options(box)
        self.ctx.config_listeners.append(self._show_picked)

    def _show_picked(self) -> None:
        """The dropdown follows a pick made elsewhere (level rotation)."""
        self.menu_profile.configure(values=self._found() or config_names())
        self.menu_profile.set(picked_config().stem)

    def _found(self) -> list[str]:
        query = self.ent_search.get()
        names = config_names()
        levels = profile_levels() if any(w.isdigit() for w in query.split()) else None
        return matching_profiles(names, query, levels)

    def _on_search(self, _event: object = None) -> None:
        """The dropdown lists only what the search box finds; nothing is picked yet."""
        found = self._found()
        query = self.ent_search.get().strip()
        self.menu_profile.configure(values=found or ["(none found)"])
        self.lbl_found.configure(text=f"{len(found)} found" if query else "")

    def _on_search_enter(self, _event: object = None) -> None:
        """Enter picks the first profile found."""
        found = self._found()
        if found:
            self.menu_profile.set(found[0])
            self._on_pick(found[0])

    def _on_pick(self, name: str) -> None:
        if name == "(none found)":
            self.menu_profile.set(picked_config().stem)
            return
        self.ctx.pick_config(name)
        self.lbl_profile.configure(text=f"picked {name}")

    def _on_new(self) -> None:
        """Copy the picked profile under a new name and pick the copy."""
        name = ctk.CTkInputDialog(text="Profile name:", title="New profile").get_input()
        if not name:
            return
        name = name.strip()
        cfg = replace(load_real_config(), rotate=False)  # a copy never joins the rotation unasked
        try:
            try:
                save_config_as(cfg, name)
            except FileExistsError:
                if not messagebox.askyesno("New profile", f"{name} exists. Replace it?"):
                    return
                save_config_as(cfg, name, overwrite=True)
        except ConfigError as exc:
            self.lbl_profile.configure(text=str(exc))
            return
        self._on_pick(name)
        self.lbl_profile.configure(text=f"saved {name}")

    def _on_delete(self) -> None:
        name = self.menu_profile.get()
        if not messagebox.askyesno("Delete profile", f"Delete {name}?"):
            return
        try:
            picked = delete_config(name)
        except ConfigError as exc:
            self.lbl_profile.configure(text=str(exc))
            return
        self._on_pick(picked.stem)
        self.lbl_profile.configure(text=f"deleted {name}")

    def on_poll(self, snap: WorldState) -> None:
        stats = self._loop_stats()
        task = f"Current task: {stats.get('current_task', 'Idle')}"
        if self.lbl_task.cget("text") != task:
            self.lbl_task.configure(text=task)
        for name, text in card_values(stats, snap).items():
            label = self._cards[name]
            if label.cget("text") != text:
                label.configure(text=text)
        machine = f"HWID {self._hardware_id}    Public IP {self._public_ip}"
        if self.lbl_machine.cget("text") != machine:
            self.lbl_machine.configure(text=machine)
        arduino = self.ctx.hardware.backend is not None
        for name, ok in health(snap, arduino, self.ctx.bot_running()):
            set_label(self._dots[name], color=dot_color(ok))
        battle = "empty"
        if snap.monsters:
            monsters = snap.monsters[:20]
            lines = [f"{i + 1}. {m.name}  ({m.hp_percent:.0f}% HP)" for i, m in enumerate(monsters)]
            if snap.selected_target is not None:
                lines.insert(0, f"> selected: {snap.selected_target.name}")
            battle = "\n".join(lines)
        if battle != self._last_battle:
            self._set_text(self.battle_list, battle)
            self._last_battle = battle
        log_text = recent_errors(self.ctx.log)
        if log_text != self._last_log:
            self._set_text(self.log_view, log_text)
            self._last_log = log_text
