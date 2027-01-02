"""The search-to-add box of an item list (owner 2026-12-15: errors in bot.log)."""

from __future__ import annotations

import os
from typing import Any

import pytest

ctk = pytest.importorskip("customtkinter")

from moonlight.gui.item_list import ItemList  # noqa: E402


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs a display")
def test_matches_show_while_the_list_below_is_hidden() -> None:
    """The Targeting tab hides the list (its grid shows the rows); a typed search
    raised "isn't packed" on every key (bot.log 2026-12-14 21:59)."""
    root: Any = ctk.CTk()
    try:
        items = ItemList(
            root,
            load=lambda: [],
            save=lambda _names: None,
            search=lambda text: ["Dragon"] if text else [],
            pictures=lambda _name: [],
        )
        items.pack()
        items.list_box.pack_forget()
        items._entry.insert(0, "dra")
        items._show_matches()
        assert items._matches.winfo_manager() == "pack"
    finally:
        root.destroy()
