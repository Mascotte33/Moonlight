"""Mouse-wheel scrolling for every scrollable list in the app.

Tk 8.6 on X11 sends the wheel as buttons 4 and 5, which customtkinter's
scrollable frames never listen for. :func:`install` binds them once for the
whole app (pages, lists inside pages, pop-up windows such as Pick a hunt), so
a new ``CTkScrollableFrame`` scrolls with the wheel without any code of its own.
"""

from __future__ import annotations

import tkinter as tk
from typing import Any

import customtkinter as ctk

__all__ = ["WHEEL_LINES", "install", "scroll_canvas"]

#: Lines one wheel notch moves.
WHEEL_LINES = 1

#: Widgets Tk already scrolls with the wheel on its own.
SELF_SCROLLING = (tk.Text, tk.Listbox, ctk.CTkTextbox)


def _frame_canvas(widget: Any) -> Any | None:
    """The canvas that scrolls ``widget``, if it is a scrollable frame or its canvas."""
    canvas = getattr(widget, "_parent_canvas", None)
    if canvas is not None and hasattr(canvas, "yview_scroll"):
        return canvas
    children = getattr(widget, "children", None)
    if isinstance(children, dict):  # the empty canvas area under the last row
        for child in children.values():
            if getattr(child, "_parent_canvas", None) is widget:
                return widget
    return None


def scroll_canvas(widget: Any) -> Any | None:
    """The canvas the wheel over ``widget`` should scroll, or None.

    The innermost scrollable frame whose content does not fit wins; one whose
    content fits passes the wheel on to the frame around it. Text boxes and
    list boxes scroll themselves.
    """
    while widget is not None:
        if isinstance(widget, SELF_SCROLLING):
            return None
        canvas = _frame_canvas(widget)
        if canvas is not None and tuple(canvas.yview()) != (0.0, 1.0):
            return canvas
        widget = getattr(widget, "master", None)
    return None


def _wheel(event: Any, step: int) -> None:
    canvas = scroll_canvas(event.widget)
    if canvas is not None:
        canvas.yview_scroll(step * WHEEL_LINES, "units")


def install(root: Any) -> None:
    """Scroll lists with the wheel everywhere under ``root`` (its pop-ups too)."""
    root.bind_all("<Button-4>", lambda e: _wheel(e, -1), add="+")
    root.bind_all("<Button-5>", lambda e: _wheel(e, 1), add="+")
