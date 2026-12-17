"""Map tab: a tool writes a sqm into logs/map_goto.txt and the map centres on it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from moonlight.cavebot import map_tab
from moonlight.cavebot.route_map import MapView


def _tab() -> SimpleNamespace:
    return SimpleNamespace(
        _asked=None,
        _goto_mtime=0.0,
        _centred=False,
        chk_follow=MagicMock(),
        lbl_msg=MagicMock(),
        canvas=MagicMock(),
        _ring=1,
        view=MapView(32369, 32220, 7, scale=4, width=400, height=400),
    )


def test_the_map_centres_and_rings_the_asked_sqm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    goto = tmp_path / "map_goto.txt"
    goto.write_text("32837 31362 7 Picture 3: Harlow", encoding="utf-8")
    monkeypatch.setattr(map_tab, "GOTO_FILE", goto)
    tab = _tab()
    map_tab.MapTab._check_goto(tab)  # type: ignore[arg-type]
    assert (tab.view.x, tab.view.y, tab.view.z) == (32837, 31362, 7)
    assert tab._asked == (32837, 31362, 7)
    tab.chk_follow.deselect.assert_called_once()
    assert "Picture 3: Harlow" in tab.lbl_msg.configure.call_args.kwargs["text"]
    map_tab.MapTab._place_ring(tab)  # type: ignore[arg-type]
    x0, y0, x1, y1 = tab.canvas.coords.call_args.args[1:]
    assert x0 < 200 < x1 and y0 < 200 < y1  # round the middle of the 400 px map


def test_an_unchanged_or_bad_file_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    goto = tmp_path / "map_goto.txt"
    goto.write_text("not a sqm", encoding="utf-8")
    monkeypatch.setattr(map_tab, "GOTO_FILE", goto)
    tab = _tab()
    map_tab.MapTab._check_goto(tab)  # type: ignore[arg-type]
    assert tab._asked is None and (tab.view.x, tab.view.y) == (32369, 32220)
    monkeypatch.setattr(map_tab, "GOTO_FILE", tmp_path / "missing.txt")
    map_tab.MapTab._check_goto(tab)  # type: ignore[arg-type]
    assert tab._asked is None
