"""Ask the running GUI for a daily reward run without its button.

:func:`request_rewards` leaves :data:`REQUEST_FILE`; the GUI takes it on its
next poll and starts the run as its button would (only while Stop holds the
bot). Claude does it when the owner asks; ``tools/claim_rewards.py`` and the
control socket's ``claim_rewards`` command do the same.

# doc: docs/prs/daily-rewards.md#ask-claude
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["REQUEST_FILE", "request_rewards", "take_request"]

#: Left by a request for a reward run; the app takes (deletes) it.
REQUEST_FILE = Path("data") / "claim_rewards.request"


def request_rewards(path: Path = REQUEST_FILE) -> None:
    """Ask the running GUI for a reward run."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("claim rewards\n", encoding="utf-8")


def take_request(path: Path = REQUEST_FILE) -> bool:
    """A request was left (it is taken: deleted)."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True
