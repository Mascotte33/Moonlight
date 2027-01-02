"""The ``boat`` waypoint: find the captain by name, walk next to him, talk, land.

# doc: docs/prs/boat.md#boat-waypoint
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

import cv2
import numpy as np
import pytest

import moonlight.cavebot.boat as boat
import moonlight.cavebot.cavebot as cb
from moonlight.cavebot import travel
from moonlight.cavebot.npc_places import npc_places
from moonlight.cavebot.recorder import waypoint_json
from moonlight.cavebot.route import RouteError, RouteFileLoader, Waypoint
from moonlight.cavebot.route_map import legs
from moonlight.cavebot.travel import TravelNpc
from moonlight.core.state import Position
from moonlight.perception.creatures import PLAYER_SLOT
from moonlight.perception.npc_names import find_named, name_likeness, name_lines
from tests.test_cavebot import Sim, SteppedClicker, run_until, walk

BLUEBEAR = TravelNpc("ship", "Thais", "Captain Bluebear", 100, 100, 7)
FEARLESS = TravelNpc("ship", "Venore", "Captain Fearless", 500, 500, 7)
NPCS = (BLUEBEAR, FEARLESS)


def _boat_sim(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    start: Position,
    first: Waypoint | None = None,
) -> tuple[Sim, dict[str, tuple[int, int, int] | None], SteppedClicker]:
    """A sim whose name reader sees the captain on sqm ``seen["captain"]`` (None: not on screen)."""
    clicker = SteppedClicker()
    monkeypatch.setattr(cb, "find_chat", lambda frame: (len(
        [c for c in clicker.clicks if c[0] == (500, 600)]) % 2 == 0, (500, 600)))  # fmt: skip
    monkeypatch.setattr(cb, "captain_at", lambda x, y, z: travel.captain_at(x, y, z, NPCS))
    monkeypatch.setattr(boat, "landed", lambda d, x, y, z: travel.landed(d, x, y, z, NPCS))
    monkeypatch.setattr(boat, "BOAT_SHOTS_DIR", tmp_path / "boat")
    frame = np.zeros((10, 10, 3), np.uint8)
    first = first or Waypoint(100, 100, 7, "boat", "venore")
    sim = Sim([first, walk(510, 500)], start,
              frames=lambda: frame, clicker=clicker)  # fmt: skip
    seen: dict[str, tuple[int, int, int] | None] = {"captain": None}

    def read(frame: np.ndarray, grid: object, name: str) -> Future[object]:
        assert name == "Captain Bluebear"
        done: Future[object] = Future()
        tile, pos = seen["captain"], sim.pos
        found = None
        if tile is not None and pos is not None:
            found = ((tile[0] - pos.x + 7, tile[1] - pos.y + 5), "CaptainBluebear", 0.97)
        done.set_result(found)
        return done

    monkeypatch.setattr(boat, "read_names_later", read)
    sim.bot.start()
    return sim, seen, clicker


def test_boat_walks_next_to_the_captain_talks_and_lands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sim, seen, clicker = _boat_sim(monkeypatch, tmp_path, Position(95, 100, 7))
    seen["captain"] = (98, 101, 7)  # wandered off his home sqm
    run_until(sim, 1.0)
    assert sim.bot.boat is not None and sim.bot.boat.captain_tile == (98, 101, 7)
    assert clicker.clicks  # walking next to him
    sim.pos = Position(97, 100, 7)
    run_until(sim, 12)
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    assert keys[-15:] == [
        "shift+F11",
        "h",
        "i",
        "enter",
        *"venore",
        "enter",
        "y",
        "e",
        "s",
        "enter",
    ]
    assert sim.route.current == 0 and sim.bot.alarm is None  # sailing
    sim.pos = Position(503, 498, 7)  # landed next to Captain Fearless
    sim.step()
    assert sim.route.current == 1 and sim.bot.alarm is None
    assert sim.fake.sent_lines[-1] == "K esc"  # closes a welcome window


def test_a_captain_who_asks_twice_gets_two_answers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Targuna 2026-12-29: a sail pass? yes. Then 5000 gold instead? The trip stopped there.
    assert "Captain Indigo" in boat._ASKS_TWICE
    monkeypatch.setattr(boat, "_ASKS_TWICE", {"Captain Bluebear"})
    sim, seen, _ = _boat_sim(monkeypatch, tmp_path, Position(97, 100, 7))
    seen["captain"] = (98, 101, 7)
    run_until(sim, 13)
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    assert keys[-8:] == ["y", "e", "s", "enter"] * 2


def test_boat_follows_the_captain_when_he_wanders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sim, seen, _ = _boat_sim(monkeypatch, tmp_path, Position(95, 100, 7))
    seen["captain"] = (98, 101, 7)
    run_until(sim, 1.0)
    seen["captain"] = (101, 103, 7)
    run_until(sim, 2.0)
    assert sim.bot.boat is not None and sim.bot.boat.captain_tile == (101, 103, 7)
    assert not [line for line in sim.fake.sent_lines if line == "K h"]  # not next to him yet


def test_boat_alarms_when_the_captain_is_not_on_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sim, _, _ = _boat_sim(monkeypatch, tmp_path, Position(99, 100, 7))
    run_until(sim, 29.5)
    assert sim.bot.is_active() and sim.bot.alarm is None
    run_until(sim, 31)
    assert sim.bot.alarm == "boat" and not sim.bot.is_active()
    assert list((tmp_path / "boat").glob("boat_*.png"))  # what the bot saw


def test_boat_walks_on_to_the_captains_sqm_before_it_gives_up(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Thais 2026-11-26: his sqm at the view's edge, he out of the view: no alarm there.
    sim, _, clicker = _boat_sim(monkeypatch, tmp_path, Position(94, 100, 7))
    run_until(sim, 20)
    assert sim.bot.alarm is None and clicker.clicks  # still walking to his sqm
    sim.pos = Position(98, 100, 7)  # 2 sqm off it: looks from here
    run_until(sim, 49)
    assert sim.bot.alarm is None
    run_until(sim, 51)
    assert sim.bot.alarm == "boat"


def test_boat_alarms_when_the_trip_does_not_land(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sim, seen, _ = _boat_sim(monkeypatch, tmp_path, Position(99, 100, 7))
    seen["captain"] = (100, 100, 7)  # next to the player already
    run_until(sim, 12)
    assert sim.bot.is_active() and sim.bot.boat is not None
    assert sim.bot.boat.sailing  # talked
    run_until(sim, 30)
    assert sim.bot.alarm == "boat" and not sim.bot.is_active()


def test_boat_without_a_travel_npc_on_its_sqm_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cb, "captain_at", lambda x, y, z: None)
    frame = np.zeros((10, 10, 3), np.uint8)
    sim = Sim([Waypoint(100, 100, 7, "boat", "venore")], Position(99, 100, 7), frames=lambda: frame)
    sim.bot.start()
    sim.step()
    assert sim.bot.alarm == "boat"


def test_boat_far_from_the_harbour_walks_there_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sim, _, clicker = _boat_sim(monkeypatch, tmp_path, Position(60, 100, 7))
    run_until(sim, 30)
    assert sim.bot.alarm is None and clicker.clicks  # out of view: no search, no timeout
    assert sim.bot.boat is not None and not sim.bot.boat.searching


# -- route file, legs, travel data -------------------------------------------


def test_boat_route_keeps_its_destination_and_rejects_a_bad_one() -> None:
    raw = {
        "name": "r",
        "waypoints": [{"x": 1, "y": 2, "z": 7, "action": "boat", "label": "venore"}],
    }
    wp = RouteFileLoader.parse(raw).waypoints[0]
    assert wp == Waypoint(1, 2, 7, "boat", "venore")
    assert waypoint_json(wp) == raw["waypoints"][0]
    for label in ("", "venore!", "1"):
        bad = {
            "name": "r",
            "waypoints": [{"x": 1, "y": 2, "z": 7, "action": "boat", "label": label}],
        }
        with pytest.raises(RouteError):
            RouteFileLoader.parse(bad)


def test_no_leg_across_a_goto_or_after_a_boat() -> None:
    wps = [
        Waypoint(100, 100, 7),
        Waypoint(0, 0, 0, "goto", "Depot"),
        Waypoint(300, 300, 7),
        Waypoint(310, 300, 6, "boat", "venore"),
        Waypoint(900, 900, 6),
        Waypoint(905, 900, 6),
    ]
    assert legs(wps) == [(2, 3), (4, 5), (5, 0)]
    assert legs([*wps, Waypoint(0, 0, 0, "goto", "Depot")]) == [(2, 3), (4, 5)]


def test_travel_npcs_file_has_the_free_captains() -> None:
    npcs = travel.load_travel_npcs()
    assert travel.captain_at(32310, 32210, 6, npcs) == TravelNpc(
        "ship", "Thais", "Captain Bluebear", 32310, 32210, 6
    )
    assert travel.captain_at(32388, 31821, 6, npcs) is not None  # Carlin
    assert travel.captain_at(32732, 31669, 6, npcs) is not None  # Ab'Dendriel
    assert travel.landed("venore", 32950, 32025, 6, npcs)
    assert not travel.landed("venore", 32950, 32040, 6, npcs)  # 19 sqm off
    assert not travel.landed("venore", 32950, 32025, 7, npcs)  # another floor
    assert travel.landed("ab dendriel", 32732, 31670, 6, npcs)


# -- reading names --------------------------------------------------------------


def test_name_likeness_ignores_case_and_spaces() -> None:
    assert name_likeness("CaptainBluebear", "Captain Bluebear") == 1.0
    assert name_likeness("Captain Bluebcar", "Captain Bluebear") >= 0.8
    assert name_likeness("Captain Fearless", "Captain Bluebear") < 0.7  # not him
    assert name_likeness("", "Captain Bluebear") == 0.0


GRID = (0, 0, 15 * 96, 11 * 96)
GREEN = (0, 192, 0)  # NAME_GREEN: a creature at full health


def _named_frame(names: dict[tuple[int, int], str], speech: str = "") -> np.ndarray:
    """Names in the client's green over their tiles; NPCs have no health bar."""
    frame = np.full((GRID[3], GRID[2], 3), 90, np.uint8)
    for (col, row), name in names.items():
        bottom = row * 96 - 28  # the name's bottom, 28 px over its tile like the client
        org = (col * 96 + 48 - len(name) * 4, bottom)
        cv2.putText(frame, name, org, cv2.FONT_HERSHEY_SIMPLEX, 0.42, (0, 0, 0), 3, cv2.LINE_8)
        cv2.putText(frame, name, org, cv2.FONT_HERSHEY_SIMPLEX, 0.42, GREEN, 1, cv2.LINE_8)
    if speech:
        cv2.putText(frame, speech, (300, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.42, (255, 255, 0), 1)
    return frame


needs_tesseract = pytest.mark.skipif(shutil.which("tesseract") is None, reason="no Tesseract")


@needs_tesseract
def test_find_named_picks_the_captain_among_other_names() -> None:
    frame = _named_frame({(8, 5): "Rat", (10, 3): "Captain Bluebear", (3, 8): "Captain Fearless"})
    found = find_named(frame, GRID, "Captain Bluebear")
    assert found is not None and found[0] == (10, 3) and found[2] >= 0.7  # a thinner font


@needs_tesseract
def test_find_named_finds_nobody_when_no_name_is_close() -> None:
    frame = _named_frame(
        {(8, 5): "Rat", (3, 8): "Captain Fearless"}, speech="Captain Bluebear says"
    )
    assert find_named(frame, GRID, "Captain Bluebear") is None  # yellow speech is no name


def test_name_lines_put_a_name_on_the_tile_below_it() -> None:
    frame = _named_frame({(4, 2): "Benjamin", (11, 9): "Yuzuki Ruka"})
    assert sorted(slot for slot, _ in name_lines(frame, GRID)) == [(4, 2), (11, 9)]


def test_the_ship_from_ab_dendriel_lands_next_to_karith_in_yalahar() -> None:
    """2026-11-27: the ship landed at 32816,31272,6; Karith was listed on
    floor 5, so the landing did not count and the route stopped."""
    assert travel.landed("yalahar", 32816, 31272, 6)


def test_boat_lands_far_from_every_captain_of_its_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # 2026-12-07: Newhaven -> Targuna lands by the depot, no captain near.
    sim, seen, _ = _boat_sim(monkeypatch, tmp_path, Position(99, 100, 7))
    seen["captain"] = (100, 100, 7)
    run_until(sim, 12)
    assert sim.bot.boat is not None and sim.bot.boat.sailing
    sim.pos = Position(300, 300, 7)
    sim.step()
    assert sim.route.current == 1 and sim.bot.alarm is None


def test_npc_waypoint_says_its_lines_to_the_npc_and_goes_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    npc = Waypoint(100, 100, 7, "npc", "Captain Bluebear: mission, yes")
    sim, seen, _ = _boat_sim(monkeypatch, tmp_path, Position(99, 100, 7), npc)
    seen["captain"] = (100, 101, 7)
    run_until(sim, 12)
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    assert "".join(k for k in keys if len(k) == 1) == "himissionyes"
    assert sim.route.current == 1 and sim.bot.alarm is None


def _typed(sim: Sim) -> str:
    keys = [line[2:] for line in sim.fake.sent_lines if line.startswith("K ")]
    return "".join(k for k in keys if len(k) == 1)


def test_an_npc_behind_a_counter_is_talked_to_over_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Lokur, Kazordoon 2026-12-30: no sqm next to him can be walked to.
    npc = Waypoint(100, 100, 7, "npc", "Captain Bluebear: ticket, yes")
    sim, seen, _ = _boat_sim(monkeypatch, tmp_path, Position(100, 100, 7), npc)
    seen["captain"] = (97, 100, 7)
    far = 100.0
    for y in range(90, 111):  # the counter
        sim.bot._blocked[98, y, 7] = sim.bot._blocked[99, y, 7] = far
    run_until(sim, 12)
    assert _typed(sim) == "hiticketyes" and sim.route.current == 1


def test_a_trade_with_a_name_walks_up_to_the_npc_wherever_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # Etzel, Kazordoon 2026-12-30: 5 sqm from the waypoint's sqm he never answered.
    shop = Waypoint(100, 100, 7, "trade", "Captain Bluebear")
    sim, seen, clicker = _boat_sim(monkeypatch, tmp_path, Position(100, 100, 7), shop)
    window: list[tuple[int, int] | None] = [None]
    monkeypatch.setattr(cb, "find_picture", lambda frame, path: window[0])
    seen["captain"] = (95, 100, 7)
    run_until(sim, 1.5)
    assert clicker.clicks and _typed(sim) == ""  # on the waypoint, too far to talk
    sim.pos = Position(96, 100, 7)
    run_until(sim, 6)
    assert _typed(sim).startswith("hitrade")
    seen["captain"] = (92, 100, 7)  # he walks off before he opens the shop
    run_until(sim, 25)
    talked = _typed(sim).count("trade")
    run_until(sim, 32)
    assert _typed(sim).count("trade") == talked  # he is walked after, not talked to from afar
    sim.pos = Position(93, 100, 7)
    window[0] = (700, 400)
    run_until(sim, 50)
    assert _typed(sim).count("trade") == talked + 1
    assert sim.route.current == 1 and sim.bot.alarm is None


@pytest.mark.parametrize(
    ("label", "talk"),
    [
        ("Lizzie: save, yes", ("Lizzie", ("hi", "save", "yes"))),
        ("Captain Indigo:passage", ("Captain Indigo", ("hi", "passage"))),
        ("Lizzie", None),
        ("Lizzie: ", None),
        ("Lizzie: sa!ve", None),
    ],
)
def test_npc_label_is_a_name_and_its_words(
    label: str, talk: tuple[str, tuple[str, ...]] | None
) -> None:
    from moonlight.cavebot.route import label_error, npc_talk

    assert npc_talk(label) == talk
    assert (label_error("npc", label) is None) == (talk is not None)


#: Norf's house, floor 6 (the walk map, 2026-12-30): x from 32336, y from 32358; the
#: south door is blocked, so the only way to him is out of the north door and round.
_NORF_HOUSE = """
#####...........###
#####.##.###.#..###
#####.#...##.#..###
#####.#......#..###
#####.###...##..###
#####.###...##..###
#####.##.....#..###
#####.##.....#..###
#####.######.#..###
#####.....#.....###
#####...........###
""".split()


def test_an_npc_on_the_other_side_of_a_wall_is_walked_round_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Norf 2026-12-30: one sqm out of the north door the tiles near him were off the
    # screen, so none counted as reachable and the bot stood there until it gave up.
    norf = (32342, 32367, 6)

    def free(x: int, y: int, z: int) -> bool:
        row, col = y - 32358, x - 32336
        return z == 6 and 0 <= row < 11 and 0 <= col < 19 and _NORF_HOUSE[row][col] == "."

    at = [Position(32345, 32362, 6)]

    def read(*_: object) -> Future[boat.NameRead | None]:
        slot = (norf[0] - at[0].x + PLAYER_SLOT[0], norf[1] - at[0].y + PLAYER_SLOT[1])
        seen = 0 <= slot[0] <= 2 * PLAYER_SLOT[0] and 0 <= slot[1] <= 2 * PLAYER_SLOT[1]
        done: Future[boat.NameRead | None] = Future()
        done.set_result((slot, "Norf", 1.0) if seen else None)
        return done

    monkeypatch.setattr(boat, "read_names_later", read)
    wp = Waypoint(32345, 32362, 6, "npc", "Norf: spiritual, yes")
    trip = boat.BoatTrip(TravelNpc("npc", "", "Norf", wp.x, wp.y, wp.z), "", lines=("hi",))
    for tick in range(60):  # 0.25 s a sqm: the 15 s it has
        step = trip.step(
            wp, at[0], tick * 0.25,
            settled=True, screen=lambda: np.zeros((1, 1, 3), np.uint8),
            region=(0, 0, 1, 1), free=free,
        )  # fmt: skip
        assert not step.failed
        if step.talk:
            assert max(abs(at[0].x - norf[0]), abs(at[0].y - norf[1])) <= 1
            return
        if step.walk is not None:
            at[0] = _one_step(at[0], step.walk, free)
    pytest.fail("never got next to Norf")


#: Sigurd's shop, the hall south of it and Etzel's room north of it, from 32618,31914,5.
_SIGURD_SHOP = """
..##################
###..###..#......###
.######...#.......##
.##..##............#
.....##...#........#
.....###..#........#
###########..#######
#.######..#..##...##
.######...#..##...##
.######...#..#.....#
.######......#.###.#
.#######..#..#.###.#
############.#######
#..#######....######
...##.........######
..............######
..............######
...#..........######
####################
""".split()
_SIGURD_PLACES = ((32629, 31923, 5), (32627, 31928, 5), (32628, 31917, 5))


def _find_sigurd(
    monkeypatch: pytest.MonkeyPatch,
    sigurd: tuple[int, int, int],
    places: tuple[tuple[int, int, int], ...],
    start: tuple[int, int, int] = (32630, 31926, 5),
) -> tuple[float, Position]:
    """Seconds until he is talked to, and where the player stands then."""

    def free(x: int, y: int, z: int) -> bool:
        row, col = y - 31914, x - 32618
        return z == 5 and 0 <= row < 19 and 0 <= col < 20 and _SIGURD_SHOP[row][col] == "."

    at = [Position(*start)]

    def read(*_: object) -> Future[boat.NameRead | None]:
        slot = (sigurd[0] - at[0].x + PLAYER_SLOT[0], sigurd[1] - at[0].y + PLAYER_SLOT[1])
        seen = 0 <= slot[0] <= 2 * PLAYER_SLOT[0] and 0 <= slot[1] <= 2 * PLAYER_SLOT[1]
        done: Future[boat.NameRead | None] = Future()
        done.set_result((slot, "Sigurd", 1.0) if seen else None)
        return done

    monkeypatch.setattr(boat, "read_names_later", read)
    wp = Waypoint(*start, "trade", "Sigurd")
    npc = TravelNpc("npc", "", "Sigurd", wp.x, wp.y, wp.z)
    trip = boat.BoatTrip(npc, "", lines=("hi",), roam=True, places=places)
    for tick in range(240):
        step = trip.step(
            wp, at[0], tick * 0.25,
            settled=True, screen=lambda: np.zeros((1, 1, 3), np.uint8),
            region=(0, 0, 1, 1), free=free,
        )  # fmt: skip
        assert not step.failed
        if step.talk:
            return tick * 0.25, at[0]
        if step.walk is not None:
            at[0] = _one_step(at[0], step.walk, free)
    pytest.fail("Sigurd not found")


@pytest.mark.parametrize(
    "sigurd",
    [
        (32627, 31921, 5), (32626, 31924, 5), (32629, 31925, 5),
        (32623, 31929, 5), (32628, 31931, 5), (32630, 31927, 5),
        (32625, 31918, 5), (32626, 31919, 5),
    ],
)  # fmt: skip
def test_sigurd_is_found_at_each_of_his_places(
    monkeypatch: pytest.MonkeyPatch, sigurd: tuple[int, int, int]
) -> None:
    # Every sqm he was met on, 2026-12-30 and 31. In Etzel's room he was talked to over
    # the wall from the shop.
    took, at = _find_sigurd(monkeypatch, sigurd, _SIGURD_PLACES)
    assert took <= 10
    assert max(abs(at.x - sigurd[0]), abs(at.y - sigurd[1])) <= 3
    assert sigurd[1] > 31919 or at.y <= 31919


@pytest.mark.parametrize("sigurd", [(32627, 31921, 5), (32626, 31923, 5), (32620, 31931, 5)])
def test_a_shop_npc_without_places_is_looked_for_around_the_waypoint(
    monkeypatch: pytest.MonkeyPatch, sigurd: tuple[int, int, int]
) -> None:
    _, at = _find_sigurd(monkeypatch, sigurd, (), start=(32627, 31929, 5))
    assert max(abs(at.x - sigurd[0]), abs(at.y - sigurd[1])) <= 3


def test_a_missing_shop_npc_is_looked_for_at_each_place_in_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nobody: Future[boat.NameRead | None] = Future()
    nobody.set_result(None)
    monkeypatch.setattr(boat, "read_names_later", lambda *_: nobody)
    wp, at = Waypoint(32630, 31926, 5, "trade", "Sigurd"), Position(32630, 31926, 5)
    npc = TravelNpc("npc", "", "Sigurd", wp.x, wp.y, wp.z)
    trip = boat.BoatTrip(npc, "", lines=("hi",), roam=True, places=_SIGURD_PLACES)
    visits: list[tuple[int, int, int]] = []
    for tick in range(80):
        step = trip.step(
            wp, at, tick * 0.25,
            settled=True, screen=lambda: np.zeros((1, 1, 3), np.uint8),
            region=(0, 0, 1, 1), free=lambda x, y, z: True,
        )  # fmt: skip
        if step.walk is not None:
            at = Position(step.walk.x, step.walk.y, 5)
            visits.append((at.x, at.y, at.z))
    assert set(visits[:3]) == set(visits[3:6]) == set(_SIGURD_PLACES)
    assert all(a != b for a, b in zip(visits, visits[1:], strict=False))


def test_the_places_file_reads(tmp_path: Path) -> None:
    assert set(npc_places("Sigurd")) == set(_SIGURD_PLACES)
    assert npc_places("Nobody") == ()
    broken = tmp_path / "places.csv"
    broken.write_text("npc,place,x,y,z\nSigurd,shop,here,1,5\n")
    assert npc_places("Sigurd", broken) == ()
    assert npc_places("Sigurd", tmp_path / "none.csv") == ()


def test_the_search_for_a_shop_npc_moves_on_and_ends(monkeypatch: pytest.MonkeyPatch) -> None:
    nobody: Future[boat.NameRead | None] = Future()
    nobody.set_result(None)
    monkeypatch.setattr(boat, "read_names_later", lambda *_: nobody)
    wp, here = Waypoint(100, 100, 7, "trade", "Sigurd"), Position(100, 100, 7)
    trip = boat.BoatTrip(TravelNpc("npc", "", "Sigurd", 100, 100, 7), "", lines=("hi",), roam=True)
    spots, failed_at = set(), None
    for tick in range(300):  # the way is blocked: he never gets anywhere
        step = trip.step(
            wp, here, tick * 0.25,
            settled=True, screen=lambda: np.zeros((1, 1, 3), np.uint8),
            region=(0, 0, 1, 1), free=lambda x, y, z: True,
        )  # fmt: skip
        if step.failed:
            failed_at = tick * 0.25
            break
        if step.walk is not None:
            spots.add((step.walk.x, step.walk.y))
            assert abs(step.walk.x - 100) <= PLAYER_SLOT[0]
            assert abs(step.walk.y - 100) <= PLAYER_SLOT[1]
    assert len(spots) >= 3 and failed_at == 60.0


def _one_step(pos: Position, to: Waypoint, free: Callable[[int, int, int], bool]) -> Position:
    """The first sqm of the shortest way from *pos* to *to*."""
    ways = [((to.x, to.y), (to.x, to.y))]
    seen = {(to.x, to.y)}
    for (x, y), _ in ways:
        for spot in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if spot == (pos.x, pos.y):
                return Position(x, y, pos.z)
            if spot not in seen and free(*spot, pos.z):
                seen.add(spot)
                ways.append((spot, (x, y)))
    return pos
