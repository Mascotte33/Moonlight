#!/usr/bin/env python3
"""The world map: open it in the browser, or rebuild it from the Canary map file.

Usage:
    python tools/world_map.py open            # refresh the routes on it and open it
    python tools/world_map.py open --at 32661,31908,8
    python tools/world_map.py build           # after a new data/maps/world/otservbr.otbm
    python tools/world_map.py fix "MiddleSpike 50-79"   # stairs, ladders, ropes as on the map
    python tools/world_map.py fix --all                 # every route (backup in logs/)
    python tools/world_map.py shortcut        # "Tibia world map" on the desktop
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import struct
import subprocess
import time
from array import array
from multiprocessing import Pool
from pathlib import Path

import cv2
import numpy as np
from world_picture import write_world  # tools/world_picture.py

from moonlight.cavebot.floor_changes import load_confirmed
from moonlight.cavebot.route import RouteFileLoader
from moonlight.cavebot.route_plan import CITY_DEPOTS, known_floor_kinds
from moonlight.cavebot.world_map import (
    KINDS,
    KINDS_FILE,
    item_kind,
    load_world_kinds,
    mismatches,
    pack,
)
from moonlight.core.wiring import MAP_DIR

WORLD_DIR = KINDS_FILE.parent
OTBM = WORLD_DIR / "otservbr.otbm"
PAGE = WORLD_DIR / "map.html"
TEMPLATE = Path(__file__).with_name("world_map.html")
ITEMS = Path("data/assets/index.json")
PICTURES = Path("data/assets/objects")
GAME_DIR = WORLD_DIR / "game"
BACKUPS = Path("logs/route_backups")
ROUTES = Path("data/waypoints")
_NODE = re.compile(rb"\xfe((?:[^\xfd\xfe\xff]|\xfd.)*)", re.S)
_ESCAPED = re.compile(rb"\xfd(.)", re.S)
_PIECE = re.compile(r"(\d+)_(\d+)_(\d+)")
_WORKERS = 6
_CUTS = 48


def _read_part(part: tuple[int, int]) -> tuple[bytes, bytes, bytes, bytes]:
    """x, y, z and item id of every item between two file offsets."""
    with OTBM.open("rb") as f:
        f.seek(part[0])
        data = f.read(part[1] - part[0])
    xs, ys, zs, ids = array("H"), array("H"), array("B"), array("H")
    base_x = base_y = z = 0
    tile: tuple[int, int] | None = None
    for m in _NODE.finditer(data):
        node = _ESCAPED.sub(rb"\1", m.group(1))
        found: list[int] = []
        if node[0] == 4:  # a 256x256 area
            base_x, base_y, z = struct.unpack_from("<HHB", node, 1)
            tile = None
        elif node[0] in (5, 14):  # a tile, a house tile
            tile = (base_x + node[1], base_y + node[2])
            i = 3 if node[0] == 5 else 7
            while i < len(node) and node[i] in (3, 9):
                if node[i] == 9:  # its ground
                    found.append(node[i + 1] | node[i + 2] << 8)
                i += 3 if node[i] == 9 else 5
        elif node[0] == 6 and tile and len(node) >= 3:  # an item on it
            found.append(node[1] | node[2] << 8)
        elif node[0] != 19:
            tile = None
        for item in found:
            assert tile is not None
            xs.append(tile[0])
            ys.append(tile[1])
            zs.append(z)
            ids.append(item)
    return xs.tobytes(), ys.tobytes(), zs.tobytes(), ids.tobytes()


def _yellow_spots() -> np.ndarray:
    """Every sqm the client's minimap marks as a floor change."""
    out = []
    for path in sorted(MAP_DIR.glob("*.png")):
        m = _PIECE.fullmatch(path.stem)
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if m is None or image is None:
            continue
        x, y, z = (int(v) for v in m.groups())
        rows, cols = np.nonzero(cv2.inRange(image, (0, 255, 255), (0, 255, 255)))
        out.append(pack(cols + x, rows + y, np.full(len(rows), z)))
    return np.unique(np.concatenate(out))


