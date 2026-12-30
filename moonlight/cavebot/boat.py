"""A ``boat`` waypoint under way: find the captain by name, walk next to him,
talk, and wait to land.

The cavebot asks :meth:`BoatTrip.step` each tick what to do; the talk itself
is the cavebot's NPC talk, after which it calls :meth:`BoatTrip.sail`.

# doc: docs/prs/boat.md#boat-waypoint
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from moonlight.cavebot.route import Waypoint
from moonlight.cavebot.travel import TravelNpc, landed
from moonlight.core.state import Position
from moonlight.perception.creatures import PLAYER_SLOT
from moonlight.perception.minimap import Rect
from moonlight.perception.npc_names import find_named

__all__ = [
    "BOAT_SHOTS_DIR",
    "BOAT_TIMEOUT",
    "BoatStep",
    "BoatTrip",
    "read_names_later",
    "save_shot",
]

logger = logging.getLogger(__name__)

#: Seconds a boat waypoint looks for its captain, walks next to him, or waits to land.
BOAT_TIMEOUT = 15.0
# doc: docs/prs/boat.md#boat-waypoint
#: Seconds the search for the captain goes on near his sqm: his speech to other
#: players covers his name while he answers them (Thais 2026-11-26).
_SEARCH_TIMEOUT = 30.0
#: The search for the captain waits within this many sqm of his home sqm (he
#: wanders: at the view's edge he can be out of it, Thais 2026-11-26).
_NEAR_HOME = 2
#: Sqm from the captain's home sqm that count as sailed, wherever the trip landed.
_SAILED_SQM = 30
#: An NPC hears a talk from this many sqm: one behind a counter is talked to from
#: the nearest sqm the player can get to (Etzel and Lokur, Kazordoon 2026-12-30).
_HEARS = 3
#: Seconds between two reads of the names on screen while a boat waypoint runs.
_RELOOK = 0.5
#: Screenshots of a failed boat trip (bot.log names each).
BOAT_SHOTS_DIR = Path("logs") / "boat"

#: Captains who ask twice. The first trip off Targuna: "Do you have a sail pass?"
#: (yes), then "you may pay 5000 gold coins to travel ... as often as you wish"
#: (yes). Once that is paid the second yes says nothing (live 2026-12-29).
_ASKS_TWICE = frozenset({"Captain Indigo"})

#: A name read: the creature's game-grid slot, the name read and how alike it is.
NameRead = tuple[tuple[int, int], str, float]

_name_reader: ThreadPoolExecutor | None = None


def read_names_later(frame: np.ndarray, grid: Rect, name: str) -> Future[NameRead | None]:
    """:func:`find_named` on a worker thread: Tesseract takes ~0.1 s a name."""
    global _name_reader
    if _name_reader is None:
        _name_reader = ThreadPoolExecutor(max_workers=1, thread_name_prefix="npc-names")
    return _name_reader.submit(find_named, frame, grid, name)


def save_shot(frame: np.ndarray | None) -> None:
    """Keep what the bot saw when a trip failed."""
    if frame is None:
        return
    BOAT_SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    shot = BOAT_SHOTS_DIR / time.strftime("boat_%Y%m%d_%H%M%S.png")
    picture = cv2.cvtColor(np.ascontiguousarray(frame), cv2.COLOR_RGB2BGR)
    if cv2.imwrite(str(shot), picture):
        logger.warning("cavebot: boat: screenshot %s", shot)


@dataclass(frozen=True)
class BoatStep:
    """What the cavebot does this tick for the trip.

    Exactly one is set: *walk* (walk there), *talk* (say these lines to the
    captain), *landed*, *failed* (why: stop the route); none: stand still,
    *busy* meaning it is not stuck (looking, sailing).
    """

    walk: Waypoint | None = None
    talk: tuple[str, ...] = ()
    landed: bool = False
    failed: str = ""
    busy: bool = False


class BoatTrip:
    """One ``boat`` waypoint: the captain on its sqm, *destination* its label."""

    def __init__(
        self, captain: TravelNpc, destination: str, lines: tuple[str, ...] | None = None
    ) -> None:
        self.captain = captain
        self.destination = destination
        #: An ``npc`` waypoint's lines (no sailing after them); a boat says
        #: ``hi``, the destination, ``yes``.
        self.lines = lines
        #: When the captain's sqm came in view (the search timeout runs from it).
        self._since: float | None = None
        #: When the player stood near his sqm (the search timeout runs from it).
        self._near_since: float | None = None
        #: When the captain was found (the walk-next-to-him timeout runs from it).
        self._found_at: float | None = None
        self._looked = float("-inf")
        #: The name read in progress and the position it was grabbed at.
        self._scan: Future[NameRead | None] | None = None
        self._scan_pos: Position | None = None
        self._captain_tile: tuple[int, int, int] | None = None
        #: Where the player stood when he was read there. The way to him is looked for on
        #: that view too: one sqm out of Norf's door the tiles near him were off the
        #: screen, and the bot stood there until it gave up (2026-12-30).
        self._seen_from: Position | None = None
        #: After the talk: give up waiting to land at this time.
        self._sail_until: float | None = None

    @property
    def captain_tile(self) -> tuple[int, int, int] | None:
        """The captain's sqm as last read."""
        return self._captain_tile

    @property
    def searching(self) -> bool:
        """His sqm came in view: the bot looks for him."""
        return self._since is not None

    @property
    def sailing(self) -> bool:
        """The talk is done: waiting to land."""
        return self._sail_until is not None

    def sail(self, now: float) -> None:
        """The captain was asked: wait to land."""
        self._sail_until = now + BOAT_TIMEOUT
        logger.info("cavebot: boat: asked %s for %r", self.captain.name, self.destination)

    def step(
        self,
        wp: Waypoint,
        pos: Position,
        now: float,
        *,
        settled: bool,
        screen: Callable[[], np.ndarray | None],
        region: Rect,
        free: Callable[[int, int, int], bool],
    ) -> BoatStep:
        """*settled*: the view stopped scrolling (names read mid-step are a
        tile off); *free*: a sqm the player can stand on."""
        if self._sail_until is not None:
            # A trip can land away from every travel NPC of its destination
            # (Newhaven -> Targuna lands by the depot, 2026-12-07): far from
            # the captain counts as landed too.
            far = pos.z != wp.z or max(abs(pos.x - wp.x), abs(pos.y - wp.y)) > _SAILED_SQM
            if far or landed(self.destination, pos.x, pos.y, pos.z):
                return BoatStep(landed=True, busy=True)
            if now >= self._sail_until:
                why = f"talked to {self.captain.name} but did not land in {self.destination!r}"
                return BoatStep(failed=why, busy=True)
            return BoatStep(busy=True)
        dx, dy = wp.x - pos.x, wp.y - pos.y
        if pos.z != wp.z or abs(dx) > PLAYER_SLOT[0] or abs(dy) > PLAYER_SLOT[1]:
            return BoatStep(walk=wp)  # walk until the captain's sqm is in view
        if self._since is None:
            self._since = now
            logger.info("cavebot: boat: looking for %s", self.captain.name)
        self._read(pos, now, settled, screen, region)
        if self._captain_tile is None:
            near = max(abs(dx), abs(dy)) <= _NEAR_HOME
            if not near and now - self._since < _SEARCH_TIMEOUT:
                return BoatStep(walk=wp)  # his sqm at the view's edge: he may stand off it
            if self._near_since is None:
                self._near_since = now
            if now - self._near_since >= _SEARCH_TIMEOUT:
                return BoatStep(failed=f"{self.captain.name} not found on screen", busy=True)
            return BoatStep(busy=True)  # looking around is not being stuck
        cx, cy, cz = self._captain_tile
        away = max(abs(cx - pos.x), abs(cy - pos.y))
        stand = self._stand(pos, free) if away > 1 and cz == pos.z else None
        if cz == pos.z and (
            away <= 1 or (stand is None and away <= _HEARS)
        ):  # no nearer sqm to walk to
            logger.info("cavebot: boat: next to %s at %s,%s, talking", self.captain.name, cx, cy)
            answers = ("yes", "yes") if self.captain.name in _ASKS_TWICE else ("yes",)
            return BoatStep(talk=self.lines or ("hi", self.destination, *answers))
        assert self._found_at is not None
        if now - self._found_at >= BOAT_TIMEOUT:
            return BoatStep(failed=f"could not get next to {self.captain.name}")
        if stand is None:
            return BoatStep()  # every sqm around him taken: look again
        return BoatStep(walk=Waypoint(*stand, "boat", self.destination))

    def _read(
        self,
        pos: Position,
        now: float,
        settled: bool,
        screen: Callable[[], np.ndarray | None],
        region: Rect,
    ) -> None:
        """Take a finished name read, and start the next one every ``_RELOOK`` s."""
        if self._scan is not None and self._scan.done():
            scan, base = self._scan, self._scan_pos
            self._scan = None
            try:
                found = scan.result()
            except Exception as exc:  # the reader must not kill the tick
                logger.warning("cavebot: boat: reading names failed: %s", exc)
                found = None
            if found is not None and base is not None:
                (col, row), name, likeness = found
                tile = (base.x + col - PLAYER_SLOT[0], base.y + row - PLAYER_SLOT[1], base.z)
                if tile != self._captain_tile:
                    logger.info(
                        "cavebot: boat: %s at %s,%s (read %r, %.0f%% alike)",
                        self.captain.name, tile[0], tile[1], name, likeness * 100,
                    )  # fmt: skip
                if self._found_at is None:
                    self._found_at = now
                self._captain_tile, self._seen_from = tile, base
        if self._scan is None and settled and now - self._looked >= _RELOOK:
            frame = screen()
            if frame is not None:
                self._looked, self._scan_pos = now, pos
                self._scan = read_names_later(frame.copy(), region, self.captain.name)

    def _stand(
        self, pos: Position, free: Callable[[int, int, int], bool]
    ) -> tuple[int, int, int] | None:
        """The sqm the player can walk to that is nearest to the captain, then to
        the player; None: the player stands on it, or none is near enough to talk."""
        assert self._captain_tile is not None and self._seen_from is not None
        cx, cy, cz = self._captain_tile
        near = {
            s: max(abs(s[0] - cx), abs(s[1] - cy))
            for s in _walkable_in_view(pos, self._seen_from, free)
            if s != self._captain_tile
        }
        here = (pos.x, pos.y, pos.z)
        best = min(near.values(), default=_HEARS + 1)
        if best > _HEARS or near.get(here) == best:
            return None
        return min(
            (s for s, away in near.items() if away == best),
            key=lambda s: (max(abs(s[0] - pos.x), abs(s[1] - pos.y)), s),
        )


def _walkable_in_view(
    pos: Position, seen_from: Position, free: Callable[[int, int, int], bool]
) -> set[tuple[int, int, int]]:
    """The sqm the player can walk to, its own included, on the screen now or on the one
    at *seen_from* (a sqm behind a counter is free but out of reach)."""
    start = (pos.x, pos.y, pos.z)
    seen, todo = {start}, [start]
    while todo:
        x, y, z = todo.pop()
        for spot in ((x + 1, y, z), (x - 1, y, z), (x, y + 1, z), (x, y - 1, z)):
            on_screen = any(
                abs(spot[0] - view.x) <= PLAYER_SLOT[0] and abs(spot[1] - view.y) <= PLAYER_SLOT[1]
                for view in (pos, seen_from)
            )
            if on_screen and spot not in seen and free(*spot):
                seen.add(spot)
                todo.append(spot)
    return seen
