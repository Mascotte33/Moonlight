#!/usr/bin/env python3
"""List or set each profile's route status (the Rotation tab's Works column).

Usage:
    python tools/route_status.py                         # every profile: mark, levels, route
    python tools/route_status.py set "Bog Raiders" works # works, unknown or broken

Marks: ✔ works, ? unknown (not tested yet), ✘ broken.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from moonlight.core.config import ROUTE_STATUSES, BotConfig, ConfigError  # noqa: E402
from moonlight.gui.loop_factory import CONFIGS_DIR, config_names, config_path  # noqa: E402

MARKS = {"works": "✔", "unknown": "?", "broken": "✘"}


def listing() -> None:
    for name in config_names(CONFIGS_DIR):
        try:
            cfg = BotConfig.load(config_path(name, CONFIGS_DIR))
        except ConfigError as exc:
            print(f"!  {name}: {exc}")
            continue
        route = cfg.cavebot.route if cfg.cavebot is not None else "-"
        levels = f"{cfg.min_level}-{cfg.max_level}"
        print(f"{MARKS[cfg.route_status]}  {name:32} {levels:>8}  {route}")


def set_status(name: str, status: str) -> None:
    if status not in ROUTE_STATUSES:
        sys.exit(f"status must be one of {ROUTE_STATUSES}")
    path = config_path(name, CONFIGS_DIR)
    if not path.exists():
        sys.exit(f"no profile {name!r}")
    replace(BotConfig.load(path), route_status=status).validate().save(path)
    print(f"{MARKS[status]}  {name}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", nargs="?", choices=("list", "set"), default="list")
    parser.add_argument("profile", nargs="?")
    parser.add_argument("status", nargs="?", help="works, unknown or broken")
    args = parser.parse_args()
    if args.command == "list":
        listing()
        return
    if args.profile is None or args.status is None:
        parser.error("set needs a profile name and a status")
    set_status(args.profile, args.status)


if __name__ == "__main__":
    main()
