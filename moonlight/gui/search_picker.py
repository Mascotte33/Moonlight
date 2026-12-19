"""One field to search and pick from a long list (the dashboard's profiles).

The field shows the picked name. Click it (or its arrow) and every name drops
down under it; type and the list keeps only the names that match, a word
anywhere in the name. Up/Down move, Enter or a click picks, Escape puts the
picked name back.
"""

from __future__ import annotations

from collections.abc import Callable

import customtkinter as ctk

from moonlight.gui import theme

__all__ = ["SearchPicker"]

#: Rows shown at once; more scroll.
VISIBLE_ROWS = 10
ROW_HEIGHT = 28


class SearchPicker(ctk.CTkFrame):  # type: ignore[misc]  # customtkinter is untyped
    """A search field whose matches drop down right under it."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        names: Callable[[], list[str]],
        find: Callable[[list[str], str], list[str]],
        command: Callable[[str], None],
        width: int = 240,
    ) -> None:
        super().__init__(master, fg_color="transparent")
        self._names = names
        self._find = find
        self._command = command
        self._width = width
        self._picked = ""
        self._shown: list[str] = []
        self._active = 0
        self._typing = False
        self._list: ctk.CTkFrame | None = None
        self._buttons: list[ctk.CTkButton] = []
        self.entry = ctk.CTkEntry(self, width=width - 28, placeholder_text="Search profiles")
        self.entry.pack(side="left")
        ctk.CTkButton(
            self,
            text="▾",
            width=28,
            fg_color=theme.RAISED,
            hover_color=theme.HOVER,
            command=self._toggle,
        ).pack(side="left")
        self.entry.bind("<Button-1>", self._on_click)
        self.entry.bind("<KeyRelease>", self._on_key)
        self.entry.bind("<Down>", lambda _e: self._move(1))
        self.entry.bind("<Up>", lambda _e: self._move(-1))
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", lambda _e: self.close())
        # A click anywhere else closes the list (ctk widgets do not take focus).
        self.winfo_toplevel().bind("<Button-1>", self._on_any_click, add="+")

    # -- what the field shows ---------------------------------------------

    def set(self, name: str) -> None:
        """Show *name* as the picked one (no command)."""
        self._picked = name
        self._typing = False
        self.entry.delete(0, "end")
        self.entry.insert(0, name)

    def get(self) -> str:
        return self._picked

    def matches(self) -> list[str]:
        """What the list shows: all names until something is typed."""
        query = self.entry.get() if self._typing else ""
        return self._find(self._names(), query)

    # -- the list -----------------------------------------------------------

    def _on_click(self, _event: object = None) -> None:
        if self._list is None:
            self.entry.select_range(0, "end")  # typing replaces the name
            self._open()

    def _toggle(self) -> None:
        if self._list is None:
            self.entry.focus_set()
            self.entry.select_range(0, "end")
            self._open()
        else:
            self.close()

    def _on_key(self, event: object) -> None:
        key = getattr(event, "keysym", "")
        if key in ("Up", "Down", "Return", "Escape", "Tab"):
            return
        self._typing = True
        self._active = 0
        self._open()

    def _open(self) -> None:
        self._shown = self.matches()
        if not self._typing and self._picked in self._shown:
            self._active = self._shown.index(self._picked)
        top = self.winfo_toplevel()
        self._drop_list()  # rebuilt: a scrollable frame keeps its first height
        rows = max(1, min(len(self._shown), VISIBLE_ROWS))
        if len(self._shown) > VISIBLE_ROWS:  # scrolls; its height has a floor
            self._list = ctk.CTkScrollableFrame(
                top,
                width=self._width - 20,
                height=rows * ROW_HEIGHT,
                fg_color=theme.RAISED,
                corner_radius=6,
            )
        else:  # just as tall as its rows
            self._list = ctk.CTkFrame(
                top, width=self._width, fg_color=theme.RAISED, corner_radius=6
            )
        self._buttons = []
        for name in self._shown or ["(none found)"]:
            b = ctk.CTkButton(
                self._list,
                text=name,
                anchor="w",
                height=ROW_HEIGHT - 4,
                width=self._width - 28,
                fg_color="transparent",
                hover_color=theme.HOVER,
                command=(lambda n=name: self._pick(n)) if self._shown else None,
            )
            b.pack(fill="x", padx=4, pady=1)
            self._buttons.append(b)
        self._highlight()
        x = self.entry.winfo_rootx() - top.winfo_rootx()
        y = self.entry.winfo_rooty() - top.winfo_rooty() + self.entry.winfo_height() + 2
        self._list.place(x=x, y=y)
        self._list.lift()

    def _highlight(self) -> None:
        for i, b in enumerate(self._buttons):
            b.configure(
                fg_color=theme.HOVER if i == self._active and self._shown else "transparent"
            )

    def _move(self, step: int) -> str:
        if self._list is None:
            self._open()
        elif self._shown:
            self._active = (self._active + step) % len(self._shown)
            self._highlight()
        return "break"

    def _on_enter(self, _event: object = None) -> str:
        if self._shown and self._list is not None:
            self._pick(self._shown[self._active])
        return "break"

    def _pick(self, name: str) -> None:
        self.close(restore=False)
        self.set(name)
        self._command(name)

    def _on_any_click(self, event: object) -> None:
        widget = str(getattr(event, "widget", ""))
        mine = [str(self)] + ([str(self._list)] if self._list is not None else [])
        if self._list is not None and not any(widget.startswith(m) for m in mine):
            self.close()

    def _drop_list(self) -> None:
        if self._list is not None:
            self._list.place_forget()
            # A scrollable frame sits in an outer frame that destroy() leaves behind.
            getattr(self._list, "_parent_frame", self._list).destroy()
            self._list.destroy()
            self._list = None
            self._buttons = []

    def close(self, restore: bool = True) -> None:
        """Hide the list; *restore* shows the picked name again."""
        self._drop_list()
        if restore:
            self.set(self._picked)
