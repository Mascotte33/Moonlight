"""Copy item, creature and corpse pictures from the Tibia client into data/assets.

Run again after a Tibia update. Usage: .venv/bin/python tools/extract_client_assets.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from moonlight.client_assets import extract  # noqa: E402

if __name__ == "__main__":
    out = Path(__file__).resolve().parents[1] / "data" / "assets"
    print(extract(out))
