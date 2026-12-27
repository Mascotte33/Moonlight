"""The character list and the waiting-list queue, read from real client crops (2026-12-27)."""
# doc: docs/prs/accounts-list.md#character-list

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.accounts.recorder import login_watchers
from moonlight.accounts.store import Character, account_key, load_infos
from moonlight.perception.login_screens import in_waiting_list, read_character_list
from moonlight.scripts import rotation
from moonlight.scripts.rotation import RotationConfig, login_on_start

FRAMES = Path(__file__).parent / "login"
HUNINI = Character("Hunini", 61, "Antica")
needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="no Tesseract")


def frame(name: str) -> np.ndarray:
    image = cv2.imread(str(FRAMES / f"{name}.png"))
    assert image is not None
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


@needs_tesseract
def test_the_character_list_gives_name_level_and_world() -> None:
    assert read_character_list(frame("character_list")) == (HUNINI,)


@needs_tesseract
def test_every_character_line_is_read() -> None:
    assert read_character_list(frame("character_list_two")) == (HUNINI, HUNINI)


def test_no_list_on_screen_reads_nothing() -> None:
    assert read_character_list(frame("waiting_list")) == ()
    assert read_character_list(np.zeros((40, 40, 3), np.uint8)) == ()


def test_the_waiting_list_box_is_seen() -> None:
    assert in_waiting_list(frame("waiting_list"))
    assert not in_waiting_list(frame("character_list"))


@needs_tesseract
def test_the_watchers_save_the_list_and_survive_a_failed_grab(tmp_path: Path) -> None:
    info = tmp_path / "info.json"
    shown = [frame("character_list")]

    def grab() -> np.ndarray:
        if not shown:
            raise RuntimeError("no window")
        return shown[0]

    waiting, characters = login_watchers(grab, info_file=info)
    characters("acc")
    assert load_infos(info)[account_key("acc")].characters == (HUNINI,)
    assert not waiting()
    shown.clear()
    assert not waiting()
    characters("acc")  # nothing read: the saved list stays
    assert load_infos(info)[account_key("acc")].characters == (HUNINI,)


# -- the queue is no failure ------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture(autouse=True)
def playing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rotation, "PLAYING_FILE", tmp_path / "playing.json")


def run_login(
    tmp_path: Path,
    in_game_at: float,
    queue_until: float,
    front: Callable[[float], bool] = lambda _t: True,
    pressed: list[str] | None = None,
) -> tuple[Clock, list[str], list[str]]:
    path = tmp_path / "accounts.txt"
    path.write_text("first pw1\n", encoding="utf-8")
    clock = Clock()
    logs: list[str] = []
    lists: list[str] = []
    login_on_start(
        RotationConfig(accounts_file=path),
        window_open=lambda: True,
        start_client=lambda exe: None,
        focus_client=lambda: True,
        in_game=lambda: clock.now >= in_game_at,
        press=(pressed if pressed is not None else []).append,
        quiet=lambda on: None,
        log_info=logs.append,
        sleep=clock.sleep,
        clock=clock,
        wall=lambda: datetime(2026, 12, 27, 12, tzinfo=UTC),
        waiting_list=lambda: clock.now < queue_until and front(clock.now),
        on_character_list=lists.append,
        front=lambda: front(clock.now),
    )
    return clock, logs, lists


def test_a_login_in_the_queue_waits_until_it_gets_in(tmp_path: Path) -> None:
    # The queue takes 10 min, far over LOGIN_WAIT (30 s): no failure.
    clock, logs, lists = run_login(tmp_path, in_game_at=600, queue_until=599)
    assert "login: the world is full, waiting in its queue" in logs
    assert logs[-1] == "login: in game" and clock.now >= 600
    assert lists == ["first"]  # the character list was read on the way


def test_without_a_queue_a_login_still_fails_after_its_wait(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="did not show"):
        run_login(tmp_path, in_game_at=10_000, queue_until=0)


def test_a_window_over_the_queue_does_not_fail_the_login(tmp_path: Path) -> None:
    # Another window covers the client from 100 s to 400 s, hiding the queue
    # box (2026-12-27: the run gave up on a covered queue).
    def front(now: float) -> bool:
        return not 100 <= now < 400

    clock, logs, _ = run_login(tmp_path, in_game_at=600, queue_until=599, front=front)
    assert logs[-1] == "login: in game" and clock.now >= 600


def test_no_key_is_typed_while_another_window_is_in_front(tmp_path: Path) -> None:
    pressed: list[str] = []
    with pytest.raises(RuntimeError, match="not in front"):
        run_login(tmp_path, in_game_at=600, queue_until=0, front=lambda _t: False, pressed=pressed)
    assert pressed == []  # the password never went to the other window
