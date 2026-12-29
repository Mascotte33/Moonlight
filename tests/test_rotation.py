"""Offline tests for the stamina switch: the accounts file, the trigger, the restart."""

# doc: docs/prs/stamina-switch.md#stamina-switch

from __future__ import annotations

from pathlib import Path

import pytest

from moonlight.core.state import WorldState
from moonlight.gui.loop_factory import LoggedInput
from moonlight.hardware.input import FakeInput
from moonlight.perception.stamina import LOW_STAMINA_MINUTES
from moonlight.scripts.rotation import (
    LIST_TOP,
    Account,
    Rotation,
    RotationConfig,
    load_accounts,
    stamina_is_low,
)
from moonlight.scripts.scripts import ScriptRunner

EXE = Path("tibia/client_launcher.exe")
LOGIN_B = ["K esc", "K ctrl+a", "K d", "K shift+minus", "K e", "K minus", "K f", "K shift+2"]
LOGIN_B += ["K x", "K period", "K i", "K o", "K tab"]  # the email login d_e-f@x.io
LOGIN_B += ["K ctrl+a", "K shift+x", "K shift+y", "K enter"]  # the password XY
PICK_1 = ["K up"] * LIST_TOP + ["K enter"]


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Client:
    """A fake Tibia: the window shows once started, closes on alt+f4."""

    def __init__(self) -> None:
        self.window = True
        self.started: list[Path] = []
        self.focused = 0

    def start(self, exe: Path) -> None:
        self.started.append(exe)
        self.window = True

    def focus(self) -> bool:
        self.focused += 1
        return True


def accounts_file(tmp_path: Path, text: str = "Abc1 Pw9\n\n# note\nd_e-f@x.io XY\n") -> Path:
    path = tmp_path / "accounts.txt"
    path.write_text(text, encoding="utf-8")
    return path


def setup(
    tmp_path: Path, stamina: int | None, restart: bool = True
) -> tuple[ScriptRunner, Rotation, Clock, Client]:
    clock, client = Clock(), Client()
    r = ScriptRunner(tmp_path, clock=clock)
    config = RotationConfig(accounts_file=accounts_file(tmp_path), client_exe=EXE)
    r.rotation = Rotation(
        config,
        clock=clock,
        start_client=client.start,
        window_open=lambda: client.window,
        focus_client=client.focus,
        restart_client=restart,
        client_in_front=lambda: False,
    )
    rotation = r.rotation
    first = rotation.index  # the others are rested
    r.stamina = lambda: stamina if rotation.index == first else 2520
    return r, rotation, clock, client


def play(
    r: ScriptRunner,
    inp: object,
    clock: Clock,
    in_game: bool,
    seconds: float,
    client: Client | None = None,
) -> None:
    """Step the runner for *seconds* at 10 ticks/s, the game shown or not.

    The fake client closes when alt+f4 was sent (the keys go to the fake input).
    """
    snap = WorldState(screen_ok=in_game, hp_percent=100.0 if in_game else 0.0)
    for _ in range(int(seconds * 10)):
        r.step(snap, inp)  # type: ignore[arg-type]
        if client is not None and "K alt+f4" in getattr(inp, "sent_lines", []):
            client.window = bool(client.started)
        clock.now += 0.1


def test_load_accounts(tmp_path: Path) -> None:
    expected = (Account("Abc1", "Pw9"), Account("d_e-f@x.io", "XY"))
    assert load_accounts(accounts_file(tmp_path)) == expected


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a1 p1\nb2\n", "line 2"),  # a bad line
        ("a1 p1 extra\nb2 p2\n", "line 1"),
        ("a1 p1\nb2 pż2\n", "password must be letters, digits and symbols"),  # not on the keyboard
        ("aż1 p1\nb2 p2\n", "login must be letters, digits and symbols"),
        ("a1 p1\n# only one\n", "at least 2 account"),
    ],
)
def test_a_bad_accounts_file_is_refused_without_the_password(
    tmp_path: Path, text: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message) as error:
        load_accounts(accounts_file(tmp_path, text))
    assert "pż2" not in str(error.value)


def test_a_missing_accounts_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="accounts file"):
        load_accounts(tmp_path / "nope.txt")


