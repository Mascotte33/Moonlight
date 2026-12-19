"""The hotkey box: a box destroyed while it waits for a key breaks no other box."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Iterator

import pytest

from moonlight.gui.tab_base import HotkeyBox


@pytest.fixture
def root() -> Iterator[tk.Tk]:
    try:
        window = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    window.withdraw()
    yield window
    window.destroy()


def test_a_box_destroyed_while_listening_lets_the_next_one_listen(root: tk.Tk) -> None:
    # A healing rule removed (or the rows rebuilt) after its "set key" click.
    row = tk.Frame(root)
    gone = HotkeyBox(row)
    other = HotkeyBox(root)
    gone.btn.invoke()
    row.destroy()
    root.update()
    assert HotkeyBox._listening is None
    other.btn.invoke()  # raised TclError on the dead box, for every box until a restart
    assert HotkeyBox._listening is other
    assert other.btn.cget("text") == "key / Bksp clears"
    other.set("F1")
    assert HotkeyBox._listening is None
