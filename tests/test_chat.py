"""Offline tests for the chat log: spells skipped, depot chat ignored, PMs kept."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.chat import panel
from moonlight.chat.log import HOLD_SECONDS, KEEP_DAYS, ChatLog
from moonlight.chat.panel import LOCAL, Message, PanelReader, Tabs, View
from moonlight.chat.spells import SpellFilter, load_spells
from moonlight.core.loop import DecisionModules
from moonlight.core.state import WorldState
from moonlight.core.wiring import _wire_chat
from moonlight.extras.extras import Extras, ExtrasConfig

FRAME = np.zeros((2, 2, 3), np.uint8)
PICTURES = Path(__file__).parent / "chat"
NEEDS_TESSERACT = pytest.mark.skipif(shutil.which("tesseract") is None, reason="no tesseract")


@pytest.fixture(scope="module")
def spells() -> SpellFilter:
    return SpellFilter(load_spells())


@pytest.mark.parametrize(
    "text",
    [
        "exura",
        "exura ico",
        "Exori Gran Con",
        "utani gran hur",
        "exani hur up",
        'exiva "Some Player',
        "exiva “Some Player”",
        'exura sio "Some Player"',
        'utevo res ina "rat',
        "exevo gran mas flam",
        "exori gran max flam",  # not in the list: a new spell of known words
    ],
)
def test_cast_spells_are_spells(spells: SpellFilter, text: str) -> None:
    assert spells.is_spell(text)


@pytest.mark.parametrize(
    "text",
    ["exuraico", "exvra ico", "exura ic0", "utani gram hur", "exevo gran nas flan", 'exlva "Bob'],
)
def test_misread_spells_are_spells(spells: SpellFilter, text: str) -> None:
    assert spells.is_spell(text)


@pytest.mark.parametrize(
    "text",
    [
        "can u leave this floor? :)",
        "exura?",
        "use exura ico when low",
        "exori gran con hits hard",
        "exiva him pls",
        "why do you exiva me",
        'he said "exura"',
        "extra",
        "exit",
        "hi",
        "con",
        "min 200 lvl",
        "san",
        "up",
        "20 minut",
        "ok",
        "?",
    ],
)
def test_sentences_are_kept(spells: SpellFilter, text: str) -> None:
    assert not spells.is_spell(text)


class Screen:
    """A chat panel the tests write on, and the log that reads it."""

    def __init__(self, directory: Path, *, private_tab: bool = False) -> None:
        self.time = datetime(2026, 12, 29, 12, 0, 30)
        self.seconds = 0.0
        self.directory = directory
        self.private_tab = private_tab
        self.messages: list[Message] = []
        self.open()

    def open(self) -> None:
        self.log = ChatLog(
            self,  # type: ignore[arg-type]
            directory=self.directory,
            now=lambda: self.time,
            clock=lambda: self.seconds,
            character=lambda: "Knight",
            background=False,
        )

    def read(self, _frame: np.ndarray) -> View:
        return View("Some Player" if self.private_tab else LOCAL, tuple(self.messages))

    def tabs(self, _frame: np.ndarray, _seen_at: float) -> None:
        return None

    def say(self, text: str, *, sender: str = "Some Player", own: bool = False) -> None:
        key = f"{len(self.messages)} {text}".encode()
        t = self.time
        self.messages.append(
            Message(t.hour, t.minute, sender, 50, text, self.private_tab, own, key)
        )

    def wait(self, seconds: float, *, in_town: bool = False) -> None:
        self.time += timedelta(seconds=seconds)
        self.seconds += seconds
        self.log.in_town = in_town
        self.log.look(FRAME)

    def saved(self) -> list[str]:
        files = sorted(self.directory.glob("*.jsonl"))
        return [json.loads(x)["text"] for f in files for x in f.read_text("utf-8").splitlines()]


def test_local_chat_on_the_hunt_is_saved_once_without_the_spells(tmp_path: Path) -> None:
    screen = Screen(tmp_path)
    screen.wait(60)
    screen.say("exura ico")
    screen.say("can u leave this floor? :)")
    screen.wait(1)
    screen.wait(1)
    assert screen.saved() == []  # held back in case this is a depot
    screen.wait(HOLD_SECONDS)
    screen.wait(60)
    assert screen.saved() == ["can u leave this floor? :)"]
    record = json.loads((tmp_path / "2026-12-29.jsonl").read_text("utf-8"))
    assert record == {
        "time": "2026-12-29T12:01",
        "character": "Knight",
        "tab": LOCAL,
        "private": False,
        "sender": "Some Player",
        "level": 50,
        "text": "can u leave this floor? :)",
    }
    assert (tmp_path / "2026-12-29.jsonl").stat().st_mode & 0o077 == 0


def test_depot_local_chat_is_ignored_also_when_it_is_still_shown_on_the_hunt(
    tmp_path: Path,
) -> None:
    screen = Screen(tmp_path)
    screen.wait(60)
    screen.say("buying stuff")
    screen.wait(1, in_town=True)
    screen.say("selling stuff")  # nobody looks before the bot is out
    screen.wait(1)
    screen.wait(90)
    screen.say("hello")
    screen.wait(1)
    screen.wait(HOLD_SECONDS)
    assert screen.saved() == ["hello"]


def test_local_chat_just_before_the_depot_is_noticed_is_ignored(tmp_path: Path) -> None:
    screen = Screen(tmp_path)
    screen.wait(60)
    screen.say("buying stuff")
    screen.wait(1)
    screen.wait(HOLD_SECONDS - 5, in_town=True)
    screen.wait(120)
    screen.wait(HOLD_SECONDS)
    assert screen.saved() == []


def test_private_messages_are_kept_in_the_depot(tmp_path: Path) -> None:
    screen = Screen(tmp_path, private_tab=True)
    screen.wait(60, in_town=True)
    screen.say("hey, you there?")
    screen.say("exura ico")
    screen.wait(1, in_town=True)
    assert screen.saved() == ["hey, you there?"]


def test_the_same_text_twice_is_two_messages(tmp_path: Path) -> None:
    screen = Screen(tmp_path, private_tab=True)
    screen.say("hi")
    screen.wait(1)
    screen.say("hi")
    screen.wait(1)
    assert screen.saved() == ["hi", "hi"]


def test_a_restart_does_not_save_a_private_message_again(tmp_path: Path) -> None:
    screen = Screen(tmp_path, private_tab=True)
    screen.say("hi")
    screen.wait(1)
    screen.open()
    screen.wait(1)
    assert screen.saved() == ["hi"]


def test_a_message_shown_for_days_is_saved_once(tmp_path: Path) -> None:
    screen = Screen(tmp_path, private_tab=True)
    screen.say("hi")
    for _ in range(4 * 24):
        screen.wait(3600)
    assert screen.saved() == ["hi"]


def test_a_message_from_before_midnight_goes_in_its_own_day(tmp_path: Path) -> None:
    screen = Screen(tmp_path, private_tab=True)
    screen.time = datetime(2026, 12, 29, 23, 59, 50)
    screen.say("hi")
    screen.wait(20)
    assert [f.stem for f in tmp_path.glob("*.jsonl")] == ["2026-12-29"]


def test_old_files_are_deleted(tmp_path: Path) -> None:
    today = datetime(2026, 12, 29)
    days = [(today - timedelta(days=n)).strftime("%Y-%m-%d") for n in (KEEP_DAYS, KEEP_DAYS + 1)]
    for day in days:
        (tmp_path / f"{day}.jsonl").write_text("cut line")
    (tmp_path / "notes.jsonl").write_text("mine")
    Screen(tmp_path).wait(1)
    assert sorted(f.stem for f in tmp_path.glob("*.jsonl")) == [days[0], "notes"]


def test_a_stop_saves_what_still_waits_but_not_in_town(tmp_path: Path) -> None:
    screen = Screen(tmp_path)
    screen.wait(60)
    screen.say("hello")
    screen.wait(1)
    screen.log.close()
    assert screen.saved() == ["hello"]


def test_a_failed_read_does_not_reach_the_bot(tmp_path: Path) -> None:
    class Broken:
        def read(self, _frame: np.ndarray) -> View:
            raise RuntimeError("no tesseract")

    ChatLog(Broken(), directory=tmp_path, background=False).look(FRAME)  # type: ignore[arg-type]


def picture(name: str) -> np.ndarray:
    image = cv2.imread(str(PICTURES / name))
    assert image is not None
    return np.asarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB))


@pytest.fixture
def reader() -> PanelReader:
    tab = cv2.imread("data/templates/linux/local_chat_tab.png", cv2.IMREAD_GRAYSCALE)
    assert tab is not None
    return PanelReader(np.asarray(tab))


@NEEDS_TESSERACT
def test_local_chat_is_read_off_a_client_picture(reader: PanelReader) -> None:
    view = reader.read(picture("local_chat.png"))
    assert view is not None and view.tab == LOCAL
    assert [(m.hour, m.minute, m.sender, m.level, m.text, m.private) for m in view.messages] == [
        *[(22, 56, "Dove", 12, "exura ico", False)] * 4,
        *[
            (
                23,
                0,
                "Dove",
                None,
                "If you need help with letters or parcels, just ask me. I can explain everything.",
                False,
            )
        ]
        * 2,
    ]


@NEEDS_TESSERACT
def test_the_npcs_tab_is_no_chat_and_private_colours_are_told(
    reader: PanelReader, monkeypatch: pytest.MonkeyPatch
) -> None:
    frame = picture("npc_talk.png")
    assert reader.read(frame) is None
    monkeypatch.setattr(panel, "SKIPPED", ())  # its lines have a private message's colours
    view = reader.read(frame)
    assert view is not None and view.tab == "NPCs"
    assert [(m.sender, m.private) for m in view.messages][:3] == [
        ("Digger", True),
        ("Digger", True),
        ("Digger", False),
    ]


def test_an_unchanged_line_is_read_by_tesseract_once() -> None:
    reads: list[int] = []

    def ocr(_ink: np.ndarray) -> str:
        reads.append(1)
        return "12:00 Some Player [50]: hi"

    tab = cv2.imread("data/templates/linux/local_chat_tab.png", cv2.IMREAD_GRAYSCALE)
    assert tab is not None
    reader = PanelReader(np.asarray(tab), ocr)
    frame = picture("local_chat.png")
    reader.read(frame)
    first = len(reads)
    reader.read(frame)
    assert first and len(reads) == first


def test_a_frame_without_the_chat_reads_nothing(reader: PanelReader) -> None:
    assert reader.read(np.zeros((200, 400, 3), np.uint8)) is None
    assert reader.read(FRAME) is None


@pytest.mark.parametrize("raw", ["12:00 ¥era: hi", "12:00 ¥Yera: hi", "12:00 ¥Vera: hi"])
def test_the_clients_barred_v_is_a_v(monkeypatch: pytest.MonkeyPatch, raw: str) -> None:
    monkeypatch.setattr("pytesseract.image_to_string", lambda *_a, **_k: raw)
    assert panel.ocr_line(np.zeros((14, 90), np.uint8)) == "12:00 Vera: hi"


def test_a_long_message_is_joined_from_its_lines() -> None:
    lines = iter(["Server Log", "and this is its end", "12:00 Some Player [50]: a long message"])
    tab = cv2.imread("data/templates/linux/local_chat_tab.png", cv2.IMREAD_GRAYSCALE)
    assert tab is not None
    frame = picture("local_chat.png")
    frame[26 : 118 - 2 * 14, 8:1305] = 70  # two lines left
    frame[108, 700:704] = 255  # the two are alike: make them two pictures
    view = PanelReader(np.asarray(tab), lambda _ink: next(lines)).read(frame)
    assert view is not None
    assert [m.text for m in view.messages] == ["a long message and this is its end"]


def test_the_extras_frames_feed_the_chat_log_and_the_switch_stops_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    looked: list[np.ndarray] = []

    class Log:
        closed = False

        def __init__(self, **_kw: object) -> None: ...

        def look(self, frame: np.ndarray) -> None:
            looked.append(frame)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("moonlight.chat.log.ChatLog", Log)
    extras = Extras(ExtrasConfig(), grab=lambda: FRAME, pictures={})
    first = DecisionModules(extras=extras)
    _wire_chat(first, None, on=True)
    extras.observe(WorldState())
    assert len(looked) == 1

    kept = DecisionModules(extras=extras)
    _wire_chat(kept, first, on=True)
    assert kept.chat is first.chat

    off = DecisionModules(extras=extras)
    _wire_chat(off, kept, on=False)
    assert off.chat is None and extras.on_frame is None
    assert isinstance(first.chat, Log) and first.chat.closed


def test_no_tab_picture_for_this_os_only_turns_the_chat_log_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(panel, "LOCAL_TAB", Path("nowhere.png"))
    modules = DecisionModules(extras=Extras(ExtrasConfig(), grab=lambda: FRAME, pictures={}))
    _wire_chat(modules, None, on=True)
    assert modules.chat is None


@NEEDS_TESSERACT
@pytest.mark.parametrize(
    ("name", "open_tab", "unread"),
    [
        ("local_chat.png", LOCAL, ["Server Log"]),
        ("npc_talk.png", "NPCs", [LOCAL, "Server Log"]),
    ],
)
def test_the_open_and_unread_tabs_are_read_off_a_client_picture(
    reader: PanelReader, name: str, open_tab: str, unread: list[str]
) -> None:
    tabs = reader.tabs(picture(name), 5.0)
    assert tabs is not None and tabs.open is not None and tabs.local is not None
    assert (tabs.open.name, [t.name for t in tabs.unread]) == (open_tab, unread)
    assert tabs.local.centre == (106, 11) and tabs.seen_at == 5.0 and not tabs.chat_on


def test_a_tab_counts_as_read_only_after_its_messages_are_saved(tmp_path: Path) -> None:
    screen = Screen(tmp_path, private_tab=True)
    saved: list[list[str]] = []

    def tabs(_frame: np.ndarray, seen_at: float) -> Tabs:
        saved.append(screen.saved())
        return Tabs(seen_at, None, (), None, False)

    screen.tabs = tabs  # type: ignore[method-assign,assignment]
    screen.say("hi")
    screen.wait(1)
    assert saved == [["hi"]]
    assert screen.log.tabs is not None and screen.log.tabs.open_has_private is True


#: The live client panels of 2026-12-29: the NPCs tab is open in all of them, while the
#: closed Local Chat (and Server Log) flash white in the first two.
LIVE = ("shop_end.png", "now.png", "shop_after.png", "before.png")


@NEEDS_TESSERACT
@pytest.mark.parametrize("name", LIVE)
def test_a_name_flashing_white_is_not_the_open_tab(reader: PanelReader, name: str) -> None:
    frame = picture(name)
    tabs = reader.tabs(frame, 0.0)
    assert tabs is not None and tabs.open is not None and tabs.open.name == "NPCs"
    assert [t.name for t in tabs.unread] == [LOCAL, "Server Log", "Loot"]
    assert reader.read(frame) is None


def flash(frame: np.ndarray, cell: int = 0) -> np.ndarray:
    """*frame* with the name of tab number *cell* white, as for a moment at a new message."""
    out = frame.copy()
    name = out[5:19, 20 + 96 * cell : 110 + 96 * cell]
    name[name.max(axis=2) > 100] = 247
    return out


@NEEDS_TESSERACT
def test_a_flash_while_a_private_tab_is_open(reader: PanelReader) -> None:
    frame = flash(flash(picture("private_tab.png")), 1)
    tabs, view = reader.tabs(frame, 0.0), reader.read(frame)
    assert tabs is not None and tabs.open is not None
    assert (tabs.open.name, tabs.open.centre) == ("Digger", (586, 11))
    assert [t.name for t in tabs.unread] == [LOCAL, "Server Log"]
    assert view is not None and view.tab == "Digger"
    assert [(m.private, m.own) for m in view.messages] == [(True, True), (True, False)]


@NEEDS_TESSERACT
def test_a_closed_private_tab_flashing_is_unread(reader: PanelReader) -> None:
    tabs = reader.tabs(flash(picture("private_tab.png"), 4), 0.0)
    assert tabs is not None and tabs.unread[-1].centre == (490, 11)


@NEEDS_TESSERACT
def test_an_open_local_chat_stays_open_while_another_tab_flashes(reader: PanelReader) -> None:
    tabs = reader.tabs(flash(picture("local_chat.png"), 1), 0.0)
    assert tabs is not None and tabs.open is not None and tabs.open.name == LOCAL


@NEEDS_TESSERACT
@pytest.mark.parametrize("border", [116, 71])
def test_no_open_tab_or_several_is_not_known(reader: PanelReader, border: int) -> None:
    frame = picture("local_chat.png")
    frame[19:21, 18:210] = border  # under the first two tabs: both closed, or both open
    tabs = reader.tabs(frame, 0.0)
    assert tabs is not None and tabs.open is None
    assert reader.read(frame) is None


def test_own_lines_are_saved_in_a_private_tab_only(tmp_path: Path) -> None:
    local = Screen(tmp_path / "local")
    local.wait(60)
    local.say("deposit all", own=True)  # the colour of an NPC talk
    local.say("hello all", sender="Knight")
    local.say("hello too", sender="Knlght")  # misread
    local.say("hi knight")
    local.wait(1)
    local.wait(HOLD_SECONDS)
    assert local.saved() == ["hi knight"]
    private = Screen(tmp_path / "private", private_tab=True)
    private.say("hi", sender="Knight", own=True)
    private.wait(1)
    assert private.saved() == ["hi"]


def test_a_smaller_window_is_searched_anew(reader: PanelReader) -> None:
    big = np.zeros((900, 1700, 3), np.uint8)
    big[700:842, 300:1630] = picture("local_chat.png")
    small = picture("local_chat.png")
    assert reader._corners(big) is not None
    corners = reader._corners(small)
    assert corners is not None and corners[0] == (32, 6)
