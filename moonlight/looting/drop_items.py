"""Drop unwanted items: drag each picked item out of the open backpacks.

A free account has no loot sorting, so the owner picks the items to throw
away (Cavebot tab, Settings: "+" cuts each item's picture). Every 20-60 s
(random), once the mouse is free and no town action is on, a round starts:
also with monsters in view and between a fight's clicks (owner 2026-11-27:
the mouse sat idle while the items waited for an empty battle list).
Each round looks left and right of the game window (both side panels hold
backpacks) for every picture. Each found item is dragged (a whole stack moves in one drag) to a
random free walkable sqm within 2 of the character. If the item is still in
the same place 0.6 s later, another free sqm is tried, 3 tries in all. With
no free sqm the round ends and the next timer tries again.

# doc: docs/prs/drop-items.md#drop-items
"""

from __future__ import annotations

import contextlib
import difflib
import functools
import logging
import random
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np

from moonlight.core.hand import Hand, Send
from moonlight.core.state import WorldState
from moonlight.hardware.input import ClickSide, InputBackend
from moonlight.looting.item_catalogue import (
    back_up,
    item_names,
    item_pictures,
    prune_backups,
    read_names,
    write_names,
)
from moonlight.perception import gear
from moonlight.perception.corpses import slot_ring
from moonlight.perception.creatures import PLAYER_SLOT

__all__ = [
    "DEPOSITING_FILE",
    "DROPPING_FILE",
    "DROP_ITEMS_DIR",
    "profile_lists_dir",
    "DropItems",
    "deposit_pictures",
    "depositing",
    "drop_pictures",
    "dropping",
    "find_item",
    "find_items",
    "free_drop_slots",
    "retire_clipped_pictures",
    "set_depositing",
    "set_dropping",
]

#: The picked item pictures, ``<name>.png``, in the profiles folder.
DROP_ITEMS_DIR = "drop_items"
#: A round starts this many seconds (random in between) after the last one.
ROUND_EVERY_SECONDS = (20.0, 60.0)
#: Under this free capacity (oz) a round starts at once, also mid-fight ...
ALMOST_FULL_CAP = 5
#: ... the cap read at most every this many seconds (owner 2026-12-04).
CAP_LOOK_EVERY_SECONDS = 1.0
#: Items land at most this many sqm from the character.
DROP_REACH = 2
#: Sqm tried for one item before it is left for this round.
TRIES_PER_ITEM = 3
#: Seconds after a drag before the backpacks are looked at again.
LOOK_AGAIN_SECONDS = 0.6
#: Seconds (random in between) from one drag's end to the next queued drag:
#: back to back was way too fast (owner 2026-11-28); about twice the old pace.
DRAG_GAP_SECONDS = (0.9, 1.4)
#: An item found within this many pixels of where it was dragged from did not move.
SAME_SPOT_PIXELS = 3

log = logging.getLogger(__name__)

Point = tuple[int, int]


#: The names on the drop list, one per line, in the drop items folder.
DROPPING_FILE = "dropping.txt"
#: The names a ``deposit`` puts in the depot, one per line, same folder.
DEPOSITING_FILE = "depositing.txt"


def profile_lists_dir(base: Path, profile: str) -> Path:
    """The drop and deposit lists of *profile*: ``base/profiles/<profile>``.

    Each profile keeps its own lists (owner 2026-12-02). A profile without
    them yet starts from the lists all profiles shared before.
    """
    folder = base / "profiles" / profile
    if not folder.exists():
        folder.mkdir(parents=True)
        for name in (DROPPING_FILE, DEPOSITING_FILE):
            if (base / name).exists():
                shutil.copy2(base / name, folder / name)
    return folder


def dropping(folder: Path) -> list[str]:
    """The item names on the drop list."""
    return read_names(folder / DROPPING_FILE)


def set_dropping(folder: Path, names: list[str]) -> None:
    """Save the drop list (unique names, in order)."""
    write_names(folder / DROPPING_FILE, names)


def depositing(folder: Path) -> list[str]:
    """The item names on the deposit list."""
    return read_names(folder / DEPOSITING_FILE)


