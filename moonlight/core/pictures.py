"""Debug picture folders: only the newest pictures stay."""

from __future__ import annotations

from pathlib import Path


def prune_pictures(folder: Path, keep: int) -> None:
    """Delete all but the *keep* newest pictures in *folder*, by when they were saved.

    Not by name: names with the time of day alone kept last week's late evenings
    and deleted today's at once (2026-12-31).
    """
    by_age = sorted(folder.glob("*.png"), key=lambda p: (p.stat().st_mtime_ns, p.name))
    for old in by_age[:-keep]:
        old.unlink(missing_ok=True)
