#!/usr/bin/env python3
"""Claim the daily reward (Anniversary Calendar) on every account, with a screenshot of each.

Run from the repo root, with the bot stopped (it holds the Arduino). Usage:
    python tools/daily_rewards.py                      # every account of the accounts file
    python tools/daily_rewards.py --account 2 3        # only its second and third account
    python tools/daily_rewards.py --accounts ~/acc.txt # another accounts file
    python tools/daily_rewards.py --replace-bonus      # Yes when a reward ends a running bonus

For each account: log in (``tools/login.py``), click Claim on every open day of
the calendar that shows after the login, save a screenshot of the client to
``logs/rewards/<date>/<account>-<character>.png``, click Close, log out and
close Tibia. Buttons are found by their pictures (``data/templates/rewards``).

A reward that would end a running temporary bonus asks "Replace Active Bonus?".
Without ``--replace-bonus`` the tool stops there and leaves the box open. It
also stops, the client left as it is, when anything else is not as expected.
An account that cannot log in is tried once, skipped and named at the end.
"""

from __future__ import annotations

import argparse
import re
import sys
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from moonlight import x11  # noqa: E402
from moonlight.gui.loop_factory import load_real_config, log_in, make_backend  # noqa: E402
from moonlight.gui.state_bridge import HardwareController  # noqa: E402
from moonlight.hardware.input import ABS_MAX, ClickSide  # noqa: E402
from moonlight.scripts.rotation import load_accounts  # noqa: E402
from tools.login import rotation_for  # noqa: E402

TEMPLATES = Path("data") / "templates" / "rewards"
OUT = Path("logs") / "rewards"
MATCH = 0.85
#: A greyed-out button matches its picture too; its text is darker than this.
LIT = 170
CALENDAR_WAIT = 20.0  # s for the calendar to show after the login
TITLE_BAR = 32  # px above the client: the character's name in the screenshot
MAX_CLAIMS = 6  # more open days than this at once: something is wrong


