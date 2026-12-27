"""Agent and receiver must refer to the same Feishu application and runtime DB."""
import json
import os
from pathlib import Path

from agent.channel_inbox import GatewayUnavailable, Inbox as ChannelInbox

__all__ = ["GatewayUnavailable", "Inbox"]


class Inbox(ChannelInbox):
    def __init__(self, directory: Path, app: str, secret: str):
        super().__init__(directory, app, secret, channel="feishu", kinds=("message", "menu", "order_card"))

    @classmethod
    def configured(cls):
        state = (Path(__file__).parent / "state").resolve(strict=True)
        app = os.getenv("FEISHU_APP_ID", "")
        if not app:
            raise GatewayUnavailable("Missing Feishu app")
        identity = json.dumps([app, os.getenv("AGENT_DB_HOST", "127.0.0.1"),
                               os.getenv("AGENT_DB_PORT", "3306"), os.getenv("AGENT_DB_NAME", "agent_db")])
        return cls(state / "gateway", identity, os.getenv("FEISHU_APP_SECRET", ""))
