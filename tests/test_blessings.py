"""The Blessings window: which blessings the character has."""

from __future__ import annotations

import importlib.util
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from moonlight.cavebot.route import Route, Waypoint
from moonlight.perception.blessings import BLESSINGS, TWIST, close_button, read_blessings
from moonlight.scripts import blessings
from moonlight.scripts.scripts import Bot, ScriptRunner
from tests.script_modules import attach

_WINDOW = Path(__file__).parent / "blessings_window.png"


def _window(missing: tuple[str, ...] = ()) -> np.ndarray:
    """The live window (2026-12-30, all eight), a 0 painted over the 1 of *missing*."""
    bgr = cv2.imread(str(_WINDOW))
    assert bgr is not None
    frame = np.full((900, 1000, 3), 40, np.uint8)
    frame[100 : 100 + bgr.shape[0], 200 : 200 + bgr.shape[1]] = bgr[:, :, ::-1]
    for name in missing:
        x, y = 200 + 29 + 71 * BLESSINGS.index(name), 225
        text = frame[y : y + 17, x : x + 58]
        zero = text[:, 30:38].copy()
        text[:, 13:21] = zero
    return frame


def test_reads_all_eight_and_the_missing_ones() -> None:
    assert read_blessings(_window()) == dict.fromkeys(BLESSINGS, True)
    lost = (TWIST, "Blood of the Mountain")
    got = read_blessings(_window(lost))
    assert got is not None and [n for n, has in got.items() if not has] == list(lost)


def test_no_window_or_a_covered_count_reads_nothing() -> None:
    assert read_blessings(np.zeros((900, 1000, 3), np.uint8)) is None
    frame = _window()
    frame[225:242, 300:358] = 40
    assert read_blessings(frame) is None
    assert close_button(_window()) == (776, 491)


@pytest.mark.parametrize(
    ("missing", "at", "goes_to"),
    [
        ([], (32369, 32241, 7), "Done"),
        ([TWIST], (32369, 32241, 7), "TwistOfFate"),
        ([TWIST], (32649, 31925, 11), None),  # not in Thais: the whole tour
        ([TWIST, "Fire of the Suns"], (32369, 32241, 7), None),
        (None, (32369, 32241, 7), None),
    ],
)
def test_the_tour_starts_where_the_missing_ones_are(
    missing: list[str] | None,
    at: tuple[int, int, int],
    goes_to: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def look(_bot: Bot) -> Generator[object, None, list[str] | None]:
        yield from ()
        return missing

    monkeypatch.setattr(blessings, "missing_blessings", look)
    path = Path(__file__).parent.parent / "scripts" / "blessings_check.py"
    spec = importlib.util.spec_from_file_location("blessings_check", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    labels = [Waypoint(0, 0, 0, "label", name) for name in ("TwistOfFate", "Done")]
    went: list[str] = []
    runner = ScriptRunner(tmp_path)
    monkeypatch.setattr(runner, "goto", went.append)
    monkeypatch.setattr(Bot, "position", at)
    attach(runner, cavebot=SimpleNamespace(route=Route(name="Tour", waypoints=labels)))
    for commands in module.run(Bot(runner)):
        for command in commands:
            command()
    assert went == ([] if goes_to is None else [goes_to])
