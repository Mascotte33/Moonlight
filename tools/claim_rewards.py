#!/usr/bin/env python3
"""Ask the running Moonlight GUI for a daily reward run (its Rotation tab's button).

Run from the repo root. The GUI starts the run on its next poll, only while
Stop holds the bot (it needs the Arduino); its log says how it goes. Usage:

    python tools/claim_rewards.py
"""

from __future__ import annotations

from moonlight.accounts.reward_request import REQUEST_FILE, request_rewards


def main() -> None:
    request_rewards()
    print(f"asked for a reward run ({REQUEST_FILE}); the GUI starts it if the bot is stopped")


if __name__ == "__main__":
    main()
