"""Stable facade for TMS session profiles."""

import math
from dataclasses import dataclass, field

from agent.tms_runtime.session_support import *  # noqa: F403
from agent.tms_runtime.session_adapters import (
    RonghuiSessionAdapter,
    SessionProviderAdapter,
    YundaSessionAdapter,
)
from agent.tms_runtime.session_persistence import SessionPersistenceMixin
from agent.tms_runtime.session_validation_service import SessionValidationMixin
from agent.tms_runtime.session_best_adapter import BestSessionAdapter


_BROWSER_ACTION_TIMEOUT_ENV = "TMS_BROWSER_ACTION_TIMEOUT_SECONDS"
_DEFAULT_BROWSER_ACTION_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class OriginalPageReadScope:
    """Host-only ownership of a connection pool. Never contains the live session."""

    invocation_id: str
    lease_id: str
    account_id: str
    on_completion: Callable[[Callable[[], None]], None] = field(repr=False)


class SessionBroker(SessionPersistenceMixin, SessionValidationMixin):
    def __init__(
        self,
        *,
        profile_name: str = "default",
        username_envs: tuple[str, ...] = DEFAULT_USERNAME_ENVS,
        password_envs: tuple[str, ...] = DEFAULT_PASSWORD_ENVS,
        phone_envs: tuple[str, ...] = DEFAULT_PHONE_ENVS,
        base_origin_envs: tuple[str, ...] = ("TMS_BASE_ORIGIN",),
        base_origin_default: str = BASE_ORIGIN,
        login_path_envs: tuple[str, ...] = (),
        login_path_default: str = LOGIN_PATH,
        home_path_envs: tuple[str, ...] = (),
        home_path_default: str = HOME_PATH,
        login_url_keywords: tuple[str, ...] = ("/system/login",),
        login_body_markers: tuple[str, ...] = ("用户名", "验证码", "system/login"),
        login_page_marker: str = LOGIN_PAGE_MARKER,
        login_mode: str = "image",
        require_phone: bool = False,
        state_dir_override: str | Path | None = None,
        execute_login_inline: bool = False,
        browser_action_timeout_sec: float | None = None,
    ) -> None:
        module_dir = Path(__file__).resolve().parent
        self.profile_name = _safe_profile_name(profile_name)
        self._username_envs = tuple(username_envs)
        self._password_envs = tuple(password_envs)
        self._phone_envs = tuple(phone_envs)
        self._base_origin_envs = tuple(base_origin_envs)
        self._base_origin_default = str(base_origin_default or BASE_ORIGIN).strip() or BASE_ORIGIN
        self._login_path_envs = tuple(login_path_envs)
        self._login_path_default = str(login_path_default or LOGIN_PATH).strip() or LOGIN_PATH
        self._home_path_envs = tuple(home_path_envs)
        self._home_path_default = str(home_path_default or HOME_PATH).strip() or HOME_PATH
        self._login_url_keywords = tuple(keyword for keyword in login_url_keywords if keyword)
        self._login_body_markers = tuple(marker for marker in login_body_markers if marker)
        self._login_page_marker = str(login_page_marker or "").strip()
        self._login_mode = str(login_mode or "image").strip().lower() or "image"
        self._require_phone = bool(require_phone)
        self._state_dir = Path(state_dir_override) if state_dir_override is not None else module_dir / "state"
        if state_dir_override is None and self.profile_name != "default":
            self._state_dir = self._state_dir / self.profile_name
        self._state_store = SessionStateStore(self._state_dir)
        self._meta_path = self._state_dir / "session_meta.json"
        self._storage_state_path = self._state_dir / "storage_state.json"
        self._cookies_path = self._state_dir / "cookies.json"
        self._pending_storage_state_path = self._state_dir / "pending_storage_state.json"
        self._pending_login_state_path = self._state_dir / "pending_login_state.json"
        self._login_profile_path = self._state_dir / "login_profile.json"
        self._lock = threading.RLock()
        self._original_page_request_lock = threading.Lock()
        self._read_adapters: dict[tuple[OriginalPageReadScope, int], HTTPAdapter] = {}
        self._login_operation_lock = threading.Lock()
        self._active_login_token: str | None = None
        self._state_epoch = 0
        self._execute_login_inline = bool(execute_login_inline)
        timeout_value: float | str
        if browser_action_timeout_sec is not None:
            timeout_value = browser_action_timeout_sec
        else:
            configured_timeout = os.getenv(_BROWSER_ACTION_TIMEOUT_ENV)
            timeout_value = (
                configured_timeout
                if configured_timeout is not None
                else _DEFAULT_BROWSER_ACTION_TIMEOUT_SECONDS
            )
        try:
            self._browser_action_timeout_sec = float(timeout_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{_BROWSER_ACTION_TIMEOUT_ENV} must be a positive number") from exc
        if not math.isfinite(self._browser_action_timeout_sec) or self._browser_action_timeout_sec <= 0:
            raise ValueError(f"{_BROWSER_ACTION_TIMEOUT_ENV} must be a positive number")
        self._health_snapshot_meta = self._load_meta()
        self._pending: PendingBrowser | None = None
        self._provider_adapter: SessionProviderAdapter = (
            BestSessionAdapter(self) if self._is_best_mode()
            else YundaSessionAdapter(self) if self._login_mode.startswith("yunda")
            else RonghuiSessionAdapter(self)
        )

    def _is_best_mode(self) -> bool:
        return self._login_mode == "best_qr"

    def _read_existing_meta_for_transition(self) -> dict[str, Any]:
        return self._state_store.read_dict(self._meta_path) or {}

    def _dependency_error(self, message: str) -> TMSAuthStateError:
        return TMSAuthStateError(
            "AUTH_UNAVAILABLE",
            (
                f"{message} "
                "请在项目 agent 目录执行 "
                "`.venv/bin/python -m pip install -r requirements.txt` 和 "
                "`.venv/bin/python -m playwright install chromium` 后重试。"
            ),
        )

    def send_code(self) -> dict[str, Any]:
        """Start the provider-specific login flow through the stable façade."""
        if self._execute_login_inline:
            return self._provider_adapter.send_code()
        return self._run_staged_login_operation("send", "")

    def submit_code(self, code: str) -> dict[str, Any]:
        """Complete the provider-specific login flow through the stable façade."""
        code_value = str(code or "").strip()
        if not code_value:
            raise TMSAuthStateError("AUTH_PENDING_CODE", "验证码不能为空。")
        if self._execute_login_inline:
            return self._provider_adapter.submit_code(code_value)
        return self._run_staged_login_operation("submit", code_value)

    def _session_from_saved_state_locked(self) -> requests.Session:
        storage_state = self._load_storage_state()
        cookies = storage_state.get("cookies", [])
        session = requests.Session()
        session.mount("https://", _RonghuiTLSAdapter())
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "Referer": self.resolve_login_config().home_url,
                "Origin": self.resolve_login_config().base_origin,
            }
        )
        for cookie in cookies:
            if not isinstance(cookie, dict):
                continue
            _set_requests_cookie_from_storage(session, cookie)
        return self._install_session_auth_hook(session)

    def describe_status(self, *, validate: bool = True, force: bool = False) -> dict[str, Any]:
        meta = self._validate(force=force) if validate else self._read_meta_snapshot()
        with self._lock:
            credentials = self._credentials_status_locked()
            return {
                "profile": self.profile_name,
                "status": meta["status"],
                "label": meta["label"],
                "status_tone": _status_tone(meta["status"]),
                "authenticated": meta["status"] == "authenticated",
                "pending_code": meta["status"] == "pending_code",
                "last_validation_at": meta.get("last_validation_at", ""),
                "last_error_summary": meta.get("last_error_summary", ""),
                "authenticated_at": meta.get("authenticated_at", ""),
                "pending_since": meta.get("pending_since", ""),
                "expires_at": meta.get("expires_at", ""),
                "has_saved_credentials": credentials["has_saved_credentials"],
                "has_manual_credentials": credentials["has_manual_credentials"],
                "has_env_credentials": credentials["has_env_credentials"],
                "credential_source": credentials["credential_source"],
                "challenge_type": meta.get("challenge_type", "") if meta["status"] == "pending_code" else "",
                "challenge_label": meta.get("challenge_label", "") if meta["status"] == "pending_code" else "",
                "captcha_image": meta.get("captcha_image", "") if meta["status"] == "pending_code" else "",
                "captcha_image_mime": meta.get("captcha_image_mime", "") if meta["status"] == "pending_code" else "",
                "captcha_captured_at": meta.get("captcha_captured_at", "") if meta["status"] == "pending_code" else "",
                "account_choices": meta.get("account_choices", []) if meta["status"] == "pending_code" else [],
            }

    def health_snapshot(self) -> dict[str, Any]:
        """Return the last persisted status without waiting on provider I/O."""

        meta = dict(getattr(self, "_health_snapshot_meta", None) or self._load_meta())
        status = str(meta.get("status") or "error")
        return {
            "profile": self.profile_name,
            "status": status,
            "label": str(meta.get("label") or _status_label(status)),
            "status_tone": _status_tone(status),
            "authenticated": status == "authenticated",
            "pending_code": status == "pending_code",
            "last_validation_at": str(meta.get("last_validation_at") or ""),
            "last_error_summary": str(meta.get("last_error_summary") or ""),
            "authenticated_at": str(meta.get("authenticated_at") or ""),
            "pending_since": str(meta.get("pending_since") or ""),
            "expires_at": str(meta.get("expires_at") or ""),
        }

    def ensure_authenticated(self, *, validate: bool = True) -> dict[str, Any]:
        status = self.describe_status(validate=validate)
        if status["status"] == "authenticated":
            return status
        if status["status"] == "pending_code":
            challenge_label = str(status.get("challenge_label") or "验证码").strip()
            challenge_type = str(status.get("challenge_type") or "").strip().lower()
            if self._is_yunda_mode():
                raise TMSAuthStateError("AUTH_PENDING_CODE", YUNDA_SMS_PENDING_MESSAGE)
            if challenge_type == "qr":
                raise TMSAuthStateError("AUTH_PENDING_CODE", "百世快运二维码已生成，等待微信扫码确认。")
            if challenge_type == "image":
                raise TMSAuthStateError("AUTH_PENDING_CODE", f"融辉{challenge_label}已生成，等待人工提交验证码。")
            raise TMSAuthStateError("AUTH_PENDING_CODE", "短信验证码已发送，等待人工提交验证码。")
        raise TMSAuthStateError("AUTH_REQUIRED", status.get("last_error_summary") or "当前未登录或登录态已过期。")

    def build_requests_session(self, *, validate: bool = True) -> requests.Session:
        if validate:
            self.ensure_authenticated(validate=True)
        with self._lock:
            if self._active_login_token is not None:
                raise TMSAuthStateError("BLOCKED_LOGIN", "该账号正在登录，本次动作未排队。")
            if not self._storage_state_path.exists():
                raise TMSAuthStateError("AUTH_REQUIRED", "共享登录态不存在，请重新登录。")
            return self._session_from_saved_state_locked()

    def build_requests_session_unchecked(self) -> requests.Session:
        return self.build_requests_session(validate=False)

    def _borrow_read_adapter_locked(self, session: requests.Session, scope: OriginalPageReadScope) -> None:
        # Only a connection pool survives. Keep the freshly restored headers,
        # cookies and response hooks, even if the previous request set cookies.
        key = (scope, self._state_epoch)
        fresh = session.adapters["https://"]
        previous = self._read_adapters.get(key)
        if previous is not None:
            session.mount("https://", previous)
            fresh.close()
            return

        def release():
            # The Host drains all in-flight requests before revoking the grant.
            with self._lock:
                adapter = self._read_adapters.pop(key, None)
            if adapter is not None:
                adapter.close()

        scope.on_completion(release)
        self._read_adapters[key] = fresh

    def request_original_page(
        self, method: str, url: str, *, timeout: float,
        deadline_monotonic: float | None = None, cancelled: threading.Event | None = None,
        response_consumer: Callable[[requests.Response], Any] | None = None,
        request_timeout: tuple[float, float] | None = None,
        read_scope: OriginalPageReadScope | None = None,
        **kwargs: Any,
    ) -> Any:
        """Carry upstream response state across this profile's raw page requests."""
        deadline = time.monotonic() + timeout
        if deadline_monotonic is not None:
            deadline = min(deadline, deadline_monotonic)

        def remaining_budget() -> float:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (cancelled is not None and cancelled.is_set()):
                raise TimeoutError("原页请求已超时或取消，本次等待中的动作未发送。")
            return remaining

        with self._lock:
            epoch = self._state_epoch
            if self._active_login_token is not None:
                raise TMSAuthStateError("BLOCKED_LOGIN", "该账号正在登录，本次动作未排队。")
        # Serialize the request and commit so a parallel page resource cannot
        # replace a newer cookie jar with the state it started with. Login and
        # status operations retain their short, independent state lock.
        if not self._original_page_request_lock.acquire(timeout=remaining_budget()):
            raise TimeoutError("原页请求等待已超时，本次动作未发送。")
        session = None
        borrowed = False
        try:
            with self._lock:
                if epoch != self._state_epoch:
                    raise TMSAuthStateError("BLOCKED_LOGIN", "账号登录状态已变化，本次等待中的动作未发送。")
                remaining_budget()
                session = self.build_requests_session(validate=False)
                if read_scope is not None and response_consumer is not None and url.startswith("https://"):
                    self._borrow_read_adapter_locked(session, read_scope)
                    borrowed = True
                domain = urlparse(self.resolve_login_config().base_origin).hostname or ""
                before = self._storage_cookies_from_requests_session(session, domain)
            budget = remaining_budget()
            transport_timeout = (
                tuple(min(value, budget) for value in request_timeout) if request_timeout is not None else budget
            )
            response = session.request(method, url, timeout=transport_timeout, **kwargs)
            try:
                result = response_consumer(response) if response_consumer is not None else response
            finally:
                after = self._storage_cookies_from_requests_session(session, domain)
                with self._lock:
                    if epoch != self._state_epoch or self._active_login_token is not None:
                        raise TMSAuthStateError("BLOCKED_LOGIN", "账号登录状态已变化，本次旧响应未采用。")
                    if after != before:
                        # HTTP errors can also set session state. Preserve
                        # browser origins and login metadata; this is not login.
                        state = self._load_storage_state()
                        state["cookies"] = after
                        self._state_store.write_dict(self._storage_state_path, state)
            return result
        finally:
            if session is not None:
                if borrowed:
                    # Session.close() must not close the invocation-owned HTTPS pool.
                    session.adapters.pop("https://", None)
                session.close()
            self._original_page_request_lock.release()

    def get_storage_state_path(self, *, validate: bool = True) -> str:
        if validate:
            self.ensure_authenticated(validate=True)
        with self._lock:
            if self._active_login_token is not None:
                raise TMSAuthStateError("BLOCKED_LOGIN", "该账号正在登录，本次动作未排队。")
            if not self._storage_state_path.exists():
                raise TMSAuthStateError("AUTH_REQUIRED", "共享 storage state 不存在，请重新登录。")
            return str(self._storage_state_path)

    def __getattr__(self, name):
        adapter = self.__dict__.get("_provider_adapter")
        if adapter is not None and hasattr(type(adapter), name):
            return getattr(adapter, name)
        raise AttributeError(f"{type(self).__name__!s} has no attribute {name!r}")