def set_depositing(folder: Path, names: list[str]) -> None:
    """Save the deposit list (unique names, in order)."""
    write_names(folder / DEPOSITING_FILE, names)


def drop_pictures(folder: Path) -> list[Path]:
    """Every picture (all looks) of the items on the drop list."""
    return [p for name in dropping(folder) for p in item_pictures(name)]


def deposit_pictures(folder: Path) -> list[Path]:
    """Every picture (all looks) of the items on the deposit list."""
    return [p for name in depositing(folder) for p in item_pictures(name)]


def retire_clipped_pictures(folder: Path) -> None:
    """Rename the list entries to the client's item names, move the old clipped
    pictures into a backup (owner 2026-12-02: the client's own pictures replace
    them) and delete backups older than a week."""
    clips = sorted(folder.glob("*.png"))
    if clips:
        for read, write in ((dropping, set_dropping), (depositing, set_depositing)):
            write(folder, [client_name(name, folder / f"{name}.png") for name in read(folder)])
        back_up(clips, folder)
    prune_backups(folder)


def client_name(name: str, clip: Path) -> str:
    """The client's name of the item an old list entry *name* (clipped at *clip*)
    stands for: the item whose picture holds the clip exactly, else *name* without
    a number or plural "s" when that is an item, else *name* as is."""
    known = item_names()
    if name in known:
        return name
    loaded = _load(clip) if clip.exists() else None
    if loaded is not None:
        exact = []
        for other in known:
            for path in item_pictures(other):
                frame = _padded(path)
                found = None if frame is None else _scores(frame, clip)
                if found is not None and float(np.nanmin(found[0])) == 0.0:
                    exact.append(other)
                    break
        if exact:
            return difflib.get_close_matches(name, exact, 1, 0.0)[0]
    plain = name.rstrip("0123456789").strip()
    for guess in (plain, plain.removesuffix("s"), plain.replace("-", " ")):
        if guess in known:
            return guess
    return name


@functools.cache
def _padded(path: Path, pad: int = 8, gray: int = 64) -> np.ndarray | None:
    """A client picture drawn on a plain gray slot, *pad* px all round."""
    raw = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if raw is None or raw.ndim != 3 or raw.shape[2] != 4:
        return None
    h, w = raw.shape[:2]
    slot = np.full((h + 2 * pad, w + 2 * pad, 3), gray, np.uint8)
    rgb = cv2.cvtColor(raw, cv2.COLOR_BGRA2RGB)
    slot[pad : pad + h, pad : pad + w] = np.where(raw[:, :, 3:] > 0, rgb, gray)
    return slot


#: Largest squared colour difference per pixel and channel of the item's body that is
#: still the item. Live 2026-11-21: the clipped items 0..6, the closest other item
#: 282. The old grey 0.8 match threw away an item that was not on the list.
DROP_MATCH_MAX = 50.0
#: The stack count's corner, left out of the match: rows from this share down ...
_COUNT_TOP = 0.6
#: ... and columns from this share right ...
_COUNT_LEFT = 0.35
#: ... from this share for a stack picture: "100" is three digits wide and
#: covered the item past 0.35 (owner 2026-12-06: arrows by 100 never dropped).
_COUNT_LEFT_STACK = 0.15


def _count_left(path: Path) -> float:
    """Where the count corner starts for the picture at *path* (``<id>_<count>``: a stack)."""
    return _COUNT_LEFT_STACK if "_" in path.stem else _COUNT_LEFT


#: An item pixel: channels this far apart (the slot is gray) ...
_ITEM_SATURATION = 12
#: ... or this bright (the slot is darker).
_ITEM_BRIGHT = 150
#: Fewer item pixels than this: the whole picture is matched.
_ITEM_MIN_PIXELS = 30


#: Share of the picture's empty pixels (count corner left out) that may look like an
#: item. A burnt torch (70 dark pixels) fit inside a sword ring and rainbow waffles
#: and threw them away (owner 2026-12-02); around a real item the slot is plain.
_EMPTY_MAX_ITEM_SHARE = 0.1
#: The slot's usual colour (tinted by the item's value) is no brighter than this ...
_SLOT_MAX_BRIGHT = 150
#: ... and its pixels stray from it by at most this much.
_SLOT_MAX_OFF = 50
#: Pixels at the slot's edge left out.
_SLOT_EDGE = 3


