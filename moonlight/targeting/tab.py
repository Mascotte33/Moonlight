"""Targeting tab: Attack and Ignore lists, area rules and the settings.

# doc: docs/prs/targeting.md#monster-rows
# doc: docs/prs/targeting.md#area-rules
# doc: docs/prs/attack-types.md#inner-tabs

Every change saves at once into the picked config, like the other tabs. A
value the config refuses shows its reason in the message label and is not
saved. :func:`apply_targeting` is the pure row-to-config step.
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, NamedTuple

import customtkinter as ctk

from moonlight.core.config import BotConfig, ConfigError
from moonlight.gui import theme
from moonlight.gui.item_list import LIST_HEIGHT, ItemList, picture_frames
from moonlight.gui.loop_factory import load_real_config, picked_config
from moonlight.gui.tab_base import (
    HotkeyBox,
    Label,
    Row,
    Tab,
    module_switch,
    read_option,
    row_button,
    row_entry,
    section,
)
from moonlight.targeting.monster_catalogue import is_boss, monster_pictures, search_monsters
from moonlight.targeting.targeting import (
    AREA_GRID_RADIUS,
    AREA_KINDS,
    CIRCLE_AREA,
    SQUARE_AREA,
    TARGET_ORDERS,
    TargetingConfig,
)

if TYPE_CHECKING:  # pragma: no cover
    from moonlight.core.state import WorldState

__all__ = [
    "MOVEMENT_LABELS",
    "AreaRuleFields",
    "MonsterRowFields",
    "TargetingSettings",
    "TargetingTab",
    "apply_targeting",
]

#: Movement menu text for each config value.
MOVEMENT_LABELS = {"none": "stand", "follow": "chase", "keep distance": "keep distance"}


class MonsterRowFields(NamedTuple):
    """One monster row as the controls hold it: numbers are text."""

    name: str
    priority: str
    ignore: bool
    hotkey: str
    minimum_mana: str
    movement: str
    cooldown_ms: str = ""
    challenge: bool = False


class AreaRuleFields(NamedTuple):
    """One area rule as the controls hold it."""

    hotkey: str
    kind: str
    minimum_monsters: str
    minimum_mana: str
    enabled: bool = True
    area: tuple[tuple[int, int], ...] = SQUARE_AREA
    cooldown_ms: str = ""


class TargetingSettings(NamedTuple):
    """The Settings card as the controls hold it."""

    attack_cooldown_ms: str
    unreachable_after_seconds: str
    toggle_chase_hotkey: str = ""
    target_order: str = "lowest hp"
    only_attack_within_range: bool = False
    attack_range_tiles: str = "3"
    keep_distance_tiles: str = "3"
    kite_when_in_danger: bool = False
    kite_when_monsters_within_one_tile: str = "3"
    kite_when_hp_below_percent: str = "20"
    next_target_hotkey: str = ""
    chase_steps: str = "0"
    lure_monsters: str = "0"
    lure_until_hp_percent: str = "70"
    chase_below_monsters: str = "0"
    challenge_hotkey: str = ""
    challenge_below_hp_percent: str = "50"


def _number(text: str, cast: Callable[[str], float], where: str) -> float:
    """*text* through *cast* (blank = 0); a ConfigError that names *where* when it is no number."""
    if text.strip() == "":
        return 0
    try:
        return cast(text.strip())
    except ValueError:
        raise ConfigError(f"{where}: {text!r} is not a number") from None


def apply_targeting(
    cfg: BotConfig,
    monster_rows: Sequence[MonsterRowFields],
    area_rows: Sequence[AreaRuleFields],
    settings: TargetingSettings,
) -> BotConfig:
    """*cfg* with its targeting section set from the tab's rows.

    The first monster row is ``default_monster`` (its name is ignored); the
    others are the named rows. A row still being filled in (a monster row
    without a name, an area rule without a key) is left out until it has one.
    A turned-off targeting module keeps the values.

    Raises:
        ConfigError: For a number that is not one, or any value the config refuses.
    """
    monster_dicts = [
        {
            "name": row.name.strip() if number > 0 else "",
            "priority": _number(row.priority, int, f"monster row {number} priority"),
            "ignore": row.ignore,
            "hotkey": row.hotkey.strip(),
            "minimum_mana": _number(row.minimum_mana, int, f"monster row {number} minimum mana"),
            "movement": row.movement,
            "cooldown_ms": _number(row.cooldown_ms, int, f"monster row {number} cooldown"),
            "challenge": row.challenge,
        }
        for number, row in enumerate(monster_rows)
        if number == 0 or row.name.strip()
    ]
    area_dicts = [
        {
            "hotkey": row.hotkey.strip(),
            "kind": row.kind,
            "minimum_monsters": _number(
                row.minimum_monsters, int, f"area rule {number} minimum monsters"
            ),
            "minimum_mana": _number(row.minimum_mana, int, f"area rule {number} minimum mana"),
            "enabled": row.enabled,
            "cooldown_ms": _number(row.cooldown_ms, int, f"area rule {number} cooldown"),
            "area": [list(offset) for offset in row.area],
        }
        for number, row in enumerate(area_rows, start=1)
        if row.hotkey.strip()
    ]
    data = cfg.to_dict()
    data["modules"]["targeting"].update(
        monsters=monster_dicts[1:],
        default_monster=monster_dicts[0],
        area_rules=area_dicts,
        attack_cooldown_ms=_number(settings.attack_cooldown_ms, int, "attack cooldown"),
        unreachable_after_seconds=_number(
            settings.unreachable_after_seconds, float, "unreachable time"
        ),
        toggle_chase_hotkey=settings.toggle_chase_hotkey.strip(),
        target_order=settings.target_order,
        only_attack_within_range=settings.only_attack_within_range,
        attack_range_tiles=_number(settings.attack_range_tiles, int, "attack range tiles"),
        keep_distance_tiles=_number(settings.keep_distance_tiles, int, "keep distance tiles"),
        kite_when_in_danger=settings.kite_when_in_danger,
        kite_when_monsters_within_one_tile=_number(
            settings.kite_when_monsters_within_one_tile, int, "kite monsters"
        ),
        kite_when_hp_below_percent=_number(settings.kite_when_hp_below_percent, int, "kite HP %"),
        next_target_hotkey=settings.next_target_hotkey.strip(),
        chase_steps=_number(settings.chase_steps, int, "chase steps"),
        lure_monsters=_number(settings.lure_monsters, int, "lure monsters"),
        lure_until_hp_percent=_number(settings.lure_until_hp_percent, int, "lure HP %"),
        chase_below_monsters=_number(settings.chase_below_monsters, int, "chase below monsters"),
        challenge_hotkey=settings.challenge_hotkey.strip(),
        challenge_below_hp_percent=_number(
            settings.challenge_below_hp_percent, int, "challenge HP %"
        ),
    )
    return BotConfig.from_dict(data)


def _card(parent: ctk.CTkFrame, title: str, hint: str = "") -> tuple[ctk.CTkFrame, ctk.CTkFrame]:
    """A titled card; returns the card and the frame its grid rows go in."""
    box = section(parent, title)
    box.pack(fill="x", padx=10, pady=(10, 0))
    if hint:
        Label(
            box, text=hint, anchor="w", justify="left", wraplength=640, text_color=theme.TEXT_DIM
        ).pack(fill="x", padx=theme.PAD)
    rows = Row(box)
    rows.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
    return box, rows


def _header(rows: ctk.CTkFrame, titles: Sequence[str]) -> None:
    """Column titles in grid row 0 of *rows*."""
    for column, title in enumerate(titles):
        Label(rows, text=title, anchor="w", text_color=theme.TEXT_DIM).grid(
            row=0, column=column, sticky="w", padx=(0, theme.UNIT)
        )


def _add_button(box: ctk.CTkFrame, text: str, command: Callable[[], None]) -> None:
    button = row_button(box, text, command, width=120)
    button.pack_configure(padx=theme.PAD, pady=theme.UNIT, anchor="w")


def _place(widgets: Sequence[Any], grid_row: int) -> None:
    """Put *widgets* in grid row *grid_row*, one per column."""
    for column, widget in enumerate(widgets):
        widget.grid(row=grid_row, column=column, sticky="w", padx=(0, theme.UNIT), pady=(2, 0))


def _retire_seen_monsters() -> None:
    """The old Seen Monsters screenshots go to a backup kept a week."""
    from moonlight.calibration.calibrate import SEEN_MONSTERS_FILE, data_dir
    from moonlight.looting.item_catalogue import back_up, prune_backups

    old = data_dir() / SEEN_MONSTERS_FILE
    folder = data_dir() / "old_seen_monsters"
    back_up([old, old.with_suffix("")], folder)
    if folder.exists():
        prune_backups(folder)


def _boss_tag(name: str) -> str:
    return "boss" if is_boss(name) else ""


def _blank_zero(percent: float) -> str:
    return "" if percent == 0.0 else f"{percent:g}"


@dataclass
class _MonsterLine:
    """The controls of one monster row."""

    name: str
    priority: ctk.CTkEntry
    hotkey: HotkeyBox
    mana: ctk.CTkEntry
    movement: ctk.CTkOptionMenu
    cooldown: ctk.CTkEntry
    challenge: ctk.CTkCheckBox
    widgets: list[Any]

    def fields(self) -> MonsterRowFields:
        label = self.movement.get()
        movement = next(value for value, text in MOVEMENT_LABELS.items() if text == label)
        return MonsterRowFields(
            self.name,
            self.priority.get(),
            False,
            self.hotkey.get(),
            self.mana.get(),
            movement,
            self.cooldown.get(),
            bool(self.challenge.get()),
        )


@dataclass
class _AreaLine:
    """The controls of one area rule."""

    enabled: ctk.CTkCheckBox
    kind: ctk.CTkOptionMenu
    hotkey: HotkeyBox
    count: ctk.CTkEntry
    mana: ctk.CTkEntry
    cooldown: ctk.CTkEntry
    edit_area: ctk.CTkButton
    preview: tk.Canvas
    area: tuple[tuple[int, int], ...]
    widgets: list[Any] = field(default_factory=list)

    def fields(self) -> AreaRuleFields:
        return AreaRuleFields(
            self.hotkey.get(),
            self.kind.get(),
            self.count.get(),
            self.mana.get(),
            bool(self.enabled.get()),
            self.area,
            self.cooldown.get(),
        )

    def show_lock(self) -> None:
        """A ticked (working) rule grays its values so they are not changed by accident."""
        state = "disabled" if self.enabled.get() else "normal"
        for widget in (
            self.hotkey.btn,
            self.kind,
            self.count,
            self.mana,
            self.cooldown,
            self.edit_area,
        ):
            widget.configure(state=state)

    def draw_preview(self) -> None:
        """The shape in small, so it shows without opening the editor; white = the middle."""
        self.preview.delete("all")
        for dy in range(-AREA_GRID_RADIUS, AREA_GRID_RADIUS + 1):
            for dx in range(-AREA_GRID_RADIUS, AREA_GRID_RADIUS + 1):
                color = _HIT_COLOR if (dx, dy) in self.area else _TILE_COLOR
                if (dx, dy) == (0, 0):
                    color = theme.TEXT
                x = (dx + AREA_GRID_RADIUS) * _PREVIEW_TILE_PIXELS
                y = (dy + AREA_GRID_RADIUS) * _PREVIEW_TILE_PIXELS
                self.preview.create_rectangle(
                    x,
                    y,
                    x + _PREVIEW_TILE_PIXELS - 1,
                    y + _PREVIEW_TILE_PIXELS - 1,
                    fill=color,
                    width=0,
                )


def _default_area(kind: str) -> tuple[tuple[int, int], ...]:
    """The shape a new area rule of *kind* starts with."""
    return CIRCLE_AREA if kind == "on a tile" else SQUARE_AREA


_TILE_COLOR, _HIT_COLOR = "#4a4d52", theme.BLOOD
_PREVIEW_TILE_PIXELS = 3


# doc: docs/prs/attack-types.md#area-kinds
def _edit_area_window(parent: ctk.CTkFrame, line: _AreaLine, on_change: Callable[[], None]) -> None:
    """A 13x13 grid of game tiles; a click lights a tile the spell hits or clears it.

    The middle tile is the player ("around me", "wave": drawn facing up) or
    the aimed tile ("on a tile").
    """
    window = ctk.CTkToplevel(parent)
    window.title(f"Area: {line.kind.get()} (click tiles; a wave faces up)")
    window.resizable(False, False)
    grid = tk.Frame(window, bg=theme.NIGHT)
    grid.pack(padx=theme.PAD, pady=theme.PAD)
    middle_text = "X" if line.kind.get() == "on a tile" else "you"

    def toggle(offset: tuple[int, int], tile: tk.Label, _event: object) -> None:
        lit = offset not in line.area
        line.area = tuple(sorted({*line.area, offset} if lit else set(line.area) - {offset}))
        tile.configure(bg=_HIT_COLOR if lit else _TILE_COLOR)
        on_change()

    for dy in range(-AREA_GRID_RADIUS, AREA_GRID_RADIUS + 1):
        for dx in range(-AREA_GRID_RADIUS, AREA_GRID_RADIUS + 1):
            tile = tk.Label(
                grid,
                width=3,
                height=1,
                text=middle_text if (dx, dy) == (0, 0) else "",
                fg=theme.TEXT,
                bg=_HIT_COLOR if (dx, dy) in line.area else _TILE_COLOR,
            )
            tile.grid(row=dy + AREA_GRID_RADIUS, column=dx + AREA_GRID_RADIUS, padx=1, pady=1)
            tile.bind("<Button-1>", partial(toggle, (dx, dy), tile))
    window.after(100, window.lift)


class TargetingTab(Tab):
    """Attack and Ignore lists, area spells and Settings; saves the config."""

    title = "Targeting"
    polls_hidden = True  # a script's range toggle ticks the box even while hidden
    #: The running bot's range setting at the last poll (None: bot off).
    _live_only_attack_within_range: bool | None = None

    def build(self, parent: ctk.CTkFrame) -> None:
        # doc: docs/prs/profiles.md#module-switches
        self._monster_lines: list[_MonsterLine] = []
        top = Row(parent)
        top.pack(fill="x", padx=10, pady=(10, 0))
        module_switch(self.ctx, top, "targeting", "Targeting on")
        targeting_page = Row(parent)
        targeting_page.pack(fill="x")
        settings_box = section(targeting_page, "Settings")  # packed below Area spells
        line = Row(settings_box)
        line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(line, text="Attack key every (ms)", text_color=theme.TEXT_DIM).pack(side="left")
        self._cooldown_entry = row_entry(line, "", 64, self._save)
        chase_line = Row(settings_box)
        chase_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(chase_line, text="Client key: Toggle Chase Mode", text_color=theme.TEXT_DIM).pack(
            side="left"
        )
        self._toggle_chase_hotkey = HotkeyBox(chase_line, self._save)
        self._toggle_chase_hotkey.pack(side="left", padx=(theme.UNIT, 0))
        Label(chase_line, text="Attack Next Target", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.PAD, 0)
        )
        self._next_target_hotkey = HotkeyBox(chase_line, self._save)
        self._next_target_hotkey.pack(side="left", padx=(theme.UNIT, 0))
        more = Row(settings_box)
        more_button = row_button(settings_box, "More settings ▸", lambda: None, width=140)
        more_button.pack_configure(padx=theme.PAD, pady=theme.UNIT, anchor="w")

        def toggle_more() -> None:
            if more.winfo_ismapped():
                more.pack_forget()
                more_button.configure(text="More settings ▸")
            else:
                more.pack(fill="x", after=more_button)
                more_button.configure(text="More settings ▾")

        more_button.configure(command=toggle_more)
        give_up_line = Row(more)
        give_up_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(give_up_line, text="Give up on a target after (s)", text_color=theme.TEXT_DIM).pack(
            side="left"
        )
        self._unreachable_entry = row_entry(give_up_line, "", 48, self._save)
        # doc: docs/prs/GUI_visual_changes.md#target-order
        order_line = Row(more)
        order_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(order_line, text="Same priority: attack first the", text_color=theme.TEXT_DIM).pack(
            side="left"
        )
        self._target_order = ctk.CTkOptionMenu(
            order_line,
            values=list(TARGET_ORDERS),
            width=120,
            fg_color=theme.RAISED,
            button_color=theme.RAISED,
            button_hover_color=theme.HOVER,
            command=lambda _v: self._save(),
        )
        self._target_order.pack(side="left", padx=(theme.UNIT, 0))
        # doc: docs/prs/near-targeting.md#in-range
        range_line = Row(more)
        range_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        self._only_attack_within_range = ctk.CTkCheckBox(
            range_line, text="Ignore monsters more than", command=self._save
        )
        self._only_attack_within_range.pack(side="left")
        self._attack_range_tiles_entry = row_entry(range_line, "", 32, self._save)
        Label(range_line, text="tiles away", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )
        chase_line = Row(more)
        chase_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(chase_line, text="Walk at most", text_color=theme.TEXT_DIM).pack(side="left")
        self._chase_steps_entry = row_entry(chase_line, "", 32, self._save)
        Label(chase_line, text="steps to a new target (0: any)", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )
        below_line = Row(more)
        below_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(below_line, text="Chase only with fewer than", text_color=theme.TEXT_DIM).pack(
            side="left"
        )
        self._chase_below_entry = row_entry(below_line, "", 32, self._save)
        Label(below_line, text="monsters on screen (0: always)", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )
        challenge_line = Row(more)
        challenge_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(challenge_line, text="Exeta res key", text_color=theme.TEXT_DIM).pack(side="left")
        self._challenge_key_entry = row_entry(challenge_line, "", 72, self._save)
        Label(
            challenge_line, text="for a ticked monster next to me at", text_color=theme.TEXT_DIM
        ).pack(side="left", padx=(theme.UNIT, 0))
        self._challenge_hp_entry = row_entry(challenge_line, "", 32, self._save)
        Label(challenge_line, text="% HP or less", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )
        lure_line = Row(more)
        lure_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(lure_line, text="Walk on until", text_color=theme.TEXT_DIM).pack(side="left")
        self._lure_monsters_entry = row_entry(lure_line, "", 32, self._save)
        Label(
            lure_line, text="monsters are near (0: attack at once), or HP is under",
            text_color=theme.TEXT_DIM,
        ).pack(side="left", padx=(theme.UNIT, 0))  # fmt: skip
        self._lure_hp_entry = row_entry(lure_line, "", 32, self._save)
        Label(lure_line, text="%", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )
        # doc: docs/prs/attack-types.md#keep-distance
        distance_line = Row(more)
        distance_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        Label(distance_line, text="Keep distance:", text_color=theme.TEXT_DIM).pack(side="left")
        self._keep_distance_tiles_entry = row_entry(distance_line, "", 32, self._save)
        Label(distance_line, text="tiles from every monster", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )
        # doc: docs/prs/kiting.md#kiting
        kite_line = Row(more)
        kite_line.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        self._kite_when_in_danger = ctk.CTkCheckBox(kite_line, text="Kite when", command=self._save)
        self._kite_when_in_danger.pack(side="left")
        self._kite_monsters_entry = row_entry(kite_line, "", 32, self._save)
        Label(
            kite_line, text="monsters are next to me and HP is below", text_color=theme.TEXT_DIM
        ).pack(side="left", padx=(theme.UNIT, 0))
        self._kite_hp_entry = row_entry(kite_line, "", 32, self._save)
        Label(kite_line, text="% or drops fast", text_color=theme.TEXT_DIM).pack(
            side="left", padx=(theme.UNIT, 0)
        )

        lists = Row(targeting_page)
        lists.pack(fill="x", padx=10, pady=(10, 0))
        attack_box = section(lists, "Attack")
        attack_box.pack(side="left", fill="both", expand=True, anchor="n")
        self._attack_search = ItemList(
            attack_box, load=self._attack_names, save=self._save_attack_names,
            search=search_monsters, pictures=monster_pictures, tag=_boss_tag,
        )  # fmt: skip
        self._attack_search.pack(fill="x", padx=theme.PAD, pady=(theme.UNIT, 0))
        self._attack_search.list_box.pack_forget()  # the grid below shows the rows
        self._monsters_frame = ctk.CTkScrollableFrame(
            attack_box, height=LIST_HEIGHT, fg_color="transparent"
        )
        self._monsters_frame.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)
        _header(
            self._monsters_frame,
            [
                "",
                "Monster",
                "Priority",
                "Attack key",
                "Min mana",
                "Cooldown ms",
                "Movement",
                "Exeta res",
                "",
            ],
        )
        ignore_box = section(lists, "Ignore")
        ignore_box.pack(side="left", fill="both", padx=(10, 0), anchor="n")
        self._ignored: list[str] = []
        self._ignore_list = ItemList(
            ignore_box, load=lambda: list(self._ignored), save=self._save_ignored,
            search=search_monsters, pictures=monster_pictures, tag=_boss_tag,
            empty_text="Nothing ignored",
        )  # fmt: skip
        self._ignore_list.pack(fill="x", padx=theme.PAD, pady=theme.UNIT)

        area_box, self._area_frame = _card(
            targeting_page,
            "Area spells (the first matching rule is used)",
        )
        _header(
            self._area_frame,
            ["Use", "Kind", "Key", "Min monsters", "Min mana", "Cooldown ms", "Area", "", ""],
        )
        _add_button(area_box, "+ Add area spell", self._add_area_rule)

        settings_box.pack(fill="x", padx=10, pady=(10, 0))

        self.lbl_msg = Label(parent, text="", anchor="w", text_color=theme.AMBER)
        self.lbl_msg.pack(fill="x", padx=10)

        self._area_lines: list[_AreaLine] = []
        #: Last used grid row; removed rows leave empty grid rows, which take no space.
        self._last_grid_row = 0
        self._load_rows()
        _retire_seen_monsters()

    def _load_rows(self) -> None:
        """Fill every row and the settings from the picked config."""
        cfg = load_real_config()
        targeting = read_option(cfg, "targeting")
        assert isinstance(targeting, TargetingConfig)
        old_widgets = [w for line in self._monster_lines for w in line.widgets]
        old_widgets += [w for line in self._area_lines for w in line.widgets]
        for widget in old_widgets:
            widget.destroy()
        self._monster_lines, self._area_lines = [], []
        self._ignored = [row.name for row in targeting.monsters if row.ignore]
        attack = [row for row in targeting.monsters if not row.ignore]
        for row in (targeting.default_monster, *attack):
            self._add_monster_line(
                MonsterRowFields(
                    row.name,
                    str(row.priority),
                    row.ignore,
                    row.hotkey,
                    _blank_zero(row.minimum_mana),
                    row.movement,
                    _blank_zero(row.cooldown_ms),
                    row.challenge,
                )
            )
        for rule in targeting.area_rules:
            self._add_area_line(
                AreaRuleFields(
                    rule.hotkey,
                    rule.kind,
                    str(rule.minimum_monsters),
                    _blank_zero(rule.minimum_mana),
                    rule.enabled,
                    rule.area,
                    _blank_zero(rule.cooldown_ms),
                )
            )
        self._ignore_list.refresh()
        for entry, value in (
            (self._cooldown_entry, str(targeting.attack_cooldown_ms)),
            (self._unreachable_entry, f"{targeting.unreachable_after_seconds:g}"),
            (self._attack_range_tiles_entry, str(targeting.attack_range_tiles)),
            (self._chase_steps_entry, str(targeting.chase_steps)),
            (self._lure_monsters_entry, str(targeting.lure_monsters)),
            (self._lure_hp_entry, str(targeting.lure_until_hp_percent)),
            (self._chase_below_entry, str(targeting.chase_below_monsters)),
            (self._challenge_key_entry, targeting.challenge_hotkey),
            (self._challenge_hp_entry, str(targeting.challenge_below_hp_percent)),
            (self._keep_distance_tiles_entry, str(targeting.keep_distance_tiles)),
            (self._kite_monsters_entry, str(targeting.kite_when_monsters_within_one_tile)),
            (self._kite_hp_entry, str(targeting.kite_when_hp_below_percent)),
        ):
            entry.delete(0, "end")
            entry.insert(0, value)
        self._toggle_chase_hotkey.set(targeting.toggle_chase_hotkey)
        self._next_target_hotkey.set(targeting.next_target_hotkey)
        self._target_order.set(targeting.target_order)
        if targeting.only_attack_within_range:
            self._only_attack_within_range.select()
        else:
            self._only_attack_within_range.deselect()
        if targeting.kite_when_in_danger:
            self._kite_when_in_danger.select()
        else:
            self._kite_when_in_danger.deselect()

    def _next_grid_row(self) -> int:
        self._last_grid_row += 1
        return self._last_grid_row

    def _add_monster_line(self, row: MonsterRowFields) -> None:
        rows = self._monsters_frame
        first = not self._monster_lines
        frames = [] if first else picture_frames(monster_pictures(row.name), 24)
        picture = ctk.CTkLabel(rows, text="", image=frames[0] if frames else None, width=24)
        label = "Default (all others)" if first else row.name
        if not first and is_boss(row.name):
            label += "  [boss]"
        name_widget = ctk.CTkLabel(rows, text=label, width=120, anchor="w")
        priority = row_entry(rows, row.priority, 40, self._save, pack_left=False)
        hotkey = HotkeyBox(rows, self._save)
        hotkey.set(row.hotkey)
        mana = row_entry(rows, row.minimum_mana, 48, self._save, pack_left=False)
        movement = ctk.CTkOptionMenu(
            rows,
            values=list(MOVEMENT_LABELS.values()),
            width=110,
            fg_color=theme.RAISED,
            button_color=theme.RAISED,
            button_hover_color=theme.HOVER,
            command=lambda _v: self._save(),
        )
        movement.set(MOVEMENT_LABELS[row.movement])
        cooldown = row_entry(rows, row.cooldown_ms, 56, self._save, pack_left=False)
        challenge = ctk.CTkCheckBox(rows, text="", width=24, command=self._save)
        if row.challenge:
            challenge.select()
        widgets: list[Any] = [
            picture, name_widget, priority, hotkey, mana, cooldown, movement, challenge,
        ]  # fmt: skip
        line = _MonsterLine(
            row.name, priority, hotkey, mana, movement, cooldown, challenge, widgets
        )
        if not first:
            widgets.append(
                row_button(rows, "✕", partial(self._delete_monster, line), pack_left=False)
            )
        _place(widgets, self._next_grid_row())
        self._monster_lines.append(line)

    def _attack_names(self) -> list[str]:
        return [line.name for line in self._monster_lines[1:]]

    def _save_attack_names(self, names: list[str]) -> None:
        """The search box added a name: a new attack row (and off the Ignore list)."""
        for name in names:
            if name not in self._attack_names():
                self._ignored = [n for n in self._ignored if n.lower() != name.lower()]
                self._ignore_list.refresh()
                self._add_monster(name)

    def _save_ignored(self, names: list[str]) -> None:
        """Ignore list changed; a name put on it leaves the Attack rows."""
        self._ignored = list(names)
        wanted = {n.lower() for n in names}
        for line in [x for x in self._monster_lines[1:] if x.name.lower() in wanted]:
            for widget in line.widgets:
                widget.destroy()
            self._monster_lines.remove(line)
        self._save()

    def _add_area_line(self, row: AreaRuleFields) -> None:
        rows = self._area_frame
        enabled = ctk.CTkCheckBox(rows, text="", width=24)
        kind = ctk.CTkOptionMenu(
            rows,
            values=list(AREA_KINDS),
            width=100,
            fg_color=theme.RAISED,
            button_color=theme.RAISED,
            button_hover_color=theme.HOVER,
        )
        kind.set(row.kind)
        hotkey = HotkeyBox(rows, self._save)
        hotkey.set(row.hotkey)
        count = row_entry(rows, row.minimum_monsters, 40, self._save, pack_left=False)
        mana = row_entry(rows, row.minimum_mana, 48, self._save, pack_left=False)
        cooldown = row_entry(rows, row.cooldown_ms, 56, self._save, pack_left=False)
        preview_size = (2 * AREA_GRID_RADIUS + 1) * _PREVIEW_TILE_PIXELS
        preview = tk.Canvas(
            rows, width=preview_size, height=preview_size, bg=theme.NIGHT, highlightthickness=0
        )
        edit_area = row_button(rows, "Edit area", lambda: None, 80, False)
        buttons = Row(rows)
        line = _AreaLine(enabled, kind, hotkey, count, mana, cooldown, edit_area, preview, row.area)
        line.widgets = [enabled, kind, hotkey, count, mana, cooldown, preview, edit_area, buttons]
        line.draw_preview()
        kind.configure(command=partial(self._change_area_kind, line))
        edit_area.configure(
            command=partial(_edit_area_window, rows, line, partial(self._area_changed, line))
        )
        row_button(buttons, "↑", partial(self._move_area_rule, line, -1))
        row_button(buttons, "↓", partial(self._move_area_rule, line, 1))
        row_button(buttons, "✕", partial(self._delete_area_rule, line))
        enabled.configure(command=partial(self._toggle_area_rule, line))
        if row.enabled:
            enabled.select()
        line.show_lock()
        _place(line.widgets, self._next_grid_row())
        self._area_lines.append(line)

    def _add_monster(self, name: str) -> None:
        """A new attack row for *name* at the bottom."""
        self._add_monster_line(MonsterRowFields(name, "1", False, "", "", "follow"))
        self._save()

    def _delete_monster(self, line: _MonsterLine) -> None:
        for widget in line.widgets:
            widget.destroy()
        self._monster_lines.remove(line)
        self._save()

    def _add_area_rule(self) -> None:
        """A blank, unticked rule at the bottom; it saves once it has a key."""
        self._add_area_line(AreaRuleFields("", "around me", "1", "", enabled=False))

    def _change_area_kind(self, line: _AreaLine, kind: str) -> None:
        """A shape still at a kind's default follows the new kind's default."""
        if line.area in (SQUARE_AREA, CIRCLE_AREA):
            line.area = _default_area(kind)
        self._area_changed(line)

    def _area_changed(self, line: _AreaLine) -> None:
        line.draw_preview()
        self._save()

    def _toggle_area_rule(self, line: _AreaLine) -> None:
        line.show_lock()
        self._save()

    def _move_area_rule(self, line: _AreaLine, step: int) -> None:
        index = self._area_lines.index(line)
        target = index + step
        if 0 <= target < len(self._area_lines):
            other = self._area_lines[target]
            row = int(line.enabled.grid_info()["row"])
            other_row = int(other.enabled.grid_info()["row"])
            _place(line.widgets, other_row)
            _place(other.widgets, row)
            self._area_lines[index], self._area_lines[target] = other, line
            self._save()

    def _delete_area_rule(self, line: _AreaLine) -> None:
        for widget in line.widgets:
            widget.destroy()
        self._area_lines.remove(line)
        self._save()

    def _settings(self) -> TargetingSettings:
        return TargetingSettings(
            self._cooldown_entry.get(),
            self._unreachable_entry.get(),
            self._toggle_chase_hotkey.get(),
            self._target_order.get(),
            bool(self._only_attack_within_range.get()),
            self._attack_range_tiles_entry.get(),
            self._keep_distance_tiles_entry.get(),
            bool(self._kite_when_in_danger.get()),
            self._kite_monsters_entry.get(),
            self._kite_hp_entry.get(),
            self._next_target_hotkey.get(),
            self._chase_steps_entry.get(),
            self._lure_monsters_entry.get(),
            self._lure_hp_entry.get(),
            self._chase_below_entry.get(),
            self._challenge_key_entry.get(),
            self._challenge_hp_entry.get(),
        )

    def _save(self) -> None:
        """Save everything; a refused value shows its reason and nothing is saved."""
        try:
            self.apply()
        except ConfigError as exc:
            self.lbl_msg.configure(text=str(exc))
            return
        self.lbl_msg.configure(text="")
        self.ctx.config_changed()

    def submit(self) -> None:
        self._save()

    def apply(self) -> BotConfig:
        path = picked_config()
        cfg = load_real_config(path)
        cfg = apply_targeting(
            cfg,
            [line.fields() for line in self._monster_lines]
            + [MonsterRowFields(n, "1", True, "", "", "follow") for n in self._ignored],
            [line.fields() for line in self._area_lines],
            self._settings(),
        )
        cfg.save(path)
        return cfg

    def reload_options(self) -> None:
        super().reload_options()
        self._load_rows()

    def on_poll(self, snap: WorldState) -> None:
        # doc: docs/prs/near-targeting.md#range-script
        targeting = self.ctx.live_module("targeting")
        live = None if targeting is None else targeting.config.only_attack_within_range
        last, self._live_only_attack_within_range = self._live_only_attack_within_range, live
        if last is not None and live is not None and live != last:
            if live != bool(self._only_attack_within_range.get()):  # a script changed it
                if live:
                    self._only_attack_within_range.select()
                else:
                    self._only_attack_within_range.deselect()
                self._save()