_SESSION_BROKERS: dict[str, SessionBroker] = {}
_SESSION_BROKERS_LOCK = threading.Lock()


def build_session_broker(
    profile_name: str = "default",
    *,
    state_dir_override: str | Path | None = None,
    execute_login_inline: bool = False,
    browser_action_timeout_sec: float | None = None,
) -> SessionBroker:
    normalized = _safe_profile_name(profile_name)
    if normalized == "ronghui":
        normalized = "default"
    common = {
        "profile_name": normalized,
        "state_dir_override": state_dir_override,
        "execute_login_inline": execute_login_inline,
        "browser_action_timeout_sec": browser_action_timeout_sec,
    }
    if normalized.startswith("best_"):
        return SessionBroker(
            **common,
            username_envs=(), password_envs=(), phone_envs=(),
            base_origin_envs=(), base_origin_default="https://v5.800best.com",
            login_path_default="/login", home_path_default="/",
            login_url_keywords=("/login",),
            login_body_markers=("普通密码登录", "请输入用户名"),
            login_page_marker="", login_mode="best_qr",
        )
    if normalized == "yunda" or normalized.startswith("yunda_"):
        return SessionBroker(
            **common,
            username_envs=YUNDA_USERNAME_ENVS if normalized == "yunda" else (),
            password_envs=YUNDA_PASSWORD_ENVS if normalized == "yunda" else (),
            phone_envs=YUNDA_PHONE_ENVS if normalized == "yunda" else (),
            base_origin_envs=YUNDA_BASE_ORIGIN_ENVS,
            base_origin_default=YUNDA_BASE_ORIGIN,
            login_path_envs=YUNDA_LOGIN_PATH_ENVS,
            login_path_default=YUNDA_LOGIN_PATH,
            home_path_envs=YUNDA_HOME_PATH_ENVS,
            home_path_default=YUNDA_HOME_PATH,
            login_url_keywords=("ky-sso.yunda56.com/login", "/login"),
            login_body_markers=("用户登录", "请输入用户名"),
            login_page_marker="",
            login_mode="yunda_password",
            require_phone=False,
        )
    if normalized != "default":
        # Every managed non-default account owns an independent saved
        # credential file and session directory. It must never inherit a
        # deployment-wide username/password from another account.
        return SessionBroker(
            **common,
            username_envs=(),
            password_envs=(),
            phone_envs=(),
        )
    return SessionBroker(**common)


def get_session_broker(profile_name: str = "default") -> SessionBroker:
    normalized = _safe_profile_name(profile_name)
    if normalized == "ronghui":
        normalized = "default"
    with _SESSION_BROKERS_LOCK:
        broker = _SESSION_BROKERS.get(normalized)
        if broker is None:
            broker = build_session_broker(normalized)
            _SESSION_BROKERS[normalized] = broker
        return broker
