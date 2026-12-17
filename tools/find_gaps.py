#!/usr/bin/env python3
"""Where a hunt is cut off from its town on the walk map: one numbered picture per hunt.

Usage:
    python tools/find_gaps.py hunts.json                 # every hunt make_hunt.py cannot make
    python tools/find_gaps.py hunts.json --only BogRaiders

For each hunt (``make_hunt.py``'s spec) it walks the walk map from the
hunt's busiest spawn and from the nearest city depot, each as far as it
gets, and finds where the two areas come closest: that is where a hole, a
rope spot, a ladder, a gate or a boat is missing from the map. The picture
``logs/gaps/NN_<hunt>.png`` shows that place: the hunt side marked H, the
town side marked T, each on its own floor. ``index.json`` next to it keeps
both sqm for ``tools/extra_links.csv`` (see ``make_hunt.py``).
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from moonlight.cavebot.route_map import MapTiles  # noqa: E402
from moonlight.cavebot.route_plan import SPAWNS_FILE, FloorMap, load_floor_map  # noqa: E402
from moonlight.core.wiring import MAP_DIR  # noqa: E402
from moonlight.gui.loop_factory import load_real_config  # noqa: E402

sys.path.insert(0, str(ROOT / "tools"))
import make_hunt  # noqa: E402

Spot = tuple[int, int, int]
LIMIT = 400_000  # sqm one side may reach before it stops
POCKET = 300  # fewer sqm than this is a pocket the map closes off, not the spawn


def reach(floors: FloorMap, start: Spot, box: tuple[int, int, int, int]) -> set[Spot]:
    """Every sqm walkable from *start* inside *box* (x0, y0, x1, y1), over floor changes."""
    x0, y0, x1, y1 = box
    seen = {start}
    todo = collections.deque([start])
    while todo and len(seen) < LIMIT:
        x, y, z = todo.popleft()
        nexts = [link.to for link in floors.links.get((x, y, z), ())]
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                n = (x + dx, y + dy, z)
                if not (x0 <= n[0] <= x1 and y0 <= n[1] <= y1) or n in seen:
                    continue
                if floors.walkable(*n):
                    nexts.append(n)
                else:
                    nexts += [c.to for c in floors.changes_at(*n)]
        for n in nexts:
            if n not in seen:
                seen.add(n)
                todo.append(n)
    return seen


def closest(hunt: set[Spot], town: set[Spot]) -> tuple[Spot, Spot, float]:
    """The hunt sqm and town sqm nearest each other (a floor apart counts 3 sqm)."""
    by_cell: dict[tuple[int, int], list[Spot]] = collections.defaultdict(list)
    for t in town:
        by_cell[t[0] // 16, t[1] // 16].append(t)
    best: tuple[float, Spot, Spot] = (math.inf, (0, 0, 0), (0, 0, 0))
    for h in hunt:
        cx, cy = h[0] // 16, h[1] // 16
        for ring in range(0, 40):
            if ring * 16 - 16 > best[0]:
                break
            for gx in range(cx - ring, cx + ring + 1):
                for gy in range(cy - ring, cy + ring + 1):
                    if max(abs(gx - cx), abs(gy - cy)) != ring:
                        continue
                    for t in by_cell.get((gx, gy), ()):
                        d = math.dist(h[:2], t[:2]) + 3 * abs(h[2] - t[2])
                        if d < best[0]:
                            best = (d, h, t)
    return best[1], best[2], best[0]


def floor_name(z: int) -> str:
    """Floor *z* in words: ground floor, 2 floors up, 1 floor down."""
    if z == 7:
        return "ground floor"
    n = abs(z - 7)
    return f"{n} floor{'s' if n > 1 else ''} {'up' if z < 7 else 'down'}"


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _tag(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, colour: str) -> None:
    """*text* in white on a *colour* box with a black edge, left-top at *xy*."""
    font = _font(18)
    box = draw.textbbox(xy, text, font=font)
    draw.rectangle(
        (box[0] - 5, box[1] - 4, box[2] + 5, box[3] + 4), fill=colour, outline="black", width=2
    )
    draw.text(xy, text, fill="white", font=font)


def _panel(
    tiles: MapTiles, centre: Spot, across: int, down: int, px: int
) -> tuple[Image.Image, int, int]:
    """The map round *centre*: *across* x *down* sqm, *px* pixels each; and its top-left sqm."""
    x0, y0 = centre[0] - across // 2, centre[1] - down // 2
    area = tiles.area(x0, y0, centre[2], across, down)
    big = cv2.resize(area, (across * px, down * px), interpolation=cv2.INTER_NEAREST)
    return Image.fromarray(big), x0, y0


MARKS = (("HUNT SIDE", "#00a000"), ("TOWN SIDE", "#1060ff"))


def picture(tiles: MapTiles, number: int, name: str, h: Spot, t: Spot) -> np.ndarray:
    """Per floor: a wide view (the close-up's area boxed) and a close-up with the marks."""
    rows = []
    floors = [h[2]] if h[2] == t[2] else [h[2], t[2]]
    for z in floors:
        marks = zip((h, t), MARKS, strict=True)
        here = [(s, label, colour) for s, (label, colour) in marks if s[2] == z]
        cx = sum(s[0] for s, _, _ in here) // len(here)
        cy = sum(s[1] for s, _, _ in here) // len(here)
        centre = (cx, cy, z)
        wide, wx0, wy0 = _panel(tiles, centre, 110, 80, 4)
        close, cx0, cy0 = _panel(tiles, centre, 26, 19, 18)
        d = ImageDraw.Draw(wide)
        bx, by = (cx0 - wx0) * 4, (cy0 - wy0) * 4
        d.rectangle((bx, by, bx + 26 * 4, by + 19 * 4), outline="#ffe000", width=3)
        d.rectangle((bx - 3, by - 3, bx + 26 * 4 + 3, by + 19 * 4 + 3), outline="black", width=1)
        _tag(d, (8, 8), "AREA (yellow box = close-up)", "#333333")
        d = ImageDraw.Draw(close)
        for s, label, colour in here:
            px, py = (s[0] - cx0) * 18, (s[1] - cy0) * 18
            d.rectangle((px, py, px + 18, py + 18), fill=colour, outline="white", width=3)
            d.ellipse((px - 14, py - 14, px + 32, py + 32), outline="black", width=4)
            d.ellipse((px - 12, py - 12, px + 30, py + 30), outline=colour, width=3)
            _tag(d, (min(px + 36, close.width - 150), max(py - 10, 4)), label, colour)
        _tag(d, (8, 8), f"CLOSE-UP, {floor_name(z)}", "#333333")
        row = Image.new(
            "RGB", (wide.width + close.width + 12, max(wide.height, close.height)), "white"
        )
        row.paste(wide, (0, 0))
        row.paste(close, (wide.width + 12, 0))
        rows.append(row)
    head = 70
    image = Image.new(
        "RGB", (max(r.width for r in rows), head + sum(r.height + 10 for r in rows)), "white"
    )
    d = ImageDraw.Draw(image)
    d.text((10, 8), f"PICTURE {number}: {name}", fill="black", font=_font(22))
    if h[2] == t[2]:
        how = (
            f"Both on the {floor_name(h[2])}.  No way from TOWN SIDE to HUNT SIDE."
        )
    else:
        how = (
            f"HUNT SIDE: {floor_name(h[2])} (top row).  TOWN SIDE: {floor_name(t[2])} "
            "(bottom row).  No way between them."
        )
    d.text((10, 40), how, fill="black", font=_font(15))
    y = head
    for r in rows:
        image.paste(r, (0, y))
        y += r.height + 10
    return np.asarray(image)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("spec", type=Path)
    parser.add_argument("--only", action="append")
    parser.add_argument("--radius", type=int, default=35)
    parser.add_argument("--start", type=int, default=1, help="number of the first picture")
    args = parser.parse_args()
    hunts = [make_hunt.Hunt(**h) for h in json.loads(args.spec.read_text(encoding="utf-8"))]
    if args.only:
        hunts = [h for h in hunts if h.name in args.only]
    data = json.loads(SPAWNS_FILE.read_text(encoding="utf-8"))
    routes_dir = Path(load_real_config().routes_dir)
    floors = load_floor_map(MAP_DIR, routes_dir)
    make_hunt.add_extra_links(floors)
    tiles = MapTiles(MAP_DIR)
    out = ROOT / "logs" / "gaps"
    out.mkdir(parents=True, exist_ok=True)
    index: list[dict[str, Any]] = []
    for hunt in hunts:
        points, _ = make_hunt.spawns_of(data, hunt.spots)
        areas = [a for a in make_hunt.areas(points, args.radius) if len(a) >= 5] if points else []
        if not areas:
            print(f"{hunt.name}: no spawns")
            continue
        area = areas[0]
        centre = (sum(p[0] for p in area) / len(area), sum(p[1] for p in area) / len(area))
        start = min(make_hunt.stops(area, 8), key=lambda p: math.dist(p[:2], centre))
        city = min(make_hunt.TOWNS, key=lambda c: math.dist(make_hunt.TOWNS[c][0][:2], start[:2]))
        depot = make_hunt.TOWNS[city][0]
        pad = 120
        box = (
            min(start[0], depot[0]) - pad,
            min(start[1], depot[1]) - pad,
            max(start[0], depot[0]) + pad,
            max(start[1], depot[1]) + pad,
        )
        hunt_side: set[Spot] = set()
        for stop in sorted(make_hunt.stops(area, 8), key=lambda p: math.dist(p[:2], centre)):
            side = reach(floors, stop, box)
            if len(side) > len(hunt_side):
                hunt_side = side
            if len(hunt_side) >= POCKET:
                break  # a real spawn, not a closed-off pocket between trees
        if depot in hunt_side:
            print(f"{hunt.name}: reaches {city} already")
            continue
        town_side = reach(floors, depot, box)
        if hunt_side & town_side:
            print(f"{hunt.name}: reaches {city} already")
            continue
        h, t, dist = closest(hunt_side, town_side)
        number = len(index) + args.start
        name = f"{hunt.name} ({city} depot)"
        cv2.imwrite(
            str(out / f"{number:02}_{hunt.name}.png"),
            cv2.cvtColor(picture(tiles, number, name, h, t), cv2.COLOR_RGB2BGR),
        )
        index.append(
            {
                "number": number,
                "hunt": hunt.name,
                "city": city,
                "hunt_side": h,
                "town_side": t,
                "sqm": round(dist),
            }
        )
        print(f"{number:02} {hunt.name}: hunt {h} town {t} ({round(dist)} sqm, {city})", flush=True)
    (out / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
