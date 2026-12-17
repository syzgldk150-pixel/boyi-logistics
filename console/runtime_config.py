"""Explicit Console configuration bootstrap used only by service entrypoints."""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

from shared.mysql_connection import database_target_environment


MODULE_DIR = Path(__file__).resolve().parent


@lru_cache(maxsize=1)
def load_console_environment() -> None:
    """Load Console and Agent environment files once at Console process startup."""

    from dotenv import load_dotenv

    app_dir = MODULE_DIR
    if "BOYI_RELEASE_SLOT" in os.environ:
        app_dir = Path(os.environ["BOYI_CONSOLE_RUNTIME_DIR"]).parent
    project_root = app_dir.parent / "agent"
    for candidate in (app_dir / ".env", project_root / ".env"):
        if candidate.exists():
            load_dotenv(candidate)
    from console.config import OCR_MODULE_DIR

    if OCR_MODULE_DIR is not None:
        load_dotenv(OCR_MODULE_DIR / ".env")
    os.environ.update(database_target_environment(project_root / "runtime" / "database-target.json"))