def build() -> None:
    """Read the map file: keep every floor change's kind and draw the world."""
    data = OTBM.read_bytes()
    starts = [m.start() for m in re.finditer(rb"(?<!\xfd)\xfe\x04", data)]
    cuts = [starts[i * len(starts) // _CUTS] for i in range(_CUTS)] + [len(data)]
    del data
    with Pool(_WORKERS) as pool:
        parts = pool.map(_read_part, list(zip(cuts, cuts[1:], strict=False)), chunksize=1)
    types = ("u2", "u2", "u1", "u2")
    x, y, z, item = (np.frombuffer(b"".join(p[i] for p in parts), t) for i, t in enumerate(types))
    flags = {int(k): v["flags"] for k, v in json.loads(ITEMS.read_text())["objects"].items()}
    kind_of = np.full(65536, len(KINDS), np.uint8)
    for i, f in flags.items():
        if i < len(kind_of) and (kind := item_kind(i, f)):
            kind_of[i] = KINDS.index(kind)
    kinds = kind_of[item]
    spots = pack(x, y, z)
    yellow = np.isin(spots, _yellow_spots())
    # A ladder standing on a "walk onto" ground is a ladder: the used kinds go first.
    order = {k: KINDS.index(k) for k in KINDS}
    used = (kinds == order["ladder"]) | (kinds == order["rope"])
    keep = used | (yellow & (kinds == order["stairs"]))
    spots, kinds, used = spots[keep], kinds[keep], used[keep]
    rank = np.lexsort((~used, spots))
    spots, first = np.unique(spots[rank], return_index=True)
    np.savez_compressed(KINDS_FILE, spots=spots, kinds=kinds[rank][first])
    load_world_kinds.cache_clear()
    print(f"{len(spots)} floor changes in {KINDS_FILE}")
    _compare()
    print(f"{write_world(x, y, z, item, PICTURES, GAME_DIR)} pictures in {GAME_DIR}")


def _compare() -> None:
    """How often the map agrees with the spots confirmed in the game."""
    world = load_world_kinds()
    assert world is not None
    seen = [(spot, kind) for spot, kind in load_confirmed() if kind in KINDS]
    said = [(world.get(*spot), kind) for spot, kind in seen]
    right = sum(a == b for a, b in said)
    silent = sum(a is None for a, _ in said)
    print(f"confirmed in the game: {right} of {len(said)} right, {silent} not known, "
          f"{len(said) - right - silent} wrong")  # fmt: skip


def _marks() -> dict[int, list[list[int]]]:
    """Per floor: x, y, kind, 1 when confirmed in the game."""
    world = load_world_kinds()
    marks: dict[tuple[int, int, int], tuple[int, int]] = {}
    if world is not None:
        for spot, kind in zip(world.spots.tolist(), world.kinds.tolist(), strict=True):
            marks[(spot >> 16) & 0xFFFF, spot & 0xFFFF, spot >> 32] = (kind, 0)
    for spot, kind in load_confirmed():
        if kind in KINDS:
            marks[spot] = (KINDS.index(kind), 1)
    floors: dict[int, list[list[int]]] = {}
    for (x, y, z), (k, sure) in marks.items():
        floors.setdefault(z, []).append([x, y, k, sure])
    return floors


def _routes() -> dict[str, list[list[object]]]:
    out = {}
    for path in sorted(ROUTES.glob("*.json")):
        waypoints = json.loads(path.read_text(encoding="utf-8")).get("waypoints", [])
        out[path.stem] = [
            [w["x"], w["y"], w["z"], w["action"], i] for i, w in enumerate(waypoints) if w.get("z")
        ]
    return out


def write_page() -> None:
    data = {
        "pieces": sorted(p.stem for p in MAP_DIR.glob("*.png") if _PIECE.fullmatch(p.stem)),
        "game": sorted(p.stem for p in GAME_DIR.glob("*.jpg")),
        "kinds": KINDS,
        "marks": _marks(),
        "cities": CITY_DEPOTS,
        "routes": _routes(),
    }
    text = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = TEMPLATE.read_text(encoding="utf-8").replace("/*DATA*/null", text)
    PAGE.write_text(page, encoding="utf-8")


def fix(names: list[str]) -> None:
    """Make every stairs, ladder and rope of the routes what the map says it is."""
    world = load_world_kinds()
    if world is None:
        raise SystemExit("no world map yet: run build")
    confirmed = known_floor_kinds()
    backup = BACKUPS / time.strftime("world-map-%Y%m%d-%H%M%S")
    changed = 0
    for name in names:
        path = ROUTES / f"{name}.json"
        text = path.read_text(encoding="utf-8")
        raw = json.loads(text)
        route = RouteFileLoader.parse(raw)
        left = 0
        fixed = 0
        for miss in mismatches(route.waypoints, world, confirmed):
            if miss.right is None:
                left += 1
                wp = route.waypoints[miss.index]
                print(f"{name}: waypoint {miss.index} goes down on a {miss.kind} "
                      f"at {wp.x},{wp.y},{wp.z}: not fixed")  # fmt: skip
                continue
            (x, y, z), kind = miss.right
            raw["waypoints"][miss.index].update(x=x, y=y, z=z, action=kind)
            fixed += 1
        if not fixed:
            continue
        RouteFileLoader.parse(raw)
        backup.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup / path.name)
        indent = 2 if "\n  " in text[:300] else None
        path.write_text(json.dumps(raw, indent=indent), encoding="utf-8")
        changed += 1
        print(f"{name}: {fixed} fixed" + (f", {left} left" if left else ""))
    print(f"{changed} routes changed" + (f", backup in {backup}" if changed else ""))


def shortcut() -> None:
    root = Path.cwd()
    path = Path.home() / "Desktop" / "Tibia world map.desktop"
    path.write_text(
        "[Desktop Entry]\nType=Application\nName=Tibia world map\nIcon=applications-internet\n"
        f"Path={root}\nExec={root}/.venv/bin/python {root}/tools/world_map.py open\n"
        "Terminal=false\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    print(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("command", choices=("open", "page", "build", "fix", "shortcut"))
    parser.add_argument("route", nargs="?", help="fix: file name in data/waypoints, without .json")
    parser.add_argument("--all", action="store_true", help="fix: every route")
    parser.add_argument("--at", default="", help="open: x,y,z to start at")
    args = parser.parse_args()
    if args.command == "build":
        build()
    elif args.command == "fix":
        if not args.all and not args.route:
            parser.error("fix needs a route or --all")
        fix(sorted(p.stem for p in ROUTES.glob("*.json")) if args.all else [args.route])
    elif args.command == "shortcut":
        shortcut()
    else:
        write_page()
        print(PAGE.resolve())
        if args.command == "open":
            spot = f"#{args.at}" if args.at else ""
            subprocess.Popen(["xdg-open", PAGE.resolve().as_uri() + spot])


if __name__ == "__main__":
    main()
