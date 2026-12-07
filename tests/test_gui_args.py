"""The GUI's command line (no window opens)."""

import pytest

from moonlight.gui.app import parse_args


def test_route_names_the_route_to_open_on_the_map() -> None:
    name = "Venore Amazons 20-40"
    assert parse_args(["--route", name]).open_route_on_map == name


def test_no_route_opens_the_first_tab() -> None:
    assert parse_args([]).open_route_on_map is None


def test_control_flags_parse() -> None:
    args = parse_args(["--control", "--pc-silent-after", "5", "--hp-critical-below", "25"])
    assert (args.control, args.pc_silent_after, args.hp_critical_below) == (True, 5.0, 25.0)


def test_control_is_off_by_default() -> None:
    args = parse_args([])
    assert (args.control, args.pc_silent_after, args.hp_critical_below) == (False, None, None)


@pytest.mark.parametrize(
    "argv",
    [
        ["--pc-silent-after", "5"],
        ["--hp-critical-below", "25"],
        ["--control", "--pc-silent-after", "0"],
        ["--control", "--pc-silent-after", "nan"],
        ["--control", "--pc-silent-after", "soon"],
        ["--control", "--hp-critical-below", "0"],
        ["--control", "--hp-critical-below", "101"],
        ["--control", "--hp-critical-below", "inf"],
    ],
)
def test_bad_control_flags_are_refused(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        parse_args(argv)
