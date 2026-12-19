"""Map tab: drag a waypoint onto another sqm; it moves there and the route file is saved."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from moonlight.cavebot.map_tab import MapTab, UndoStack, move_waypoint_to
from moonlight.cavebot.route import RouteFileLoader, Waypoint
from moonlight.cavebot.route_map import MapView, leg_near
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


def test_a_sqm_on_or_next_to_a_route_line_is_that_leg() -> None:
    wps = [Waypoint(1000, 2000, 6), Waypoint(0, 0, 0, "label", "x"), Waypoint(1010, 2000, 6),
           Waypoint(1010, 2010, 5, "walk")]  # fmt: skip
    assert leg_near(wps, (1005, 2000, 6)) == (0, 2)  # on the line
    assert leg_near(wps, (1005, 2001, 6)) == (0, 2)  # one sqm off
    assert leg_near(wps, (1005, 2003, 6)) is None  # too far
    assert leg_near(wps, (1005, 2000, 5)) is None  # another floor
    # With a walk-map path the leg is where the path goes, not the straight line.
    bend = [(1000, 2001), (1005, 2005), (1010, 2000)]
    assert leg_near(wps, (1005, 2005, 6), lambda a, b: bend) == (0, 2)
    assert leg_near(wps, (1005, 2000, 6), lambda a, b: bend) is None


def test_add_between_puts_it_after_the_first_end_and_saves() -> None:
    wps = [Waypoint(1000, 2000, 6), Waypoint(1010, 2000, 6), Waypoint(1020, 2000, 6)]
    tab = _tab(wps)
    tab.editor.typed_label.return_value = ""
    MapTab._add(tab, "walk", (1015, 2000, 6), 2)  # type: ignore[arg-type]
    assert wps[2] == Waypoint(1015, 2000, 6) and len(wps) == 4
    tab.editor.map_edited.assert_called_once_with(2)
    tab.editor.map_save.assert_called_once()
    MapTab._undo_edit(tab)  # type: ignore[arg-type]
    assert len(wps) == 3 and Waypoint(1015, 2000, 6) not in wps


def test_no_add_while_the_cavebot_walks() -> None:
    wps = [Waypoint(1000, 2000, 6), Waypoint(1010, 2000, 6)]
    tab = _tab(wps, walking=True)
    MapTab._add(tab, "walk", (1005, 2000, 6), 1)  # type: ignore[arg-type]
    assert len(wps) == 2
    tab.editor.map_save.assert_not_called()
