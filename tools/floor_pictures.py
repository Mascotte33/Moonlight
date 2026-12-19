#!/usr/bin/env python3
"""Numbered pictures of a route's unconfirmed floor changes, and setting their kind.

Usage:
    python tools/floor_pictures.py show "BogRaiders 50-100"       # logs/floors/<route>/01.png ...
    python tools/floor_pictures.py set "BogRaiders 50-100" 214 ladder
    python tools/floor_pictures.py set "BogRaiders 50-100" 230 step w

``show`` makes one picture per floor change that no saved route uses the same
way (the ones ``map.py check`` and ``make_hunt.py`` call guesses): on the left
the floor the bot stands on, the X on the floor change's sqm; on the right the
floor it should come out on, the X where the route goes on. Each picture says
its number, the waypoint number (the GUI's) and the guessed kind, so the owner
can answer "picture 3: ladder". The list is also printed and written to
``index.txt`` next to the pictures.

``set ROUTE N KIND [KEY]`` changes waypoint N to KIND (stairs, ladder, rope,
step; a step needs its key: w, a, s or d). A copy of the route is kept as
``<route>.json.bak-floor``.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from moonlight.cavebot.route_map import MapTiles, draw_route  # noqa: E402
from moonlight.cavebot.route_plan import known_floor_kinds  # noqa: E402
from moonlight.core.wiring import MAP_DIR  # noqa: E402
from moonlight.gui.loop_factory import load_real_config  # noqa: E402

FLOOR_ACTIONS = ("stairs", "ladder", "rope", "step")
STEP_KEYS = ("w", "a", "s", "d")
SIZE = 24  # sqm across one half of a picture
SCALE = 14  # px per sqm
BAR = 56  # px of text above the pictures


def _route_file(name: str) -> Path:
    path = Path(load_real_config().routes_dir) / f"{name}.json"
    if not path.exists():
        sys.exit(f"no route {name!r} in {path.parent}")
    return path


def unconfirmed(waypoints: list[dict[str, Any]], known: dict[Any, str]) -> list[int]:
    """Indexes of the floor changes no saved route uses the same way."""
    return [
        i
        for i, wp in enumerate(waypoints)
        if wp.get("action") in FLOOR_ACTIONS
        and known.get((wp["x"], wp["y"], wp["z"])) != wp["action"]
    ]


def landing(waypoints: list[dict[str, Any]], index: int) -> tuple[int, int, int] | None:
    """The next waypoint with a sqm on another floor: where the floor change comes out."""
    z = waypoints[index]["z"]
    for wp in waypoints[index + 1 : index + 6]:
        if "x" in wp and wp.get("z") not in (None, 0) and wp["z"] != z:
            return wp["x"], wp["y"], wp["z"]
    return None


def _half(tiles: MapTiles, spot: tuple[int, int, int]) -> np.ndarray:
    x, y, z = spot
    x0, y0 = x - SIZE // 2, y - SIZE // 2
    area = tiles.area(x0, y0, z, SIZE, SIZE)
    return draw_route(area, (x0, y0), z, SCALE, [], [], me=spot)


def picture(tiles: MapTiles, number: int, index: int, wp: dict[str, Any], to: Any) -> np.ndarray:
    """Both floors side by side under a line saying what the picture asks."""
    left = _half(tiles, (wp["x"], wp["y"], wp["z"]))
    right = _half(tiles, to) if to else np.full_like(left, 40)
    gap = np.full((left.shape[0], 12, 3), 255, np.uint8)
    body = np.hstack([left, gap, right])
    image = np.full((body.shape[0] + BAR, body.shape[1], 3), 255, np.uint8)
    image[BAR:] = body
    kind = wp["action"] + (f" {wp['label']}" if wp.get("action") == "step" else "")
    lines = (
        f"PICTURE {number}: waypoint {index}, guessed {kind}",
        f"left: floor {wp['z']} (bot on X)   right: floor {to[2] if to else '?'} (comes out on X)",
    )
    for row, text in enumerate(lines):
        cv2.putText(image, text, (8, 22 + row * 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 1)
    return image


def show(name: str) -> None:
    path = _route_file(name)
    waypoints = json.loads(path.read_text(encoding="utf-8"))["waypoints"]
    known = known_floor_kinds(path.parent)
    todo = unconfirmed(waypoints, known)
    out = ROOT / "logs" / "floors" / name
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    tiles = MapTiles(MAP_DIR)
    index_lines = []
    for number, i in enumerate(todo, 1):
        wp = waypoints[i]
        to = landing(waypoints, i)
        image = picture(tiles, number, i, wp, to)
        cv2.imwrite(str(out / f"{number:02}.png"), cv2.cvtColor(image, cv2.COLOR_RGB2BGR))
        index_lines.append(
            f"{number:02}.png  waypoint {i}  {wp['action']} {wp.get('label', '')}".rstrip()
            + f"  at {wp['x']},{wp['y']},{wp['z']} -> {to}"
        )
    (out / "index.txt").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    print("\n".join(index_lines))
    print(f"{len(todo)} unconfirmed floor changes, pictures in {out}")


def set_kind(name: str, index: int, kind: str, key: str | None) -> None:
    if kind not in FLOOR_ACTIONS:
        sys.exit(f"kind must be one of {FLOOR_ACTIONS}")
    if kind == "step" and key not in STEP_KEYS:
        sys.exit("a step needs its key: w, a, s or d")
    path = _route_file(name)
    route = json.loads(path.read_text(encoding="utf-8"))
    waypoints = route["waypoints"]
    if not 0 <= index < len(waypoints) or waypoints[index].get("action") not in FLOOR_ACTIONS:
        sys.exit(f"waypoint {index} is not a floor change")
    shutil.copy(path, path.with_name(path.name + ".bak-floor"))
    wp = waypoints[index]
    wp["action"] = kind
    if kind == "step":
        wp["label"] = key
    else:
        wp.pop("label", None)
    path.write_text(json.dumps(route, indent=2), encoding="utf-8")
    print(f"waypoint {index}: {kind} {key or ''}".rstrip())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("show", "set"))
    parser.add_argument("route", help="route file name in data/waypoints, without .json")
    parser.add_argument("waypoint", nargs="?", type=int, help="set: the waypoint number")
    parser.add_argument("kind", nargs="?", help="set: stairs, ladder, rope or step")
    parser.add_argument("key", nargs="?", help="set: a step's key (w, a, s, d)")
    args = parser.parse_args()
    if args.command == "show":
        show(args.route)
        return
    if args.waypoint is None or args.kind is None:
        parser.error("set needs a waypoint number and a kind")
    set_kind(args.route, args.waypoint, args.kind, args.key)


if __name__ == "__main__":
    main()