def find(image: np.ndarray, name: str) -> list[tuple[int, int]]:
    """Centres of the lit buttons (or titles) *name* in *image* (BGR), left to right."""
    picture = cv2.imread(str(TEMPLATES / f"{name}.png"), cv2.IMREAD_GRAYSCALE)
    if picture is None:
        raise RuntimeError(f"no picture {TEMPLATES / name}.png")
    grey = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = picture.shape
    if grey.shape[0] < h or grey.shape[1] < w:
        return []
    score = cv2.matchTemplate(grey, picture, cv2.TM_CCOEFF_NORMED)
    lit = min(LIT, int(picture.max()) - 20)
    out: list[tuple[int, int]] = []
    while True:
        _, best, _, (x, y) = cv2.minMaxLoc(score)
        if best < MATCH:
            return sorted(out)
        score[max(0, y - h) : y + h, max(0, x - w) : x + w] = -1.0
        if grey[y : y + h, x : x + w].max() >= lit:
            out.append((x + w // 2, y + h // 2))


def claim_all(
    look: Callable[[], np.ndarray],
    click: Callable[[tuple[int, int]], None],
    *,
    replace_bonus: bool,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Click Claim until no open day is left; how many were claimed.

    Raises:
        RuntimeError: For a bonus box without *replace_bonus*, or a Claim that did nothing.
    """
    claimed = 0
    days = find(look(), "claim")
    while days:
        if claimed >= MAX_CLAIMS:
            raise RuntimeError(f"more than {MAX_CLAIMS} open days: stopped")
        click(days[0])
        sleep(2.0)
        yes = find(look(), "bonus_yes")
        if yes:
            if not replace_bonus:
                raise RuntimeError('"Replace Active Bonus?" is open: --replace-bonus says Yes')
            click(yes[0])
            sleep(2.0)
        image = look()
        left = find(image, "claim")
        if not find(image, "calendar") or len(left) >= len(days):
            raise RuntimeError("Claim did not claim the day")
        claimed, days = claimed + 1, left
    return claimed


class Client:
    """The Tibia client in front: looked at, clicked and typed into."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend

    def rect(self) -> tuple[int, int, int, int]:
        """Its screen rect; it must be in front (a click or key would go elsewhere)."""
        wid = x11.find_window("Tibia")
        rect = None if wid is None else x11.window_rect(wid)
        if wid is None or rect is None:
            raise RuntimeError("no Tibia window")
        if not x11.is_tibia_title(x11.active_title() or ""):
            x11.activate(wid)
            time.sleep(1.0)
            if not x11.is_tibia_title(x11.active_title() or ""):
                raise RuntimeError("Tibia is not in front")
        return rect

    def look(self, title_bar: int = 0) -> np.ndarray:
        """The client's pixels (BGR), with *title_bar* px of the screen above it."""
        import mss

        left, top, width, height = self.rect()
        above = min(title_bar, top)
        top, height = top - above, height + above
        with mss.mss() as screen:
            raw = screen.grab({"left": left, "top": top, "width": width, "height": height})
        return np.ascontiguousarray(np.asarray(raw)[..., :3])

    def click(self, at: tuple[int, int]) -> None:
        """Click a pixel of the client, only once the cursor is on it."""
        from moonlight.core.wiring import _absolute_screen

        x0, y0, _, _ = self.rect()
        x, y = x0 + at[0], y0 + at[1]
        left, top, w, h = _absolute_screen()
        ax = ((x - left) * (ABS_MAX + 1) + w // 2) // w
        ay = ((y - top) * (ABS_MAX + 1) + h // 2) // h
        for _ in range(6):
            self.backend.mouse_to(ax, ay)
            time.sleep(0.2)
            now = x11.cursor()
            if now is not None and abs(now[0] - x) <= 2 and abs(now[1] - y) <= 2:
                self.rect()
                self.backend.click(ClickSide.LEFT)
                return
        raise RuntimeError("the cursor did not reach the button: not clicked")

    def press(self, combo: str) -> None:
        self.rect()
        self.backend.press_combo(combo)

    def character(self) -> str | None:
        """The character in game, by the window title; None on the login screen."""
        title = x11.title_of(x11.find_window("Tibia") or 0) or ""
        return title.removeprefix("Tibia - ") if title.startswith("Tibia - ") else None


def wait_for(what: Callable[[], bool], limit: float) -> bool:
    end = time.monotonic() + limit
    while not what():
        if time.monotonic() > end:
            return False
        time.sleep(0.5)
    return True


def close_client(client: Client, name: str) -> None:
    """Close Tibia on its login screen."""
    if x11.find_window("Tibia") is None:
        return
    if client.character() is not None:
        raise RuntimeError(f"{name}: still in game, Tibia left open")
    client.press("alt+f4")
    if not wait_for(lambda: x11.find_window("Tibia") is None, 20.0):
        raise RuntimeError(f"{name}: Tibia did not close")


def claim_and_close(client: Client, number: int, name: str, out: Path, replace_bonus: bool) -> str:
    """Claim on the open calendar, save the screenshot, close it; what was done."""
    time.sleep(1.0)
    claimed = claim_all(client.look, client.click, replace_bonus=replace_bonus)
    close = find(client.look(), "close")
    file = out / f"{number}-{re.sub(r'[^A-Za-z0-9]+', '-', name)}.png"
    out.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(file), client.look(TITLE_BAR)):
        raise RuntimeError(f"{name}: could not save {file}")
    if not close:
        raise RuntimeError(f"{name}: no Close button")
    client.click(close[0])
    if not wait_for(lambda: not find(client.look(), "calendar"), 5.0):
        raise RuntimeError(f"{name}: the calendar did not close")
    return f"claimed {claimed}, {file}"


def one_account(client: Client, number: int, logout: str, out: Path, replace_bonus: bool) -> str:
    """Claim, screenshot, close, log out and close Tibia; the line to print."""
    name = client.character() or f"account {number}"
    if wait_for(lambda: bool(find(client.look(), "calendar")), CALENDAR_WAIT):
        what = claim_and_close(client, number, name, out, replace_bonus)
    else:  # it opens by itself only while a reward is open (2026-12-21)
        what = "the calendar did not open: no reward to claim"
    client.press(logout)
    if not wait_for(lambda: client.character() is None, 15.0):
        raise RuntimeError(f"{name}: did not log out")
    time.sleep(2.0)
    close_client(client, name)
    return f"{number} {name}: {what}"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--account", type=int, nargs="+", help="lines of the accounts file, from 1")
    parser.add_argument("--accounts", type=Path, help="the accounts file (default: the profile's)")
    parser.add_argument("--replace-bonus", action="store_true", help="Yes to ending a bonus")
    args = parser.parse_args(argv)
    cfg = load_real_config()
    rotation = rotation_for(cfg, args.accounts)
    assert rotation.accounts_file is not None
    count = len(load_accounts(rotation.accounts_file, at_least=1))
    numbers = args.account or list(range(1, count + 1))
    if any(not 1 <= n <= count for n in numbers):
        sys.exit(f"the accounts file has {count} account(s)")
    if x11.find_window("Tibia") is not None:
        sys.exit("close Tibia first: each account starts it fresh")

    from moonlight.perception.capture import ScreenCapture

    failed: list[int] = []
    out = OUT / date.today().isoformat()
    hardware = HardwareController()
    capture = ScreenCapture(window_title=cfg.window_title)
    try:
        backend = make_backend(cfg, hardware)
        try:
            for number in numbers:
                client = Client(backend)
                try:
                    log_in(rotation, capture, backend, print, account=number - 1)
                except RuntimeError as exc:
                    # No second try: it is mostly a wrong password (2026-12-21), and
                    # wrong tries can lock the account.
                    print(f"{number}: {exc}; are its email and password right?", flush=True)
                    failed.append(number)
                    close_client(client, f"account {number}")
                    continue
                line = one_account(client, number, rotation.logout_hotkey, out, args.replace_bonus)
                print(line, flush=True)
                time.sleep(3.0)
        finally:
            backend.release_all()
    except (RuntimeError, ValueError) as exc:
        sys.exit(f"stopped: {exc}")
    finally:
        hardware.disconnect()
        capture.close()
    if failed:
        sys.exit(f"daily rewards: NOT claimed on account {', '.join(map(str, failed))}")
    print("daily rewards: done")


if __name__ == "__main__":
    main()