def test_validate() -> None:
    RotationConfig(accounts_file=EXE).validate()
    with pytest.raises(ValueError):
        RotationConfig(accounts_file=EXE, logout_hotkey="").validate()


def test_the_trigger_is_stamina_under_39_30() -> None:
    assert stamina_is_low(LOW_STAMINA_MINUTES - 1)
    assert not stamina_is_low(LOW_STAMINA_MINUTES) and not stamina_is_low(None)


def test_refill_is_asked_once_per_account_when_the_last_read_is_low(tmp_path: Path) -> None:
    _, rot, _, _ = setup(tmp_path, 100)
    assert not rot.refill_due(None) and not rot.refill_due(LOW_STAMINA_MINUTES)
    assert rot.refill_due(100) and not rot.refill_due(100)  # asked once


@pytest.mark.parametrize("stamina", [None, LOW_STAMINA_MINUTES])
def test_rotate_does_nothing_when_stamina_is_not_low(tmp_path: Path, stamina: int | None) -> None:
    r, _, clock, client = setup(tmp_path, stamina)
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 1, client)
    assert inp.sent_lines == [] and r.running is None and not client.started


def test_low_stamina_restarts_tibia_and_logs_the_next_account_in(tmp_path: Path) -> None:
    r, rot, clock, client = setup(tmp_path, 100)
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5, client)
    assert inp.sent_lines == ["K ctrl+l"]
    play(r, inp, clock, False, 16, client)  # alt+f4, the window goes, started, the login typed
    assert client.started == [EXE] and client.focused == 1 and not rot.client_closed
    assert inp.sent_lines == ["K ctrl+l", "K alt+f4", *LOGIN_B, *PICK_1]
    play(r, inp, clock, True, 1, client)
    assert r.running is None and rot.index == 1 and not rot.failed
    assert r.from_start and not rot.switched  # the new character starts at point 0


def test_a_failed_login_is_skipped_and_all_failing_stops(tmp_path: Path) -> None:
    r, rot, clock, client = setup(tmp_path, 100)
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.2, client)
    play(r, inp, clock, False, 90, client)  # B, then A, never log in
    # Esc before each login (a character list left open) and after each failure.
    assert inp.sent_lines.count("K esc") == 4 and inp.sent_lines.count("K ctrl+l") == 1
    assert rot.failed and r.running is None and rot.index == 0


def three_accounts(
    tmp_path: Path, stamina: list[int | None]
) -> tuple[ScriptRunner, Rotation, Clock]:
    r, rot, clock, _ = setup(tmp_path, 100, restart=False)
    accounts_file(tmp_path, "a p\nb p\nc p\n")
    rot.reload_accounts()
    r.stamina = lambda: stamina[rot.index]
    return r, rot, clock


def test_a_character_low_on_stamina_after_its_login_gives_way_to_the_next(tmp_path: Path) -> None:
    r, rot, clock = three_accounts(tmp_path, [100, 2369, 2520])
    saved: list[tuple[int, int]] = []
    r.record_stamina = lambda minutes: saved.append((rot.index, minutes))
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5)
    play(r, inp, clock, False, 20)  # b logs in ...
    play(r, inp, clock, True, 0.5)  # ... is low, logged out ...
    assert rot.index == 1 and inp.sent_lines.count("K ctrl+l") == 2
    play(r, inp, clock, False, 20)
    play(r, inp, clock, True, 1)  # ... and c hunts
    assert rot.index == 2 and r.running is None and r.from_start and not rot.failed
    assert saved == [(0, 100), (1, 2369), (2, 2520)]


def test_every_account_low_stays_logged_out(tmp_path: Path) -> None:
    r, rot, clock = three_accounts(tmp_path, [100, 200, 300])
    inp = FakeInput()
    r.start("account_rotate")
    for _ in range(3):
        play(r, inp, clock, True, 0.5)
        play(r, inp, clock, False, 20)
    assert rot.failed and rot.all_low and r.running is None and not r.from_start
    assert inp.sent_lines.count("K ctrl+l") == 3  # a, b and c out, a not in again