def _empty_is_plain(frame: np.ndarray, x: int, y: int, path: Path) -> bool:
    """True when the pixels around the item at (x, y) (top-left) are plain slot."""
    raw = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if raw is None or raw.ndim != 3 or raw.shape[2] != 4:
        return True  # an old clip holds its slot already
    h, w = raw.shape[:2]
    empty = raw[:, :, 3] == 0
    empty[int(h * _COUNT_TOP) :, int(w * _count_left(path)) :] = False
    # The slot's edge may be drawn over (a green frame around a hovered slot).
    empty[:_SLOT_EDGE], empty[-_SLOT_EDGE:] = False, False
    empty[:, :_SLOT_EDGE], empty[:, -_SLOT_EDGE:] = False, False
    if not empty.any():
        return True
    px = frame[y : y + h, x : x + w].astype(np.int32)[empty]
    # Slots are dark and even but not always gray (a green-tinted slot held a
    # swampling club that was then never deposited, 2026-12-02).
    middle = np.median(px, axis=0)
    if middle.max() > _SLOT_MAX_BRIGHT:
        return False
    off = np.abs(px - middle).max(axis=1) > _SLOT_MAX_OFF
    return float(off.mean()) <= _EMPTY_MAX_ITEM_SHARE


#: Per picture file: (mtime, mask, mask * picture, sum of mask * picture², kept count).
_PICTURES: dict[Path, tuple[float, np.ndarray, np.ndarray, float, int]] = {}


def _load(path: Path) -> tuple[np.ndarray, np.ndarray] | None:
    """The item picture at *path* as RGB and the pixels of the item itself.

    A client picture (RGBA) keeps its opaque pixels. An old clipped one (the
    frame's RGB as is) keeps its coloured or bright pixels: the slot behind is
    plain gray, lighter or darker by backpack (2026-11-22: a torch clipped on a
    lighter slot never matched). The stack count's corner is left out.
    """
    raw = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if raw is None or raw.ndim != 3:
        return None
    if raw.shape[2] == 4:
        pic = cv2.cvtColor(raw, cv2.COLOR_BGRA2RGB)
        keep = raw[:, :, 3] > 0
    else:
        pic = raw
        px = pic.astype(np.int32)
        spread = px.max(axis=2) - px.min(axis=2)
        keep = (spread > _ITEM_SATURATION) | (px.max(axis=2) >= _ITEM_BRIGHT)
    h, w = pic.shape[:2]
    left = _count_left(path)
    keep[int(h * _COUNT_TOP) :, int(w * left) :] = False
    if keep.sum() < _ITEM_MIN_PIXELS:  # a plain gray item: the whole picture
        keep[:] = raw.shape[2] != 4 or raw[:, :, 3] > 0
        keep[int(h * _COUNT_TOP) :, int(w * left) :] = False
    if not keep.any():
        # Drawn only in the count's corner (silky tapestry): with nothing to compare it
        # "matched" the top bar, and the mouse there hid the mana bar (2026-12-29).
        keep = raw[:, :, 3] > 0 if raw.shape[2] == 4 else np.ones((h, w), bool)
    if not keep.any():
        return None  # a blank picture shows no item
    return pic, keep


def _picture(path: Path) -> tuple[np.ndarray, np.ndarray, float, int] | None:
    """The item at *path* as a float mask, the masked picture, Σ mask·pic² and the
    masked value count, cached until the file changes."""
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    cached = _PICTURES.get(path)
    if cached is not None and cached[0] == mtime:
        return cached[1:]
    loaded = _load(path)
    if loaded is None:
        return None
    pic, keep = loaded
    mask = np.repeat(keep[:, :, None], 3, axis=2).astype(np.float32)
    masked = mask * pic.astype(np.float32)
    entry = (mtime, mask, masked, float((masked * pic).sum()), int(mask.sum()))
    _PICTURES[path] = entry
    return entry[1:]


