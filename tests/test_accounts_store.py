"""Account records, the stamina clock and reordering the accounts file."""

from __future__ import annotations

import json
import stat
import threading
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from moonlight.accounts import accounts_file
from moonlight.accounts.stamina_clock import (
    FULL_MINUTES,
    GREEN_MINUTES,
    format_stamina,
    stamina_now,
)
from moonlight.accounts.store import (
    AccountInfo,
    Character,
    account_key,
    load_infos,
    update_info,
)
from moonlight.scripts import rotation

T0 = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


# -- stamina clock -----------------------------------------------------------


@pytest.mark.parametrize(
    ("minutes", "offline", "expected"),
    [
        (2000, timedelta(minutes=5), 2000),  # under the 10 min delay
        (2000, timedelta(minutes=10), 2000),
        (2000, timedelta(minutes=13), 2001),  # 3 min after the delay: +1
        (2000, timedelta(minutes=10 + 300), 2100),  # 5 h: +100
        (GREEN_MINUTES - 1, timedelta(minutes=10 + 3 + 6), GREEN_MINUTES + 1),
        (GREEN_MINUTES, timedelta(hours=18, minutes=10), FULL_MINUTES),  # 39 -> 42 h
        (GREEN_MINUTES, timedelta(hours=18, minutes=9), FULL_MINUTES - 1),
        (0, timedelta(days=30), FULL_MINUTES),
        (2000, -timedelta(hours=1), 2000),  # a read "in the future"
    ],
)
def test_stamina_now_regenerates_offline(minutes: int, offline: timedelta, expected: int) -> None:
    assert stamina_now(minutes, T0, T0 + offline) == expected


def test_stamina_formats_like_the_client() -> None:
    assert format_stamina(2370) == "39:30"
    assert format_stamina(65) == "01:05"


# -- store ---------------------------------------------------------------------


def test_records_are_keyed_by_a_hash_never_the_login(tmp_path: Path) -> None:
    path = tmp_path / "info.json"
    update_info("secretlogin", path, stamina_minutes=2300, stamina_at=T0)
    text = path.read_text(encoding="utf-8")
    assert "secretlogin" not in text
    assert account_key("secretlogin") in json.loads(text)["accounts"]
    assert account_key("a") != account_key("b")


def test_a_record_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "info.json"
    info = update_info(
        "acc",
        path,
        ticked=False,
        characters=(Character("Hunini", 59, "Antica"), Character("Alt", None, "")),
        stamina_minutes=2400,
        stamina_at=T0,
        last_reward=date(2026, 12, 20),
        reward_progress=20,
        last_result="ok",
    )
    assert load_infos(path)[account_key("acc")] == info
    assert update_info("acc", path, last_result="failed").characters == info.characters


def test_a_missing_or_broken_file_is_empty_and_defaults_ticked(tmp_path: Path) -> None:
    assert load_infos(tmp_path / "none.json") == {}
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_infos(bad) == {}
    odd = tmp_path / "odd.json"
    key = account_key("x")
    odd.write_text(json.dumps({"accounts": {key: {"stamina_minutes": "lots"}}}), "utf-8")
    assert load_infos(odd)[key] == AccountInfo()
    assert AccountInfo().ticked


def test_writes_from_two_threads_keep_both(tmp_path: Path) -> None:
    path = tmp_path / "info.json"

    def write(login: str) -> None:
        for minutes in range(30):
            update_info(login, path, stamina_minutes=minutes)

    threads = [threading.Thread(target=write, args=(f"acc{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    infos = load_infos(path)
    assert all(infos[account_key(f"acc{i}")].stamina_minutes == 29 for i in range(4))


# -- reorder ---------------------------------------------------------------------


@pytest.fixture
def playing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "playing.json"
    monkeypatch.setattr(rotation, "PLAYING_FILE", path)
    return path


def accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.txt"
    path.write_text("# mine\na pa\n\nb pb\n# alt\nc pc\n", encoding="utf-8")
    path.chmod(0o600)
    return path


def test_reorder_moves_account_lines_and_keeps_comments(tmp_path: Path, playing_file: Path) -> None:
    path = accounts(tmp_path)
    accounts_file.reorder_accounts(path, [2, 0, 1])
    assert path.read_text(encoding="utf-8") == "# mine\nc pc\n\na pa\n# alt\nb pb\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600  # it holds passwords


def test_the_playing_account_moves_with_its_line(tmp_path: Path, playing_file: Path) -> None:
    path = accounts(tmp_path)
    rotation.save_playing(1)  # b plays
    accounts_file.move_account(path, 1, 0)
    assert path.read_text(encoding="utf-8").splitlines()[1] == "b pb"
    assert rotation.load_playing(3) == 0  # still b


def test_move_clamps_and_a_no_move_writes_nothing(tmp_path: Path, playing_file: Path) -> None:
    path = accounts(tmp_path)
    before = path.stat().st_mtime_ns
    assert accounts_file.move_account(path, 0, -5) == [0, 1, 2]
    assert path.stat().st_mtime_ns == before
    assert accounts_file.move_account(path, 0, 99) == [1, 2, 0]
    with pytest.raises(ValueError, match="no account 4"):
        accounts_file.move_account(path, 3, 0)


def test_reorder_refuses_a_bad_order(tmp_path: Path, playing_file: Path) -> None:
    path = accounts(tmp_path)
    with pytest.raises(ValueError, match="not a reordering"):
        accounts_file.reorder_accounts(path, [0, 0, 1])
    assert "a pa" in path.read_text(encoding="utf-8")


def test_with_no_playing_saved_the_first_keeps_playing(tmp_path: Path, playing_file: Path) -> None:
    path = accounts(tmp_path)
    accounts_file.move_account(path, 0, 2)  # a plays (the default), now last
    assert rotation.load_playing(3) == 2
