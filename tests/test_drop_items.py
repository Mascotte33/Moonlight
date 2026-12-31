"""Drop items: picked pictures leave the backpacks for a free sqm within 2."""

# doc: docs/prs/drop-items.md#drop-items

from __future__ import annotations

import random
from pathlib import Path

import cv2
import numpy as np
import pytest

from moonlight.core.state import Monster, Position, WorldState
from moonlight.looting.drop_items import (
    DropItems,
    free_drop_slots,
)
from moonlight.perception import gear
from moonlight.perception.cap import CapReader

GRID = (0, 0, 150, 110)  # 10 px sqm; the backpacks are right of x 150
BOOTS_AT = (200, 40)  # top-left of the boots in the frame


@pytest.fixture(autouse=True)
def _nothing_worn(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """These small frames have no inventory panel (tests marked by name keep the real one)."""
    if "worn" not in request.node.name:
        monkeypatch.setattr(gear, "hide_worn", lambda frame: frame)


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Input:
    def __init__(self) -> None:
        self.sent: list[tuple[object, ...]] = []

    def mouse_to(self, x: int, y: int) -> None:
        self.sent.append(("to", x, y))

    def mouse_down(self, side: object) -> None:
        self.sent.append(("down",))

    def mouse_up(self, side: object) -> None:
        self.sent.append(("up",))


def boots(tmp_path: Path) -> np.ndarray:
    picture = np.random.default_rng(1).integers(0, 255, (16, 16, 3), dtype=np.uint8)
    cv2.imwrite(str(tmp_path / "leather boots.png"), picture)
    return picture


def frame_with(picture: np.ndarray | None) -> np.ndarray:
    frame = np.zeros((120, 300, 3), np.uint8)
    if picture is not None:
        x, y = BOOTS_AT
        frame[y : y + 16, x : x + 16] = picture
    return frame


def snap(monsters: int = 0) -> WorldState:
    s = WorldState.default()
    s.position = Position(100, 100, 7)
    s.monsters = [Monster("Rat", 100.0, battle_list_row=i) for i in range(monsters)]
    return s


def dropper(tmp_path: Path, frames: list[np.ndarray], clock: Clock, inp: Input) -> DropItems:
    def grab() -> np.ndarray:
        return frames[0] if len(frames) == 1 else frames.pop(0)

    return DropItems(
        inp,  # type: ignore[arg-type]
        lambda point: point,
        grab,
        GRID,
        lambda: sorted(tmp_path.glob("*.png")),
        clock=clock,
        rng=random.Random(0),
    )


def run_round(drop: DropItems, clock: Clock, state: WorldState, ticks: int = 40) -> None:
    for _ in range(ticks):
        if not drop.due(state):
            return
        drop.step(state)
        clock.now += 0.05


def test_free_slots_are_within_2_with_mine_and_skip_creatures_and_walls() -> None:
    state = snap()
    state.creature_slots = ((8, 5),)
    slots = free_drop_slots(state, lambda x, y, z: x != 98)  # a wall 2 west
    assert (7, 5) in slots and (8, 5) not in slots  # my own sqm: items drop while walking
    assert all(abs(c - 7) <= 2 and abs(r - 5) <= 2 for c, r in slots)
    assert not any(c == 5 for c, _ in slots)
    assert len(slots) == 25 - 1 - 5


def test_waits_1_to_3_minutes_even_with_monsters_in_view(tmp_path: Path) -> None:
    clock = Clock()
    drop = dropper(tmp_path, [frame_with(None)], clock, Input())
    assert not drop.due(snap())
    clock.now = 180.0
    assert drop.due(snap(monsters=1))  # owner 2026-11-27: no wait for an empty battle list
    assert drop.due(snap())


def test_drags_the_item_to_a_free_sqm_and_ends_when_it_is_gone(tmp_path: Path) -> None:
    picture = boots(tmp_path)
    clock, inp = Clock(), Input()
    # the look, the check before the drag, then gone
    frames = [frame_with(picture), frame_with(picture), frame_with(None)]
    drop = dropper(tmp_path, frames, clock, inp)
    clock.now = 180.0
    run_round(drop, clock, snap())
    assert not drop.in_round
    assert [s[0] for s in inp.sent] == ["to", "down", "to", "up"]
    assert inp.sent[0][1:] == (BOOTS_AT[0] + 8, BOOTS_AT[1] + 8)  # the item's middle
    _, x, y = inp.sent[2]
    assert isinstance(x, int) and isinstance(y, int)
    assert x < 150 and abs(x - 75) <= 20 and abs(y - 55) <= 20  # within 2 sqm of me


def test_an_item_that_stays_gets_3_sqm_then_is_left(tmp_path: Path) -> None:
    picture = boots(tmp_path)
    clock, inp = Clock(), Input()
    drop = dropper(tmp_path, [frame_with(picture)], clock, inp)
    clock.now = 180.0
    run_round(drop, clock, snap(), ticks=200)
    assert not drop.in_round
    targets = [s[1:] for s in inp.sent[2::4]]
    assert len(targets) == 3 and len(set(targets)) == 3


def test_with_every_sqm_around_taken_my_own_is_left() -> None:
    state = snap()
    state.creature_slots = tuple((7 + dx, 5 + dy) for dx in range(-2, 3) for dy in range(-2, 3))
    assert free_drop_slots(state, None) == [(7, 5)]


def test_a_monster_mid_round_does_not_stop_it(tmp_path: Path) -> None:
    picture = boots(tmp_path)
    clock, inp = Clock(), Input()
    frames = [frame_with(picture), frame_with(picture), frame_with(None)]
    drop = dropper(tmp_path, frames, clock, inp)
    clock.now = 180.0
    drop.step(snap())  # the first look starts a drag
    run_round(drop, clock, snap(monsters=2))
    assert [s[0] for s in inp.sent] == ["to", "down", "to", "up"]
    assert not drop.in_round  # ended because the item is gone, not for the monsters


def test_the_lists_hold_names_and_match_every_look(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from moonlight.looting import drop_items
    from moonlight.looting.drop_items import depositing, dropping, set_depositing, set_dropping

    set_dropping(tmp_path, ["fish", "boots", "fish"])
    assert dropping(tmp_path) == ["fish", "boots"]  # no duplicates
    set_depositing(tmp_path, ["fish"])
    assert depositing(tmp_path) == ["fish"]  # one item may be on both lists
    looks = {"fish": [Path("a.png"), Path("b.png")], "boots": [Path("c.png")]}
    monkeypatch.setattr(drop_items, "item_pictures", lambda name: looks.get(name, []))
    assert drop_items.drop_pictures(tmp_path) == [Path("a.png"), Path("b.png"), Path("c.png")]
    assert drop_items.deposit_pictures(tmp_path) == [Path("a.png"), Path("b.png")]


def test_old_clipped_pictures_go_to_a_backup_kept_a_week(tmp_path: Path) -> None:
    import os
    import time

    from moonlight.looting.drop_items import retire_clipped_pictures

    (tmp_path / "boots.png").write_bytes(b"x")
    retire_clipped_pictures(tmp_path)
    (backup,) = tmp_path.glob("backup-*")
    assert (backup / "boots.png").exists() and not (tmp_path / "boots.png").exists()
    week_ago = time.time() - 8 * 86400
    os.utime(backup, (week_ago, week_ago))
    retire_clipped_pictures(tmp_path)
    assert not backup.exists()


def test_a_client_picture_matches_by_its_opaque_pixels(tmp_path: Path) -> None:
    from moonlight.looting.drop_items import find_item

    rgba = np.zeros((32, 32, 4), np.uint8)
    rgba[4:20, 6:22, :3] = np.random.default_rng(3).integers(0, 255, (16, 16, 3))
    rgba[4:20, 6:22, 3] = 255
    cv2.imwrite(str(tmp_path / "gem.png"), cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
    frame = np.full((80, 80, 3), 70, np.uint8)  # a gray slot behind the item
    frame[30:62, 20:52] = np.where(rgba[:, :, 3:] > 0, rgba[:, :, :3], 70)
    assert find_item(frame, tmp_path / "gem.png") == (36, 46)


def test_only_the_clipped_item_itself_is_found(tmp_path: Path) -> None:
    # 2026-11-21: the grey 0.8 match threw away an item that was not on the list.
    from moonlight.looting.drop_items import find_item

    rng = np.random.default_rng(3)
    item = rng.integers(0, 255, (32, 32, 3), np.uint8)
    cv2.imwrite(str(tmp_path / "torch.png"), item)
    frame = np.full((200, 200, 3), 60, np.uint8)
    lookalike = item.copy()
    lookalike[:, :, 0] = 255 - lookalike[:, :, 0]  # same shape, other colours
    frame[20:52, 20:52] = lookalike
    assert find_item(frame, tmp_path / "torch.png") is None
    counted = item.copy()
    counted[24:, 20:] = 255  # another stack count in the corner
    frame[100:132, 100:132] = counted
    assert find_item(frame, tmp_path / "torch.png") == (116, 116)


def test_an_item_that_moved_before_the_drag_is_not_dragged(tmp_path: Path) -> None:
    # 2026-11-21: a loot press or a used item shifted the backpack between the look
    # and the drag, and an item not on the list was thrown away.
    picture = boots(tmp_path)
    clock, inp = Clock(), Input()
    frames = [frame_with(picture), frame_with(None)]  # the look sees it; then it moved
    drop = dropper(tmp_path, frames, clock, inp)
    clock.now = 180.0
    drop.step(snap())  # the look starts a drag
    drop.step(snap())  # the mouse goes to it
    drop.step(snap())  # the check: gone from there
    for _ in range(3):
        drop.step(snap())
    assert [c for c in inp.sent if c[0] != "to"] == []  # never pressed, never dropped


def test_one_look_drags_every_item_last_slot_first(tmp_path: Path) -> None:
    # owner 2026-11-28: one drop per 2-3 s, then back to back was way too fast.
    picture = boots(tmp_path)
    fish = np.random.default_rng(2).integers(0, 255, (16, 16, 3), dtype=np.uint8)
    cv2.imwrite(str(tmp_path / "fish.png"), fish)
    both = frame_with(picture)
    both[80:96, 230:246] = fish
    clock, inp = Clock(), Input()
    frames = [both, both, both, frame_with(None)]  # look, check, check, gone
    drop = dropper(tmp_path, frames, clock, inp)
    clock.now = 180.0
    for _ in range(5):  # the first drag
        drop.step(snap())
    drop.step(snap())
    assert len(inp.sent) == 4  # a pause before the next drag
    clock.now += 1.4  # no new look: the next queued item
    for _ in range(5):
        drop.step(snap())
    presses = [s for s in inp.sent if s[0] == "down"]
    assert len(presses) == 2
    assert inp.sent[0][1:] == (238, 88)  # the fish: the later slot first
    assert inp.sent[4][1:] == (BOOTS_AT[0] + 8, BOOTS_AT[1] + 8)
    run_round(drop, clock, snap())
    assert not drop.in_round


def test_a_fight_start_starts_a_round_once(tmp_path: Path) -> None:
    # owner 2026-11-28: drop at once when a fight starts.
    from types import SimpleNamespace

    clock = Clock()
    drop = dropper(tmp_path, [frame_with(None)], clock, Input())
    drop.hand = SimpleNamespace(moving=False)  # type: ignore[assignment]
    clock.now = 1.0
    assert not drop.due(snap())  # no fight
    assert drop.due(snap(monsters=1))
    run_round(drop, clock, snap(monsters=1))  # nothing to drop: the round ends
    assert not drop.due(snap(monsters=1))  # once per fight
    assert not drop.due(snap())
    assert drop.due(snap(monsters=1))  # the next fight
    drop.in_round = False
    drop.hand = SimpleNamespace(moving=True)  # type: ignore[assignment]
    assert not drop.due(snap())


def test_a_small_picture_inside_another_item_is_not_that_item(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A burnt torch's dark pixels fit inside a sword ring; the ring is kept (2026-12-02)."""
    import cv2 as _cv2
    import numpy as _np

    from moonlight.looting.drop_items import find_item

    torch = _np.zeros((32, 32, 4), _np.uint8)
    torch[10:20, 12:16] = (20, 30, 40, 255)  # BGRA: a small dark stick
    path = tmp_path / "torch.png"
    _cv2.imwrite(str(path), torch)
    slot = _np.full((48, 48, 3), 45, _np.uint8)
    ring = slot.copy()
    ring[8:40, 8:40] = (200, 200, 210)  # a bright item all around ...
    ring[18:28, 20:24] = (40, 30, 20)  # ... holding the torch's pixels (RGB)
    assert find_item(ring, path) is None
    plain = slot.copy()
    plain[18:28, 20:24] = (40, 30, 20)
    assert find_item(plain, path) is not None


def test_an_item_on_a_tinted_framed_slot_is_found(tmp_path) -> None:  # type: ignore[no-untyped-def]
    """A green-tinted slot with a bright frame still holds the item (2026-12-02)."""
    import cv2 as _cv2
    import numpy as _np

    from moonlight.looting.drop_items import find_item

    club = _np.zeros((32, 32, 4), _np.uint8)
    club[6:26, 12:18] = (90, 120, 140, 255)
    path = tmp_path / "club.png"
    _cv2.imwrite(str(path), club)
    frame = _np.full((48, 48, 3), (36, 60, 37), _np.uint8)
    frame[8:40, 8:40] = (30, 140, 30)  # the frame ...
    frame[10:38, 10:38] = (36, 60, 37)  # ... around the tinted slot
    frame[14:34, 20:26] = (140, 120, 90)
    assert find_item(frame, path) is not None


@pytest.mark.parametrize(
    "colour",
    [(120, 120, 120), (30, 200, 30), (40, 90, 230), (170, 50, 220), (230, 200, 40)],
    ids=["gray", "green", "blue", "purple", "yellow"],
)
def test_an_item_with_any_value_frame_is_found(tmp_path, colour) -> None:  # type: ignore[no-untyped-def]
    """The client frames and tints a slot by the item's price on the world (2026-12-02)."""
    import cv2 as _cv2
    import numpy as _np

    from moonlight.looting.drop_items import find_item

    item = _np.zeros((32, 32, 4), _np.uint8)
    item[6:26, 12:18] = (90, 120, 140, 255)
    path = tmp_path / "item.png"
    _cv2.imwrite(str(path), item)
    tint = (0.65 * _np.array((50, 50, 50)) + 0.35 * _np.array(colour)).astype(_np.uint8)
    frame = _np.full((48, 48, 3), 50, _np.uint8)
    frame[8:40, 8:40] = colour
    frame[10:38, 10:38] = tint
    frame[14:34, 20:26] = (140, 120, 90)
    assert find_item(frame, path) is not None


def test_each_profile_starts_from_the_shared_lists_then_keeps_its_own(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from moonlight.looting.drop_items import depositing, dropping, profile_lists_dir, set_dropping

    (tmp_path / "dropping.txt").write_text("torch\n", encoding="utf-8")
    a = profile_lists_dir(tmp_path, "Cave A")
    b = profile_lists_dir(tmp_path, "Cave B")
    assert dropping(a) == dropping(b) == ["torch"] and depositing(a) == []
    set_dropping(a, ["fish"])
    assert dropping(profile_lists_dir(tmp_path, "Cave A")) == ["fish"]
    assert dropping(b) == ["torch"]


def test_one_look_finds_every_slot_of_the_same_item(tmp_path: Path) -> None:
    # 2026-12-03 Swamp Trolls: 17 torches, one found per look; the next torch slid
    # into the dragged one's slot, counted as "stayed" and the rest were left.
    picture = boots(tmp_path)
    slots = [(200, 40), (230, 40), (260, 40)]
    clock, inp = Clock(), Input()

    def grab() -> np.ndarray:
        frame = np.zeros((120, 300, 3), np.uint8)
        left = len(slots) - sum(1 for s in inp.sent if s[0] == "up")
        for x, y in slots[:left]:  # a drop shifts the later slots back
            frame[y : y + 16, x : x + 16] = picture
        return frame

    drop = DropItems(
        inp,  # type: ignore[arg-type]
        lambda point: point,
        grab,
        GRID,
        lambda: sorted(tmp_path.glob("*.png")),
        clock=clock,
        rng=random.Random(0),
    )
    clock.now = 180.0
    run_round(drop, clock, snap(), ticks=400)
    assert not drop.in_round
    downs = [i for i, s in enumerate(inp.sent) if s[0] == "down"]
    assert len(downs) == 3
    assert [inp.sent[i - 1][1:] for i in downs] == [(268, 48), (238, 48), (208, 48)]


def test_backpacks_left_of_the_game_window_are_looked_at_too(tmp_path: Path) -> None:
    # Owner 2026-12-04: backpacks open in the left panel were never emptied.
    picture = boots(tmp_path)
    slots = [(20, 40), (250, 40)]  # left panel, right panel
    clock, inp = Clock(), Input()

    def grab() -> np.ndarray:
        frame = np.zeros((120, 300, 3), np.uint8)
        dropped = sum(1 for s in inp.sent if s[0] == "up")
        for x, y in slots[: len(slots) - dropped]:
            frame[y : y + 16, x : x + 16] = picture
        return frame

    drop = DropItems(
        inp,  # type: ignore[arg-type]
        lambda point: point,
        grab,
        (60, 0, 150, 110),  # game window from x 60 to 210
        lambda: sorted(tmp_path.glob("*.png")),
        clock=clock,
        rng=random.Random(0),
    )
    clock.now = 180.0
    run_round(drop, clock, snap(), ticks=400)
    downs = [i for i, s in enumerate(inp.sent) if s[0] == "down"]
    assert sorted(inp.sent[i - 1][1:] for i in downs) == [(28, 48), (258, 48)]


def test_a_round_starts_at_once_under_5_cap_also_mid_fight(tmp_path: Path) -> None:
    # Owner 2026-12-04: the drop script waits out fights; nearly full must not.
    boots(tmp_path)
    clock, cap = Clock(), [50]
    drop = DropItems(
        Input(),  # type: ignore[arg-type]
        lambda point: point,
        lambda: frame_with(None),
        GRID,
        lambda: sorted(tmp_path.glob("*.png")),
        clock=clock,
        rng=random.Random(0),
        free_cap=lambda: cap[0],
    )
    fight = snap(monsters=2)
    drop._fight_round_done = True  # this fight had its round already
    clock.now = 1.0  # long before the 20-60 s timer
    assert not drop.due(fight)
    cap[0] = 3
    clock.now = 1.5
    assert not drop.due(fight)  # the cap is read once a second
    clock.now = 2.1
    assert drop.due(fight)
    cap[0] = 50
    clock.now = 2.2
    assert drop.due(fight)  # stays due until the round runs


def test_a_stack_of_100_is_found_under_its_wide_count(tmp_path: Path) -> None:
    # Owner 2026-12-06: arrows by 100 were never dropped; "100" covers more of
    # the picture than a one- or two-digit count.
    from moonlight.looting.drop_items import find_item

    rgba = np.random.default_rng(2).integers(60, 255, (32, 32, 4), dtype=np.uint8)
    rgba[:, :, 3] = 255
    path = tmp_path / "3447_50.png"
    cv2.imwrite(str(path), rgba)
    frame = np.full((60, 60, 3), 40, np.uint8)
    frame[10:42, 10:42] = cv2.cvtColor(rgba, cv2.COLOR_BGRA2RGB)
    frame[10 + 21 : 10 + 30, 10 + 6 : 10 + 30] = 255  # the white "100"
    assert find_item(frame, path) == (26, 26)


def corner_picture(path: Path) -> np.ndarray:
    """An item drawn only in the stack count's corner, as the silky tapestry is."""
    rgba = np.zeros((32, 32, 4), np.uint8)
    rgba[21:31, 14:30, :3] = np.random.default_rng(5).integers(80, 255, (10, 16, 3))
    rgba[21:31, 14:30, 3] = 255
    cv2.imwrite(str(path), cv2.cvtColor(rgba, cv2.COLOR_RGBA2BGRA))
    return rgba


def test_an_item_drawn_only_in_the_count_corner_matches_itself_alone(tmp_path: Path) -> None:
    # 2026-12-29: the silky tapestry matched the top bar; the mouse went there and
    # the game's tooltip hid the mana bar, so the bot paused.
    from moonlight.looting.drop_items import find_items

    rgba = corner_picture(tmp_path / "tapestry.png")
    frame = np.full((120, 120, 3), 70, np.uint8)
    assert find_items(frame, tmp_path / "tapestry.png") == []
    frame[60:92, 40:72] = np.where(rgba[:, :, 3:] > 0, rgba[:, :, :3], 70)
    assert find_items(frame, tmp_path / "tapestry.png") == [(56, 76)]


def test_a_blank_picture_never_moves_the_mouse(tmp_path: Path) -> None:
    from moonlight.looting.drop_items import find_item, find_items

    cv2.imwrite(str(tmp_path / "blank.png"), np.zeros((32, 32, 4), np.uint8))
    frame = np.full((120, 300, 3), 70, np.uint8)
    assert find_item(frame, tmp_path / "blank.png") is None
    assert find_items(frame, tmp_path / "blank.png") == []
    clock, inp = Clock(), Input()
    drop = dropper(tmp_path, [frame], clock, inp)
    clock.now = 180.0
    run_round(drop, clock, snap())
    assert inp.sent == []


def _worn_and_carried(tmp_path: Path, label: bool = True) -> tuple[np.ndarray, tuple[int, int]]:
    """One item worn in the weapon slot and once more in a backpack under the panel."""
    picture = boots(tmp_path)
    frame = np.full((400, 400, 3), 40, np.uint8)
    if label:
        cap = CapReader(lambda: frame)._label.astype(np.uint8)
        frame[150 : 150 + cap.shape[0], 300 : 300 + cap.shape[1]] = cap
    dx, dy = gear.SLOTS["weapon"]
    for x, y in ((300 + dx + 9, 150 + dy + 9), (250, 300)):
        frame[y : y + 16, x : x + 16] = picture
    return frame, (258, 308)


def test_a_worn_item_is_never_dropped(tmp_path: Path) -> None:
    frame, carried = _worn_and_carried(tmp_path)
    clock, inp = Clock(), Input()
    drop = dropper(tmp_path, [frame], clock, inp)
    assert [at for _, at in drop._find_all_in(frame)] == [carried]
    drop._dragged = (tmp_path / "leather boots.png", (300 - 81 + 17, 150 - 73 + 17))
    assert not drop._still_there()  # nor picked up when the look was wrong


def test_nothing_is_dropped_when_the_worn_slots_are_not_seen(tmp_path: Path) -> None:
    frame, _ = _worn_and_carried(tmp_path, label=False)
    clock, inp = Clock(), Input()
    drop = dropper(tmp_path, [frame], clock, inp)
    clock.now = 100.0
    run_round(drop, clock, snap())
    assert inp.sent == []


def test_a_worn_item_is_never_deposited(tmp_path: Path) -> None:
    from moonlight.cavebot.cavebot import _DepositLook, _still_at

    frame, carried = _worn_and_carried(tmp_path)
    path = tmp_path / "leather boots.png"
    hidden = gear.hide_worn(frame)
    assert hidden is not None
    look = _DepositLook(hidden, [path], GRID)
    assert look.find_from(0, frozenset()) == (0, path, carried)
    assert look.count(path) == 1
    assert _still_at(frame, path, carried)
    assert not _still_at(frame, path, (300 - 81 + 17, 150 - 73 + 17))