def test_an_unread_stamina_after_the_login_plays_on(tmp_path: Path) -> None:
    r, rot, clock = three_accounts(tmp_path, [100, None, 2520])
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5)
    play(r, inp, clock, False, 20)
    play(r, inp, clock, True, 12)
    assert rot.index == 1 and r.running is None and r.from_start


def test_the_client_that_never_shows_stops_the_bot(tmp_path: Path) -> None:
    r, rot, clock, client = setup(tmp_path, 100)
    client.start = lambda exe: None  # type: ignore[method-assign]
    rot._start_client = lambda exe: None
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.2, client)
    play(r, inp, clock, False, 120, client)
    assert rot.failed and not rot.client_closed and r.running is None


def test_still_in_game_after_logout_keeps_the_account(tmp_path: Path) -> None:
    r, rot, clock, client = setup(tmp_path, 100)
    play(r, FakeInput(), clock, True, 0.1)
    r.start("account_rotate")
    play(r, FakeInput(), clock, True, 12)
    assert r.running is None and rot.index == 0 and not client.started
    assert not r.from_start


def test_the_login_and_password_never_reach_the_command_log(tmp_path: Path) -> None:
    r, _, clock, client = setup(tmp_path, 100)
    lines: list[str] = []
    r.start("account_rotate")
    play(r, LoggedInput(FakeInput(), lines.append), clock, True, 0.2)
    play(r, LoggedInput(FakeInput(), lines.append), clock, False, 25, client)
    assert "input: press d" not in lines and "input: press shift+x" not in lines
    assert lines.count("input: press (hidden)") == 12  # 10 login keys, 2 password keys


def test_rotate_switched_off_does_nothing_and_is_not_broken(tmp_path: Path) -> None:
    r, _, clock, client = setup(tmp_path, 100)  # low stamina
    r.rotation = None  # the Scripts tab switch is off
    inp = FakeInput()
    assert not r.start("account_rotate")
    play(r, inp, clock, True, 1, client)
    assert inp.sent_lines == [] and r.running is None and not client.started
    assert "account_rotate" not in r.failed


def test_the_queue_goes_on_after_a_restart_and_wraps_to_the_first(tmp_path: Path) -> None:
    from moonlight.scripts.rotation import load_playing

    r, rot, clock, client = setup(tmp_path, 100)
    assert rot.index == 0  # nothing saved: the first account
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5, client)
    play(r, inp, clock, False, 15, client)
    play(r, inp, clock, True, 1, client)
    assert rot.index == 1 and load_playing(2) == 1  # saved: the logged-out one is at the back
    _, again, _, _ = setup(tmp_path, 100)
    assert again.index == 1  # a restart goes on from it
    again._logged_in(0)  # the last account rotated: the first again
    assert load_playing(2) == 0


def test_on_linux_the_next_account_logs_in_on_the_login_screen(tmp_path: Path) -> None:
    # The logout leaves the client on its login screen or the character list
    # (Esc closes it); Alt+F4 never closed it.
    r, rot, clock, client = setup(tmp_path, 100, restart=False)
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5, client)
    play(r, inp, clock, False, 16, client)
    assert client.started == [] and client.focused == 1
    assert inp.sent_lines == ["K ctrl+l", *LOGIN_B, *PICK_1]
    play(r, inp, clock, True, 1, client)
    assert r.running is None and rot.index == 1 and not rot.failed
    assert r.from_start and not rot.switched  # the new character starts at point 0


def test_refocus_focuses_the_open_client_every_2_s(tmp_path: Path) -> None:
    _, rot, clock, client = setup(tmp_path, 100)
    client.window = True
    rot.refocus()
    rot.refocus()  # too soon
    clock.now += 2.0
    rot.refocus()
    assert client.focused == 2


def test_refocus_clicks_the_client_when_the_window_manager_ignores_it(tmp_path: Path) -> None:
    # 2026-11-28: Cinnamon ignored every focus request after a real logout.
    _, rot, clock, client = setup(tmp_path, 100)
    client.window = True
    clicks: list[int] = []
    for _ in range(6):
        rot.refocus(lambda: clicks.append(1))
        clock.now += 2.0
    assert client.focused == 4 and len(clicks) == 2  # 2 requests, then click / request
    clock.now += 30  # focused meanwhile: a new wait asks the window manager first
    rot.refocus(lambda: clicks.append(1))
    assert client.focused == 5 and len(clicks) == 2


