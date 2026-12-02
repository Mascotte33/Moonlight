"""Item names and pictures from the client's own files (``data/assets``).

``tools/extract_client_assets.py`` copies them once. Every name the owner can
put on a list is an item a character can pick up; one name may stand for
several objects (two kinds of "arrow") and each stackable one has a picture
per stack size. :func:`item_pictures` gives them all, so a list entry matches
every look of its item.
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

__all__ = [
    "ASSETS_DIR",
    "BACKUP_DAYS",
    "back_up",
    "item_names",
    "item_pictures",
    "prune_backups",
    "read_names",
    "search_items",
    "write_names",
]

#: Where the extractor writes ``index.json`` and the pictures.
ASSETS_DIR = Path(__file__).resolve().parents[2] / "data" / "assets"
#: A backup folder older than this many days is deleted.
BACKUP_DAYS = 7
BACKUP_PREFIX = "backup-"


@lru_cache(maxsize=4)
def _catalogue(assets: Path) -> dict[str, tuple[Path, ...]]:
    """Name -> every picture of the pickable items of that name."""
    index_file = assets / "index.json"
    if not index_file.exists():
        return {}
    objects = json.loads(index_file.read_text(encoding="utf-8"))["objects"]
    out: dict[str, list[Path]] = {}
    for item in objects.values():
        if not item["name"] or "pickupable" not in item["flags"]:
            continue
        stack = item.get("stack")
        looks = list(stack.values()) if stack else [item["picture"]]
        out.setdefault(item["name"], []).extend(assets / p for p in looks)
    return {name: tuple(paths) for name, paths in sorted(out.items())}


def item_names(assets: Path = ASSETS_DIR) -> list[str]:
    """Every item name a list can hold, sorted."""
    return list(_catalogue(assets))


def item_pictures(name: str, assets: Path = ASSETS_DIR) -> list[Path]:
    """Every picture of item *name* (all its objects and stack sizes); [] when unknown."""
    return list(_catalogue(assets).get(name, ()))


def search_items(text: str, limit: int = 30, assets: Path = ASSETS_DIR) -> list[str]:
    """Names holding *text*, the ones starting with it first."""
    text = text.strip().lower()
    if not text:
        return []
    names = [n for n in _catalogue(assets) if text in n]
    names.sort(key=lambda n: (not n.startswith(text), len(n), n))
    return names[:limit]


def read_names(path: Path) -> list[str]:
    """The names in list file *path*, one per line; [] with no file."""
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def write_names(path: Path, names: Iterable[str]) -> None:
    """Save *names* to list file *path*: no duplicates, order kept."""
    path.parent.mkdir(parents=True, exist_ok=True)
    unique = dict.fromkeys(n.strip() for n in names if n.strip())
    path.write_text("".join(f"{n}\n" for n in unique), encoding="utf-8")


def back_up(files: Iterable[Path], folder: Path, now: float | None = None) -> Path | None:
    """Move *files* into a dated backup folder inside *folder*; None when there were none."""
    moving = [f for f in files if f.exists()]
    if not moving:
        return None
    stamp = time.strftime("%Y-%m-%d_%H%M%S", time.localtime(now))
    backup = folder / f"{BACKUP_PREFIX}{stamp}"
    backup.mkdir(parents=True, exist_ok=True)
    for f in moving:
        shutil.move(str(f), backup / f.name)
    return backup


def prune_backups(folder: Path, days: float = BACKUP_DAYS, now: float | None = None) -> list[Path]:
    """Delete the backup folders in *folder* older than *days*; the deleted ones."""
    now = time.time() if now is None else now
    gone = []
    for backup in sorted(folder.glob(f"{BACKUP_PREFIX}*")):
        if backup.is_dir() and now - backup.stat().st_mtime > days * 86400:
            shutil.rmtree(backup)
            gone.append(backup)
    return gone
