"""Rebuild a route's hunt loop as the fewest stops that bring its rooms on screen.

Usage:
    python tools/hunt_loop.py "DemonwarCrypt 75-150"      # rebuild one route
    python tools/hunt_loop.py --all                       # every route it can
    python tools/hunt_loop.py --all --dry-run             # only say what it would do

The hunt loop is the part from ``label StartHunt`` to ``check``. The rooms are
every tile within 10 sqm walk of the old loop's walk; the new loop is the fewest
stops whose screens (15 x 11 sqm) show them, in the shortest round, from and
back to the loop's first sqm. See ``moonlight/cavebot/hunt_sweep.py``.

Left as they are: loops on more than one floor, and loops with anything but
walking inside (doors, npc talk, labels); the scripts right after the first
sqm (ring_on, targeting_on) are kept. A loop is written only if it shows at
least what the old one did. The old file goes to logs/route_backups first.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from moonlight.cavebot.hunt_sweep import ROOM, Sweep, Tile, spread  # noqa: E402
from moonlight.cavebot.route_map import leg_path  # noqa: E402
from moonlight.core.wiring import MAP_DIR, walk_map_walkable  # noqa: E402

ROUTES = Path("data/waypoints")
BACKUPS = Path("logs/route_backups")


def hunt_part(waypoints: list[dict[str, Any]]) -> tuple[int, int, int] | str:
    """(StartHunt index, first walking index, check index), or why the loop is left alone."""
    starts = (i for i, w in enumerate(waypoints) if w.get("label") == "StartHunt")
    s = next((i for i in starts if waypoints[i]["action"] == "label"), None)
    e = next((i for i, w in enumerate(waypoints) if w["action"] == "check"), None)
    if s is None or e is None or e < s:
        return "no hunt loop"
    seg = waypoints[s + 1 : e]
    if not seg or seg[0]["action"] != "stand":
        return "no stand at the hunt start"
    if len({w["z"] for w in seg if "x" in w}) != 1:
        return "more than one floor"
    first = s + 2
    while first < e and waypoints[first]["action"] == "script":
        first += 1
    inside = sorted({w["action"] for w in waypoints[first:e]} - {"walk", "stand"})
    if inside:
        return "inside the hunt: " + ", ".join(inside)
    return s, first, e


Raw = list[dict[str, Any]]


def rebuild(waypoints: Raw, walkable: Any) -> tuple[Raw, str] | str:
    """(new waypoints, report) with the hunt loop rebuilt, or why it is left alone."""
    part = hunt_part(waypoints)
    if isinstance(part, str):
        return part
    s, first, e = part
    loop = [w for w in waypoints[s + 1 : e] if "x" in w]
    z = loop[0]["z"]
    start: Tile = (loop[0]["x"], loop[0]["y"])
    path3 = leg_path(walkable)

    def floor(x: int, y: int) -> bool:
        return bool(walkable(x, y, z))

    def path(a: Tile, b: Tile) -> list[Tile] | None:
        found = path3((*a, z), (*b, z))
        return None if found is None else [(x, y) for x, y in found]

    old = [(w["x"], w["y"]) for w in loop]
    old_walk: list[Tile] = []
    for a, b in zip(old, old[1:] + old[:1], strict=True):
        old_walk += [a, *(path(a, b) or [])]
    sweep = Sweep(spread(old_walk, floor, ROOM), floor, path)
    seen_before = len(sweep.covered(old_walk))
    order = sweep.plan(start)
    order = [order[0]] + [t for t in order[1:] if path(start, t) is not None]
    seen_after = len(sweep.covered(sweep.walked(order)))
    if seen_after < seen_before:
        return f"new loop shows less ({seen_after} < {seen_before} sqm)"
    if any(sweep.walk(a, b) is None for a, b in zip(order, order[1:] + order[:1], strict=True)):
        return "no walk between two stops"
    new = [{"x": x, "y": y, "z": z, "action": "walk"} for x, y in order[1:]]
    new.append({"x": start[0], "y": start[1], "z": z, "action": "stand"})
    report = (
        f"hunt loop {len(loop)} -> {len(new) + 1} sqm, "
        f"walk {sweep.length(old)} -> {sweep.length(order)} sqm per round, "
        f"on screen {seen_before} -> {seen_after} of {len(sweep.target)} sqm"
    )
    return waypoints[:first] + new + waypoints[e:], report


def main() -> None:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("route", nargs="?", help="route name (data/waypoints/<name>.json)")
    ap.add_argument("--all", action="store_true", help="every route")
    ap.add_argument("--dry-run", action="store_true", help="write nothing")
    args = ap.parse_args()
    if not args.all and not args.route:
        ap.error("give a route name or --all")
    walkable = walk_map_walkable(MAP_DIR)
    if walkable is None:
        sys.exit(f"no walk map in {MAP_DIR / 'cost'}")
    files = sorted(ROUTES.glob("*.json")) if args.all else [ROUTES / f"{args.route}.json"]
    backup = BACKUPS / time.strftime("hunt-loop-%Y%m%d-%H%M%S")
    for f in files:
        raw = json.loads(f.read_text(encoding="utf-8"))
        done = rebuild(raw["waypoints"], walkable)
        if isinstance(done, str):
            print(f"{f.stem}: left alone, {done}")
            continue
        waypoints, report = done
        print(f"{f.stem}: {report}")
        if args.dry_run:
            continue
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, backup / f.name)
        raw["waypoints"] = waypoints
        f.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    if backup.exists():
        print(f"old files in {backup}")


if __name__ == "__main__":
    main()