def test_the_next_character_reads_its_own_stamina_before_the_depot(tmp_path: Path) -> None:
    # 2026-11-29: account 3 logged in and went to the depot on account 2's
    # low stamina read, to switch again at once.
    r, rot, _clock, _client = setup(tmp_path, 100)
    staminas = iter([100, 2400])
    r.stamina = lambda: next(staminas)
    r.log_stamina()
    assert r.refill_due()  # account 1: low
    rot._logged_in(1)
    assert not r.refill_due()  # account 2 read again: 2400 min is fine
    assert r.last_stamina_minutes == 2400


def test_a_server_save_running_long_retries_the_same_account(tmp_path: Path) -> None:
    from datetime import datetime

    r, rot, clock, client = setup(tmp_path, 100)
    rot._wall = lambda: datetime(2026, 12, 19, 10, 20)  # the save still runs
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.2, client)
    play(r, inp, clock, False, 240, client)  # every login refused
    assert not rot.failed and r.running is not None  # never gives up while it may be the save
    assert inp.sent_lines.count("K shift+a") == 0  # account A (Abc1) is never tried
    assert inp.sent_lines.count("K shift+x") >= 2  # B's password typed again


# doc: docs/prs/accounts-list.md#stamina-now
def test_the_stamina_is_saved_before_the_rotation_logs_out(tmp_path: Path) -> None:
    r, _, clock, client = setup(tmp_path, 100)
    saved: list[int] = []
    r.record_stamina = saved.append
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5, client)
    assert saved == [100] and inp.sent_lines == ["K ctrl+l"]


def test_the_five_minute_stamina_read_is_saved(tmp_path: Path) -> None:
    r, _, clock, _ = setup(tmp_path, 2400)
    saved: list[int] = []
    r.record_stamina = saved.append
    r.log_stamina()
    r.log_stamina()  # within 5 min: not read again
    clock.now += 301
    r.log_stamina()
    assert saved == [2400, 2400]
    r.stamina = lambda: None
    clock.now += 301
    r.log_stamina()  # unread: nothing saved
    assert saved == [2400, 2400]


# doc: docs/prs/accounts-list.md#waiting-list
def test_the_switch_waits_in_a_full_worlds_queue(tmp_path: Path) -> None:
    r, rot, clock, client = setup(tmp_path, 100)
    queued = {"on": True}
    rot.waiting_list = lambda: queued["on"]
    lists: list[str] = []
    rot.on_character_list = lists.append
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5, client)
    play(r, inp, clock, False, 16, client)  # logged out, the login typed, now queued
    play(r, inp, clock, False, 120, client)  # 2 min in the queue: far over LOGIN_WAIT
    assert r.running == "account_rotate" and not rot.failed
    assert inp.sent_lines.count("K esc") == 1  # no "failed" Esc, no other account tried
    queued["on"] = False
    play(r, inp, clock, True, 1, client)
    assert r.running is None and rot.index == 1 and not rot.failed
    assert lists == ["d_e-f@x.io"]


# doc: docs/prs/accounts-list.md#reorder
def test_a_reorder_while_hunting_is_taken_at_the_next_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moonlight.accounts.accounts_file import move_account
    from moonlight.scripts import rotation as rotation_module

    monkeypatch.setattr(rotation_module, "PLAYING_FILE", tmp_path / "playing.json")
    r, rot, clock, client = setup(tmp_path, 100)
    path = tmp_path / "accounts.txt"
    path.write_text("Abc1 Pw9\nd_e-f@x.io XY\nThird P3\n", encoding="utf-8")
    rot.reload_accounts()
    assert rot.index == 0
    move_account(path, 0, 2)  # the playing Abc1 goes last: d_e-f, Third, Abc1
    inp = FakeInput()
    r.start("account_rotate")
    play(r, inp, clock, True, 0.5, client)
    play(r, inp, clock, False, 16, client)
    play(r, inp, clock, True, 1, client)
    assert rot.index == 0 and rot.accounts[0].login == "d_e-f@x.io"  # after Abc1: the first
    assert "K shift+t" not in inp.sent_lines  # not Third
