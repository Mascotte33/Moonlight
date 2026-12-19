"""The dashboard's profile field: search and pick in one place."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from moonlight.gui.dashboard_tab import matching_profiles

NAMES = ["Forest Fury Carlin", "Targuna Crimson Court", "Targuna Quest", "Yalahar Elves"]


def test_one_word_from_the_middle_of_a_name_finds_it() -> None:
    assert matching_profiles(NAMES, "crimson") == ["Targuna Crimson Court"]
    assert matching_profiles(NAMES, "rimso") == ["Targuna Crimson Court"]
    assert matching_profiles(NAMES, "fury") == ["Forest Fury Carlin"]
    assert matching_profiles(NAMES, "una") == ["Targuna Crimson Court", "Targuna Quest"]


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs a display")
def test_typing_lists_the_matches_under_the_field_and_enter_picks() -> None:
    import customtkinter as ctk

    from moonlight.gui.search_picker import SearchPicker

    root = ctk.CTk()
    picked: list[str] = []
    try:
        field = SearchPicker(root, lambda: NAMES, matching_profiles, picked.append)
        field.pack()
        field.set("Yalahar Elves")
        root.update()
        field._on_click()
        assert field._shown == NAMES  # a click shows every name
        field.entry.delete(0, "end")
        field.entry.insert(0, "quest")
        field._on_key(SimpleNamespace(keysym="t"))
        assert field._shown == ["Targuna Quest"]
        field._on_enter()
        assert picked == ["Targuna Quest"] and field.get() == "Targuna Quest"
        assert field._list is None
        field._on_click()
        field.entry.insert("end", "zzz")
        field._on_key(SimpleNamespace(keysym="z"))
        field.close()  # Escape: the picked name comes back
        assert field.entry.get() == "Targuna Quest"
    finally:
        root.destroy()
