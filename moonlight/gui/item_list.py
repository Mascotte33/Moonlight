"""A list of names picked from a searchable catalogue, each with its picture.

Used for the drop and deposit item lists (Cavebot tab) and the Attack and
Ignore monster lists (Targeting tab). Typing in the box shows the matching
names; a click adds one (a name already on the list is not added again).
Each row shows the picture and the name, and "x" takes it off. A name with
several looks (stack sizes, versions) cycles through them.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

import customtkinter as ctk
from PIL import Image

from moonlight.gui import theme
from moonlight.gui.tab_base import Label, Row

__all__ = ["LIST_HEIGHT", "ItemList", "picture_frames"]

#: Milliseconds each look of a many-look row stays on screen.
FRAME_MS = 400
#: Matches shown under the search box.
SHOWN_MATCHES = 8
#: Pixels of a row's picture.
PICTURE = 32
#: Height of the saved list's window; longer lists scroll (owner 2026-12-02).
LIST_HEIGHT = 260


def picture_frames(paths: list[Path], size: int = PICTURE) -> list[ctk.CTkImage]:
    """The pictures at *paths* as images for a row, unreadable ones left out."""
    frames = []
    for path in paths:
        try:
            image = Image.open(path).convert("RGBA")
        except OSError:
            continue
        frames.append(ctk.CTkImage(image, size=(size, size)))
    return frames


def _stamp(path: Path) -> tuple[Path, int]:
    """*path* and when it last changed (-1 when it is gone)."""
    try:
        return path, path.stat().st_mtime_ns
    except OSError:
        return path, -1


class ItemList(ctk.CTkFrame):  # type: ignore[misc]  # customtkinter is untyped
    """Search box, matches and the saved list."""

    def __init__(
        self,
        parent: ctk.CTkFrame,
        *,
        load: Callable[[], list[str]],
        save: Callable[[list[str]], None],
        search: Callable[[str], list[str]],
        pictures: Callable[[str], list[Path]],
        on_change: Callable[[], None] | None = None,
        tag: Callable[[str], str] | None = None,
        empty_text: str = "Nothing on the list",
    ) -> None:
        super().__init__(parent, fg_color="transparent")
        self._load, self._save, self._search = load, save, search
        self._pictures, self._on_change, self._tag = pictures, on_change, tag
        self._empty_text = empty_text
        #: Per row label with more than one look: its looks and the one shown.
        self._animated: list[tuple[ctk.CTkLabel, list[ctk.CTkImage]]] = []
        self._tick = 0
        #: What the rows show; the same again is not drawn again.
        self._shown: tuple[object, ...] | None = None
        self._entry = ctk.CTkEntry(
            self, placeholder_text="Search to add…", fg_color=theme.NIGHT,
            border_color=theme.RAISED,
        )  # fmt: skip
        self._entry.pack(fill="x")
        self._entry.bind("<KeyRelease>", lambda _e: self._show_matches())
        self._matches = Row(self)  # packed only while it holds matches
        self.list_box = Row(self)
        self.list_box.pack(fill="x", pady=(theme.UNIT, 0))
        self._rows = ctk.CTkScrollableFrame(
            self.list_box, height=LIST_HEIGHT, fg_color="transparent"
        )
        self._rows.pack(fill="x")
        self.refresh()
        self.after(FRAME_MS, self._animate)

    def names(self) -> list[str]:
        return self._load()

    def _label(self, name: str) -> str:
        tag = self._tag(name) if self._tag is not None else ""
        return f"{name}  [{tag}]" if tag else name

    def _show_matches(self) -> None:
        for child in self._matches.winfo_children():
            child.destroy()
        on_list = set(self._load())
        found = self._search(self._entry.get())[:SHOWN_MATCHES]
        # An emptied frame keeps its old height: the gap under the search box.
        if found:
            self._matches.pack(fill="x", after=self._entry)  # the list may be hidden
        else:
            self._matches.pack_forget()
        for name in found:
            frames = picture_frames(self._pictures(name)[:1])
            ctk.CTkButton(
                self._matches,
                text=self._label(name) + ("  (on the list)" if name in on_list else ""),
                image=frames[0] if frames else None,
                anchor="w",
                fg_color="transparent",
                hover_color=theme.HOVER,
                state="disabled" if name in on_list else "normal",
                command=partial(self.add, name),
            ).pack(fill="x")

    def add(self, name: str) -> None:
        """Put *name* on the list (once)."""
        names = self._load()
        if name not in names:
            self._save([*names, name])
            self._changed()
        self._entry.delete(0, "end")
        self._show_matches()

    def remove(self, name: str) -> None:
        self._save([n for n in self._load() if n != name])
        self._changed()

    def _changed(self) -> None:
        self.refresh()
        if self._on_change is not None:
            self._on_change()

    def refresh(self) -> None:
        """Redraw the rows from the saved list, unless they already show it.

        Every saved option in any tab refreshes the lists; rebuilding the same
        rows (a widget and its pictures each) made each such click take ~0.5 s.
        """
        names = self._load()
        shown = tuple(
            (name, self._label(name), tuple(_stamp(p) for p in self._pictures(name)))
            for name in names
        )
        if shown == self._shown:
            return
        self._shown = shown
        for child in self._rows.winfo_children():
            child.destroy()
        self._animated = []
        if not names:
            Label(self._rows, text=self._empty_text, text_color=theme.TEXT_MUTED).pack(anchor="w")
        for name in names:
            row = Row(self._rows)
            row.pack(fill="x")
            frames = picture_frames(self._pictures(name))
            picture = ctk.CTkLabel(
                row, text="" if frames else "?", image=frames[0] if frames else None,
                width=PICTURE, height=PICTURE,
            )  # fmt: skip
            picture.pack(side="left")
            if len(frames) > 1:
                self._animated.append((picture, frames))
            Label(row, text=self._label(name)).pack(side="left", padx=(theme.UNIT, 0))
            ctk.CTkButton(
                row, text="x", width=24, fg_color=theme.RAISED, hover_color=theme.HOVER,
                command=partial(self.remove, name),
            ).pack(side="right")  # fmt: skip

    def _animate(self) -> None:
        self._tick += 1
        for label, frames in self._animated:
            try:
                label.configure(image=frames[self._tick % len(frames)])
            except Exception:  # the row was redrawn meanwhile
                continue
        self.after(FRAME_MS, self._animate)
