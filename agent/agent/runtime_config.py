"""Explicit runtime configuration bootstrap for Agent service entrypoints."""

from __future__ import annotations

from functools import lru_cache
import os
from pathlib import Path

from shared.mysql_connection import database_target_environment


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def load_agent_environment() -> None:
    """Load the Agent environment once, only when a service entrypoint starts."""

    from dotenv import load_dotenv

    pinned = os.getenv("BOYI_RELEASE_SLOT") or os.getenv("BOYI_GATEWAY_SERVICE") in {"feishu", "wechat"}
    root = Path("/home/boyce/agent") if pinned else PROJECT_ROOT
    load_dotenv(root / ".env")
    os.environ.update(database_target_environment(root / "runtime" / "database-target.json"))
