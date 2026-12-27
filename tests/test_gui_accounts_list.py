"""The Rotation tab's accounts rows: titles, stamina now, rewards, the playing one."""
# doc: docs/prs/accounts-list.md#accounts-list

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from moonlight.accounts.store import AccountInfo, Character, account_key
from moonlight.gui.accounts_list import account_rows, character_text
from moonlight.scripts import rotation

NOW = datetime(2026, 12, 27, 18, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def playing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rotation, "PLAYING_FILE", tmp_path / "playing.json")


def accounts(tmp_path: Path) -> Path:
    path = tmp_path / "accounts.txt"
    path.write_text("# mine\nfirst pw1\nsecond pw2\n", encoding="utf-8")
    return path


def test_an_unseen_account_never_shows_its_login(tmp_path: Path) -> None:
    rows = account_rows(accounts(tmp_path), {}, NOW)
    assert [r.title for r in rows] == [
        "Account 1 \u2014 not checked yet",
        "Account 2 \u2014 not checked yet",
    ]
    assert all("first" not in r.title + r.stamina + r.result for r in rows)
    assert rows[0].ticked and rows[0].playing and not rows[1].playing
    assert (rows[0].stamina, rows[0].reward, rows[0].result) == ("\u2014",) * 3


def test_a_seen_account_shows_its_first_character_stamina_and_reward(tmp_path: Path) -> None:
    info = AccountInfo(
        ticked=False,
        characters=(Character("Hunini", 61, "Antica"), Character("Alt", 8, "Antica")),
        stamina_minutes=2000,
        stamina_at=NOW - timedelta(hours=5, minutes=10),  # 5 h offline after the delay: +100
        last_reward=date(2026, 12, 20),
        reward_progress=20,
        last_result="ok",
    )
    rows = account_rows(accounts(tmp_path), {account_key("second"): info}, NOW)
    row = rows[1]
    assert row.title == "Hunini \u00b7 61 \u00b7 Antica" and not row.ticked
    assert row.stamina == "35:00"  # 2000 + 100 min
    assert row.reward == "20 Dec (20/30)" and row.result == "ok"
    assert len(row.characters) == 2


def test_the_playing_account_in_game_shows_the_last_read(tmp_path: Path) -> None:
    rotation.save_playing(1)
    info = AccountInfo(stamina_minutes=2000, stamina_at=NOW - timedelta(hours=2))
    infos = {account_key("second"): info}
    rows = account_rows(accounts(tmp_path), infos, NOW, in_game=True)
    assert rows[1].playing and rows[1].stamina == "33:20 in game"
    assert account_rows(accounts(tmp_path), infos, NOW)[1].stamina == "33:56"  # logged out


def test_a_bad_accounts_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="accounts file"):
        account_rows(tmp_path / "none.txt", {}, NOW)


def test_character_text_leaves_out_what_was_not_read() -> None:
    assert character_text(Character("Kakul", None, "")) == "Kakul"
