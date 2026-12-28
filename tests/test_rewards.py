"""The daily reward run and the calendar reader."""
# doc: docs/prs/daily-rewards.md#reward-run

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.accounts.rewards import RewardIO, run_rewards
from moonlight.accounts.store import account_key, load_infos, update_info
from moonlight.perception import reward_calendar
from moonlight.scripts import rotation

NOW = datetime(2026, 12, 27, 20, 0, tzinfo=UTC)
FIXTURE = Path(__file__).parent / "rewards" / "calendar.png"
needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="no tesseract")


# -- the calendar reader on a real screen ---------------------------------------


def calendar() -> np.ndarray:
    image = cv2.imread(str(FIXTURE))
    assert image is not None
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def test_the_calendar_and_its_one_open_reward_are_found() -> None:
    frame = calendar()
    assert reward_calendar.calendar_at(frame) == (394, 10)
    # Dec 27 is open; Dec 25 and 26 are claimed and Dec 28-30 locked: no Claim of theirs counts.
    assert reward_calendar.claim_buttons(frame) == [(848, 285)]
    assert reward_calendar.close_button(frame) == (885, 550)


def test_nothing_is_found_without_the_calendar() -> None:
    frame = calendar()
    frame[:40] = 60  # the title gone
    assert reward_calendar.calendar_at(frame) is None
    assert reward_calendar.claim_buttons(frame) == []
    assert reward_calendar.close_button(frame) is None


@needs_tesseract
def test_the_progress_is_read() -> None:
    assert reward_calendar.progress(calendar()) == 18


@needs_tesseract
@needs_tesseract
def test_the_light_ring_around_the_progress_is_not_read_as_a_digit() -> None:
    # 2026-12-28: "20" and "24" read as "203" and "243".
    frame = calendar()
    x, y = reward_calendar.calendar_at(frame) or (0, 0)
    cv2.circle(frame, (x + 275, y + 81), 17, (200, 200, 200), 1)
    assert reward_calendar.progress(frame) == 18


@needs_tesseract
def test_the_replace_question_s_yes_is_found() -> None:
    frame = np.full((600, 800, 3), 60, np.uint8)
    cv2.putText(frame, "Replace Active Bonus?", (260, 260), cv2.FONT_HERSHEY_PLAIN, 1, (200,) * 3)
    cv2.putText(frame, "Yes", (330, 330), cv2.FONT_HERSHEY_PLAIN, 1, (200,) * 3)
    cv2.putText(frame, "No", (430, 330), cv2.FONT_HERSHEY_PLAIN, 1, (200,) * 3)
    x, y = reward_calendar.yes_button(frame) or (0, 0)
    assert 330 <= x <= 365 and 315 <= y <= 335


# -- the run, against a fake client ----------------------------------------------


@dataclass
class Client:
    """A fake Tibia: per account, the open rewards and whether a bonus runs."""

    open_rewards: dict[int, int]
    bonus: set[int] = field(default_factory=set)
    bad_login: set[int] = field(default_factory=set)
    stop_after_claims: int | None = None
    running: bool = False
    in_game: bool = False
    account: int | None = None
    calendar: bool = False
    asking: bool = False
    clicks: list[str] = field(default_factory=list)
    logins: list[int] = field(default_factory=list)
    pressed: list[str] = field(default_factory=list)
    claims: int = 0

    def log_in(self, index: int) -> None:
        self.logins.append(index)
        self.running = True
        if index in self.bad_login:
            raise RuntimeError("login: the game did not show")
        self.in_game, self.account = True, index
        self.calendar = self.open_rewards.get(index, 0) >= 0

    def click(self, x: int, y: int) -> None:
        assert self.account is not None
        if (x, y) == (1, 1):  # a Claim
            self.clicks.append("claim")
            self.open_rewards[self.account] -= 1
            self.claims += 1
            if self.account in self.bonus:
                self.calendar, self.asking = False, True
        elif (x, y) == (2, 2):
            self.clicks.append("yes")
            self.asking, self.calendar = False, True
            self.bonus.discard(self.account)
        elif (x, y) == (3, 3):
            self.clicks.append("close")
            self.calendar = False

    def press(self, combo: str) -> None:
        self.pressed.append(combo)
        if combo == "ctrl+l":
            self.in_game = self.calendar = False
        elif combo == "alt+f4" and not self.in_game:
            self.running, self.account = False, None

    def stop(self) -> bool:
        return self.stop_after_claims is not None and self.claims >= self.stop_after_claims


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setattr(rotation, "PLAYING_FILE", tmp_path / "playing.json")
    accounts = tmp_path / "accounts.txt"
    accounts.write_text("# mine\na1 p1\na2 p2\na3 p3\n", encoding="utf-8")
    return accounts, tmp_path / "info.json"


def world(monkeypatch: pytest.MonkeyPatch, client: Client) -> RewardIO:
    """The calendar reader reads the fake client; time passes on each sleep."""
    clock = [0.0]

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    monkeypatch.setattr(
        reward_calendar, "calendar_at", lambda _f: (0, 0) if client.calendar else None
    )
    monkeypatch.setattr(
        reward_calendar,
        "claim_buttons",
        lambda _f: [(1, 1)] if client.calendar and client.open_rewards[client.account or 0] else [],
    )
    monkeypatch.setattr(
        reward_calendar, "close_button", lambda _f: (3, 3) if client.calendar else None
    )
    monkeypatch.setattr(reward_calendar, "progress", lambda _f: 20 if client.calendar else None)
    monkeypatch.setattr(reward_calendar, "yes_button", lambda _f: (2, 2) if client.asking else None)
    return RewardIO(
        log_in=client.log_in,
        grab=lambda: np.zeros((4, 4, 3), np.uint8),
        click=client.click,
        press=client.press,
        in_game=lambda: client.in_game,
        client_open=lambda: client.running,
        read_stamina=lambda: 2400,
        stop=client.stop,
        sleep=sleep,
        clock=lambda: clock[0],
        now=lambda: NOW,
        today=lambda: date(2026, 12, 27),
        log=lambda _m: None,
    )


