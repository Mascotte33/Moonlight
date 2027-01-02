"""The places a shop NPC walks between, read from ``data/npc_places.csv``.

Each line is ``npc,place,x,y,z``: a sqm the player looks from. A shop NPC with
places is looked for at each in turn; one without is looked for around the
waypoint (:mod:`moonlight.cavebot.boat`).
"""

from __future__ import annotations

import csv
import logging
from functools import cache
from pathlib import Path

__all__ = ["NPC_PLACES_FILE", "npc_places"]

log = logging.getLogger(__name__)

NPC_PLACES_FILE = Path("data") / "npc_places.csv"

Spot = tuple[int, int, int]


@cache
def _load(path: Path) -> dict[str, tuple[Spot, ...]]:
    places: dict[str, tuple[Spot, ...]] = {}
    try:
        lines = [
            ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")
        ]
        for r in csv.DictReader(lines):
            spot = (int(r["x"]), int(r["y"]), int(r["z"]))
            places[r["npc"]] = (*places.get(r["npc"], ()), spot)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        log.warning("npc places: cannot read %s: %s", path, exc)
        return {}
    return places


def npc_places(name: str, path: Path | None = None) -> tuple[Spot, ...]:
    """The sqm to look for *name* from; empty when it has none."""
    return _load(NPC_PLACES_FILE if path is None else path).get(name, ())
