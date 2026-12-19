"""The mouse wheel scrolls every scrollable list: pages, inner lists, pop-ups."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from moonlight.gui import wheel


class Canvas:
    def __init__(self, view: tuple[float, float], master: Any = None) -> None:
        self.view = view
        self.master = master
        self.children: dict[str, Any] = {}
        self.scrolled: list[tuple[int, str]] = []

    def yview(self) -> tuple[float, float]:
        return self.view

    def yview_scroll(self, n: int, what: str) -> None:
        self.scrolled.append((n, what))


class Frame:
    def __init__(self, master: Any = None) -> None:
        self.master = master


class Scrollable(Frame):
    """Shaped like ctk.CTkScrollableFrame: content in a frame on a canvas."""

    def __init__(self, view: tuple[float, float], master: Any = None) -> None:
        self._parent_canvas = Canvas(view, master)
        self._parent_canvas.children["frame"] = self
        super().__init__(self._parent_canvas)


class Event:
    def __init__(self, widget: Any) -> None:
        self.widget = widget


def test_popup_list_scrolls_without_a_page() -> None:
    hunts = Scrollable((0.0, 0.4), master=Frame())  # Pick a hunt's table
    row = Frame(Frame(hunts))
    assert wheel.scroll_canvas(row) is hunts._parent_canvas


def test_inner_list_wins_over_the_page() -> None:
    page = Scrollable((0.2, 0.5))
    items = Scrollable((0.0, 0.3), master=Frame(page))
    assert wheel.scroll_canvas(Frame(items)) is items._parent_canvas


def test_list_that_fits_passes_the_wheel_to_the_page() -> None:
    page = Scrollable((0.2, 0.5))
    items = Scrollable((0.0, 1.0), master=Frame(page))
    assert wheel.scroll_canvas(Frame(items)) is page._parent_canvas


def test_empty_area_under_the_rows_scrolls() -> None:
    hunts = Scrollable((0.0, 0.4), master=Frame())
    assert wheel.scroll_canvas(hunts._parent_canvas) is hunts._parent_canvas


def test_nothing_to_scroll() -> None:
    assert wheel.scroll_canvas(Frame(Scrollable((0.0, 1.0)))) is None
    assert wheel.scroll_canvas("not a widget") is None


def test_wheel_down_scrolls_down() -> None:
    hunts = Scrollable((0.0, 0.4))
    wheel._wheel(Event(Frame(hunts)), 1)
    wheel._wheel(Event(Frame(hunts)), -1)
    assert hunts._parent_canvas.scrolled == [(1, "units"), (-1, "units")]


def test_install_binds_both_wheel_buttons() -> None:
    bound: list[str] = []

    class Root:
        def bind_all(self, seq: str, func: Any, add: str) -> None:
            bound.append(seq)

    wheel.install(Root())
    assert bound == ["<Button-4>", "<Button-5>"]


def test_wheel_is_handled_in_one_place() -> None:
    """New scrollable widgets rely on wheel.install, not their own bindings.

    Only the map canvas binds the wheel itself (it zooms, not scrolls).
    """
    root = Path(__file__).resolve().parents[1] / "moonlight"
    allowed = {root / "gui" / "wheel.py", root / "cavebot" / "map_tab.py"}
    hits = [
        f"{path.relative_to(root)}:{n}"
        for path in root.rglob("*.py")
        if path not in allowed
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "<Button-4>" in line or "<Button-5>" in line or "<MouseWheel>" in line
    ]
    assert hits == []
