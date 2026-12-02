"""Monster names, pictures and boss flags from the client's files (``data/assets``)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from moonlight.looting.item_catalogue import ASSETS_DIR
from moonlight.perception.monster_names import title

__all__ = ["is_boss", "monster_pictures", "search_monsters"]


@lru_cache(maxsize=4)
def _monsters(assets: Path) -> dict[str, tuple[str, Path, bool]]:
    """Lower-case name -> (name as the client writes it, picture, boss)."""
    index = assets / "index.json"
    if not index.exists():
        return {}
    creatures = json.loads(index.read_text(encoding="utf-8"))["creatures"]
    return {
        n.lower(): (title(n), assets / c["picture"], bool(c.get("boss")))
        for n, c in sorted(creatures.items())
    }


def monster_pictures(name: str, assets: Path = ASSETS_DIR) -> list[Path]:
    found = _monsters(assets).get(name.strip().lower())
    return [found[1]] if found else []


def is_boss(name: str, assets: Path = ASSETS_DIR) -> bool:
    found = _monsters(assets).get(name.strip().lower())
    return bool(found and found[2])


def search_monsters(text: str, limit: int = 30, assets: Path = ASSETS_DIR) -> list[str]:
    """Monster names holding *text*, the ones starting with it first."""
    text = text.strip().lower()
    if not text:
        return []
    hits = [k for k in _monsters(assets) if text in k]
    hits.sort(key=lambda k: (not k.startswith(text), len(k), k))
    return [_monsters(assets)[k][0] for k in hits[:limit]]
