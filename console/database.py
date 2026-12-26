import hashlib
import json
import threading
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Callable, Iterator
from urllib.parse import urlencode

import pymysql

from console.config import Settings
from shared.mysql_connection import mysql_tls_options
from shared.redaction import redact_sensitive, redact_text
from shared.runtime_repositories import ScheduledTaskRepository, WorkflowResourceRepository
from shared.runtime_repositories import WaybillRepository
from shared.identity_repository import IdentityRepository
from shared.wechat_bot_repository import WeChatDeviceRepository
from shared.logistics_tables import waybill_table, receipt_table

import re

_TASK_SLOT_ID_RE = re.compile(r"^(?P<base>.+?)__slot_(?P<slot>\d+)$")
_TASK_TIME_SUFFIX_RE = re.compile(r"^(?P<base>.+?)_(?P<hour>[01]\d|2[0-3])(?P<minute>[0-5]\d)$")
_MONEY_CLEAN_RE = re.compile(r"[\s,￥¥元]")
MANUAL_WAYBILL_SEQUENCE_KEY = "boyi_manual_waybill"
MANUAL_PAYMENT_METHODS = ("寄付", "到付", "月结")

WAYBILL_STATUS_LABELS = {
    "pending": "待发货",
    "in_transit": "运输中",
    "signed": "已签收",
    "cancelled": "已取消",
}
WAYBILL_STATUS_TONES = {
    "pending": "warning",
    "in_transit": "info",
    "signed": "success",
    "cancelled": "muted",
}
_COARSE_WAYBILL_STATUS_TEXT = {
    "pending",
    "in_transit",
    "signed",
    "cancelled",
    "待发货",
    "运输中",
    "运输途中",
    "未签收",
    "已签收",
    "已取消",
    "已作废",
}
_SCAN_STATUS_SHORT_LABELS = {
    "收件扫描": "收件",
    "发件扫描": "发件",
    "到件扫描": "到件",
    "到达扫描": "到达",
    "派件扫描": "派件",
    "签收扫描": "签收",
    "问题扫描": "问题",
}
WAYBILL_SOURCE_LABELS = {
    "manual": "博益开单",
    "ocr": "OCR",
    "ronghui": "融辉寄件",
    "yunda": "韵达寄件",
}
RECEIPT_PLATFORM_LABELS = {
    "yunda": "韵达",
    "ronghui": "融辉",
}
RECEIPT_DIRECTION_LABELS = {
    "send": "寄件",
    "receive": "派件",
}
_RECEIPT_COMPLETED_AUDIT_STATUSES = (
    "\u5ba1\u6838\u901a\u8fc7",
    "\u5ba1\u6838\u4e0d\u901a\u8fc7",
)
_RECEIPT_PENDING_AUDIT_STATUSES = (
    "\u5f85\u5ba1\u6838",
    "\u672a\u5ba1\u6838",
)
_RECEIPT_PENDING_AUDIT_LIKE_PAIRS = (
    ("%\u5f85%", "%\u5ba1\u6838%"),
    ("%\u672a%", "%\u5ba1\u6838%"),
)
RECEIPT_DETAIL_FIELD_CANDIDATES = {
    "recipient_name": (
        "收货人",
        "收件人",
        "收件人姓名",
        "RECEIVER_NAME",
        "RECEIVE_MAN",
        "CONSIGNEE",
        "CONSIGNEE_NAME",
        "ReceiverName",
        "receiverName",
        "receiveName",
    ),
    "recipient_address": (
        "收件地址",
        "收货地址",
        "收方地址",
        "RECEIVER_ADDRESS",
        "RECEIVER_ADDR",
        "CONSIGNEE_ADDRESS",
        "DESTINATION_ADDRESS",
        "ReceiverAddress",
        "receiverAddress",
        "receiveAddress",
    ),
    "goods_name": (
        "货物名称",
        "货物品名",
        "品名",
        "GOODS_NAME",
        "CARGO_NAME",
        "PRODUCT_NAME",
        "GoodsName",
        "goodsName",
        "CargoName",
    ),
    "package_type": (
        "包装类型",
        "包装",
        "PACKAGE_TYPE",
        "PACK_TYPE",
        "PACKING",
        "PackageType",
        "packageType",
    ),
    "piece_count": (
        "件数",
        "数量",
        "PIECE_COUNT",
        "PIECE",
        "QTY",
        "Goods_Num",
        "goodsNum",
        "Package_Num",
    ),
    "actual_weight": (
        "实际重量",
        "重量",
        "ACTUAL_WEIGHT",
        "REAL_WEIGHT",
        "WEIGHT",
        "ActualWeight",
        "actualWeight",
        "Weight",
    ),
    "volume": (
        "体积",
        "VOLUME",
        "VOL",
        "CUBE",
        "Volume",
        "volume",
    ),
    "waybill_no": (
        "运单号",
        "运单编号",
        "BILL_CODE",
        "BILLCODE",
        "BILL_NO",
        "Logistics_Id",
        "LogisticsId",
        "logisticsId",
        "waybill_no",
    ),
}


def normalize_waybill_status(value: Any) -> str:
    status = str(value or "").strip().lower()
    if status in WAYBILL_STATUS_LABELS:
        return status
    legacy_map = {
        "待发货": "pending",
        "运输中": "in_transit",
        "运输途中": "in_transit",
        "未签收": "in_transit",
        "签收": "signed",
        "已签收": "signed",
        "已取消": "cancelled",
        "已作废": "cancelled",
        "作废": "cancelled",
        "取消": "cancelled",
    }
    return legacy_map.get(str(value or "").strip(), "in_transit")


def normalize_waybill_scan_status(value: Any) -> str:
    text = re.sub(r"\s+", "", str(value or "").strip())
    if not text or text in _COARSE_WAYBILL_STATUS_TEXT:
        return ""
    return text


def short_waybill_scan_status(value: Any) -> str:
    text = normalize_waybill_scan_status(value)
    if not text:
        return ""
    if text in _SCAN_STATUS_SHORT_LABELS:
        return _SCAN_STATUS_SHORT_LABELS[text]
    if text.endswith("扫描") and len(text) > 2:
        return text[:-2]
    return text


def _normalize_scheduled_task_group_id(task_id: str) -> str:
    raw = str(task_id or "").strip()
    match = _TASK_SLOT_ID_RE.fullmatch(raw)
    normalized = match.group("base") if match else raw
    time_match = _TASK_TIME_SUFFIX_RE.fullmatch(normalized)
    return time_match.group("base") if time_match else normalized


def _close_quietly(connection: Any) -> None:
    try:
        connection.close()
    except Exception:
        pass


# Fields of a saved Boyi manual waybill an operator may change from the query
# page; the waybill number, source and status are not editable here.
MANUAL_WAYBILL_EDIT_LABELS = {
    "sender_name": "发货人",
    "sender_phone": "发货电话",
    "sender_address": "发货地址",
    "receiver_name": "收货人",
    "receiver_phone": "收货电话",
    "receiver_address": "收货地址",
    "destination_site": "到站",
    "open_date": "开单日期",
    "goods_name_lines": "货物名称",
    "package_type_lines": "包装类型",
    "quantity_lines": "件数",
    "weight_volume": "重量 / 体积",
    "delivery_method": "送货方式",
    "freight_fee": "运费",
    "transfer_fee": "中转费",
    "payment_method": "结算方式",
    "insurance_amount": "保价金额",
    "cod_amount": "代收金额",
    "remark": "备注",
    "receipt_required": "需要回单",
}
MANUAL_WAYBILL_EDIT_FIELDS = tuple(MANUAL_WAYBILL_EDIT_LABELS)
# Platforms available for a Boyi waybill's live tracking link.
WAYBILL_LINK_PLATFORMS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
# Linked platforms whose synced waybills carry a route status; Best has none.
_LINKED_ROUTE_PLATFORMS = ("ronghui", "yunda")
_WAYBILL_LINK_NUMBER = re.compile(r"^[A-Z0-9]{4,40}$")


def normalize_waybill_link(platform: Any, waybill_no: Any) -> tuple[str, str]:
    """Validated (platform, number), or ("", "") to clear; ValueError otherwise."""
    platform_text = str(platform or "").strip().lower()
    number = re.sub(r"\s+", "", str(waybill_no or "")).upper()
    if not platform_text and not number:
        return "", ""
    if platform_text not in WAYBILL_LINK_PLATFORMS:
        raise ValueError("请选择绑定平台：融辉、韵达或百世。")
    if not _WAYBILL_LINK_NUMBER.fullmatch(number):
        raise ValueError("平台运单号应为 4–40 位字母或数字。")
    return platform_text, number


def waybill_link_text(platform: Any, waybill_no: Any) -> str:
    platform_text = str(platform or "")
    number = str(waybill_no or "")
    if not platform_text and not number:
        return ""
    return f"{WAYBILL_LINK_PLATFORMS.get(platform_text, platform_text)} {number}".strip()


_MANUAL_WEIGHT_PART = re.compile(r"^(\d+(?:\.\d+)?)kg$")
_MANUAL_VOLUME_PART = re.compile(r"^(\d+(?:\.\d+)?)m³$")


def split_manual_weight_volume(text: Any) -> tuple[str, str] | None:
    """Split the entry page's weight/volume value; None for unrecognized text."""
    value = str(text or "").strip()
    if not value:
        return "", ""
    weight = volume = ""
    for part in (item.strip() for item in value.split(" / ")):
        weight_match = _MANUAL_WEIGHT_PART.fullmatch(part)
        volume_match = _MANUAL_VOLUME_PART.fullmatch(part)
        if weight_match and not weight and not volume:
            weight = weight_match.group(1)
        elif volume_match and not volume:
            volume = volume_match.group(1)
        else:
            return None
    return weight, volume


