"""The Hunts window: every hunt with its depot city, exp/h and profit/h."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from moonlight.gui.hunt_picker import (
    BLANK,
    STATUS_WORDS,
    HuntRow,
    HuntStats,
    city_label,
    depot_city,
    filter_rows,
    filter_value,
    heading_text,
    hunt_key,
    hunt_rows,
    load_hunt_stats,
    per_hour,
    sort_rows,
)


def _route(folder: Path, name: str, depot: tuple[int, int, int] | None) -> None:
    wps: list[dict[str, object]] = [{"action": "label", "label": "Depot"}]
    if depot is not None:
        wps.append({"x": depot[0], "y": depot[1], "z": depot[2], "action": "finddepo"})
    (folder / f"{name}.json").write_text(json.dumps({"name": name, "waypoints": wps}), "utf-8")


def _profile(folder: Path, name: str, route: str, low: int, high: int, status: str) -> None:
    data = {
        "min_level": low,
        "max_level": high,
        "route_status": status,
        "modules": {"cavebot": {"route": route}},
    }
    (folder / f"{name}.json").write_text(json.dumps(data), "utf-8")


def _row(name: str, **kw: object) -> HuntRow:
    base = HuntRow(name, name, name, 0, 0, "", None, None, "", "unknown")
    return replace(base, **kw)  # type: ignore[arg-type]


def test_per_hour_reads_like_the_hunting_sites() -> None:
    assert per_hour(1_500_000) == "1.5kk"
    assert per_hour(1_750_000) == "1.75kk"
    assert per_hour(45_000) == "45k"
    assert per_hour(1_500) == "1.5k"
    assert per_hour(-200_000) == "-200k"
    assert per_hour(None) == "\u2014"


def test_hunt_key_drops_the_level_range() -> None:
    assert hunt_key("YalaharDragons 60-100") == "YalaharDragons"
    assert hunt_key("Newhaven") == "Newhaven"


def test_depot_city_is_the_first_finddepo_city() -> None:
    yalahar = {"x": 32788, "y": 31247, "z": 7, "action": "finddepo"}
    venore = {"x": 32922, "y": 32072, "z": 7, "action": "finddepo"}
    assert depot_city([{"action": "walk", "x": 1, "y": 1, "z": 7}, yalahar, venore]) == "Yalahar"
    assert depot_city([{"x": 31946, "y": 31902, "z": 7, "action": "finddepo"}]) == "Targuna"
    assert depot_city([{"x": 100, "y": 100, "z": 7, "action": "finddepo"}]) == ""
    assert depot_city([]) == ""
    assert city_label("PortHope") == "Port Hope"


def test_stats_file_skips_comments_and_blanks(tmp_path: Path) -> None:
    path = tmp_path / "stats.csv"
    path.write_text(
        "# a note\nhunt,exp_h,profit_h,account,source\nBog,450000,-40000,,Route\nCave,,,free,\n",
        "utf-8",
    )
    assert load_hunt_stats(path) == {
        "Bog": HuntStats(450000, -40000, "", "Route"),
        "Cave": HuntStats(None, None, "free", ""),
    }
    assert load_hunt_stats(tmp_path / "missing.csv") == {}


def test_the_committed_stats_file_reads() -> None:
    stats = load_hunt_stats()
    assert stats["YalaharDragons"].exp_h == 275_000
    assert all(s.account in ("", "free", "premium") for s in stats.values())


def test_rows_join_profile_route_city_and_stats(tmp_path: Path) -> None:
    routes, profiles = tmp_path / "routes", tmp_path / "profiles"
    routes.mkdir()
    profiles.mkdir()
    _route(routes, "BogRaiders 50-100", (32788, 31247, 7))  # Yalahar
    _route(routes, "Trolls 8-25", (32922, 32072, 7))  # Venore
    _route(routes, "Spare 10-20", None)
    _profile(profiles, "Bog Raiders", "BogRaiders 50-100", 50, 100, "works")
    _profile(profiles, "Trolls", "Trolls 8-25", 8, 25, "unknown")
    (profiles / "broken.json").write_text("{", "utf-8")
    stats = {"BogRaiders": HuntStats(450_000, 40_000, "", "Route")}
    rows = hunt_rows(profiles, routes, stats)
    assert rows == [
        HuntRow(
            "Bog Raiders", "Bog Raiders", "BogRaiders 50-100", 50, 100,
            "Yalahar", 450_000, 40_000, "free", "works",  # Yalahar is free
        ),
        HuntRow("Spare 10-20", "", "Spare 10-20", 10, 20, "", None, None, "", "unknown"),
        HuntRow("Trolls", "Trolls", "Trolls 8-25", 8, 25, "Venore", None, None, "free", "unknown"),
    ]  # fmt: skip


def test_filter_by_words_city_account_and_level() -> None:
    rows = [
        _row("Yalahar Elves", city="Yalahar", min_level=35, max_level=60, account="premium"),
        _row("Swamp Trolls", city="Venore", min_level=8, max_level=25, account="free"),
        _row("Port Crocs", city="PortHope", min_level=8, max_level=28, account="premium"),
    ]

    def names(found: list[HuntRow]) -> list[str]:
        return [r.name for r in found]

    assert names(filter_rows(rows, "elv")) == ["Yalahar Elves"]
    assert names(filter_rows(rows, "venore")) == ["Swamp Trolls"]  # the city counts
    assert names(filter_rows(rows, "port hope")) == ["Port Crocs"]
    assert names(filter_rows(rows, picks={"city": {"Port Hope"}})) == ["Port Crocs"]
    two = {"city": {"Port Hope", "Venore"}}
    assert names(filter_rows(rows, picks=two)) == ["Swamp Trolls", "Port Crocs"]
    assert names(filter_rows(rows, picks={"account": {"free"}})) == ["Swamp Trolls"]
    premium = names(filter_rows(rows, picks={"account": {"premium"}}))
    assert premium == ["Yalahar Elves", "Port Crocs"]
    assert names(filter_rows(rows, picks={"account": set()})) == []
    assert names(filter_rows(rows, level=40)) == ["Yalahar Elves"]
    assert names(filter_rows(rows, level=20)) == ["Swamp Trolls", "Port Crocs"]
    assert names(filter_rows(rows, "", None, {})) == names(rows)


def test_works_filter_and_blank_cells() -> None:
    rows = [_row("a", status="works"), _row("b", status="broken"), _row("c")]
    assert filter_value(rows[2], "city") == BLANK and filter_value(rows[2], "account") == BLANK
    kept = filter_rows(rows, picks={"status": {STATUS_WORDS["works"], STATUS_WORDS["unknown"]}})
    assert [r.name for r in kept] == ["a", "c"]


def test_heading_text_marks_sort_and_filter() -> None:
    assert heading_text("name", ("name", False)) == "Hunt \u25b2"
    assert heading_text("exp_h", ("name", False)) == "Exp/h"
    assert heading_text("status", ("name", False)) == "Works \u25be"
    assert heading_text("city", ("city", True)) == "Depot city \u25bc \u25be"


def test_yalahar_is_free_but_sunken_quaras_premium() -> None:
    from moonlight.gui.hunt_picker import FREE_CITIES, load_hunt_stats

    assert "Yalahar" in FREE_CITIES
    assert load_hunt_stats()["YalaharSunkenQuaras"].account == "premium"


def test_sort_puts_unknown_numbers_last_both_ways() -> None:
    rows = [_row("a", exp_h=100), _row("b"), _row("c", exp_h=300), _row("d", exp_h=-5)]
    assert [r.name for r in sort_rows(rows, "exp_h", True)] == ["c", "a", "d", "b"]
    assert [r.name for r in sort_rows(rows, "exp_h")] == ["d", "a", "c", "b"]
    lv = [_row("x", min_level=50), _row("y", min_level=8)]
    assert [r.name for r in sort_rows(lv, "levels")] == ["y", "x"]


@pytest.mark.skipif(not os.environ.get("DISPLAY"), reason="needs a display")
def test_window_filters_sorts_and_picks() -> None:
    import customtkinter as ctk

    from moonlight.gui import theme
    from moonlight.gui.hunt_picker import HuntPicker

    rows = [
        _row("Elves", city="Yalahar", exp_h=80_000, min_level=35, max_level=60),
        _row("Trolls", city="Venore", exp_h=24_000, account="free", min_level=8, max_level=25),
        _row("Dragons", city="Yalahar", exp_h=275_000, min_level=60, max_level=100),
    ]
    root = ctk.CTk()
    picked: list[HuntRow] = []
    try:
        win = HuntPicker(root, rows, picked.append, picked="Elves")
        root.update()
        assert [r.name for r in win._shown or []] == ["Dragons", "Elves", "Trolls"]
        win._quick_sort("Most exp")
        assert [r.name for r in win._shown or []] == ["Dragons", "Elves", "Trolls"]
        win._sort_by("exp_h")  # again: the other way
        assert [r.name for r in win._shown or []] == ["Trolls", "Elves", "Dragons"]
        win.filters["account"].set({"free"})
        assert [r.name for r in win._shown or []] == ["Trolls"]
        win.filters["account"].set(win.filters["account"].values)
        city = win.filters["city"]
        assert city is win._heads["city"]  # the Depot city heading itself
        city.invoke()  # a click on the heading drops the list down
        root.update()
        assert city.popup is not None
        city._boxes["Venore"].deselect()
        city._tick("Venore")
        assert [r.name for r in win._shown or []] == ["Elves", "Dragons"]
        assert city.cget("text_color") == theme.MANA  # it filters
        city._sort(True)  # Sort Z to A, from the same list
        assert city.popup is None and win._sort == ("city", True)
        win.clear()
        win.level.insert(0, "70")
        win.refresh()
        assert [r.name for r in win._shown or []] == ["Dragons"]
        win.search.insert(0, "nothing")
        win.refresh()
        assert win._shown == [] and win.empty.winfo_manager() == "pack"
        win.clear()
        win._pick_first()
        assert [r.name for r in picked] == ["Elves"]  # still Yalahar (Z to A) first
    finally:
        root.destroy()
