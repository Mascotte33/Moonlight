"""Saving the playing account's stamina and characters."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from moonlight.accounts.recorder import (
    accounts_path,
    playing_login,
    record_characters,
    stamina_recorder,
)
from moonlight.accounts.store import Character, account_key, load_infos
from moonlight.core.config import BotConfig
from moonlight.scripts import rotation
from moonlight.scripts.rotation import RotationConfig

T0 = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def playing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "playing.json"
    monkeypatch.setattr(rotation, "PLAYING_FILE", path)
    return path


def accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.txt"
    path.write_text("# me\nfirst pw1\nsecond pw2\n", encoding="utf-8")
    return path


def test_the_playing_login_is_the_rotations(tmp_path: Path) -> None:
    path = accounts(tmp_path)
    assert playing_login(path) == "first"  # none saved: the first
    rotation.save_playing(1)
    assert playing_login(path) == "second"
    assert playing_login(None) is None and playing_login(tmp_path / "none.txt") is None


def test_a_stamina_read_is_saved_for_the_playing_account(tmp_path: Path) -> None:
    info = tmp_path / "info.json"
    rotation.save_playing(1)
    record = stamina_recorder(lambda: accounts(tmp_path), info_file=info, now=lambda: T0)
    record(2300)
    saved = load_infos(info)[account_key("second")]
    assert (saved.stamina_minutes, saved.stamina_at) == (2300, T0)


def test_nothing_is_saved_without_an_accounts_file(tmp_path: Path) -> None:
    info = tmp_path / "info.json"
    stamina_recorder(lambda: None, info_file=info)(2300)
    assert not info.exists()


def test_characters_are_saved_and_an_empty_read_keeps_them(tmp_path: Path) -> None:
    info = tmp_path / "info.json"
    chars = (Character("Hunini", 59, "Antica"),)
    record_characters("first", chars, info_file=info, now=T0)
    record_characters("first", (), info_file=info)
    saved = load_infos(info)[account_key("first")]
    assert saved.characters == chars and saved.seen_at == T0


def test_the_accounts_file_is_found_with_the_rotation_on_or_off(tmp_path: Path) -> None:
    path = accounts(tmp_path)
    on = BotConfig(rotation=RotationConfig(accounts_file=path))
    assert accounts_path(on) == path
    off = BotConfig(off={"rotation": RotationConfig(accounts_file=path)})
    assert accounts_path(off) == path
    assert accounts_path(BotConfig()) is None