class ManualWaybillEditError(ValueError):
    """A manual waybill edit that must not be saved, with a stable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _stored_text(value: Any) -> str:
    return "" if value is None else str(value)


def manual_waybill_fingerprint(row: dict[str, Any]) -> str:
    """Digest of the editable content and status the operator started from."""
    material = {field: _stored_text(row.get(field)) for field in MANUAL_WAYBILL_EDIT_FIELDS}
    material["status"] = _stored_text(row.get("status"))
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _receipt_date_bound(value: Any, *, end_of_day: bool) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return f"{text} {'23:59:59' if end_of_day else '00:00:00'}"
    return text


def _waybill_date_bound(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    compact = re.sub(r"\s+", "", text)
    patterns = (
        r"(?P<year>\d{4})(?P<month>\d{2})(?P<day>\d{2})",
        r"(?P<year>\d{4})[./-](?P<month>\d{1,2})[./-](?P<day>\d{1,2})",
    )
    for pattern in patterns:
        match = re.fullmatch(pattern, compact)
        if not match:
            continue
        try:
            parsed = datetime(
                int(match.group("year")),
                int(match.group("month")),
                int(match.group("day")),
            )
        except ValueError:
            return text
        return parsed.strftime("%Y-%m-%d")
    return text


def format_manual_waybill_no(sequence_value: int) -> str:
    return f"BY{int(sequence_value):05d}"


def _to_money_decimal(value: Any) -> tuple[Decimal, bool]:
    text = str(value or "").strip()
    if not text:
        return Decimal("0.00"), False
    cleaned = _MONEY_CLEAN_RE.sub("", text)
    if not cleaned:
        return Decimal("0.00"), False
    try:
        amount = Decimal(str(cleaned)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if not amount.is_finite():
            return Decimal("0.00"), True
    except (InvalidOperation, ValueError):
        return Decimal("0.00"), True
    return amount, False


def _format_money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):.2f}"


def _loads_json(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


LINE_HAUL_CONTACT_FIELDS = (
    "company_name",
    "service_area",
    "address",
    "contact_name",
    "phone_numbers",
    "remark",
    "source_text",
)


# The production database is a cross-region RDS endpoint: a new TLS connection
# costs ~0.27s while a statement round trip is ~35ms. Reuse committed
# connections instead of reconnecting for every query in every request.
_IDLE_CONNECTION_LIMIT = 8
_IDLE_PING_AFTER_SECONDS = 30.0
_CONNECTION_MAX_AGE_SECONDS = 1800.0


class DocumentRepository:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.placeholder = "%s"
        self._mysql = pymysql
        self._idle_connections: deque[tuple[Any, float, float]] = deque()
        self._idle_lock = threading.Lock()
        self._scheduled_tasks = ScheduledTaskRepository(self.connect)
        self._workflow_resources = WorkflowResourceRepository(self.connect)
        self._waybills = WaybillRepository(self.connect)
        self.identities = IdentityRepository(self.connect)
        self.wechat_devices = WeChatDeviceRepository(self.connect)

    @contextmanager
    def connect(self) -> Iterator[Any]:
        connection, created_at = self._checkout_connection()
        try:
            yield connection
            connection.commit()
        except BaseException:
            # A failed or interrupted use may leave unknown session state.
            try:
                connection.rollback()
            except Exception:
                pass
            finally:
                _close_quietly(connection)
            raise
        self._checkin_connection(connection, created_at)

    def _checkout_connection(self) -> tuple[Any, float]:
        while True:
            with self._idle_lock:
                if not self._idle_connections:
                    break
                connection, created_at, returned_at = self._idle_connections.pop()
            now = time.monotonic()
            if now - created_at >= _CONNECTION_MAX_AGE_SECONDS or not getattr(connection, "open", False):
                _close_quietly(connection)
                continue
            if now - returned_at >= _IDLE_PING_AFTER_SECONDS:
                try:
                    connection.ping(reconnect=False)
                except Exception:
                    _close_quietly(connection)
                    continue
            return connection, created_at
        return self._open_connection(), time.monotonic()

    def _checkin_connection(self, connection: Any, created_at: float) -> None:
        if getattr(connection, "open", False) is True:
            with self._idle_lock:
                if len(self._idle_connections) < _IDLE_CONNECTION_LIMIT:
                    self._idle_connections.append((connection, created_at, time.monotonic()))
                    return
        _close_quietly(connection)

    def _open_connection(self) -> Any:
        return self._mysql.connect(
            host=self.settings.mysql_host,
            port=self.settings.mysql_port,
            user=self.settings.mysql_user,
            password=self.settings.mysql_password,
            database=self.settings.mysql_database,
            connect_timeout=self.settings.mysql_connect_timeout_seconds,
            read_timeout=self.settings.mysql_connect_timeout_seconds,
            write_timeout=self.settings.mysql_connect_timeout_seconds,
            charset="utf8mb4",
            cursorclass=self._mysql.cursors.DictCursor,
            autocommit=False,
            **mysql_tls_options(self.settings.mysql_ssl_ca),
        )

    def initialize(self) -> None:
        """Validate the deployment-managed schema without mutating it at runtime."""
        required_tables = {
            "documents",
            "training_samples",
            "model_versions",
            "accuracy_log",
            "writers",
            "waybill_sequences",
            "waybill_provider_snapshots",
            "receipt_records",
            "receipt_attachments",
            "receipt_audit_logs",
            "receipt_sequences",
            "yunda_receipts",
            "ronghui_receipts",
            "boyi_receipts",
            "yunda_waybills",
            "ronghui_waybills",
            "boyi_waybills",
            "admin_users",
            "admin_sessions",
            "access_roles",
            "feishu_admin_bindings",
            "line_haul_contacts",
        }
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT TABLE_NAME FROM information_schema.TABLES
                WHERE TABLE_SCHEMA = DATABASE()
                """
            )
            actual_tables = {str(row.get("TABLE_NAME") or "") for row in cursor.fetchall() or []}
        missing = sorted(required_tables - actual_tables)
        if missing:
            raise RuntimeError(
                "Console schema is not migrated; run deployment migrations first: " + ", ".join(missing)
            )
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT COLUMN_NAME FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'admin_users'
                """
            )
            admin_user_columns = {str(row.get("COLUMN_NAME") or "") for row in cursor.fetchall() or []}
        missing_admin_columns = sorted(
            {"ui_preferences_json", "role", "control_plane_role", "person_id"} - admin_user_columns
        )
        if missing_admin_columns:
            raise RuntimeError(
                "Console schema is not migrated; run deployment migrations first: "
                + ", ".join(f"admin_users.{name}" for name in missing_admin_columns)
            )
        self._waybills.ensure_schema()

    def count_admin_users(self) -> int:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT COUNT(*) AS total FROM admin_users")
            row = cursor.fetchone() or {}
        return int(row.get("total") or 0)

    def list_admin_users(self) -> list[dict[str, Any]]:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT u.id, u.username, u.display_name, u.avatar_path, u.ui_preferences_json,
                       u.role, u.control_plane_role, u.person_id, p.access_role_id, u.is_active,
                       u.last_login_at, u.created_at, u.updated_at
                FROM admin_users u JOIN persons p ON p.person_id = u.person_id
                ORDER BY u.id ASC
                """
            )
            return list(cursor.fetchall() or [])

    def get_admin_user(self, user_id: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT id, username, display_name, avatar_path, ui_preferences_json,
                       role, control_plane_role, password_hash, is_active,
                       last_login_at, created_at, updated_at
                FROM admin_users
                WHERE id = %s
                """,
                (int(user_id),),
            )
            return cursor.fetchone()

    def get_admin_user_by_username(self, username: str) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT id, username, display_name, avatar_path, ui_preferences_json,
                       role, control_plane_role, password_hash, is_active,
                       last_login_at, created_at, updated_at
                FROM admin_users
                WHERE username = %s
                """,
                (str(username or "").strip(),),
            )
            return cursor.fetchone()

    def create_admin_user(
        self,
        *,
        username: str,
        display_name: str,
        password_hash: str,
        is_active: bool = True,
        role: str = "admin",
        access_role_id: str | None = None,
        person_id: str | None = None,
    ) -> int:
        """Create a login; it joins ``person_id`` or a new person with ``access_role_id``."""
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            if person_id:
                IdentityRepository.check_person(cursor, person_id)
                cursor.execute("SELECT id FROM admin_users WHERE person_id = %s FOR UPDATE", (person_id,))
                if cursor.fetchone():
                    raise ValueError("该人员已有后台账号")
            else:
                person_id = self.identities.create_person(
                    cursor, name=str(display_name or "").strip() or str(username or "").strip(), role_id=access_role_id or None)
            cursor.execute(
                """
                INSERT INTO admin_users (
                    username, display_name, password_hash, role, control_plane_role,
                    is_active, created_at, updated_at, person_id
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    str(username or "").strip(),
                    str(display_name or "").strip(),
                    str(password_hash or ""),
                    "super_admin" if role == "super_admin" else "admin",
                    "super_admin" if role == "super_admin" else "admin",
                    1 if is_active else 0,
                    now,
                    now,
                    person_id,
                ),
            )
            return int(cursor.lastrowid)

    def set_admin_user_role(self, user_id: int, role: str) -> None:
        normalized = str(role or "").strip()
        if normalized not in {"admin", "super_admin"}:
            raise ValueError("invalid administrator role")
        with self.connect() as connection:
            cursor = connection.cursor()
            if normalized == "admin":
                cursor.execute(
                    "SELECT COUNT(*) AS total FROM admin_users WHERE role = 'super_admin' AND is_active = 1 AND id <> %s",
                    (int(user_id),),
                )
                if int((cursor.fetchone() or {}).get("total") or 0) < 1:
                    raise ValueError("the final active super administrator cannot be demoted")
            cursor.execute(
                """
                UPDATE admin_users
                SET role = %s, control_plane_role = %s, updated_at = %s
                WHERE id = %s
                """,
                (normalized, normalized, _now_iso(), int(user_id)),
            )
            cursor.execute("DELETE FROM admin_sessions WHERE user_id = %s", (int(user_id),))

    def set_admin_user_active(self, user_id: int, is_active: bool) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            if not is_active:
                cursor.execute(
                    "SELECT role FROM admin_users WHERE id = %s FOR UPDATE",
                    (int(user_id),),
                )
                target = cursor.fetchone() or {}
                if str(target.get("role") or "") == "super_admin":
                    cursor.execute(
                        "SELECT COUNT(*) AS total FROM admin_users WHERE role = 'super_admin' AND is_active = 1 AND id <> %s",
                        (int(user_id),),
                    )
                    if int((cursor.fetchone() or {}).get("total") or 0) < 1:
                        raise ValueError("the final active super administrator cannot be disabled")
            cursor.execute(
                """
                UPDATE admin_users
                SET is_active = %s, updated_at = %s
                WHERE id = %s
                """,
                (1 if is_active else 0, _now_iso(), int(user_id)),
            )
            if not is_active:
                cursor.execute("DELETE FROM admin_sessions WHERE user_id = %s", (int(user_id),))

    def update_admin_user_password(self, user_id: int, password_hash: str) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                UPDATE admin_users
                SET password_hash = %s, updated_at = %s
                WHERE id = %s
                """,
                (str(password_hash or ""), _now_iso(), int(user_id)),
            )
            cursor.execute("DELETE FROM admin_sessions WHERE user_id = %s", (int(user_id),))

    def update_admin_user_avatar(self, user_id: int, avatar_path: str) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                UPDATE admin_users
                SET avatar_path = %s, updated_at = %s
                WHERE id = %s
                """,
                (str(avatar_path or "").strip(), _now_iso(), int(user_id)),
            )

    def update_admin_ui_preferences(self, user_id: int, ui_preferences_json: str) -> bool:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                UPDATE admin_users
                SET ui_preferences_json = %s, updated_at = %s
                WHERE id = %s
                """,
                (str(ui_preferences_json or "{}"), _now_iso(), int(user_id)),
            )
            # The caller has already verified that this administrator exists.
            # MySQL reports 0 affected rows when an unchanged preference is
            # submitted in the same timestamp second, which is still a valid
            # idempotent save rather than a missing-user conflict.
            return cursor.rowcount >= 0

    def record_admin_login(self, user_id: int) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                UPDATE admin_users
                SET last_login_at = %s, updated_at = %s
                WHERE id = %s
                """,
                (_now_iso(), _now_iso(), int(user_id)),
            )

    def create_admin_session(self, *, session_id: str, user_id: int, expires_at: datetime) -> None:
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                INSERT INTO admin_sessions (
                    session_id, user_id, expires_at, created_at, last_seen_at
                ) VALUES (
                    %s, %s, %s, %s, %s
                )
                """,
                (
                    str(session_id or ""),
                    int(user_id),
                    expires_at.isoformat(timespec="seconds"),
                    now,
                    now,
                ),
            )

    def get_admin_session(self, session_id: str, *, by_digest: bool = False) -> dict[str, Any] | None:
        match = "SHA2(s.session_id, 256)" if by_digest else "s.session_id"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                f"""
                SELECT
                    s.session_id,
                    s.user_id,
                    s.expires_at,
                    s.created_at,
                    s.last_seen_at,
                    u.username,
                    u.display_name,
                    u.avatar_path,
                    u.ui_preferences_json,
                    u.role,
                    u.control_plane_role,
                    u.is_active,
                    u.person_id,
                    p.access_role_id,
                    r.name AS role_name,
                    r.console_permissions_json,
                    r.agent_permissions_json,
                    r.is_active AS role_active
                FROM admin_sessions s
                JOIN admin_users u ON u.id = s.user_id
                JOIN persons p ON p.person_id = u.person_id
                LEFT JOIN access_roles r ON r.role_id = p.access_role_id
                WHERE {match} = %s
                """,
                (str(session_id or ""),),
            )
            return cursor.fetchone()

    def touch_admin_session(self, session_id: str) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                UPDATE admin_sessions
                SET last_seen_at = %s
                WHERE session_id = %s
                """,
                (_now_iso(), str(session_id or "")),
            )

    def delete_admin_session(self, session_id: str) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("DELETE FROM admin_sessions WHERE session_id = %s", (str(session_id or ""),))

    def delete_expired_admin_sessions(self, now: datetime) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                "DELETE FROM admin_sessions WHERE expires_at <= %s",
                (now.isoformat(timespec="seconds"),),
            )

    def create_document(
        self,
        *,
        doc_token: str,
        original_name: str,
        source_relpath: str,
        template_name: str,
        status: str,
        original_path: str,
        processed_path: str,
        artifacts_dir: str,
        fields: dict[str, Any],
        raw_ocr: dict[str, Any],
        notes: str = "",
        error_message: str = "",
    ) -> int:
        now = _now_iso()
        sql = f"""
            INSERT INTO documents (
                doc_token, original_name, source_relpath, template_name, status,
                original_path, processed_path, artifacts_dir, fields_json,
                raw_ocr_json, notes, error_message, created_at, updated_at, reviewed_at
            ) VALUES (
                {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder},
                {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder},
                {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}
            )
        """
        params = [
            doc_token,
            original_name,
            source_relpath,
            template_name,
            status,
            original_path,
            processed_path,
            artifacts_dir,
            json.dumps(fields, ensure_ascii=False),
            json.dumps(raw_ocr, ensure_ascii=False),
            notes,
            error_message,
            now,
            now,
            None,
        ]
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, params)
            return int(cursor.lastrowid)

    def pending_ocr_count(self) -> int:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                "SELECT COUNT(*) AS pending FROM documents WHERE status IN ('uploaded','queued','processing')"
            )
            return int(cursor.fetchone()["pending"])

    def update_document(
        self, document_id: int, *, expected_status: str | None = None, **updates: Any
    ) -> bool:
        if not updates:
            return False
        serialized: dict[str, Any] = {}
        for key, value in updates.items():
            if key in {"fields", "raw_ocr"}:
                target_key = "fields_json" if key == "fields" else "raw_ocr_json"
                serialized[target_key] = json.dumps(value, ensure_ascii=False)
            else:
                serialized[key] = value
        serialized["updated_at"] = _now_iso()

        assignments = ", ".join(
            f"{column} = {self.placeholder}" for column in serialized
        )
        sql = f"UPDATE documents SET {assignments} WHERE id = {self.placeholder}"
        params = list(serialized.values()) + [document_id]
        if expected_status is not None:
            sql += f" AND status = {self.placeholder}"
            params.append(expected_status)
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, params)
            return cursor.rowcount == 1

    def list_documents(self, limit: int = 200) -> list[dict[str, Any]]:
        sql = f"SELECT * FROM documents ORDER BY created_at DESC LIMIT {self.placeholder}"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [limit])
            rows = cursor.fetchall()
        return [self._row_to_document(row) for row in rows]

    def get_document(self, document_id: int) -> dict[str, Any] | None:
        sql = f"SELECT * FROM documents WHERE id = {self.placeholder}"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [document_id])
            row = cursor.fetchone()
        if not row:
            return None
        return self._row_to_document(row)

    def list_documents_by_status(self, statuses: list[str], limit: int = 500) -> list[dict[str, Any]]:
        if not statuses:
            return []
        placeholders = ", ".join(self.placeholder for _ in statuses)
        sql = (
            f"SELECT * FROM documents WHERE status IN ({placeholders}) "
            f"ORDER BY created_at ASC LIMIT {self.placeholder}"
        )
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [*statuses, limit])
            rows = cursor.fetchall()
        return [self._row_to_document(row) for row in rows]

    def count_by_status(self) -> dict[str, int]:
        sql = "SELECT status, COUNT(*) AS row_count FROM documents GROUP BY status"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql)
            rows = cursor.fetchall()
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = int(row["row_count"])
        return counts

    def delete_document(self, document_id: int) -> bool:
        sql = f"DELETE FROM documents WHERE id = {self.placeholder}"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [document_id])
            return int(cursor.rowcount or 0) > 0

    def rename_template_name(self, old_name: str, new_name: str) -> int:
        sql = (
            f"UPDATE documents SET template_name = {self.placeholder}, updated_at = {self.placeholder} "
            f"WHERE template_name = {self.placeholder}"
        )
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [new_name, now, old_name])
            return int(cursor.rowcount or 0)

    # ------------------------------------------------------------------
    # waybills 表操作
    # ------------------------------------------------------------------

    # Console writes only Boyi waybills (manual and OCR), which no longer carry
    # pickup or delivery fees; platform waybills keep both.
    _WAYBILL_FIELD_NAMES = [
        "waybill_no", "destination_site", "open_date", "receiver_address",
        "receiver_name", "receiver_phone", "sender_name", "sender_phone",
        "goods_name_lines", "package_type_lines", "quantity_lines",
        "weight_volume", "delivery_method", "freight_fee",
        "transfer_fee", "payment_method", "insurance_amount",
        "cod_amount", "remark", "scan_status",
    ]
    _PLATFORM_ONLY_FIELD_NAMES = [
        "pickup_fee", "delivery_fee", "recorded_cost", "to_pay_amount", "receipt_number",
    ]

    @classmethod
    def _waybill_query_table(cls, source: str | None = None) -> str:
        # Boyi manual rows always carry the linked platform route columns, so
        # the "博益开单" filter shows the same status as "全部来源".
        boyi_manual = cls._boyi_manual_query_select()
        if source == "manual":
            return f"({boyi_manual}) AS saved_waybills"
        if source and source != "all":
            return waybill_table(source)
        columns = ", ".join(cls._waybill_union_columns())
        platform_only = ", ".join(cls._PLATFORM_ONLY_FIELD_NAMES)
        return (
            f"(SELECT {columns}, {platform_only}, receipt_required, sender_address, "
            "NULL AS linked_platform, NULL AS linked_waybill_no, NULL AS linked_match_count, "
            f"NULL AS linked_platform_status FROM waybills UNION ALL {boyi_manual}) AS saved_waybills"
        )

    @classmethod
    def _boyi_manual_query_select(cls) -> str:
        boyi_absent = ", ".join(f"NULL AS {name}" for name in cls._PLATFORM_ONLY_FIELD_NAMES)
        boyi_columns, boyi_linked = cls._boyi_linked_route_columns()
        return (
            f"SELECT {boyi_columns}, {boyi_absent}, receipt_required, sender_address, "
            f"linked_platform, linked_waybill_no, {boyi_linked} "
            "FROM boyi_waybills b WHERE source='manual'"
        )

    @classmethod
    def _waybill_union_columns(cls) -> list[str]:
        return [
            "id", "document_id", *cls._WAYBILL_FIELD_NAMES,
            "writer_id", "source", "status", "created_at", "updated_at",
            "source_scope", "source_record_id", "source_account_id", "source_permission_scope",
        ]

    @classmethod
    def _boyi_linked_route_columns(cls) -> tuple[str, str]:
        """Boyi columns whose route status follows the linked platform waybill.

        Only an exactly matched, uncancelled platform row replaces the Boyi
        status and scan text; missing, ambiguous or cancelled matches keep the
        Boyi values and are labelled by _row_to_waybill.
        """
        def linked(expr: str) -> str:
            branches = " ".join(
                f"WHEN '{platform}' THEN (SELECT {expr} FROM {waybill_table(platform)} p "
                f"WHERE p.source = '{platform}' AND p.waybill_no = b.linked_waybill_no)"
                for platform in _LINKED_ROUTE_PLATFORMS
            )
            return f"CASE b.linked_platform {branches} END"

        count, status = linked("COUNT(*)"), linked("MAX(p.status)")
        follows = f"b.status <> 'cancelled' AND {count} = 1 AND {status} <> 'cancelled'"
        replaced = {
            "status": f"CASE WHEN {follows} THEN {status} ELSE b.status END AS status",
            "scan_status": f"CASE WHEN {follows} THEN {linked('MAX(p.scan_status)')} ELSE b.scan_status END AS scan_status",
        }
        return (
            ", ".join(replaced.get(name, f"b.{name}") for name in cls._waybill_union_columns()),
            f"{count} AS linked_match_count, {status} AS linked_platform_status",
        )

    def _field_value(self, fields: dict[str, Any], field_name: str) -> str:
        entry = fields.get(field_name, "")
        if isinstance(entry, dict):
            return str(entry.get("value", "") or "")
        return str(entry or "")

    def _insert_waybill(
        self,
        cursor: Any,
        *,
        fields: dict[str, Any],
        document_id: int | None,
        writer_id: str,
        source: str,
        now: str,
    ) -> int:
        columns = [
            "document_id", *self._WAYBILL_FIELD_NAMES,
            "writer_id", "source", "created_at", "updated_at",
        ]
        values = [document_id]
        for fname in self._WAYBILL_FIELD_NAMES:
            value = self._field_value(fields, fname)
            values.append(_waybill_date_bound(value) if fname == "open_date" else value)
        values.extend([writer_id, source, now, now])

        if source == "manual":
            receipt_value = self._field_value(fields, "receipt_required")
            if receipt_value not in ("0", "1"):
                raise ValueError("博益运单回单选项必须明确为 0 或 1")
            columns.append("receipt_required")
            values.append(int(receipt_value))
            columns.append("sender_address")
            values.append(self._field_value(fields, "sender_address"))

        placeholders = ", ".join(self.placeholder for _ in columns)
        col_names = ", ".join(columns)
        table = waybill_table(source)
        sql = f"INSERT INTO {table} ({col_names}) VALUES ({placeholders})"
        cursor.execute(sql, values)
        return int(cursor.lastrowid)

    def _next_manual_waybill_no(self, cursor: Any, now: str) -> str:
        sequence_key = MANUAL_WAYBILL_SEQUENCE_KEY
        cursor.execute(
            (
                "INSERT INTO waybill_sequences "
                f"(sequence_key, current_value, updated_at) VALUES ({self.placeholder}, 1, {self.placeholder}) "
                "ON DUPLICATE KEY UPDATE current_value = current_value + 1, "
                f"updated_at = {self.placeholder}"
            ),
            [sequence_key, now, now],
        )
        cursor.execute(
            f"SELECT current_value FROM waybill_sequences WHERE sequence_key = {self.placeholder} FOR UPDATE",
            [sequence_key],
        )
        row = cursor.fetchone()
        if row is None or row.get("current_value") is None:
            raise ValueError("博益运单流水号状态缺失")
        return format_manual_waybill_no(int(row["current_value"]))

    def peek_next_manual_waybill_no(self) -> str:
        """读取下一张手工单预览号；实际保存仍以事务内生成值为准。"""
        sequence_key = MANUAL_WAYBILL_SEQUENCE_KEY
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                f"SELECT current_value FROM waybill_sequences WHERE sequence_key = {self.placeholder}",
                [sequence_key],
            )
            row = cursor.fetchone()
        if row is None:
            return format_manual_waybill_no(1)
        if row.get("current_value") is None:
            raise ValueError("博益运单流水号状态缺失")
        return format_manual_waybill_no(int(row["current_value"]) + 1)

    def create_waybill_from_fields(
        self, fields: dict[str, Any], document_id: int | None = None,
        writer_id: str = "", source: str = "ocr",
    ) -> int:
        """保存确认后的字段；博益手工单独立存入服务器 boyi_waybills。"""
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            return self._insert_waybill(
                cursor,
                fields=fields,
                document_id=document_id,
                writer_id=writer_id,
                source=source,
                now=now,
            )

    def create_manual_waybill(self, fields: dict[str, Any], writer_id: str = "") -> tuple[int, str]:
        """同一事务保存博益手工单并分配从 BY00001 开始的全局流水号。"""
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            waybill_no = self._next_manual_waybill_no(cursor, now)
            fields_with_number = dict(fields)
            fields_with_number["waybill_no"] = waybill_no
            waybill_id = self._insert_waybill(
                cursor,
                fields=fields_with_number,
                document_id=None,
                writer_id=writer_id,
                source="manual",
                now=now,
            )
            return waybill_id, waybill_no

    def get_waybill(self, waybill_id: int, *, source: str | None = None) -> dict[str, Any] | None:
        table = waybill_table(source)
        sql = f"SELECT * FROM {table} WHERE id = {self.placeholder} AND source = {self.placeholder}"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [waybill_id, source])
            row = cursor.fetchone()
        if not row:
            return None
        data = dict(row)
        for field in ("created_at", "updated_at"):
            if data.get(field) and hasattr(data[field], "strftime"):
                data[field] = data[field].strftime("%Y-%m-%d %H:%M:%S")
        return data

    def get_waybill_by_no(self, waybill_no: str, *, source: str | None = None) -> dict[str, Any] | None:
        table = self._waybill_query_table(source)
        sql = f"SELECT * FROM {table} WHERE waybill_no = {self.placeholder}"
        params = [str(waybill_no or "").strip()]
        if source:
            sql += f" AND source = {self.placeholder}"
            params.append(source)
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql + " LIMIT 2", params)
            rows = cursor.fetchall()
        if len(rows) > 1:
            raise ValueError("waybill number is ambiguous; specify a verified source identity")
        return self._row_to_waybill(rows[0]) if rows else None

    def get_linked_platform_waybill(self, platform: str, waybill_no: str) -> dict[str, Any]:
        """The one platform row a Boyi waybill is linked to, as _boyi_linked_route_columns matches it."""
        table = waybill_table(platform)
        sql = (f"SELECT waybill_no, open_date, status, source_account_id FROM {table} "
               f"WHERE source = {self.placeholder} AND waybill_no = {self.placeholder} LIMIT 2")
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [platform, str(waybill_no or "").strip()])
            rows = [dict(row) for row in cursor.fetchall()]
        if not rows:
            raise LookupError("绑定的平台运单尚未入库，请先在寄件运单查询中查询该平台运单。")
        if len(rows) > 1:
            raise LookupError("绑定的平台运单号在平台运单表中不唯一，未打印。")
        if rows[0].get("status") == "cancelled":
            raise LookupError("绑定的平台运单已作废，未打印。")
        return rows[0]

    def upsert_provider_waybill(
        self,
        payload: dict[str, Any],
        *,
        source: str,
        writer_id: str = "",
    ) -> dict[str, Any] | None:
        waybill_no = str(payload.get("waybill_no", "") or "").strip()
        if not waybill_no:
            raise ValueError("waybill_no is required")
        self._waybills.sync_records([payload], source=source, writer_id=writer_id)
        return self.get_waybill_by_no(waybill_no, source=source)

    def create_waybill_provider_snapshot(
        self,
        *,
        provider: str,
        remote_waybill_no: str = "",
        snapshot_kind: str,
        payload: dict[str, Any] | list[Any] | str | None,
        waybill_id: int | None = None,
    ) -> int:
        sql = (
            "INSERT INTO waybill_provider_snapshots "
            "(waybill_id, provider, remote_waybill_no, snapshot_kind, payload_json, created_at) "
            f"VALUES ({self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder})"
        )
        serialized = payload if isinstance(payload, str) else json.dumps(payload or {}, ensure_ascii=False)
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                sql,
                [
                    waybill_id,
                    str(provider or "").strip(),
                    str(remote_waybill_no or "").strip(),
                    str(snapshot_kind or "").strip(),
                    serialized,
                    _now_iso(),
                ],
            )
            return int(cursor.lastrowid)

    # ------------------------------------------------------------------
    # 回单统一索引表操作
    # ------------------------------------------------------------------

    def upsert_receipt_record(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        platform = self._normalize_receipt_platform(payload.get("platform"))
        table = receipt_table(platform)
        direction = self._normalize_receipt_direction(payload.get("direction"))
        waybill_no = str(payload.get("waybill_no", "") or "").strip()
        receipt_no = str(payload.get("receipt_no", "") or "").strip()
        if not platform or not direction:
            raise ValueError("platform and direction are required")
        if not waybill_no and not receipt_no:
            raise ValueError("waybill_no or receipt_no is required")

        raw_payload = payload.get("raw_payload", payload.get("raw_payload_json", {}))
        if isinstance(raw_payload, str):
            raw_payload_json = raw_payload
        else:
            raw_payload_json = json.dumps(raw_payload or {}, ensure_ascii=False)

        now = _now_iso()
        updated_at = str(payload.get("updated_at") or payload.get("synced_at") or now).strip() or now
        photo_count = self._safe_int(payload.get("photo_count"), default=0)
        photo_status = str(payload.get("photo_status") or ("已上传" if photo_count > 0 else "未上传")).strip()

        columns = [
            "platform",
            "direction",
            "waybill_no",
            "receipt_no",
            "return_waybill_no",
            "receipt_status",
            "audit_status",
            "photo_status",
            "photo_count",
            "signed_confirmed",
            "remote_updated_at",
            "raw_payload_json",
            "synced_at",
            "created_at",
            "updated_at",
        ]
        values = [
            platform,
            direction,
            waybill_no,
            receipt_no,
            str(payload.get("return_waybill_no", "") or "").strip(),
            str(payload.get("receipt_status", "") or "").strip(),
            str(payload.get("audit_status", "") or "").strip(),
            photo_status,
            photo_count,
            str(payload.get("signed_confirmed", "") or "").strip(),
            str(payload.get("remote_updated_at", "") or "").strip(),
            raw_payload_json,
            now,
            now,
            updated_at,
        ]
        placeholders = ", ".join(self.placeholder for _ in columns)
        update_params: list[Any] = []
        assignments_parts: list[str] = []
        for column in columns:
            if column in {"platform", "direction", "waybill_no", "receipt_no", "created_at"}:
                continue
            if column == "audit_status":
                completed_placeholders = ", ".join(self.placeholder for _ in _RECEIPT_COMPLETED_AUDIT_STATUSES)
                pending_placeholders = ", ".join(self.placeholder for _ in _RECEIPT_PENDING_AUDIT_STATUSES)
                pending_like_conditions: list[str] = []
                for _ in _RECEIPT_PENDING_AUDIT_LIKE_PAIRS:
                    pending_like_conditions.append(
                        f"(VALUES(audit_status) LIKE {self.placeholder} AND VALUES(audit_status) LIKE {self.placeholder})"
                    )
                pending_conditions = [
                    "VALUES(audit_status) = ''",
                    f"VALUES(audit_status) IN ({pending_placeholders})",
                    *pending_like_conditions,
                ]
                assignments_parts.append(
                    "audit_status = CASE "
                    f"WHEN audit_status IN ({completed_placeholders}) "
                    f"AND ({' OR '.join(pending_conditions)}) "
                    "THEN audit_status ELSE VALUES(audit_status) END"
                )
                update_params.extend(_RECEIPT_COMPLETED_AUDIT_STATUSES)
                update_params.extend(_RECEIPT_PENDING_AUDIT_STATUSES)
                for left, right in _RECEIPT_PENDING_AUDIT_LIKE_PAIRS:
                    update_params.extend([left, right])
                continue
            assignments_parts.append(f"{column} = VALUES({column})")
        assignments = ", ".join(assignments_parts)
        sql = (
            f"INSERT INTO {table} (id, {', '.join(columns)}) "
            f"VALUES ({self.placeholder}, {placeholders}) "
            "ON DUPLICATE KEY UPDATE "
            f"{assignments}, id = LAST_INSERT_ID(id)"
        )
        with self.connect() as connection:
            cursor = connection.cursor()
            # One global receipt identity keeps existing attachment and audit
            # links valid across the three physical platform tables.
            cursor.execute("UPDATE receipt_sequences SET current_value=LAST_INSERT_ID(current_value+1) WHERE sequence_key='receipt_record'")
            if cursor.rowcount != 1:
                raise RuntimeError("receipt sequence is missing; run deployment migrations")
            cursor.execute("SELECT current_value FROM receipt_sequences WHERE sequence_key='receipt_record' FOR UPDATE")
            new_id = int(cursor.fetchone()["current_value"])
            cursor.execute(sql, [new_id, *values, *update_params])
            receipt_id = int(getattr(cursor, "lastrowid", 0) or 0)
            if not receipt_id:
                cursor.execute(
                    (
                        f"SELECT id FROM {table} "
                        f"WHERE platform = {self.placeholder} AND direction = {self.placeholder} "
                        f"AND waybill_no = {self.placeholder} AND receipt_no = {self.placeholder} "
                        "LIMIT 1"
                    ),
                    [platform, direction, waybill_no, receipt_no],
                )
                row = cursor.fetchone() or {}
                receipt_id = int(row.get("id") or 0)
        record = self.get_receipt_record(receipt_id) if receipt_id else None
        if (
            record
            and self._is_receipt_pending_audit_status(payload.get("audit_status"))
            and self._is_receipt_pending_audit_status(record.get("audit_status"))
        ):
            restored_status = self._latest_successful_receipt_audit_status(receipt_id)
            if restored_status:
                return self.update_receipt_audit_status(receipt_id, restored_status) or {
                    **record,
                    "audit_status": restored_status,
                }
        return record

    @staticmethod
    def _is_receipt_pending_audit_status(value: Any) -> bool:
        text = str(value or "").strip()
        if not text:
            return True
        if text in _RECEIPT_PENDING_AUDIT_STATUSES:
            return True
        return ("\u5ba1\u6838" in text) and ("\u5f85" in text or "\u672a" in text)

    @staticmethod
    def _receipt_audit_status_from_result(result: Any) -> str:
        normalized = str(result or "").strip().lower()
        if normalized == "passed":
            return _RECEIPT_COMPLETED_AUDIT_STATUSES[0]
        if normalized == "failed":
            return _RECEIPT_COMPLETED_AUDIT_STATUSES[1]
        return ""

    def _latest_successful_receipt_audit_status(self, receipt_id: int) -> str:
        try:
            logs = self.list_receipt_audit_logs(receipt_id, limit=20)
        except Exception:
            return ""
        for log in logs:
            if str(log.get("result_status") or "").strip().lower() != "success":
                continue
            if str(log.get("action") or "").strip() not in {"audit", "audit_original_page"}:
                continue
            request_summary = log.get("request_summary") if isinstance(log.get("request_summary"), dict) else {}
            audit_status = self._receipt_audit_status_from_result(request_summary.get("result"))
            if audit_status:
                return audit_status
        return ""

    def upsert_receipt_attachment(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        record_id = self._safe_int(payload.get("record_id"), default=0)
        if record_id <= 0:
            raise ValueError("record_id is required")
        file_hash = str(payload.get("file_hash") or "").strip() or None
        source_url = str(payload.get("source_url", "") or "").strip()
        now = _now_iso()
        columns = [
            "record_id",
            "attachment_type",
            "display_name",
            "source_url",
            "local_path",
            "file_hash",
            "mime_type",
            "file_size",
            "uploaded_at",
            "created_at",
            "updated_at",
        ]
        values = [
            record_id,
            str(payload.get("attachment_type", "") or "").strip(),
            str(payload.get("display_name", "") or "").strip(),
            source_url,
            str(payload.get("local_path", "") or "").strip(),
            file_hash,
            str(payload.get("mime_type", "") or "").strip(),
            self._safe_int(payload.get("file_size"), default=0),
            str(payload.get("uploaded_at", "") or "").strip(),
            now,
            now,
        ]
        with self.connect() as connection:
            cursor = connection.cursor()
            def update_existing(attachment_id: int) -> dict[str, Any] | None:
                cursor.execute(
                    (
                        f"UPDATE receipt_attachments SET attachment_type = {self.placeholder}, "
                        f"display_name = {self.placeholder}, source_url = {self.placeholder}, "
                        f"local_path = CASE WHEN {self.placeholder} <> '' THEN {self.placeholder} ELSE local_path END, "
                        f"file_hash = CASE WHEN {self.placeholder} <> '' THEN {self.placeholder} ELSE file_hash END, "
                        f"mime_type = CASE WHEN {self.placeholder} <> '' THEN {self.placeholder} ELSE mime_type END, "
                        f"file_size = CASE WHEN {self.placeholder} > 0 THEN {self.placeholder} ELSE file_size END, "
                        f"uploaded_at = CASE WHEN {self.placeholder} <> '' THEN {self.placeholder} ELSE uploaded_at END, "
                        f"updated_at = {self.placeholder} WHERE id = {self.placeholder}"
                    ),
                    [
                        values[1],
                        values[2],
                        values[3],
                        values[4],
                        values[4],
                        file_hash or "",
                        file_hash or "",
                        values[6],
                        values[6],
                        values[7],
                        values[7],
                        values[8],
                        values[8],
                        now,
                        int(attachment_id),
                    ],
                )
                return self.get_receipt_attachment(int(attachment_id))

            if source_url:
                cursor.execute(
                    (
                        "SELECT id FROM receipt_attachments "
                        f"WHERE record_id = {self.placeholder} AND source_url = {self.placeholder} "
                        "ORDER BY id ASC LIMIT 1"
                    ),
                    [record_id, source_url],
                )
                existing_by_source = cursor.fetchone()
                if existing_by_source and existing_by_source.get("id"):
                    return update_existing(int(existing_by_source["id"]))

            if file_hash:
                cursor.execute(
                    (
                        "SELECT id FROM receipt_attachments "
                        f"WHERE record_id = {self.placeholder} AND file_hash = {self.placeholder} "
                        "LIMIT 1"
                    ),
                    [record_id, file_hash],
                )
                existing = cursor.fetchone()
                if existing and existing.get("id"):
                    return update_existing(int(existing["id"]))
            placeholders = ", ".join(self.placeholder for _ in columns)
            cursor.execute(
                f"INSERT INTO receipt_attachments ({', '.join(columns)}) VALUES ({placeholders})",
                values,
            )
            attachment_id = int(cursor.lastrowid)
        return self.get_receipt_attachment(attachment_id)

    def record_receipt_audit_log(
        self,
        *,
        receipt_id: int | None = None,
        platform: str = "",
        direction: str = "",
        action: str,
        result_status: str = "",
        operator: str = "",
        request_summary: dict[str, Any] | list[Any] | str | None = None,
        response_status: str = "",
        message: str = "",
    ) -> int:
        safe_request = self._sanitize_receipt_log_payload(request_summary)
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    "INSERT INTO receipt_audit_logs "
                    "(receipt_id, platform, direction, action, result_status, operator, "
                    "request_summary_json, response_status, message, created_at) "
                    f"VALUES ({self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, "
                    f"{self.placeholder}, {self.placeholder}, {self.placeholder}, {self.placeholder}, "
                    f"{self.placeholder}, {self.placeholder})"
                ),
                [
                    receipt_id,
                    self._normalize_receipt_platform(platform),
                    self._normalize_receipt_direction(direction),
                    str(action or "").strip(),
                    str(result_status or "").strip(),
                    str(operator or "").strip(),
                    safe_request,
                    str(response_status or "").strip(),
                    redact_text(message).strip(),
                    _now_iso(),
                ],
            )
            return int(cursor.lastrowid)

    def update_receipt_audit_status(self, receipt_id: int, audit_status: str) -> dict[str, Any] | None:
        safe_id = self._safe_int(receipt_id, default=0)
        status = str(audit_status or "").strip()
        if safe_id <= 0:
            raise ValueError("receipt_id is required")
        if not status:
            raise ValueError("audit_status is required")
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT platform FROM receipt_records WHERE id=%s", [safe_id])
            record = cursor.fetchone()
            if not record:
                return None
            table = receipt_table(record["platform"])
            cursor.execute(
                (
                    f"UPDATE {table} "
                    f"SET audit_status = {self.placeholder}, updated_at = {self.placeholder}, synced_at = {self.placeholder} "
                    f"WHERE id = {self.placeholder}"
                ),
                [status, now, now, safe_id],
            )
        return self.get_receipt_record(safe_id)

    def search_receipts(
        self,
        filters: dict[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        filters = filters or {}
        page = max(int(page or 1), 1)
        page_size = min(max(int(page_size or 50), 10), 100)
        where_sql, params = self._build_receipt_search_where(filters)
        count_sql = f"SELECT COUNT(*) AS row_count FROM receipt_records WHERE {where_sql}"
        rows_sql = (
            "SELECT r.*, "
            "(SELECT a.id FROM receipt_attachments a WHERE a.record_id = r.id "
            "ORDER BY a.id ASC LIMIT 1) AS thumbnail_attachment_id "
            f"FROM receipt_records r WHERE {where_sql} "
            "ORDER BY r.updated_at DESC, r.id DESC "
            f"LIMIT {self.placeholder} OFFSET {self.placeholder}"
        )
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(count_sql, params)
            total = int((cursor.fetchone() or {}).get("row_count") or 0)
            total_pages = max((total + page_size - 1) // page_size, 1)
            page = min(page, total_pages)
            offset = (page - 1) * page_size
            cursor.execute(rows_sql, [*params, page_size, offset])
            rows = [self._row_to_receipt_record(row) for row in cursor.fetchall()]
        return {
            "rows": rows,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
                "offset": (page - 1) * page_size,
                "has_prev": page > 1,
                "has_next": page < total_pages,
            },
        }

    def _build_receipt_search_where(self, filters: dict[str, Any], *, table_alias: str = "") -> tuple[str, list[Any]]:
        column_prefix = f"{table_alias}." if table_alias else ""
        conditions = ["1=1", f"NOT ({column_prefix}platform = 'yunda' AND {column_prefix}direction = 'receive')"]
        params: list[Any] = []

        platform = self._normalize_receipt_platform(filters.get("platform"))
        if platform:
            conditions.append(f"{column_prefix}platform = {self.placeholder}")
            params.append(platform)

        direction = self._normalize_receipt_direction(filters.get("direction"))
        if direction:
            conditions.append(f"{column_prefix}direction = {self.placeholder}")
            params.append(direction)

        keyword = str(filters.get("q", "") or "").strip()
        if keyword:
            like = f"%{keyword}%"
            conditions.append(
                "("
                f"{column_prefix}waybill_no LIKE {self.placeholder} OR "
                f"{column_prefix}receipt_no LIKE {self.placeholder} OR "
                f"{column_prefix}return_waybill_no LIKE {self.placeholder}"
                ")"
            )
            params.extend([like, like, like])

        receipt_status = str(filters.get("receipt_status", "") or "").strip()
        if receipt_status and receipt_status.lower() != "all":
            conditions.append(f"{column_prefix}receipt_status = {self.placeholder}")
            params.append(receipt_status)

        audit_status = str(filters.get("audit_status", "") or "").strip()
        if audit_status and audit_status.lower() != "all":
            if audit_status == "待审核":
                conditions.append(
                    "("
                    f"{column_prefix}audit_status = {self.placeholder} OR "
                    f"({column_prefix}audit_status LIKE {self.placeholder} AND "
                    f"{column_prefix}audit_status LIKE {self.placeholder})"
                    ")"
                )
                params.extend([audit_status, "%待%", "%审核%"])
            else:
                conditions.append(f"{column_prefix}audit_status = {self.placeholder}")
                params.append(audit_status)

        photo_status = str(filters.get("photo_status", "") or "").strip().lower()
        if photo_status == "has_photo":
            conditions.append(f"{column_prefix}photo_count > 0")
        elif photo_status == "missing_photo":
            conditions.append(f"{column_prefix}photo_count = 0")

        date_from = str(filters.get("date_from", "") or "").strip()
        if date_from:
            conditions.append(f"{column_prefix}updated_at >= {self.placeholder}")
            params.append(_receipt_date_bound(date_from, end_of_day=False))

        date_to = str(filters.get("date_to", "") or "").strip()
        if date_to:
            conditions.append(f"{column_prefix}updated_at <= {self.placeholder}")
            params.append(_receipt_date_bound(date_to, end_of_day=True))

        return " AND ".join(conditions), params

    def get_receipt_record(self, receipt_id: int) -> dict[str, Any] | None:
        if int(receipt_id or 0) <= 0:
            return None
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    "SELECT r.*, "
                    "(SELECT a.id FROM receipt_attachments a WHERE a.record_id = r.id "
                    "ORDER BY a.id ASC LIMIT 1) AS thumbnail_attachment_id "
                    f"FROM receipt_records r WHERE r.id = {self.placeholder}"
                ),
                [int(receipt_id)],
            )
            row = cursor.fetchone()
        return self._row_to_receipt_record(row) if row else None

    def get_receipt_detail(self, receipt_id: int) -> dict[str, Any] | None:
        record = self.get_receipt_record(receipt_id)
        if not record:
            return None
        return {
            "record": record,
            "attachments": self.list_receipt_attachments(receipt_id),
            "audit_logs": self.list_receipt_audit_logs(receipt_id),
        }

    def list_receipt_attachments(self, receipt_id: int) -> list[dict[str, Any]]:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    "SELECT a.*, r.platform, r.direction, r.waybill_no "
                    "FROM receipt_attachments a "
                    "LEFT JOIN receipt_records r ON r.id = a.record_id "
                    f"WHERE a.record_id = {self.placeholder} "
                    "ORDER BY id ASC"
                ),
                [int(receipt_id)],
            )
            rows = cursor.fetchall()
        return [self._row_to_receipt_attachment(row) for row in self._dedupe_receipt_attachment_rows(rows)]

    def list_receipt_image_attachments_for_filters(self, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        where_sql, params = self._build_receipt_search_where(filters or {}, table_alias="r")
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    "SELECT a.*, r.platform, r.direction, r.waybill_no, r.receipt_no, "
                    "r.return_waybill_no, r.raw_payload_json "
                    "FROM receipt_attachments a "
                    "INNER JOIN receipt_records r ON r.id = a.record_id "
                    f"WHERE {where_sql} "
                    "ORDER BY r.updated_at DESC, r.id DESC, a.id ASC"
                ),
                params,
            )
            rows = cursor.fetchall()
        return [
            self._row_to_receipt_archive_attachment(row)
            for row in self._dedupe_receipt_attachment_rows(rows)
        ]

    def _receipt_attachment_row_score(self, row: dict[str, Any]) -> tuple[int, int, int]:
        has_local_path = 1 if str(row.get("local_path") or "").strip() else 0
        has_file_size = 1 if self._safe_int(row.get("file_size"), default=0) > 0 else 0
        attachment_id = self._safe_int(row.get("id"), default=0)
        return (has_local_path, has_file_size, attachment_id)

    def _dedupe_receipt_attachment_rows(self, rows: Any) -> list[dict[str, Any]]:
        output_order: list[tuple[str, str]] = []
        best_by_key: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows or []:
            data = dict(row or {})
            source_url = str(data.get("source_url") or "").strip()
            file_hash = str(data.get("file_hash") or "").strip()
            attachment_id = str(self._safe_int(data.get("id"), default=0))
            if source_url:
                key = ("source_url", source_url)
            elif file_hash:
                key = ("file_hash", file_hash)
            else:
                key = ("id", attachment_id)
            if key not in best_by_key:
                best_by_key[key] = data
                output_order.append(key)
                continue
            current = best_by_key[key]
            if self._receipt_attachment_row_score(data) > self._receipt_attachment_row_score(current):
                best_by_key[key] = data
        return [best_by_key[key] for key in output_order]

    def get_receipt_attachment(self, attachment_id: int) -> dict[str, Any] | None:
        if int(attachment_id or 0) <= 0:
            return None
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    "SELECT a.*, r.platform, r.direction, r.waybill_no "
                    "FROM receipt_attachments a "
                    "LEFT JOIN receipt_records r ON r.id = a.record_id "
                    f"WHERE a.id = {self.placeholder}"
                ),
                [int(attachment_id)],
            )
            row = cursor.fetchone()
        return self._row_to_receipt_attachment(row) if row else None

    def update_receipt_attachment_cache(
        self,
        attachment_id: int,
        *,
        local_path: str,
        file_hash: str,
        mime_type: str,
        file_size: int,
    ) -> None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    f"UPDATE receipt_attachments SET local_path = {self.placeholder}, "
                    f"file_hash = CASE WHEN file_hash IS NULL OR file_hash = '' THEN {self.placeholder} ELSE file_hash END, "
                    f"mime_type = {self.placeholder}, "
                    f"file_size = {self.placeholder}, updated_at = {self.placeholder} "
                    f"WHERE id = {self.placeholder}"
                ),
                [
                    str(local_path or "").strip(),
                    str(file_hash or "").strip(),
                    str(mime_type or "").strip(),
                    int(file_size or 0),
                    _now_iso(),
                    int(attachment_id),
                ],
            )

    def list_receipt_audit_logs(self, receipt_id: int, *, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                (
                    "SELECT * FROM receipt_audit_logs "
                    f"WHERE receipt_id = {self.placeholder} "
                    "ORDER BY created_at DESC, id DESC "
                    f"LIMIT {self.placeholder}"
                ),
                [int(receipt_id), int(limit)],
            )
            rows = cursor.fetchall()
        return [self._row_to_receipt_audit_log(row) for row in rows]

    def search_waybills(
        self,
        filters: dict[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int = 50,
        include_amounts: bool = True,
    ) -> dict[str, Any]:
        """Return one page with either full totals or just the list's validity warning."""
        filters = filters or {}
        page = max(int(page or 1), 1)
        page_size = min(max(int(page_size or 50), 10), 100)
        where_sql, params = self._build_waybill_search_where(filters)
        source = str(filters.get("source", "") or "").strip().lower()
        table = self._waybill_query_table(source)

        count_sql = f"SELECT COUNT(*) AS row_count FROM {table} WHERE {where_sql}"
        rows_sql = (
            f"SELECT * FROM {table} WHERE {where_sql} "
            f"ORDER BY {self._waybill_order_clause(filters)} "
            f"LIMIT {self.placeholder} OFFSET {self.placeholder}"
        )
        platform_amounts = (
            "NULL AS recorded_cost, NULL AS to_pay_amount"
            if source in {"manual", "ocr"}
            else "recorded_cost, to_pay_amount"
        )
        summary_sql = (
            "SELECT source, created_at, open_date, freight_fee, payment_method, cod_amount, "
            f"{platform_amounts} FROM {table} WHERE {where_sql}"
        )

        with self.connect() as connection:
            cursor = connection.cursor()
            # Keep count, page and summary in one repeatable-read snapshot.
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            if include_amounts:
                cursor.execute(count_sql, params)
                total = int(cursor.fetchone()["row_count"])
                cursor.execute(summary_sql, params)
                summary_rows = cursor.fetchall()
            else:
                summary, status_counts = self._waybill_list_summary(cursor, table, params, source, summary_sql, filters)
                total = summary["total"]
            total_pages = max((total + page_size - 1) // page_size, 1)
            page = min(page, total_pages)
            offset = (page - 1) * page_size
            cursor.execute(rows_sql, [*params, page_size, offset])
            rows = [self._row_to_waybill(row) for row in cursor.fetchall()]

        if include_amounts:
            summary = self._build_waybill_search_summary(summary_rows, total)
        return {
            "rows": rows,
            **({} if include_amounts else {"status_counts": status_counts}),
            "summary": summary,
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
                "offset": offset,
                "has_prev": page > 1,
                "has_next": page < total_pages,
            },
        }

    def _waybill_list_summary(self, cursor, table, params, source, summary_sql, filters):
        """Count all matches and missing platform fields in the page's read snapshot.

        Only plain, safely representable decimal text takes the SQL fast path.
        All other formats go back through the existing source-specific Python
        rules, including currency marks, exponents, invalid strings and COD.
        """
        def plain(field):
            return f"COALESCE({field}, '') REGEXP '^([+-]?[0-9]{{1,24}}([.][0-9]{{1,6}})?)?$'"

        local = f"WHEN {plain('freight_fee')} AND {plain('cod_amount')} THEN 0"
        if source in {"manual", "ocr"}:
            classification = f"CASE {local} ELSE -1 END"
        else:
            classification = (
                "CASE WHEN source IN ('ronghui', 'yunda') THEN "
                f"CASE WHEN {plain('recorded_cost')} AND {plain('to_pay_amount')} THEN "
                "(COALESCE(OCTET_LENGTH(recorded_cost), 0) = 0) + "
                "(COALESCE(OCTET_LENGTH(to_pay_amount), 0) = 0) ELSE -1 END "
                f"{local} ELSE -1 END"
            )
        # One grouped read for both the status tabs and the selected list. Let
        # SQL apply the exact same status predicate and collation as the page.
        scope, bound = self._build_waybill_search_where({**filters, "status": "all"})
        selected = str(filters.get("status") or "all").strip().lower()
        selected_classification = classification
        if selected != "all":
            selected_classification = f"CASE WHEN status = {self.placeholder} THEN {classification} END"
            bound = [normalize_waybill_status(selected), *bound]
        cursor.execute(
            f"SELECT status, {selected_classification} AS missing_fields, COUNT(*) AS n "
            f"FROM {table} WHERE {scope} GROUP BY status, missing_fields", bound,
        )
        status_counts = dict.fromkeys(WAYBILL_STATUS_LABELS, 0)
        status_counts["all"] = 0
        counts: dict[int, int] = {}
        for group in cursor.fetchall():
            n = int(group["n"])
            status_counts["all"] += n
            status = str(group["status"] or "").strip().lower()
            if status in WAYBILL_STATUS_LABELS:
                status_counts[status] += n
            if group["missing_fields"] is not None:
                missing = int(group["missing_fields"])
                counts[missing] = counts.get(missing, 0) + n
        if selected in status_counts and status_counts[selected] != sum(counts.values()):
            raise RuntimeError("状态分组与选中记录总数不一致")
        invalid = counts.get(1, 0) + 2 * counts.get(2, 0)
        if counts.get(-1):
            cursor.execute(f"{summary_sql} AND ({classification}) = -1", params)
            unusual = cursor.fetchall()
            if len(unusual) != counts[-1]:
                raise RuntimeError("运单金额核对行数不一致")
            for row in unusual:
                invalid += int(self._waybill_opening_cost(row)[1]) + int(self._waybill_pickup_payment(row)[1])
        return {"total": sum(counts.values()), "invalid_money_count": invalid}, status_counts

    def get_waybill_rows_by_keys(self, keys: list[tuple[str, int]]) -> list[dict[str, Any]]:
        """List rows of exactly these (source, id) keys, mapped like ``search_waybills``.

        Rows come from the same all-source query table, so a Boyi row carries the
        status of its linked platform waybill exactly as the list shows it. The
        result keeps the order of ``keys``; a key with no row is left out.
        """
        if not keys:
            return []
        table = self._waybill_query_table("all")
        match = " OR ".join(f"(source = {self.placeholder} AND id = {self.placeholder})" for _ in keys)
        params = [value for source, row_id in keys for value in (source, int(row_id))]
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(f"SELECT * FROM {table} WHERE waybill_no <> '' AND ({match})", params)
            found = {(str(row["source"]), int(row["id"])): self._row_to_waybill(row) for row in cursor.fetchall()}
        return [found[key] for key in ((source, int(row_id)) for source, row_id in keys) if key in found]

    def _build_waybill_search_where(self, filters: dict[str, Any]) -> tuple[str, list[Any]]:
        conditions = ["waybill_no <> ''"]
        params: list[Any] = []

        keyword = str(filters.get("q", "") or "").strip()
        if keyword:
            like = f"%{keyword}%"
            conditions.append(
                "("
                "waybill_no LIKE {0} OR receiver_name LIKE {0} OR receiver_phone LIKE {0} "
                "OR sender_name LIKE {0} OR sender_phone LIKE {0}"
                ")".format(self.placeholder)
            )
            params.extend([like] * 5)

        date_from = str(filters.get("date_from", "") or "").strip()
        if date_from:
            conditions.append(f"open_date >= {self.placeholder}")
            params.append(_waybill_date_bound(date_from))

        date_to = str(filters.get("date_to", "") or "").strip()
        if date_to:
            conditions.append(f"open_date <= {self.placeholder}")
            params.append(_waybill_date_bound(date_to))

        status = normalize_waybill_status(filters.get("status", "")) if filters.get("status") else ""
        if status and str(filters.get("status", "")).strip().lower() != "all":
            conditions.append(f"status = {self.placeholder}")
            params.append(status)

        source = str(filters.get("source", "") or "").strip().lower()
        if source and source != "all":
            conditions.append(f"source = {self.placeholder}")
            params.append(source)

        payment_method = str(filters.get("payment_method", "") or "").strip()
        if payment_method:
            conditions.append(f"payment_method = {self.placeholder}")
            params.append(payment_method)

        delivery_method = str(filters.get("delivery_method", "") or "").strip()
        if delivery_method:
            conditions.append(f"delivery_method = {self.placeholder}")
            params.append(delivery_method)

        return " AND ".join(conditions), params

    def _waybill_order_clause(self, filters: dict[str, Any]) -> str:
        sort = str(filters.get("sort", "") or "open_date_desc").strip().lower()
        if sort == "open_date_asc":
            return "open_date ASC, created_at ASC, source ASC, id ASC"
        return "open_date DESC, created_at DESC, source DESC, id DESC"

    def update_manual_waybill(
        self,
        waybill_id: int,
        fields: dict[str, str],
        *,
        expected_fingerprint: str,
        request_id: str,
        request_sha256: str,
        actor_id: str,
        actor_name: str,
        validate_new_request: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Change one Boyi manual waybill and append its edit record atomically.

        The row is locked and compared with the fingerprint the operator edited;
        only changed columns are written. The same request replays its saved
        result; a reused request ID with other content is rejected.
        """
        table = waybill_table("manual")
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                f"SELECT * FROM {table} WHERE id = {self.placeholder} AND source = 'manual' FOR UPDATE",
                [int(waybill_id)],
            )
            row = cursor.fetchone()
            if row is None:
                raise ManualWaybillEditError("NOT_FOUND", "运单不存在或不是博益开单。")
            replayed = self._replay_manual_waybill_edit(cursor, waybill_id, request_id, request_sha256)
            if replayed is not None:
                return replayed
            if normalize_waybill_status(row.get("status")) == "cancelled":
                raise ManualWaybillEditError("CANCELLED", "运单已作废，不能修改。")
            if manual_waybill_fingerprint(row) != expected_fingerprint:
                raise ManualWaybillEditError("STALE", "运单已被修改，请关闭后重新打开再修改。")
            if not fields["weight_volume"] and split_manual_weight_volume(row.get("weight_volume")) is None:
                raise ManualWaybillEditError("WEIGHT_VOLUME_UNPARSED", "原重量 / 体积无法解析，请核对并重新填写后保存。")
            if validate_new_request is not None:
                validate_new_request()
            changes = []
            for field in MANUAL_WAYBILL_EDIT_FIELDS:
                before = _stored_text(row.get(field))
                after = _waybill_date_bound(fields[field]) if field == "open_date" else fields[field]
                if before != after:
                    changes.append({"field": field, "label": MANUAL_WAYBILL_EDIT_LABELS[field],
                                    "before": before, "after": after})
            if not changes:
                return {"outcome": "UNCHANGED", "changes": []}
            assignments = ", ".join(f"{item['field']} = {self.placeholder}" for item in changes)
            values = [int(item["after"]) if item["field"] == "receipt_required" else item["after"]
                      for item in changes]
            cursor.execute(
                f"UPDATE {table} SET {assignments}, updated_at = {self.placeholder} "
                f"WHERE id = {self.placeholder} AND source = 'manual'",
                [*values, _now_iso(), int(waybill_id)],
            )
            self._insert_manual_waybill_edit(cursor, row, request_id, request_sha256, actor_id, actor_name, changes)
            return {"outcome": "SAVED", "changes": changes}

    def _replay_manual_waybill_edit(
        self, cursor: Any, waybill_id: int, request_id: str, request_sha256: str,
    ) -> dict[str, Any] | None:
        """The saved result of this request ID, or None for a new request."""
        cursor.execute(
            f"SELECT waybill_id, request_sha256, changes_json FROM boyi_waybill_edit_logs "
            f"WHERE request_id = {self.placeholder} FOR UPDATE",
            [request_id],
        )
        prior = cursor.fetchone()
        if prior is None:
            return None
        if int(prior["waybill_id"]) != int(waybill_id) or prior["request_sha256"] != request_sha256:
            raise ManualWaybillEditError("REQUEST_REUSED", "同一保存请求不能用于其他内容，请刷新后重试。")
        changes = prior["changes_json"]
        return {"outcome": "REPLAYED",
                "changes": json.loads(changes) if isinstance(changes, (str, bytes)) else changes}

    def _insert_manual_waybill_edit(
        self, cursor: Any, row: dict[str, Any], request_id: str, request_sha256: str,
        actor_id: str, actor_name: str, changes: list[dict[str, Any]],
    ) -> None:
        cursor.execute(
            "INSERT INTO boyi_waybill_edit_logs (waybill_id, waybill_no, request_id, request_sha256, "
            "actor_id, actor_name, changes_json) VALUES "
            f"({', '.join([self.placeholder] * 7)})",
            [int(row["id"]), str(row.get("waybill_no") or ""), request_id, request_sha256,
             actor_id, actor_name, json.dumps(changes, ensure_ascii=False)],
        )

    def link_manual_waybill(
        self,
        waybill_id: int,
        platform: str,
        waybill_no: str,
        *,
        expected_platform: str,
        expected_waybill_no: str,
        request_id: str,
        request_sha256: str,
        actor_id: str,
        actor_name: str,
    ) -> dict[str, Any]:
        """Link (or clear) the platform waybill of one Boyi manual waybill.

        Inputs are already normalized. The row is locked and its current link
        must equal what the operator saw; the change is recorded with the
        manual edits in the same transaction and replays by request ID.
        """
        table = waybill_table("manual")
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                f"SELECT * FROM {table} WHERE id = {self.placeholder} AND source = 'manual' FOR UPDATE",
                [int(waybill_id)],
            )
            row = cursor.fetchone()
            if row is None:
                raise ManualWaybillEditError("NOT_FOUND", "运单不存在或不是博益开单。")
            replayed = self._replay_manual_waybill_edit(cursor, waybill_id, request_id, request_sha256)
            if replayed is not None:
                return replayed
            if normalize_waybill_status(row.get("status")) == "cancelled":
                raise ManualWaybillEditError("CANCELLED", "运单已作废，不能绑定平台运单。")
            current_platform = _stored_text(row.get("linked_platform"))
            current_no = _stored_text(row.get("linked_waybill_no"))
            if (current_platform, current_no) != (expected_platform, expected_waybill_no):
                raise ManualWaybillEditError("STALE", "平台运单绑定已被修改，请关闭后重新打开再操作。")
            if (current_platform, current_no) == (platform, waybill_no):
                return {"outcome": "UNCHANGED", "changes": []}
            changes = [{"field": "linked_waybill", "label": "绑定平台运单",
                        "before": waybill_link_text(current_platform, current_no),
                        "after": waybill_link_text(platform, waybill_no)}]
            cursor.execute(
                f"UPDATE {table} SET linked_platform = {self.placeholder}, linked_waybill_no = {self.placeholder}, "
                f"updated_at = {self.placeholder} WHERE id = {self.placeholder} AND source = 'manual'",
                [platform or None, waybill_no or None, _now_iso(), int(waybill_id)],
            )
            self._insert_manual_waybill_edit(cursor, row, request_id, request_sha256, actor_id, actor_name, changes)
            return {"outcome": "SAVED", "changes": changes}

    def list_manual_waybill_edits(self, waybill_id: int, *, limit: int = 20) -> list[dict[str, Any]]:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                "SELECT actor_name, actor_id, changes_json, created_at FROM boyi_waybill_edit_logs "
                f"WHERE waybill_id = {self.placeholder} ORDER BY created_at DESC, id DESC LIMIT {int(limit)}",
                [int(waybill_id)],
            )
            rows = cursor.fetchall()
        edits = []
        for row in rows:
            changes = row["changes_json"]
            created_at = row["created_at"]
            edits.append({
                "actor": str(row.get("actor_name") or row.get("actor_id") or ""),
                "created_at": created_at.strftime("%Y-%m-%d %H:%M") if hasattr(created_at, "strftime") else str(created_at)[:16],
                "changes": json.loads(changes) if isinstance(changes, (str, bytes)) else changes,
            })
        return edits

    def update_waybill_status(self, waybill_id: int, status: str, *, source: str | None = None) -> bool:
        normalized = normalize_waybill_status(status)
        if normalized not in WAYBILL_STATUS_LABELS:
            raise ValueError("Invalid waybill status")
        table = waybill_table(source)
        sql = (
            f"UPDATE {table} SET status = {self.placeholder}, updated_at = {self.placeholder} "
            f"WHERE id = {self.placeholder} AND source = {self.placeholder}"
        )
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [normalized, _now_iso(), int(waybill_id), source])
            return int(cursor.rowcount or 0) > 0

    def _waybill_opening_cost(self, row: dict[str, Any]) -> tuple[Decimal, bool]:
        source = str(row.get("source", "") or "").strip()
        field_name = "recorded_cost" if source in {"ronghui", "yunda"} else "freight_fee"
        if source in {"ronghui", "yunda"} and row.get(field_name) in (None, ""):
            return Decimal("0.00"), True
        return _to_money_decimal(row.get(field_name))

    def _waybill_pickup_payment(self, row: dict[str, Any]) -> tuple[Decimal, bool]:
        if row.get("source") in {"ronghui", "yunda"}:
            if row.get("to_pay_amount") in (None, ""):
                return Decimal("0.00"), True
            return _to_money_decimal(row.get("to_pay_amount"))
        payment_method = str(row.get("payment_method", "") or "")
        if "提付" not in payment_method and "到付" not in payment_method:
            return Decimal("0.00"), False
        cod_value = str(row.get("cod_amount", "") or "").strip()
        if cod_value:
            return _to_money_decimal(cod_value)
        return _to_money_decimal(row.get("freight_fee"))

    def _build_waybill_search_summary(self, rows: list[dict[str, Any]], total: int) -> dict[str, Any]:
        totals = {
            "opening_cost_total": Decimal("0.00"),
            "pickup_payment_total": Decimal("0.00"),
        }
        invalid_money_count = 0
        invalid_cost = False
        invalid_payment = False
        source_counts: dict[str, int] = {}
        latest_created_at = ""
        latest_open_date = ""

        for row in rows:
            source = str(row.get("source", "") or "unknown")
            source_counts[source] = source_counts.get(source, 0) + 1

            created_at = row.get("created_at")
            if created_at and hasattr(created_at, "strftime"):
                created_at_text = created_at.strftime("%Y-%m-%d %H:%M:%S")
            else:
                created_at_text = str(created_at or "")
            if created_at_text > latest_created_at:
                latest_created_at = created_at_text

            open_date = str(row.get("open_date", "") or "")
            if open_date > latest_open_date:
                latest_open_date = open_date

            amount, invalid = self._waybill_opening_cost(row)
            totals["opening_cost_total"] += amount
            invalid_money_count += int(invalid)
            invalid_cost = invalid_cost or invalid
            amount, invalid = self._waybill_pickup_payment(row)
            totals["pickup_payment_total"] += amount
            invalid_money_count += int(invalid)
            invalid_payment = invalid_payment or invalid

        opening_cost_total = "" if invalid_cost else _format_money(totals["opening_cost_total"])
        pickup_payment_total = "" if invalid_payment else _format_money(totals["pickup_payment_total"])
        return {
            "total": total,
            "manual_count": source_counts.get("manual", 0),
            "ocr_count": source_counts.get("ocr", 0),
            "fee_total": opening_cost_total,
            "opening_cost_total": opening_cost_total,
            "insurance_total": "0.00",
            "cod_total": pickup_payment_total,
            "pickup_payment_total": pickup_payment_total,
            "invalid_money_count": invalid_money_count,
            "latest_created_at": latest_created_at,
            "latest_open_date": latest_open_date,
        }

    def _row_to_waybill(self, row: Any) -> dict[str, Any]:
        data = dict(row)
        for field in ("created_at", "updated_at"):
            if data.get(field) and hasattr(data[field], "strftime"):
                data[field] = data[field].strftime("%Y-%m-%d %H:%M:%S")
        data["source_label"] = WAYBILL_SOURCE_LABELS.get(
            str(data.get("source", "") or ""),
            str(data.get("source", "") or "未知"),
        )
        status = normalize_waybill_status(data.get("status", ""))
        data["status"] = status
        data["status_label"] = WAYBILL_STATUS_LABELS[status]
        data["status_tone"] = WAYBILL_STATUS_TONES[status]
        scan_status = normalize_waybill_scan_status(data.get("scan_status", ""))
        data["scan_status"] = "" if status == "cancelled" else scan_status
        data["scan_status_short"] = "" if status == "cancelled" else short_waybill_scan_status(scan_status)
        opening_cost, invalid_cost = self._waybill_opening_cost(data)
        pickup_payment, invalid_payment = self._waybill_pickup_payment(data)
        data["opening_cost"] = "" if invalid_cost else _format_money(opening_cost)
        data["pickup_payment_amount"] = "" if invalid_payment else _format_money(pickup_payment)
        data["print_data_url"] = f"/waybills/{data.get('id')}/print-data"
        if data.get("source") in WAYBILL_SOURCE_LABELS:
            data["print_data_url"] += f"?source={data['source']}"
        linked_platform = str(data.get("linked_platform") or "")
        linked_no = str(data.get("linked_waybill_no") or "")
        data["linked_text"] = waybill_link_text(linked_platform, linked_no)
        data["linked_status_note"] = self._linked_status_note(data, status)
        tracking = {"tracking_number": data.get("waybill_no", "")}
        if linked_platform and linked_no:
            tracking = {"tracking_number": linked_no, "provider": linked_platform}
        elif data.get("source") in WAYBILL_LINK_PLATFORMS:
            # A known source takes precedence over numeric prefix detection.
            tracking["provider"] = data["source"]
        data["tracking_url"] = "/tracking?" + urlencode(tracking)
        return data

    @staticmethod
    def _linked_status_note(data: dict[str, Any], status: str) -> str:
        """Why a linked Boyi waybill does not show its platform route status."""
        platform = str(data.get("linked_platform") or "")
        if not platform or not data.get("linked_waybill_no") or status == "cancelled":
            return ""
        label = WAYBILL_LINK_PLATFORMS.get(platform, platform)
        if platform not in _LINKED_ROUTE_PLATFORMS:
            return f"{label}状态未接入"
        if data.get("linked_match_count") is None:
            # Platform rows were not looked up for this read (e.g. detail by ID).
            return ""
        count = int(data["linked_match_count"])
        if count == 0:
            return f"{label}单未入库"
        if count > 1:
            return f"{label}单号重复"
        if normalize_waybill_status(data.get("linked_platform_status")) == "cancelled":
            return f"{label}单已作废"
        return ""

    # ------------------------------------------------------------------
    # writers 表操作
    # ------------------------------------------------------------------

    def list_writers(self) -> list[dict[str, Any]]:
        sql = "SELECT * FROM writers ORDER BY display_name"
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql)
            return [dict(row) for row in cursor.fetchall()]

    def upsert_writer(self, writer_id: str, display_name: str = "") -> None:
        """插入或更新 writer，幂等。"""
        if not writer_id:
            return
        now = _now_iso()
        sql = (
            "INSERT INTO writers (writer_id, display_name, created_at) "
            f"VALUES ({self.placeholder}, {self.placeholder}, {self.placeholder}) "
            "ON DUPLICATE KEY UPDATE display_name = VALUES(display_name)"
        )
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, [writer_id, display_name or writer_id, now])

    # ------------------------------------------------------------------
    # 专线分流公司表操作
    # ------------------------------------------------------------------

    def search_line_haul_contacts(self, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        where_sql, params = self._build_line_haul_contact_where(filters or {})
        sql = (
            "SELECT id, company_name, service_area, address, contact_name, phone_numbers, "
            "remark, source_text, is_active, sort_order, created_at, updated_at "
            f"FROM line_haul_contacts WHERE {where_sql} "
            "ORDER BY sort_order ASC, company_name ASC, service_area ASC, id ASC"
        )
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(sql, params)
            rows = cursor.fetchall()
        return [self._row_to_line_haul_contact(row) for row in rows]

    def search_line_haul_contacts_page(
        self,
        filters: dict[str, Any] | None = None,
        *,
        page: int = 1,
        page_size: int = 50,
    ) -> dict[str, Any]:
        filters = filters or {}
        page = max(int(page or 1), 1)
        page_size = min(max(int(page_size or 50), 20), 100)
        offset = (page - 1) * page_size
        where_sql, params = self._build_line_haul_contact_where(filters)

        count_sql = (
            "SELECT COUNT(*) AS row_count, "
            "COALESCE(SUM(is_active = 1), 0) AS active_count, "
            "COALESCE(SUM(is_active = 0), 0) AS inactive_count "
            f"FROM line_haul_contacts WHERE {where_sql}"
        )
        rows_sql = (
            "SELECT id, company_name, service_area, address, contact_name, phone_numbers, "
            "remark, source_text, is_active, sort_order, created_at, updated_at "
            f"FROM line_haul_contacts WHERE {where_sql} "
            "ORDER BY sort_order ASC, company_name ASC, service_area ASC, id ASC "
            f"LIMIT {self.placeholder} OFFSET {self.placeholder}"
        )

        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(count_sql, params)
            count_row = cursor.fetchone() or {}
            total = int(count_row.get("row_count") or 0)
            total_pages = max((total + page_size - 1) // page_size, 1)
            page = min(page, total_pages)
            offset = (page - 1) * page_size

            cursor.execute(rows_sql, [*params, page_size, offset])
            rows = [self._row_to_line_haul_contact(row) for row in cursor.fetchall()]

        return {
            "rows": rows,
            "summary": {
                "total": total,
                "active_count": int(count_row.get("active_count") or 0),
                "inactive_count": int(count_row.get("inactive_count") or 0),
            },
            "pagination": {
                "page": page,
                "page_size": page_size,
                "total": total,
                "total_pages": total_pages,
                "offset": offset,
                "has_prev": page > 1,
                "has_next": page < total_pages,
            },
        }

    def get_line_haul_contact(self, contact_id: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                SELECT id, company_name, service_area, address, contact_name, phone_numbers,
                       remark, source_text, is_active, sort_order, created_at, updated_at
                FROM line_haul_contacts
                WHERE id = %s
                """,
                (int(contact_id),),
            )
            row = cursor.fetchone()
        return self._row_to_line_haul_contact(row) if row else None

    def create_line_haul_contact(self, values: dict[str, Any]) -> dict[str, Any]:
        payload = self._sanitize_line_haul_contact_payload(values)
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            sort_order = self._resolve_next_line_haul_sort_order(cursor, values.get("sort_order"))
            cursor.execute(
                """
                INSERT INTO line_haul_contacts (
                    company_name, service_area, address, contact_name, phone_numbers,
                    remark, source_text, is_active, sort_order, created_at, updated_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)
                """,
                (
                    payload["company_name"],
                    payload["service_area"],
                    payload["address"],
                    payload["contact_name"],
                    payload["phone_numbers"],
                    payload["remark"],
                    payload["source_text"],
                    sort_order,
                    now,
                    now,
                ),
            )
            contact_id = int(cursor.lastrowid)
            return self._select_line_haul_contact_for_cursor(cursor, contact_id)

    def update_line_haul_contact(self, contact_id: int, values: dict[str, Any]) -> dict[str, Any] | None:
        payload = self._sanitize_line_haul_contact_payload(values)
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                """
                UPDATE line_haul_contacts
                SET company_name = %s,
                    service_area = %s,
                    address = %s,
                    contact_name = %s,
                    phone_numbers = %s,
                    remark = %s,
                    source_text = %s,
                    updated_at = %s
                WHERE id = %s
                """,
                (
                    payload["company_name"],
                    payload["service_area"],
                    payload["address"],
                    payload["contact_name"],
                    payload["phone_numbers"],
                    payload["remark"],
                    payload["source_text"],
                    now,
                    int(contact_id),
                ),
            )
            if cursor.rowcount == 0:
                return None
            return self._select_line_haul_contact_for_cursor(cursor, int(contact_id))

    def delete_line_haul_contact(self, contact_id: int) -> dict[str, Any] | None:
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT id FROM line_haul_contacts WHERE id = %s", (int(contact_id),))
            if not cursor.fetchone():
                return None
            existing = self._select_line_haul_contact_for_cursor(cursor, int(contact_id))
            cursor.execute("DELETE FROM line_haul_contacts WHERE id = %s", (int(contact_id),))
            if cursor.rowcount == 0:
                return None
            return existing

    def rename_line_haul_company(self, current_name: str, new_name: str) -> int:
        current = str(current_name or "").strip()
        target = str(new_name or "").strip()
        if not current or not target:
            raise ValueError("公司名称不能为空。")
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute(
                "UPDATE line_haul_contacts SET company_name = %s, updated_at = %s WHERE company_name = %s",
                (target, _now_iso(), current),
            )
            return int(cursor.rowcount or 0)

    def import_line_haul_contacts(self, rows: list[dict[str, Any]]) -> dict[str, int]:
        stats = {"inserted": 0, "skipped_duplicate": 0}
        if not rows:
            return stats
        now = _now_iso()
        with self.connect() as connection:
            cursor = connection.cursor()
            cursor.execute("SELECT COALESCE(MAX(sort_order), 0) AS max_sort FROM line_haul_contacts")
            base_sort = int((cursor.fetchone() or {}).get("max_sort") or 0)
            for index, row in enumerate(rows, start=1):
                payload = self._sanitize_line_haul_contact_payload(row)
                cursor.execute(
                    """
                    SELECT id
                    FROM line_haul_contacts
                    WHERE company_name = %s
                      AND service_area = %s
                      AND address = %s
                      AND phone_numbers = %s
                    LIMIT 1
                    """,
                    (
                        payload["company_name"],
                        payload["service_area"],
                        payload["address"],
                        payload["phone_numbers"],
                    ),
                )
                if cursor.fetchone():
                    stats["skipped_duplicate"] += 1
                    continue
                cursor.execute(
                    """
                    INSERT INTO line_haul_contacts (
                        company_name, service_area, address, contact_name, phone_numbers,
                        remark, source_text, is_active, sort_order, created_at, updated_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, 1, %s, %s, %s)
                    """,
                    (
                        payload["company_name"],
                        payload["service_area"],
                        payload["address"],
                        payload["contact_name"],
                        payload["phone_numbers"],
                        payload["remark"],
                        payload["source_text"],
                        base_sort + index * 10,
                        now,
                        now,
                    ),
                )
                stats["inserted"] += 1
        return stats

    def _build_line_haul_contact_where(self, filters: dict[str, Any]) -> tuple[str, list[Any]]:
        conditions = ["1 = 1"]
        params: list[Any] = []
        q = str(filters.get("q", "") or "").strip()
        if q:
            like = f"%{q}%"
            conditions.append(
                "("
                "company_name LIKE %s OR service_area LIKE %s OR address LIKE %s OR "
                "contact_name LIKE %s OR phone_numbers LIKE %s OR remark LIKE %s"
                ")"
            )
            params.extend([like, like, like, like, like, like])
        return " AND ".join(conditions), params

    def _select_line_haul_contact_for_cursor(self, cursor: Any, contact_id: int) -> dict[str, Any]:
        cursor.execute(
            """
            SELECT id, company_name, service_area, address, contact_name, phone_numbers,
                   remark, source_text, is_active, sort_order, created_at, updated_at
            FROM line_haul_contacts
            WHERE id = %s
            """,
            (int(contact_id),),
        )
        return self._row_to_line_haul_contact(cursor.fetchone() or {})

    @staticmethod
    def _sanitize_line_haul_contact_payload(values: dict[str, Any]) -> dict[str, str]:
        payload = {field: str(values.get(field, "") or "").strip() for field in LINE_HAUL_CONTACT_FIELDS}
        if not payload["source_text"]:
            payload["source_text"] = " ".join(
                value for key, value in payload.items() if key != "source_text" and value
            )
        return payload

    @staticmethod
    def _resolve_next_line_haul_sort_order(cursor: Any, raw_value: Any) -> int:
        try:
            value = int(str(raw_value or "").strip())
            if value >= 0:
                return value
        except ValueError:
            pass
        cursor.execute("SELECT COALESCE(MAX(sort_order), 0) + 10 AS next_sort FROM line_haul_contacts")
        return int((cursor.fetchone() or {}).get("next_sort") or 10)

    # ------------------------------------------------------------------
    # 内部工具
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_int(value: Any, *, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _normalize_receipt_platform(value: Any) -> str:
        platform = str(value or "").strip().lower()
        return platform if platform in RECEIPT_PLATFORM_LABELS else ""

    @staticmethod
    def _normalize_receipt_direction(value: Any) -> str:
        direction = str(value or "").strip().lower()
        alias_map = {
            "sender": "send",
            "mailing": "send",
            "send": "send",
            "receiver": "receive",
            "delivery": "receive",
            "receive": "receive",
        }
        return alias_map.get(direction, "")

    @staticmethod
    def _receipt_detail_summary(raw_payload: Any, record: dict[str, Any] | None = None) -> dict[str, str]:
        record = dict(record or {})
        summary = {field: "" for field in RECEIPT_DETAIL_FIELD_CANDIDATES}
        summary["waybill_no"] = str(record.get("waybill_no") or "").strip()
        for field, candidates in RECEIPT_DETAIL_FIELD_CANDIDATES.items():
            if field == "waybill_no" and summary[field]:
                continue
            summary[field] = DocumentRepository._first_receipt_payload_value(raw_payload, candidates)
        if not summary["waybill_no"]:
            summary["waybill_no"] = str(record.get("receipt_no") or "").strip()
        return summary

    @staticmethod
    def _first_receipt_payload_value(payload: Any, candidates: tuple[str, ...]) -> str:
        for value in DocumentRepository._iter_receipt_payload_values(payload, set(candidates), depth=0):
            text = str(value or "").strip()
            if text:
                return text
        return ""

    @staticmethod
    def _iter_receipt_payload_values(payload: Any, candidates: set[str], *, depth: int) -> Iterator[Any]:
        if depth > 4:
            return
        if isinstance(payload, dict):
            for key, value in payload.items():
                if str(key) in candidates and value not in (None, ""):
                    yield value
            for value in payload.values():
                if isinstance(value, (dict, list, tuple)):
                    yield from DocumentRepository._iter_receipt_payload_values(value, candidates, depth=depth + 1)
            return
        if isinstance(payload, (list, tuple)):
            for item in payload:
                if isinstance(item, (dict, list, tuple)):
                    yield from DocumentRepository._iter_receipt_payload_values(item, candidates, depth=depth + 1)

    @staticmethod
    def _format_datetime_field(value: Any) -> str:
        if value and hasattr(value, "strftime"):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if value is None:
            return ""
        return str(value)

    def _row_to_receipt_record(self, row: Any) -> dict[str, Any]:
        data = dict(row or {})
        platform = self._normalize_receipt_platform(data.get("platform"))
        direction = self._normalize_receipt_direction(data.get("direction"))
        data["platform"] = platform
        data["platform_label"] = RECEIPT_PLATFORM_LABELS.get(platform, platform or "未知")
        data["direction"] = direction
        data["direction_label"] = RECEIPT_DIRECTION_LABELS.get(direction, direction or "未知")
        data["photo_count"] = self._safe_int(data.get("photo_count"), default=0)
        if not str(data.get("photo_status", "") or "").strip():
            data["photo_status"] = "已上传" if data["photo_count"] > 0 else "未上传"
        thumbnail_id = self._safe_int(data.pop("thumbnail_attachment_id", 0), default=0)
        data["thumbnail_url"] = f"/receipts/attachments/{thumbnail_id}" if thumbnail_id else ""
        raw_payload = data.pop("raw_payload_json", None)
        data["raw_payload"] = _loads_json(raw_payload, {})
        data["detail_summary"] = self._receipt_detail_summary(data["raw_payload"], data)
        for field in ("synced_at", "created_at", "updated_at"):
            data[field] = self._format_datetime_field(data.get(field))
        return data

    def _row_to_receipt_attachment(self, row: Any) -> dict[str, Any]:
        data = dict(row or {})
        attachment_id = self._safe_int(data.get("id"), default=0)
        data["id"] = attachment_id
        data["record_id"] = self._safe_int(data.get("record_id"), default=0)
        data["file_size"] = self._safe_int(data.get("file_size"), default=0)
        data["file_url"] = f"/receipts/attachments/{attachment_id}" if attachment_id else ""
        for field in ("created_at", "updated_at"):
            data[field] = self._format_datetime_field(data.get(field))
        return data

    def _row_to_receipt_archive_attachment(self, row: Any) -> dict[str, Any]:
        source = dict(row or {})
        data = self._row_to_receipt_attachment(source)
        data["receipt_no"] = str(source.get("receipt_no") or "").strip()
        data["return_waybill_no"] = str(source.get("return_waybill_no") or "").strip()
        data["receipt_raw_payload"] = _loads_json(source.get("raw_payload_json"), {})
        return data

    def _row_to_receipt_audit_log(self, row: Any) -> dict[str, Any]:
        data = dict(row or {})
        data["request_summary"] = redact_sensitive(
            _loads_json(data.pop("request_summary_json", None), {})
        )
        data["message"] = redact_text(data.get("message"))
        data["created_at"] = self._format_datetime_field(data.get("created_at"))
        return data

    def _sanitize_receipt_log_payload(self, value: Any) -> str:
        if isinstance(value, str):
            return redact_text(value)
        return json.dumps(redact_sensitive(value or {}), ensure_ascii=False)

    def _row_to_document(self, row: Any) -> dict[str, Any]:
        data = dict(row)
        data["fields"] = json.loads(data.pop("fields_json"))
        data["raw_ocr"] = json.loads(data.pop("raw_ocr_json"))
        return data

    def _row_to_line_haul_contact(self, row: Any) -> dict[str, Any]:
        data = dict(row or {})
        data["is_active"] = bool(data.get("is_active"))
        for field in ("created_at", "updated_at"):
            value = data.get(field)
            if hasattr(value, "strftime"):
                data[field] = value.strftime("%Y-%m-%d %H:%M:%S")
            elif value is None:
                data[field] = ""
            else:
                data[field] = str(value)
        return data

    def list_workflow_resources(self) -> list[dict[str, Any]]:
        return self._workflow_resources.list_records()

    def get_workflow_resource(self, resource_key: str) -> dict[str, Any] | None:
        return self._workflow_resources.get_record(resource_key)

    def upsert_workflow_resource(self, resource_key: str, config: dict[str, Any], source: str = "backend_console") -> None:
        self._workflow_resources.upsert(resource_key, config, source=source)

    def list_scheduled_tasks(self) -> list[dict[str, Any]]:
        return self._scheduled_tasks.list_tasks()

    def get_scheduled_task(self, task_id: str) -> dict[str, Any] | None:
        return self._scheduled_tasks.get_task(task_id)

    def list_scheduled_task_group(self, base_task_id: str) -> list[dict[str, Any]]:
        rows = self.list_scheduled_tasks()
        return [
            row for row in rows
            if _normalize_scheduled_task_group_id(str(row.get("id", "") or "")) == base_task_id
        ]

    def upsert_scheduled_task(
        self,
        *,
        task_id: str,
        name: str,
        tool_name: str,
        tool_params: dict[str, Any],
        cron_expression: str,
        enabled: bool,
    ) -> None:
        self._scheduled_tasks.upsert_task(
            {
                "id": task_id,
                "name": name,
                "tool_name": tool_name,
                "tool_params": tool_params,
                "cron_expression": cron_expression,
                "enabled": enabled,
            }
        )

    def delete_scheduled_task(self, task_id: str) -> None:
        self._scheduled_tasks.delete_task(task_id)

    def replace_scheduled_task_group(
        self,
        *,
        base_task_id: str,
        tasks: list[dict[str, Any]],
    ) -> None:
        existing_ids = {
            str(row.get("id", "") or "")
            for row in self.list_scheduled_task_group(base_task_id)
        }
        incoming_ids = {
            str(task.get("task_id", "") or "")
            for task in tasks
        }

        self._scheduled_tasks.replace_tasks(
            [
                {
                    "id": task["task_id"],
                    "name": task["name"],
                    "tool_name": task["tool_name"],
                    "tool_params": task.get("tool_params") or {},
                    "cron_expression": task["cron_expression"],
                    "enabled": bool(task.get("enabled", False)),
                }
                for task in tasks
            ],
            stale_task_ids=existing_ids - incoming_ids,
        )

    def update_scheduled_task_runtime(
        self,
        *,
        base_task_id: str,
        last_run: str | None,
        last_status: str | None,
        last_duration_ms: int | None,
        last_message: str | None = None,
    ) -> None:
        group_rows = self.list_scheduled_task_group(base_task_id)
        if not group_rows:
            return

        group_ids = [str(row.get("id", "") or "") for row in group_rows if str(row.get("id", "") or "")]
        if not group_ids:
            return

        self._scheduled_tasks.update_runtime_at(
            group_ids,
            last_run=last_run,
            last_status=last_status,
            last_duration_ms=last_duration_ms,
            last_message=last_message,
        )
