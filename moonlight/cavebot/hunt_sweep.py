"""The fewest hunt-loop stops that bring a hunt's rooms on screen, in the shortest round.

The game screen is 15 x 11 sqm with the character in the middle, so from a stop
the bot sees 7 sqm left and right and 5 up and down. A tile counts as seen only
when a monster there can walk to the character within ``WALK`` sqm (not one
behind a wall with the way round far away). The walk between two stops shows
monsters too, so a stop the round can do without is left out.

Stops sit in the middle of their room where that sees as much (ties go to the
tile farthest from a wall), and the order is the shortest round by the bot's own
walk. Everything runs on one floor; *walkable* and *path* are the walk map's.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable

Tile = tuple[int, int]
Walkable = Callable[[int, int], bool]
Path = Callable[[Tile, Tile], list[Tile] | None]

SEE_X, SEE_Y = 7, 5  # half the 15 x 11 game screen
WALK = 12  # a monster farther to walk than this is not drawn to the bot
ROOM = 10  # tiles within this walk of the old loop's walk are its rooms
MIN_GAIN = 3  # a stop must bring at least this many new tiles on screen


def _near(t: Tile) -> Iterable[Tile]:
    x, y = t
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            if dx or dy:
                yield x + dx, y + dy


def spread(seeds: Iterable[Tile], walkable: Walkable, reach: int) -> set[Tile]:
    """Walkable tiles within *reach* sqm walking of any of *seeds*."""
    out = {s for s in seeds if walkable(*s)}
    todo = deque((s, 0) for s in out)
    while todo:
        t, d = todo.popleft()
        if d == reach:
            continue
        for n in _near(t):
            if n not in out and walkable(*n):
                out.add(n)
                todo.append((n, d + 1))
    return out


def seen_from(stop: Tile, walkable: Walkable) -> set[Tile]:
    """Tiles on screen from *stop* whose monster can walk to it within ``WALK`` sqm."""
    out = {stop}
    todo = deque([(stop, 0)])
    while todo:
        t, d = todo.popleft()
        if d == WALK:
            continue
        for n in _near(t):
            if (
                n not in out
                and abs(n[0] - stop[0]) <= SEE_X
                and abs(n[1] - stop[1]) <= SEE_Y
                and walkable(*n)
            ):
                out.add(n)
                todo.append((n, d + 1))
    return out


def wall_distance(tiles: set[Tile]) -> dict[Tile, int]:
    """Steps from each tile to the nearest tile not in *tiles*."""
    dist = {t: 0 for t in tiles if any(n not in tiles for n in _near(t))}
    todo = deque(dist)
    while todo:
        t = todo.popleft()
        for n in _near(t):
            if n in tiles and n not in dist:
                dist[n] = dist[t] + 1
                todo.append(n)
    return dist


class Sweep:
    """Stops for the tiles *target* on a floor, joined by *path* (the bot's walk)."""

    def __init__(self, target: set[Tile], walkable: Walkable, path: Path) -> None:
        self.target = target
        self.walkable = walkable
        self.path = path
        self._views: dict[Tile, set[Tile]] = {}
        self._walks: dict[tuple[Tile, Tile], list[Tile] | None] = {}

    def view(self, t: Tile) -> set[Tile]:
        if t not in self._views:
            self._views[t] = seen_from(t, self.walkable) & self.target
        return self._views[t]

    def walk(self, a: Tile, b: Tile) -> list[Tile] | None:
        if a == b:
            return []
        if (a, b) not in self._walks:
            self._walks[(a, b)] = self.path(a, b)
        return self._walks[(a, b)]

    def length(self, order: list[Tile]) -> int:
        total = 0
        for a, b in zip(order, order[1:] + order[:1], strict=True):
            w = self.walk(a, b)
            total += 10**6 if w is None else len(w)
        return total

    def walked(self, order: list[Tile]) -> list[Tile]:
        out: list[Tile] = []
        for a, b in zip(order, order[1:] + order[:1], strict=True):
            out += [a, *(self.walk(a, b) or [])]
        return out

    def covered(self, tiles: Iterable[Tile]) -> set[Tile]:
        out: set[Tile] = set()
        for t in set(tiles):
            out |= self.view(t)
        return out

    def stops(self) -> list[Tile]:
        """Greedy: each next stop the tile that brings the most new tiles on screen."""
        middle = wall_distance(self.target)
        left = set(self.target)
        out: list[Tile] = []
        while left:
            best = max(self.target, key=lambda t: (len(self.view(t) & left), middle.get(t, 0), t))
            got = self.view(best) & left
            if len(got) < MIN_GAIN:
                break
            out.append(best)
            left -= got
        return out

    def round(self, start: Tile, stops: list[Tile]) -> list[Tile]:
        """*start* then *stops* in the shortest round by walk: 2-opt and move-one passes."""
        order = [start] + sorted((s for s in stops if s != start), key=lambda s: _dist(s, start))
        best = self.length(order)
        better = True
        while better:
            better = False
            for i in range(1, len(order) - 1):
                for j in range(i + 1, len(order)):
                    cand = order[:i] + order[i : j + 1][::-1] + order[j + 1 :]
                    if (n := self.length(cand)) < best:
                        order, best, better = cand, n, True
            for i in range(1, len(order)):
                for j in range(1, len(order)):
                    if i != j:
                        cand = order[:]
                        cand.insert(j, cand.pop(i))
                        if (n := self.length(cand)) < best:
                            order, best, better = cand, n, True
        return order

    def plan(self, start: Tile) -> list[Tile]:
        """The round from *start*: the fewest stops that see as much as all of them."""
        order = self.round(start, self.stops())
        need = len(self.covered(self.walked(order)))
        dropped = True
        while dropped:
            dropped = False
            for s in sorted(order[1:], key=lambda t: len(self.view(t))):
                cand = self.round(start, [t for t in order[1:] if t != s])
                if len(self.covered(self.walked(cand))) >= need:
                    order, dropped = cand, True
                    break
        return order


def _dist(a: Tile, b: Tile) -> float:
    return float(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5)