#: Per thread: inside :func:`one_look`, the last frame :func:`_scores` was given,
#: as float32 and squared.
_FLOATS = threading.local()


@contextlib.contextmanager
def one_look() -> Iterator[None]:
    """Searches for many pictures in frames nobody changes meanwhile: each frame is
    made float32 and squared once, not once a picture (a look over ~40 pictures
    made both again for each, numpy holding the GIL the tick needs)."""
    _FLOATS.on, _FLOATS.kept = True, []
    try:
        yield
    finally:
        _FLOATS.on, _FLOATS.kept = False, []


def _as_float(frame: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """*frame* as float32 and squared (kept for the same frame within :func:`one_look`)."""
    kept: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = getattr(_FLOATS, "kept", [])
    for seen, image, squared in kept:
        if seen is frame:
            return image, squared
    image = frame.astype(np.float32)
    squared = image * image
    if getattr(_FLOATS, "on", False):
        kept[:] = [*kept[-1:], (frame, image, squared)]  # both side panels of a look
    return image, squared


def _scores(frame: np.ndarray, path: Path) -> tuple[np.ndarray, int, int] | None:
    """Per-pixel match of the item at *path* in *frame* (mean squared difference), w, h.

    Σ m(I-T)² = Σ m·I² - 2 Σ (m·T)·I + Σ m·T²: two plain correlations, far
    faster than OpenCV's masked match (a look over 44 items froze the bot for
    up to 2.7 s, 2026-11-26).
    """
    picture = _picture(path)
    if picture is None:
        return None
    mask, masked, sum_t2, count = picture
    h, w = mask.shape[:2]
    if h > frame.shape[0] or w > frame.shape[1]:
        return None
    image, squared = _as_float(frame)
    i2 = cv2.matchTemplate(squared, mask, cv2.TM_CCORR)
    it = cv2.matchTemplate(image, masked, cv2.TM_CCORR)
    scores = np.maximum(i2 - 2.0 * it + sum_t2, 0.0)
    return scores / float(max(count, 1)), w, h


def find_item(frame: np.ndarray, path: Path) -> Point | None:
    """Centre of the item pictured at *path* in *frame* (RGB), or None.

    Strict on purpose: a wrong match throws an item away. Compared in colour,
    the stack count's corner left out (it changes as the stack does).
    """
    found = _scores(frame, path)
    if found is None:
        return None
    scores, w, h = found
    _, _, (x, y), _ = cv2.minMaxLoc(scores)
    if scores[y, x] > DROP_MATCH_MAX or not _empty_is_plain(frame, x, y, path):
        return None
    return x + w // 2, y + h // 2


def find_items(frame: np.ndarray, path: Path) -> list[Point]:
    """Centre of every slot in *frame* holding the item at *path* (as :func:`find_item`)."""
    found = _scores(frame, path)
    if found is None:
        return []
    scores, w, h = found
    hits = (scores <= DROP_MATCH_MAX).astype(np.uint8)
    n, labels = cv2.connectedComponents(hits)
    spots = []
    for label in range(1, n):
        ys, xs = np.nonzero(labels == label)
        best = int(np.argmin(scores[ys, xs]))
        x, y = int(xs[best]), int(ys[best])
        if _empty_is_plain(frame, x, y, path):
            spots.append((x + w // 2, y + h // 2))
    return spots


def count_items(frame: np.ndarray, path: Path) -> int:
    """How many slots in *frame* hold the item at *path*."""
    return len(find_items(frame, path))


def free_drop_slots(
    snap: WorldState, walkable: Callable[[int, int, int], bool] | None
) -> list[Point]:
    """Screen slots within ``DROP_REACH`` of the character an item can land on.

    The character's own sqm too (items dropped while walking), not one a
    creature stands on, and (with the walk map and a known position) not a wall or a floor change.
    """
    pc, pr = PLAYER_SLOT
    pos = snap.position
    taken = set(snap.creature_slots)
    slots = []
    for dx in range(-DROP_REACH, DROP_REACH + 1):
        for dy in range(-DROP_REACH, DROP_REACH + 1):
            slot = (pc + dx, pr + dy)
            if slot in taken and (dx, dy) != (0, 0):
                continue
            if walkable is not None and pos.x and not walkable(pos.x + dx, pos.y + dy, pos.z):
                continue
            slots.append(slot)
    return slots


class DropItems:
    """Drops the picked items, one wire command per :meth:`step`."""

    #: :meth:`drop_all` asked for a round that runs even while the route stands.
    dropping_all = False

    def __init__(
        self,
        input: InputBackend,
        to_wire: Callable[[Point], Point],
        grab: Callable[[], np.ndarray],
        game_region: tuple[int, int, int, int],
        pictures: Callable[[], list[Path]],
        walkable: Callable[[int, int, int], bool] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
        background: bool = False,
        free_cap: Callable[[], int | None] | None = None,
    ) -> None:
        #: *background*: the backpack look runs on a worker thread (a look over
        #: every picture takes about a second; the loop walks on meanwhile).
        self._pool = ThreadPoolExecutor(1, "drop-look") if background else None
        self._look: Future[list[tuple[Path, Point]]] | None = None
        self._input = input
        self._to_wire = to_wire
        self._grab = grab
        self._game_region = game_region
        #: The pictures of the items to drop (read each look: the list may change).
        self.pictures = pictures
        self._walkable = walkable
        self._clock = clock
        self._rng = rng or random.Random()
        self._next_round_at = clock() + self._rng.uniform(*ROUND_EVERY_SECONDS)
        #: Reads the "Cap:" number (oz); None when it does not read.
        self._free_cap = free_cap
        self._cap_looked_at = float("-inf")
        #: This fight already had its round.
        self._fight_round_done = False
        self.in_round = False
        #: The drag's wire commands still to send.
        self._sends: list[Callable[[], None]] = []
        self._look_again_at = float("-inf")
        #: The item being dragged and where it was, checked before the button goes down.
        self._dragged: tuple[Path, Point] | None = None
        #: Items from the last look still to drag, the last backpack slot first.
        self._queue: list[tuple[Path, Point]] = []
        #: Per item (and spot) this round: the sqm tried.
        self._tries: dict[tuple[Path, Point], list[Point]] = {}
        #: Items left alone this round (no sqm took them).
        self._left: list[tuple[Path, Point]] = []
        #: The loop's hand (who holds the mouse); None: always free.
        self.hand: Hand | None = None

    @property
    def mid_drag(self) -> bool:
        """True while a drag's commands are still to send: it must not be cut off."""
        return bool(self._sends)

    @property
    def releasing(self) -> bool:
        """True when the drag's next command lets the button up: the walk stops
        for it (owner 2026-11-28: items dropped mid-step stayed in the backpack)."""
        return bool(self._sends) and self._sends[0] == self._release

    def _release(self) -> None:
        self._input.mouse_up(ClickSide.LEFT)

    def due(self, snap: WorldState) -> bool:
        """True while a round runs, when its timer is up, or once as a fight
        starts (owner 2026-11-28: drop at once when a fight starts)."""
        if self.in_round or self._clock() >= self._next_round_at:
            return True
        if self._almost_full():
            self._next_round_at = self._clock()  # stays due until the round runs
            return True
        fighting = self.hand is not None and not self.hand.moving and bool(snap.monsters)
        if not fighting:
            self._fight_round_done = False
        return fighting and not self._fight_round_done

    def _almost_full(self) -> bool:
        """Free cap under ALMOST_FULL_CAP: a round now, in fights too (owner
        2026-12-04; the script that drops waits out fights)."""
        now = self._clock()
        if self._free_cap is None or now - self._cap_looked_at < CAP_LOOK_EVERY_SECONDS:
            return False
        self._cap_looked_at = now
        cap = self._free_cap()
        return cap is not None and cap < ALMOST_FULL_CAP

    # doc: docs/prs/drop-items.md#drop-items
    def wants(self, snap: WorldState) -> bool:
        """The loop's claim: a round is due and may run now.

        A round starts only while the mouse is free (no click in flight and
        no cavebot drag, typing or NPC talk) and no corpse ring waits: items
        dropped next to the player covered the corpse's ring and it was never
        looted (2026-11-21). Never next to a rope spot or stairs, unless a
        drag is half sent. A drop never stops the walk (owner 2026-11-28): while
        the route walks to a waypoint that is not plain walking, the round waits
        (the drag half sent is finished first); in fights and while the
        character stands anyway it runs.
        """
        if not self.due(snap):
            return False
        hand = self.hand
        if hand is None:
            return True
        if not self.in_round and (hand.loot_pending(snap) or hand.busy):
            return False
        if self.mid_drag:
            return True
        if hand.moving and not hand.walking_on and not self.dropping_all:
            return False  # the walk would stop: the round waits
        return not hand.near_floor_change

    def act(self, snap: WorldState, send: Send) -> None:
        """One round step. Plain walking goes on while the items drop (owner
        2026-11-26); a waypoint that needs the mouse or a stop waits for the
        round's end."""
        hand = self.hand
        walking = hand is not None and hand.walking_on and not self.releasing
        if hand is not None and not walking:
            hand.release_walk_key()
        if self.releasing and snap.game_view_sliding:
            return  # still mid-step: the item would stay; let go once the view stands
        send(lambda: self.step(snap))
        if hand is None:
            return
        if walking:
            hand.walk(snap)
        elif not self.in_round:
            hand.resume()  # drop time is not "stuck"

    def step(self, snap: WorldState) -> None:
        """Send one command of the drag, start the next queued item, or look again.

        One look finds every picked item; they are dragged one after another,
        the last backpack slot first, so a drop never shifts an item still to
        drag (owner 2026-11-28: one drop per 2-3 s was too slow). Before each
        drag a quick check makes sure the item is still there; the next look
        (after the queue) retries what stayed.
        """
        now = self._clock()
        if not self.in_round:
            self.in_round, self._left, self._dragged, self._queue = True, [], None, []
            self._tries = {}
        if self._sends and self._sends[0] == self._check:
            self._sends.pop(0)
            if not self._still_there():
                path, item = self._dragged if self._dragged else (Path("?"), (0, 0))
                log.warning("drop: %s moved before the drag, not dragged; looking again", path.stem)
                self._sends, self._dragged, self._queue = [], None, []
                self._look_again_at = now + LOOK_AGAIN_SECONDS
            return
        if self._sends:
            dropped = getattr(self._input, "dropped", 0)
            self._sends[0]()
            if getattr(self._input, "dropped", 0) == dropped:  # the rate limit kept it
                self._sends.pop(0)
            if not self._sends:
                gap = self._rng.uniform(*DRAG_GAP_SECONDS)
                self._look_again_at = now + (gap if self._queue else LOOK_AGAIN_SECONDS)
            return
        if now < self._look_again_at:
            return
        if not self._queue:
            if self._pool is not None:
                if self._look is None:
                    self._look = self._pool.submit(self._find_all_in, self._grab())
                if not self._look.done():
                    return  # the look runs on: walking goes on
                found_all = self._look.result()
                self._look = None
            else:
                found_all = self._find_all_in(self._grab())
            for found in found_all:
                tried = self._tries.get(self._key(found), [])
                if len(tried) >= TRIES_PER_ITEM:
                    log.warning("drop: %s stayed after %d tries, left", found[0].stem, len(tried))
                    self._left.append(found)
                else:
                    self._queue.append(found)
            self._queue.sort(key=lambda f: (f[1][1], f[1][0]), reverse=True)
            if not self._queue:
                self._end_round(now)
                return
        found = self._queue.pop(0)
        tried = self._tries.setdefault(self._key(found), [])
        slots = [s for s in free_drop_slots(snap, self._walkable) if s not in tried]
        if not slots:
            log.info("drop: no free sqm within %d, next round", DROP_REACH)
            self._end_round(now)
            return
        slot = self._rng.choice(slots)
        tried.append(slot)
        self._dragged = found
        path, item = found
        a, b = self._to_wire(item), self._to_wire(slot_ring(self._game_region, slot).point)
        send = self._input
        self._sends = [
            lambda: send.mouse_to(*a),
            self._check,  # the backpack may have changed since the look: same item still there?
            lambda: send.mouse_down(ClickSide.LEFT),
            lambda: send.mouse_to(*b),
            self._release,
        ]
        dx, dy = slot[0] - PLAYER_SLOT[0], slot[1] - PLAYER_SLOT[1]
        log.info("drop: %s -> (%d, %d)", path.stem, snap.position.x + dx, snap.position.y + dy)

    def _key(self, found: tuple[Path, Point]) -> tuple[Path, Point]:
        """The tries key of *found*: an earlier key at the same spot, else its own."""
        for key in self._tries:
            if self._same(found, key):
                return key
        return found

    def _check(self) -> None:
        """A marker in the drag: :meth:`step` checks the item before the button goes down."""

    def _still_there(self) -> bool:
        """The dragged item is still at its spot in a fresh grab (a loot press or a used
        item moves the backpack's items; the wrong one would be thrown away)."""
        if self._dragged is None:
            return False
        path, (x, y) = self._dragged
        frame = gear.hide_worn(self._grab())
        loaded = _load(path)
        if frame is None or loaded is None:
            return False
        h, w = loaded[0].shape[:2]
        pad = SAME_SPOT_PIXELS
        top, left = max(0, y - h // 2 - pad), max(0, x - w // 2 - pad)
        spot = find_item(np.ascontiguousarray(frame[top : y + h, left : x + w]), path)
        return spot is not None and abs(left + spot[0] - x) <= pad and abs(top + spot[1] - y) <= pad

    def start_now(self) -> None:
        """Start a round as soon as no monster is in the battle list (``bot.drop_items``)."""
        self._next_round_at = self._clock()

    def drop_all(self) -> None:
        """A round now that runs while the cavebot waits (``deposit``: owner
        2026-11-28, drop the throwaway items before depositing);
        :attr:`dropping_all` stays True until it ends."""
        self.dropping_all = True
        self.start_now()

    def _end_round(self, now: float, wait: bool = True) -> None:
        self.in_round = False
        self.dropping_all = False
        self._fight_round_done = True
        self._next_round_at = now + (self._rng.uniform(*ROUND_EVERY_SECONDS) if wait else 0.0)

    def _find_all_in(self, frame: np.ndarray) -> list[tuple[Path, Point]]:
        """Every slot of every picked item in the side panels (left and right of
        the game window) in *frame*, not left this round (also run on the worker thread).

        Every slot, not the best match per picture: 2026-12-03 with 17 torches,
        the next torch slid into the dragged one's slot, looked like it stayed,
        and after 3 such "tries" the rest were left. Dragged last slot first,
        no drop moves a slot still queued. The worn items are never looked at.
        """
        hidden = gear.hide_worn(frame)
        if hidden is None:
            log.warning("drop: the inventory panel is not on screen, nothing dropped")
            return []
        frame = hidden
        left_end = self._game_region[0]
        right = left_end + self._game_region[2]
        sides = [(np.ascontiguousarray(frame[:, right:]), right)]
        if left_end > 0:  # owner 2026-12-04: backpacks open in the left panel too
            sides.append((np.ascontiguousarray(frame[:, :left_end]), 0))
        with one_look():
            return self._found_in(sides)

    def _found_in(self, sides: list[tuple[np.ndarray, int]]) -> list[tuple[Path, Point]]:
        found: list[tuple[Path, Point]] = []
        for path in self.pictures():
            for side, x0 in sides:
                for at in find_items(side, path):
                    item = (path, (at[0] + x0, at[1]))
                    if any(self._same(item, left) for left in self._left):
                        continue
                    if any(
                        abs(item[1][0] - f[1][0]) <= SAME_SPOT_PIXELS
                        and abs(item[1][1] - f[1][1]) <= SAME_SPOT_PIXELS
                        for f in found
                    ):
                        continue  # two looks of one item: one drag
                    found.append(item)
        return found

    @staticmethod
    def _same(a: tuple[Path, Point], b: tuple[Path, Point]) -> bool:
        (path_a, (xa, ya)), (path_b, (xb, yb)) = a, b
        return path_a == path_b and max(abs(xa - xb), abs(ya - yb)) <= SAME_SPOT_PIXELS
