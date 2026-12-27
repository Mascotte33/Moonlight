"""The Rotation tab's accounts list: tick, order and what the bot knows of each account.

One row per account of the accounts file, in its order: a tick (the daily
reward run takes the ticked ones), ▲/▼ and a drag handle to move it (the
file is rewritten, see :mod:`moonlight.accounts.accounts_file`), the first
character's name, level and world (▸ shows every character), the stamina
now, the last daily reward and the last result. A row the bot never saw
reads "Account N — not checked yet": no login ever shows (owner 2026-12-27).

# doc: docs/prs/accounts-list.md#accounts-list
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import customtkinter as ctk

from moonlight.accounts.accounts_file import move_account
from moonlight.accounts.stamina_clock import format_stamina, stamina_now
from moonlight.accounts.store import AccountInfo, Character, account_key, load_infos, update_info
from moonlight.gui import theme
from moonlight.gui.tab_base import Label, Row
from moonlight.scripts.rotation import load_accounts, load_playing

__all__ = ["AccountRow", "AccountsList", "account_rows", "character_text"]

#: s between two refills of the list while the tab shows (stamina climbs ~1 min / 3 min).
REFRESH_SECONDS = 20.0
DASH = "\u2014"


@dataclass(frozen=True)
class AccountRow:
    """What one row shows; *login* is kept for saving, never shown."""

    index: int
    login: str
    ticked: bool
    title: str
    stamina: str
    reward: str
    result: str
    characters: tuple[Character, ...]
    playing: bool


def character_text(c: Character) -> str:
    """``Hunini · 61 · Antica`` (a part not read is left out)."""
    return " \u00b7 ".join(
        part for part in (c.name, str(c.level) if c.level else "", c.world) if part
    )


def _stamina_text(info: AccountInfo, now: datetime, in_game: bool) -> str:
    if info.stamina_minutes is None or info.stamina_at is None:
        return DASH
    if in_game:
        return f"{format_stamina(info.stamina_minutes)} in game"
    return format_stamina(stamina_now(info.stamina_minutes, info.stamina_at, now))


def account_rows(
    path: Path,
    infos: dict[str, AccountInfo],
    now: datetime,
    *,
    in_game: bool = False,
) -> list[AccountRow]:
    """The rows of the accounts file *path* with their saved *infos*.

    *in_game*: the game shows, so the rotation's playing account is in it
    (its stamina is the last read, no regeneration).

    Raises:
        ValueError: For a missing or bad accounts file.
    """
    accounts = load_accounts(path, at_least=0)
    playing = load_playing(len(accounts))
    rows = []
    for i, acc in enumerate(accounts):
        info = infos.get(account_key(acc.login), AccountInfo())
        is_playing = i == playing
        title = (
            character_text(info.characters[0])
            if info.characters
            else f"Account {i + 1} {DASH} not checked yet"
        )
        reward = DASH
        if info.last_reward is not None:
            progress = f" ({info.reward_progress}/30)" if info.reward_progress is not None else ""
            reward = f"{info.last_reward:%d %b}{progress}"
        rows.append(
            AccountRow(
                index=i,
                login=acc.login,
                ticked=info.ticked,
                title=title,
                stamina=_stamina_text(info, now, in_game and is_playing),
                reward=reward,
                result=info.last_result or DASH,
                characters=info.characters,
                playing=is_playing,
            )
        )
    return rows


class AccountsList(Row):
    """The accounts rows; *accounts_file* gives the Rotation tab's file at each refill."""

    HEADINGS = ("", "", "", "Character", "Stamina", "Last reward", "Last result", "")

    def __init__(
        self,
        master: Any,
        accounts_file: Callable[[], Path | None],
        *,
        on_reorder: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self._accounts_file = accounts_file
        self._on_reorder = on_reorder
        self._rows: list[AccountRow] = []
        self._shown: object = None  # what is drawn now
        self._open: set[str] = set()  # logins whose characters are expanded
        self._drag_from: int | None = None
        self._grid_rows: dict[int, int] = {}  # account index -> grid row
        self._refreshed_at = float("-inf")
        self._in_game = False
        self.message = Label(master, text="", anchor="w", text_color=theme.BLOOD)

    # -- refill ------------------------------------------------------------------

    def refresh(self, *, in_game: bool | None = None, force: bool = False) -> None:
        """Read the file and the saved info again and redraw what changed."""
        if in_game is not None:
            self._in_game = in_game
        now = time.monotonic()
        if not force and now - self._refreshed_at < REFRESH_SECONDS:
            return
        self._refreshed_at = now
        path = self._accounts_file()
        if path is None:
            self._show([], "Pick an accounts file above to list the accounts.")
            return
        try:
            rows = account_rows(
                path.expanduser(), load_infos(), datetime.now(UTC), in_game=self._in_game
            )
        except ValueError as exc:
            self._show([], str(exc))
            return
        self._show(rows, "" if rows else "The accounts file has no accounts.")

    def _show(self, rows: list[AccountRow], message: str) -> None:
        self.message.configure(text=message)
        shown = (tuple(rows), frozenset(self._open))
        if shown == self._shown:
            return  # nothing changed: no redraw (it flickers)
        self._rows, self._shown = rows, shown
        self._draw()

    def _draw(self) -> None:
        for widget in self.winfo_children():
            widget.destroy()
        self._grid_rows.clear()
        if not self._rows:
            return
        for col, text in enumerate(self.HEADINGS):
            Label(self, text=text, anchor="w", text_color=theme.TEXT_DIM).grid(
                row=0, column=col, sticky="w", padx=(0, theme.PAD), pady=(0, theme.UNIT)
            )
        grid_row = 1
        for r in self._rows:
            self._grid_rows[r.index] = grid_row
            self._draw_row(r, grid_row)
            grid_row += 1
            if r.login in self._open:
                for c in r.characters[1:]:
                    Label(self, text="    " + character_text(c), anchor="w").grid(
                        row=grid_row, column=3, columnspan=4, sticky="w"
                    )
                    grid_row += 1

    def _draw_row(self, r: AccountRow, grid_row: int) -> None:
        tick = ctk.CTkCheckBox(self, text="", width=24, command=partial(self._toggle, r))
        if r.ticked:
            tick.select()
        tick.grid(row=grid_row, column=0, sticky="w", pady=1)
        for col, (mark, step) in enumerate((("\u25b2", -1), ("\u25bc", 1)), start=1):
            ctk.CTkButton(
                self,
                text=mark,
                width=26,
                fg_color="transparent",
                hover_color=theme.HOVER,
                command=partial(self._move, r.index, r.index + step),
            ).grid(row=grid_row, column=col, sticky="w", pady=1)
        name = Label(
            self,
            text=("\u2630 " + r.title) + ("  (playing)" if r.playing else ""),
            anchor="w",
            cursor="fleur",
        )
        name.grid(row=grid_row, column=3, sticky="w", padx=(0, theme.PAD))
        name.bind("<ButtonPress-1>", partial(self._drag_start, r.index))
        name.bind("<ButtonRelease-1>", self._drag_end)
        for col, text in ((4, r.stamina), (5, r.reward), (6, r.result)):
            Label(self, text=text, anchor="w").grid(
                row=grid_row, column=col, sticky="w", padx=(0, theme.PAD)
            )
        if len(r.characters) > 1:
            ctk.CTkButton(
                self,
                text="\u25be" if r.login in self._open else "\u25b8",
                width=26,
                fg_color="transparent",
                hover_color=theme.HOVER,
                command=partial(self._expand, r.login),
            ).grid(row=grid_row, column=7, sticky="w", pady=1)

    # -- actions -------------------------------------------------------------------

    def _toggle(self, r: AccountRow) -> None:
        try:
            update_info(r.login, ticked=not r.ticked)
        except OSError as exc:
            self.message.configure(text=f"tick not saved: {exc}")
        self.refresh(force=True)

    def _expand(self, login: str) -> None:
        self._open.symmetric_difference_update({login})
        self.refresh(force=True)

    def _move(self, index: int, to: int) -> None:
        path = self._accounts_file()
        if path is None:
            return
        try:
            move_account(path.expanduser(), index, to)
        except (OSError, ValueError) as exc:
            self.message.configure(text=f"not moved: {exc}")
            return
        if self._on_reorder is not None:
            self._on_reorder()
        self.refresh(force=True)

    def _drag_start(self, index: int, _event: object) -> None:
        self._drag_from = index

    def _drag_end(self, event: Any) -> None:
        start, self._drag_from = self._drag_from, None
        if start is None:
            return
        target: Any = self.winfo_containing(event.x_root, event.y_root)
        while target is not None and target.master is not self and target is not self:
            target = target.master
        if target is None or target is self:
            return
        grid_row = int(target.grid_info().get("row", 0))
        to = max((i for i, g in self._grid_rows.items() if g <= grid_row), default=0)
        if to != start:
            self._move(start, to)
