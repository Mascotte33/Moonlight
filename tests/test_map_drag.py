"""Map tab: drag a waypoint onto another sqm; it moves there and the route file is saved."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from moonlight.cavebot.map_tab import MapTab, UndoStack, move_waypoint_to
from moonlight.cavebot.route import RouteFileLoader, Waypoint
from moonlight.cavebot.route_map import MapView
from moonlight.cavebot.tab import CavebotTab


def _route() -> list[Waypoint]:
    return [Waypoint(1000, 2000, 7), Waypoint(0, 0, 0, "label", "start"),
            Waypoint(1003, 2000, 7, "rope")]  # fmt: skip


def test_a_pixel_is_the_sqm_under_it_at_any_zoom() -> None:
    view = MapView(1000, 2000, 7, scale=4, width=400, height=200)
    assert view.origin == (950, 1975)
    assert view.sqm_at(0, 0) == (950, 1975)
    assert view.sqm_at(3, 3) == (950, 1975)  # still the first 4x4 sqm
    assert view.sqm_at(4, 0) == (951, 1975)
    assert view.sqm_at(200, 100) == (1000, 2000)  # the middle
    view.zoom(1, 200, 100)
    assert view.sqm_at(200, 100) == (1000, 2000)  # zooming keeps the sqm under the mouse


def test_only_a_waypoint_with_a_sqm_moves_and_keeps_its_kind() -> None:
    wps = _route()
    assert move_waypoint_to(wps, 2, (1010, 2005, 6))
    assert wps[2] == Waypoint(1010, 2005, 6, "rope")
    assert not move_waypoint_to(wps, 2, (1010, 2005, 6))  # already there
    assert not move_waypoint_to(wps, 1, (1, 2, 7))  # a label has no sqm
    assert wps[1] == Waypoint(0, 0, 0, "label", "start")


def _tab(waypoints: list[Waypoint], *, walking: bool = False) -> SimpleNamespace:
    editor = MagicMock(
        route_waypoints=waypoints,
        edit_locked=True,  # the Cavebot switch on does not stop a move
        route_walking=walking,
        unsaved=False,
        selected_waypoint=None,
    )
    editor.map_save.return_value = "Saved r"
    tab = SimpleNamespace(
        editor=editor,
        _waypoints=waypoints,
        view=MapView(1000, 2000, 6, scale=4, width=400, height=200),
        canvas=MagicMock(),
        chk_follow=MagicMock(),
        lbl_msg=MagicMock(),
        _undo=UndoStack(),
        _draw=MagicMock(),
    )
    tab._sqm = lambda e: MapTab._sqm(tab, e)  # type: ignore[arg-type]
    tab._movable = lambda: MapTab._movable(tab)  # type: ignore[arg-type]
    tab._edited = lambda before, sel: MapTab._edited(tab, before, sel)  # type: ignore[arg-type]
    return tab


def _mouse(tab: SimpleNamespace, *points: tuple[int, int]) -> None:
    """Press at the first point, drag through the rest, release at the last."""
    first, *rest = points
    MapTab._pressed(tab, SimpleNamespace(x=first[0], y=first[1]))  # type: ignore[arg-type]
    for x, y in rest:
        MapTab._dragged(tab, SimpleNamespace(x=x, y=y))  # type: ignore[arg-type]
    last = points[-1]
    MapTab._released(tab, SimpleNamespace(x=last[0], y=last[1]))  # type: ignore[arg-type]


def test_dragging_a_waypoint_moves_it_to_the_floor_shown_and_saves() -> None:
    wps = [Waypoint(1000, 2000, 6), Waypoint(1001, 2000, 6, "rope")]
    tab = _tab(wps)
    _mouse(tab, (204, 100), (220, 100), (240, 112))  # waypoint 2 -> 10 sqm right, 3 down
    assert wps[1] == Waypoint(1010, 2003, 6, "rope")
    tab.editor.map_edited.assert_called_once_with(1)
    tab.editor.map_save.assert_called_once()
    assert "Moved waypoint 2. Saved r" in tab.lbl_msg.configure.call_args.kwargs["text"]
    # Undo puts it back and saves again, so the file matches.
    MapTab._undo_edit(tab)  # type: ignore[arg-type]
    assert wps[1] == Waypoint(1001, 2000, 6, "rope")
    assert tab.editor.map_save.call_count == 2


def test_a_click_selects_and_saves_nothing() -> None:
    wps = [Waypoint(1000, 2000, 6)]
    tab = _tab(wps)
    _mouse(tab, (200, 100), (202, 101))  # under CLICK_PIXELS (4)
    assert wps == [Waypoint(1000, 2000, 6)]
    tab.editor.map_selected.assert_called_once_with(0)
    tab.editor.map_save.assert_not_called()


def test_while_the_cavebot_walks_a_drag_pans_and_says_why() -> None:
    wps = [Waypoint(1000, 2000, 6)]
    tab = _tab(wps, walking=True)
    _mouse(tab, (200, 100), (240, 100))
    assert wps == [Waypoint(1000, 2000, 6)]  # the live route is untouched
    assert tab.view.x == 990  # panned
    tab.editor.map_save.assert_not_called()
    assert "Stop the bot" in tab.lbl_msg.configure.call_args.kwargs["text"]


def test_map_save_writes_the_route_file_like_the_save_button(tmp_path: Path) -> None:
    (tmp_path / "r.json").write_text(json.dumps({"name": "r", "waypoints": []}), "utf-8")
    wps = [Waypoint(1000, 2000, 7), Waypoint(1010, 2003, 7, "rope")]
    editor = SimpleNamespace(
        _name="r", _waypoints=wps, _buy=[], _routes_dir=tmp_path,
        _set_dirty=MagicMock(), lbl_msg=MagicMock(),
    )  # fmt: skip
    editor._save = lambda: CavebotTab._save(editor)  # type: ignore[arg-type]
    editor.lbl_msg.cget.return_value = "Saved r"
    assert CavebotTab.map_save(editor) == "Saved r"  # type: ignore[arg-type]
    assert RouteFileLoader.load(tmp_path / "r.json").waypoints == wps
    editor._set_dirty.assert_called_once_with(False)
