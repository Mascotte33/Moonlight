#!/usr/bin/env python3
"""Open Tibia and log an account's first character in; nothing else.

Run from the repo root, with the bot stopped (it holds the Arduino). Usage:
    python tools/login.py                       # the accounts file's first account
    python tools/login.py --account 3           # its third account
    python tools/login.py --accounts ~/acc.txt  # another accounts file

The accounts file is ``login password`` per line, as for the rotation; by
default the one picked in the Rotation tab, whether the rotation is on or
off. The tool does not need the rotation on, never switches accounts and
never starts the bot. Tibia is started when it is closed (the Rotation
tab's Tibia program); while the game already shows it does nothing. The
login and password never reach the output.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from moonlight.core.config import BotConfig
from moonlight.gui.loop_factory import load_real_config, log_in, make_backend
from moonlight.gui.state_bridge import HardwareController
from moonlight.scripts.rotation import RotationConfig


def rotation_for(cfg: BotConfig, accounts: Path | None) -> RotationConfig:
    """The profile's rotation values (on or off) with *accounts* as its file.

    Raises:
        SystemExit: When neither *accounts* nor the profile names a file.
    """
    kept = cfg.rotation if cfg.rotation is not None else cfg.off.get("rotation")
    base = kept if isinstance(kept, RotationConfig) else RotationConfig()
    path = accounts if accounts is not None else base.accounts_file
    if path is None:
        sys.exit("no accounts file: pick one in the Rotation tab or pass --accounts")
    return replace(base, accounts_file=path.expanduser())


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--account", type=int, default=1, help="the account's line, from 1")
    parser.add_argument("--accounts", type=Path, help="the accounts file (default: the profile's)")
    args = parser.parse_args(argv)
    if args.account < 1:
        sys.exit("--account counts from 1")
    cfg = load_real_config()
    rotation = rotation_for(cfg, args.accounts)

    from moonlight.perception.capture import ScreenCapture

    hardware = HardwareController()
    capture = ScreenCapture(window_title=cfg.window_title)
    try:
        backend = make_backend(cfg, hardware)
        try:
            log_in(rotation, capture, backend, print, account=args.account - 1)
        finally:
            backend.release_all()
    except (RuntimeError, ValueError) as exc:
        sys.exit(str(exc))
    finally:
        hardware.disconnect()
        capture.close()
    print("login: done")


if __name__ == "__main__":
    main()
