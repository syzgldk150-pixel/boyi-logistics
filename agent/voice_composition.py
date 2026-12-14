"""Composition boundary for the single phone line and existing host readers."""

import asyncio
import os

from agent.ai_service.service import Service
from agent.ai_service.store import Store
from agent.ai_service.media import Vault
from agent.ai_service.speech import Speech
from agent.execution_boundary import execution_capability_scope
from agent.orchestration.models import Actor, ActorType
from agent.tms_runtime.dispatch import execute_target, TaskRequest
from tools.daily_sign_values import parse_date
from agent.tms_runtime.account_manager import get_account_manager
from tools.daily_sign_store import load_daily_sign_state
from tools.track_waybill_tool import run_track_waybill
from feishu.notify import send_text_sync


def pickup_accounts():
    return [
        {"id": row["account_id"], "name": row["name"]}
        for row in get_account_manager().list_accounts(include_status=False)
        if row["system"] == "r13" and row["is_active"]
    ]


async def read_pickup(account):
    binding = await asyncio.to_thread(get_account_manager().require_active_binding_descriptor, account)
    if binding["system"] != "r13" or binding["account_id"] != account:
        raise ValueError("请核实绑定的系统账号")
    status, raw = await execute_target(
        "get_qianshou",
        TaskRequest(
            params={
                "r13_account_id": account,
                "days": 30,
                "include_history": True,
                "page": 1,
                "fetch_all": True,
                "page_size": 100,
                "max_pages": 500,
            },
            timeout_sec=75,
        ),
        wait_for_stop=True,
    )
    if status != 200 or raw.get("ok") is not True or not isinstance(raw.get("data"), list):
        raise ValueError("所选账号未返回完整未签收清单")
    rows = raw["data"]
    stats = await asyncio.to_thread(load_daily_sign_state, tracking_numbers=[r["billNumberMain"] for r in rows])
    stats["source_account"] = account
    for snapshots in stats["arrivals"].values():
        for snapshot in snapshots:
            snapshot["business_date"] = parse_date(snapshot.get("business_date"))
    return rows, stats


async def track(provider, code):
    def run():
        with execution_capability_scope("track_waybill", ttl_seconds=35):
            return run_track_waybill(
                {
                    "tracking_number": code,
                    "provider": provider,
                    "timeout_sec": 12,
                    "client_timeout_sec": 15,
                    "detail_timeout_ms": 5000,
                    "detail_client_timeout_sec": 7,
                }
            )

    return await asyncio.wait_for(asyncio.to_thread(run), 15)


def create_voice(factory, gateway, access, hold):
    def authorize(actor):
        return access.allows(
            Actor(ActorType.CONSOLE_ADMIN, actor, authenticated_by="mysql_admin_session"), "ai_service:operate"
        )

    def workstation_access(actor):
        principal = Actor(ActorType.CONSOLE_ADMIN, actor, authenticated_by="mysql_admin_session")
        return all(access.allows(principal, key) for key in ("ai_service:view", "voice.device:operate"))

    def notify(target, text):
        return send_text_sync(target, text, receive_id_type="open_id")

    return Service(
        Store(factory),
        gateway=gateway,
        source=read_pickup,
        accounts=pickup_accounts,
        track=track,
        authorize=authorize,
        workstation_access=workstation_access,
        notify=notify,
        hold=hold,
        vault=Vault(os.getenv("VOICE_MEDIA_DIR", ""), os.getenv("VOICE_MEDIA_KEY", "")),
        speech=Speech(
            os.getenv("VOICE_NLS_TOKEN", ""),
            os.getenv("VOICE_NLS_APP_8K", ""),
            os.getenv("VOICE_NLS_APP_16K", ""),
            access_id=os.getenv("VOICE_NLS_ACCESS_KEY_ID", ""),
            access_secret=os.getenv("VOICE_NLS_ACCESS_KEY_SECRET", ""),
        ),
        device_key=os.getenv("VOICE_DEVICE_KEY", ""),
        console_url=os.getenv("VOICE_CONSOLE_URL", "").rstrip("/"),
    )
