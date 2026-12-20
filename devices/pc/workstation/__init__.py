"""Shared paths for a self-contained desktop bundle."""

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models"


def lab_mode():
    return os.environ.get("BOYI_AI_LAB") == "1" or (ROOT / ".lab-mode").is_file()
