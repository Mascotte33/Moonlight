"""Extras: food, haste, a buff potion, a spell buff, ring and amulet, player timer, PM alarm.

Each extra has its own switch and presses a client hotkey. They look for
pictures the owner cuts from a screenshot into ``data/templates/icons/``
(see :data:`ICONS`), anywhere in the client window, once a second. An extra
whose picture is missing never presses. The PM alarm needs no picture: it
looks for the light blue of a received private message (:data:`PM_RGB`) or
the red name of an unread private message tab (:data:`NPCS_TAB`).

# doc: docs/prs/extras.md#extras
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from moonlight.core.random_delay import random_delay
from moonlight.core.state import WorldState
from moonlight.healing.healing import check_hotkey
from moonlight.perception.pictures import for_this_os

__all__ = [
    "RING_MEMORY",
    "forget_ring",
    "remember_ring",
    "remembered_ring",
    "ICONS",
    "ICONS_DIR",
    "Extras",
    "ExtrasConfig",
    "locate",
    "pm_shown",
    "save_screenshot",
]

logger = logging.getLogger(__name__)

ICONS_DIR = Path("data/templates/icons")
#: The last ring_on / ring_off of a script, so a restart mid-hunt keeps the ring
#: on (owner 2026-12-02). A change in the Extras tab forgets it.
RING_MEMORY = Path("data/ring_on.txt")


def remember_ring(on: bool, path: Path | None = None) -> None:
    path = path or RING_MEMORY
    try:
        path.write_text("on\n" if on else "off\n", encoding="utf-8")
    except OSError:
        logger.warning("extras: could not save the ring state to %s", path)


def remembered_ring(path: Path | None = None) -> bool | None:
    """The last script ring state; None when there is none."""
    path = path or RING_MEMORY
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return {"on": True, "off": False}.get(text)


def forget_ring(path: Path | None = None) -> None:
    path = path or RING_MEMORY
    path.unlink(missing_ok=True)


#: Picture name -> what it shows.
ICONS = {
    "hungry": "the hungry icon in the status icon row",
    "haste": "the haste icon in the status icon row",
    "pz": "the protection zone icon in the status icon row",
    "buff": "the buff potion's icon in the status icon row",
    "spell_buff": "the spell buff's icon in the status icon row",
    "ring_empty": "the empty ring slot",
    "amulet_empty": "the empty amulet slot",
}
MATCH = 0.9
#: A received private message's text colour, in the chat and the game view
#: (2026-10-30 grab: nothing else in town, depot or cave is drawn in it).
PM_RGB, PM_TOLERANCE, PM_PIXELS = (96, 248, 248), 8, 50
#: The black outline of the NPCs chat tab's name (the same in any name colour).
#: The owner's client opens a new tab for each private message, right of the NPCs
#: tab, so a red (unread) name right of it is an unread PM.
NPCS_TAB = Path("data/templates/npcs_tab.png")
TAB_RED, PM_TAB_PIXELS = (247, 95, 95), 30
SCAN_GAP = 1.0  # s between picture scans
#: Around a picture's first spot: the status row shifts sideways as icons come and go.
SPOT_PAD_X, SPOT_PAD_Y = 100, 10
RING_OFF_TRIES = 3  # ring hotkey presses until the empty ring slot shows
PRESS_GAP = 2.0  # s between two presses of one key: the icon takes a moment to change
#: No haste this long after the pz icon was last seen: the icon row can read empty
#: for a moment, and the bot hasted in the depot (owner 2026-12-14).
PZ_HOLD_SECONDS = 3.0
#: Food presses with the hungry icon still shown before food pauses (out of food).
FOOD_TRIES = 3
#: No haste under this HP percent: its mana is a heal's. Paralysing monsters took it
#: off again and again, and 5 casts went in the 20 s before a death (2026-12-30).
HASTE_MIN_HP = 60.0
#: The buff potion (berserk, 10 min) is drunk in a fight only, once its icon has
#: been gone this long: one misread of the icon row would waste a potion.
BUFF_GONE_SECONDS = 5.0
#: Under this HP no buff potion: it would hold up a health potion for a second.
BUFF_MIN_HP = 50.0
#: Presses with the icon still missing before a rest (out of potions?).
BUFF_TRIES = 5
BUFF_REST_SECONDS = 600.0
PLAYER_GONE = 60.0  # s out of the player list before a player's timer resets
SCREENSHOTS_DIR = Path("screenshots")
KEEP_SCREENSHOTS = 20


@dataclass(frozen=True)
class ExtrasConfig:
    """One switch and one hotkey per extra, plus the player limits."""

    food: bool = False
    food_hotkey: str = ""
    haste: bool = False
    haste_hotkey: str = ""
    #: Mana points haste needs; 0 = none. Without enough mana the key was pressed
    #: over and over (2026-11-21).
    haste_min_mana: int = 0
    buff: bool = False
    buff_hotkey: str = ""
    spell_buff: bool = False
    spell_buff_hotkey: str = ""
    ring: bool = False
    ring_hotkey: str = ""
    amulet: bool = False
    amulet_hotkey: str = ""
    #: A player in the players-only battle list longer than this is "staying" (0 = at once).
    player_minutes: float = 5.0
    #: A staying player sends the character to refill (the next ``check`` jumps).
    player_refill: bool = False
    #: A staying player sounds the alarm and saves a screenshot.
    player_alarm: bool = False
    #: A private message sounds the alarm and saves a screenshot.
    pm_alarm: bool = False
    #: Chat messages are saved to ``logs/chat`` (moonlight/chat/log.py).
    chat_log: bool = True
    #: An unread private message's tab is clicked open outside fights, then Local Chat
    #: again (moonlight/chat/tabs.py). Needs ``chat_log``.
    chat_tabs: bool = True

    def validate(self) -> ExtrasConfig:
        for name in ("food", "haste", "buff", "spell_buff", "ring", "amulet"):
            if getattr(self, name):
                check_hotkey(getattr(self, f"{name}_hotkey"), f"extras.{name}")
        if isinstance(self.haste_min_mana, bool) or self.haste_min_mana < 0:
            raise ValueError("extras.haste_min_mana must be 0 or more mana points")
        if self.player_minutes < 0:
            raise ValueError("extras.player_minutes must be >= 0")
        return self


def load_icons(directory: Path = ICONS_DIR) -> dict[str, np.ndarray]:
    """The :data:`ICONS` pictures found in *directory*, RGB."""
    import cv2

    out = {}
    for name in ICONS:
        image = cv2.imread(str(for_this_os(directory / f"{name}.png")), cv2.IMREAD_COLOR)
        if image is not None:
            out[name] = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
    return out


def locate(frame: np.ndarray, picture: np.ndarray) -> tuple[int, int] | None:
    """Top-left (x, y) of *picture* in *frame*, or None (same colour order, or both gray)."""
    import cv2

    if frame.shape[0] < picture.shape[0] or frame.shape[1] < picture.shape[1]:
        return None
    scores = cv2.matchTemplate(frame, picture, cv2.TM_CCOEFF_NORMED)
    _, best, _, spot = cv2.minMaxLoc(scores)
    return (int(spot[0]), int(spot[1])) if best >= MATCH else None


def save_screenshot(
    frame: np.ndarray, directory: Path = SCREENSHOTS_DIR, keep: int = KEEP_SCREENSHOTS
) -> Path:
    """Save *frame* (RGB) as a PNG; only the newest *keep* screenshots stay."""
    import cv2

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / time.strftime("%Y%m%d-%H%M%S.png")
    cv2.imwrite(str(path), cv2.cvtColor(frame, cv2.COLOR_RGB2BGR))
    for old in sorted(directory.glob("*.png"))[:-keep]:
        old.unlink()
    return path


# doc: docs/prs/extras.md#extras
def pm_shown(frame: np.ndarray, npcs_tab: np.ndarray | None = None) -> bool:
    """A received private message shows in *frame* (RGB): its text, or its unread tab
    right of *npcs_tab* (:data:`NPCS_TAB`'s outline, gray)."""
    if _pixels(frame, PM_RGB) >= PM_PIXELS:
        return True
    if npcs_tab is None:
        return False
    outline = ((frame.max(axis=2) < 16) * 255).astype(np.uint8)
    spot = locate(outline, npcs_tab)
    if spot is None:
        return False
    x, y = spot
    h, w = npcs_tab.shape
    return _pixels(frame[y : y + h, x + w + 30 :], TAB_RED) >= PM_TAB_PIXELS


def _pixels(frame: np.ndarray, rgb: tuple[int, int, int]) -> int:
    off = np.abs(frame.astype(np.int16) - np.array(rgb, np.int16)).max(axis=2)
    return int((off <= PM_TOLERANCE).sum())


class Extras:
    """Decides the extras' presses, times the players and raises their alarms."""

    def __init__(
        self,
        config: ExtrasConfig,
        *,
        grab: Callable[[], np.ndarray] | None = None,
        clock: Callable[[], float] = time.monotonic,
        pictures: dict[str, np.ndarray] | None = None,
        background: bool = False,
    ) -> None:
        """*background*: the picture scan runs on a worker thread: a search of the
        whole window for an icon not shown (hungry, haste) took 20-50 ms a picture,
        all in one tick, once a second."""
        self.config = config.validate()
        self._grab = grab
        self._clock = clock
        self._pz_seen_at = float("-inf")
        if pictures is None:
            pictures = load_icons() if grab else {}
        self._pictures = pictures
        self._npcs_tab = None
        if grab and config.pm_alarm:
            import cv2

            self._npcs_tab = cv2.imread(str(for_this_os(NPCS_TAB)), cv2.IMREAD_GRAYSCALE)
        for name in ("food", "haste", "buff", "spell_buff", "ring", "amulet"):
            picture = {
                "food": "hungry",
                "ring": "ring_empty",
                "amulet": "amulet_empty",
            }.get(name, name)
            if getattr(config, name) and picture not in self._pictures:
                logger.warning(
                    "extras: %s is on but %s/%s.png is missing", name, ICONS_DIR, picture
                )
        #: The pictures seen at the last scan.
        self.icons: frozenset[str] = frozenset()
        self._scanned = float("-inf")
        #: Picture name -> where it was first found; later scans look only there.
        self._spots: dict[str, tuple[int, int]] = {}
        self._search_turn = 0
        self._pool = ThreadPoolExecutor(1, "extras-scan") if background else None
        #: Also given each scan's frame: the chat log needs no grab of its own.
        self.on_frame: Callable[[np.ndarray], None] | None = None
        self._scan_job: Future[frozenset[str]] | None = None
        #: Key -> when it may be pressed again (``PRESS_GAP`` with a random spread).
        self._next_press_at: dict[str, float] = {}
        #: Food presses since the hungry icon last went away.
        self._food_presses = 0
        #: When the buff icon was first missed; None while it shows.
        self._buff_gone_at: float | None = None
        self._buff_presses = 0
        #: Player name hash -> (first seen, last seen).
        self.players: dict[str, tuple[float, float]] = {}
        #: True on the tick a player starts staying, with player_refill on.
        self.refill_due = False
        #: The ring hotkey to press until the empty ring slot shows: the ring was
        #: switched off while worn (a ring_off script or the Extras switch).
        self._ring_off_key = ""
        self._ring_off_presses = 0

    @property
    def ring_off_pending(self) -> str:
        """The ring hotkey still being pressed to take the ring off, else ""."""
        return self._ring_off_key

    def take_ring_off(self, hotkey: str) -> None:
        """Press *hotkey* until the empty ring slot shows (``RING_OFF_TRIES`` at most).

        One press at the ring_off script left the ring on (owner 2026-11-28).
        """
        self._ring_off_key, self._ring_off_presses = hotkey, 0

    def observe(self, snap: WorldState) -> None:
        """Scan the pictures (once a second) and time the players."""
        now = self._clock()
        scan = self._pictures or self.config.pm_alarm or self.on_frame is not None
        job = self._scan_job
        if job is not None and job.done():
            self._scan_job = None
            self._take_scan(job.result)
        if self._grab and scan and now - self._scanned >= SCAN_GAP and self._scan_job is None:
            self._scanned = now
            if self._pool is None:
                self._take_scan(lambda: self._scan(self._grab_frame()))
            else:
                try:
                    frame = self._grab_frame()
                except Exception:  # noqa: BLE001 - a failed grab only skips this scan
                    logger.exception("extras: picture scan failed")
                else:
                    self._scan_job = self._pool.submit(self._scan, frame)
        was_staying = self.staying
        for key in snap.players:
            self.players[key] = (self.players.get(key, (now, now))[0], now)
        self.players = {k: v for k, v in self.players.items() if now - v[1] < PLAYER_GONE}
        self.refill_due = self.config.player_refill and self.staying and not was_staying

    def _grab_frame(self) -> np.ndarray:
        assert self._grab is not None
        frame = self._grab()
        if self.on_frame is not None:
            self.on_frame(frame)
        return frame

    def _take_scan(self, scan: Callable[[], frozenset[str]]) -> None:
        """Take the icons *scan* returns as the ones shown now."""
        try:
            icons = scan()
        except Exception:  # noqa: BLE001 - a failed grab only skips this scan
            logger.exception("extras: picture scan failed")
            return
        if icons != self.icons:
            logger.info("extras: now showing %s", ", ".join(sorted(icons)) or "nothing")
        self.icons = icons

    # doc: docs/prs/extras.md#extras
    def _scan(self, frame: np.ndarray) -> frozenset[str]:
        """The pictures shown in *frame*: a found one is checked at its spot only.

        A full-window search costs ~50 ms (gray, 2560x1369) against ~1 ms at the
        spot, so one picture not found yet is searched per scan, in turn.
        """
        import cv2

        found = set()
        for name, picture in self._pictures.items():
            if name in self._spots:
                x, y = self._spots[name]
                window = frame[
                    max(0, y - SPOT_PAD_Y) : y + picture.shape[0] + SPOT_PAD_Y,
                    max(0, x - SPOT_PAD_X) : x + picture.shape[1] + SPOT_PAD_X,
                ]
                if locate(window, picture) is not None:
                    found.add(name)
        not_found_yet = [name for name in self._pictures if name not in self._spots]
        # The pictures of switched-on extras are searched every scan: taking turns with
        # the 7 pictures, a just-hasted character was "not hasted" for up to 7 s and the
        # haste was cast 4 times (2026-11-21). The others still take turns.
        wanted = [name for name in not_found_yet if name in self._wanted_pictures()]
        others = [name for name in not_found_yet if name not in wanted]
        search = list(wanted)
        if others:
            search.append(others[self._search_turn % len(others)])
            self._search_turn += 1
        if search:
            gray = cv2.cvtColor(frame, cv2.COLOR_RGB2GRAY)
        for name in search:
            spot = locate(gray, cv2.cvtColor(self._pictures[name], cv2.COLOR_RGB2GRAY))
            if spot is not None:
                self._spots[name] = spot
                found.add(name)
        if self.config.pm_alarm and pm_shown(frame, self._npcs_tab):
            found.add("pm")
        return frozenset(found)

    def _wanted_pictures(self) -> set[str]:
        """The pictures the switched-on extras decide by."""
        c = self.config
        return {
            picture
            for on, pictures in (
                (c.food, ("hungry",)),
                (c.haste, ("haste", "pz")),
                (c.buff, ("buff",)),
                (c.spell_buff, ("spell_buff",)),
                (c.ring or bool(self._ring_off_key), ("ring_empty",)),
                (c.amulet, ("amulet_empty",)),
            )
            if on
            for picture in pictures
        }

    @property
    def staying(self) -> bool:
        """A player has been in the player list longer than ``player_minutes``."""
        limit = self.config.player_minutes * 60.0
        return any(last - first >= limit for first, last in self.players.values())

    def alarm(self) -> str | None:
        """The alarm to raise (private message, staying player), or None."""
        if self.config.pm_alarm and "pm" in self.icons:
            return "private message"
        if self.config.player_alarm and self.staying:
            return f"player in sight over {self.config.player_minutes:g} min"
        return None

    def _buff_due(self, fighting: bool, hp: float) -> bool:
        """The buff potion is wanted: a fight, its icon gone a while, HP not low."""
        now = self._clock()
        if "buff" not in self._pictures or "buff" in self.icons:
            self._buff_gone_at, self._buff_presses = None, 0
            return False
        if self._buff_gone_at is None:
            self._buff_gone_at = now
        if not fighting or "pz" in self.icons or hp < BUFF_MIN_HP:
            return False
        return now - self._buff_gone_at >= BUFF_GONE_SECONDS

    def due(
        self,
        walking: bool,
        only_haste: bool = False,
        mana: int = 0,
        fighting: bool = False,
        hp: float = 100.0,
    ) -> str | None:
        """The hotkey to press now, or None. *walking*: the route walks or the
        player chases. *only_haste*: in a fight, between heals and attacks.
        *mana*: mana points now (0 when unknown, under any haste minimum).
        *fighting*: a monster is being attacked (the buff potion waits for one).
        *hp*: HP percent now; low, haste leaves its mana to the heals."""
        c, icons, seen = self.config, self.icons, self._pictures
        if self._ring_off_key:
            key = self._ring_off_key
            if "ring_empty" in icons or self._ring_off_presses >= RING_OFF_TRIES:
                if "ring_empty" not in icons:
                    logger.warning("extras: ring still on after %d presses", RING_OFF_TRIES)
                self._ring_off_key = ""
            elif self._clock() >= self._next_press_at.get(key, float("-inf")):
                self._ring_off_presses += 1
                n = self._ring_off_presses
                logger.info("extras: taking the ring off (%s), press %d", key, n)
                return key
        if "hungry" not in icons:
            self._food_presses = 0
        if "pz" in icons:
            self._pz_seen_at = self._clock()
        in_pz = self._clock() - self._pz_seen_at < PZ_HOLD_SECONDS
        wanted = (
            (c.food, c.food_hotkey, "hungry" in icons),
            (c.ring, c.ring_hotkey, "ring_empty" in icons),
            (c.amulet, c.amulet_hotkey, "amulet_empty" in icons),
            (
                c.haste,
                c.haste_hotkey,
                walking
                and "haste" in seen
                and "haste" not in icons
                and not in_pz
                and mana >= c.haste_min_mana
                and not 0.0 < hp < HASTE_MIN_HP,  # 0: HP not read
            ),
            (c.buff, c.buff_hotkey, c.buff and self._buff_due(fighting, hp)),
            (
                c.spell_buff,
                c.spell_buff_hotkey,
                "spell_buff" in seen and "spell_buff" not in icons,
            ),
        )
        now = self._clock()
        for on, key, need in wanted:
            if only_haste and key not in (c.haste_hotkey, c.ring_hotkey, c.buff_hotkey):
                # the ring goes back on mid-fight too (owner 2026-11-28)
                continue  # doc: docs/prs/near-targeting.md#haste-in-fight
            if on and need and now >= self._next_press_at.get(key, float("-inf")):
                if key == c.food_hotkey and self._food_presses >= FOOD_TRIES:
                    # doc: docs/prs/near-targeting.md#food-pause
                    logger.warning(
                        "extras: still hungry after %d food presses (out of food?), food paused",
                        FOOD_TRIES,
                    )
                    self.config = replace(c, food=False)
                    continue
                return key
        return None

    def pressed(self, key: str) -> None:
        # doc: docs/prs/random-delays.md#spread
        self._next_press_at[key] = self._clock() + random_delay(PRESS_GAP)
        if self.config.food and key == self.config.food_hotkey:
            self._food_presses += 1
        if self.config.buff and key == self.config.buff_hotkey:
            self._buff_presses += 1
            logger.info("extras: buff potion (%s), press %d", key, self._buff_presses)
            if self._buff_presses >= BUFF_TRIES:
                logger.warning(
                    "extras: no buff icon after %d presses (out of potions?), next try in %.0f min",
                    BUFF_TRIES,
                    BUFF_REST_SECONDS / 60,
                )
                self._buff_presses = 0
                self._next_press_at[key] = self._clock() + BUFF_REST_SECONDS

    def screenshot(self) -> None:
        """Save a screenshot of the client window (never raises)."""
        if self._grab is None:
            return
        try:
            logger.warning("screenshot saved: %s", save_screenshot(self._grab()))
        except Exception:  # noqa: BLE001
            logger.exception("screenshot failed")