def test_every_ticked_account_claims_closes_and_leaves(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    update_info("a2", info, ticked=False)
    client = Client(open_rewards={0: 2, 1: 1, 2: 1})
    result = run_rewards(world(monkeypatch, client), accounts, info, tmp_path / "fail")
    assert result.claimed == {1: 2, 3: 1} and not result.failed and not result.stopped
    assert client.open_rewards == {0: 0, 1: 1, 2: 0}  # the unticked a2 was never touched
    assert client.logins == [0, 2, 0]  # a1, a3, then a1 again to play
    assert result.playing == 0 and rotation.load_playing(3) == 0
    assert client.pressed.count("alt+f4") == 2  # Tibia closed after each account
    saved = load_infos(info)[account_key("a1")]
    assert saved.last_reward == date(2026, 12, 27) and saved.reward_progress == 20
    assert saved.stamina_minutes == 2400 and saved.last_result == "ok, 2 claimed"


def test_a_running_bonus_is_replaced(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 0, 2: 0}, bonus={0})
    result = run_rewards(world(monkeypatch, client), accounts, info, tmp_path / "fail")
    assert client.clicks[:3] == ["claim", "yes", "close"]
    assert result.claimed[1] == 1


def test_a_failed_login_is_unticked_with_a_screen_and_the_run_goes_on(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 1, 2: 1}, bad_login={0})
    result = run_rewards(world(monkeypatch, client), accounts, info, tmp_path / "fail")
    assert list(result.failed) == [1] and "could not log in" in result.failed[1]
    assert result.claimed == {2: 1, 3: 1}
    first = load_infos(info)[account_key("a1")]
    assert not first.ticked and first.last_result.startswith("failed: could not log in")
    assert [p.name for p in (tmp_path / "fail").iterdir()] == [
        f"{NOW.astimezone():%Y-%m-%d_%H%M%S}_account-1.png"
    ]  # local time
    assert not client.running or client.account == 1  # Tibia was closed after the failure
    assert result.playing == 1  # the first ticked account that worked


def test_no_calendar_is_a_failure(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: -1, 1: 0, 2: 0})  # -1: the calendar never opens
    result = run_rewards(world(monkeypatch, client), accounts, info, tmp_path / "fail")
    assert result.failed == {1: "the reward calendar did not open"}
    assert client.pressed[:2] == ["esc", "ctrl+l"]  # logged out before Tibia closed


def test_a_stop_logs_out_closes_tibia_and_skips_the_rest(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 3, 1: 1, 2: 1}, stop_after_claims=1)
    result = run_rewards(world(monkeypatch, client), accounts, info, tmp_path / "fail")
    assert result.stopped and result.playing is None and not result.failed
    assert client.logins == [0] and client.claims == 1
    assert not client.running and not client.in_game
    assert account_key("a1") not in load_infos(info)  # a stop is no failure: still ticked


def test_tibia_that_does_not_close_ends_the_run(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 1, 2: 1})
    io = world(monkeypatch, client)
    real_press = client.press

    def press(combo: str) -> None:
        if combo != "alt+f4":
            real_press(combo)

    io.press = press
    result = run_rewards(io, accounts, info, tmp_path / "fail")
    assert result.stopped and client.logins == [0]


def test_a_click_that_misses_fails_the_account(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 0, 2: 0})
    io = world(monkeypatch, client)

    def miss(_x: int, _y: int) -> None:
        raise RuntimeError("the cursor stopped at 10,10, not on 1,1")

    io.click = miss
    result = run_rewards(io, accounts, info, tmp_path / "fail")
    assert "cursor" in result.failed[1]


def test_a_reward_that_stays_open_is_not_clicked_forever(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 0, 2: 0})
    io = world(monkeypatch, client)
    io.click = lambda x, y: None  # nothing takes
    result = run_rewards(io, accounts, info, tmp_path / "fail")
    assert result.failed[1] == "a Claim click does not take"


def test_a_covered_client_is_brought_to_the_front(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 1, 2: 1})
    io = world(monkeypatch, client)
    calls: list[int] = []

    def front() -> bool:
        calls.append(1)
        return True

    io.front = front
    result = run_rewards(io, accounts, info, tmp_path / "fail")
    assert result.claimed == {1: 1, 2: 1, 3: 1} and calls


def test_alt_f4_never_goes_to_another_window(
    monkeypatch: pytest.MonkeyPatch, files: tuple[Path, Path], tmp_path: Path
) -> None:
    accounts, info = files
    client = Client(open_rewards={0: 1, 1: 1, 2: 1})
    io = world(monkeypatch, client)
    io.front = lambda: False
    result = run_rewards(io, accounts, info, tmp_path / "fail")
    assert "alt+f4" not in client.pressed and "ctrl+l" not in client.pressed
    assert client.clicks == [] and result.stopped
