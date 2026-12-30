"""A short-lived, per-account browser for fixed report adapters. No user program or URL inputs."""
from __future__ import annotations

from contextlib import contextmanager
from threading import Lock

from agent.tms_runtime.browser_capacity import BrowserBusy, browser_slot
from agent.tms_runtime.direct_business import DirectBusinessError
from agent.tms_runtime.session_support import _chromium_launch_kwargs

_EXCLUSIVE = Lock()


def timeout_ms(budget, seconds=12):
    return max(1, int(1000 * budget.remaining(ceiling=seconds)))


def _local_socket(_socket):
    # An intercepted socket without a connect call stays entirely local.
    # Synchronous close inside this callback can block Playwright's dispatcher and timeout handling.
    return None


@contextmanager
def report_session(broker, budget):
    from playwright.sync_api import Error, TimeoutError, sync_playwright

    if not _EXCLUSIVE.acquire(timeout=budget.remaining(ceiling=4)):
        raise DirectBusinessError("REPORT_TIMEOUT", "原站查询正在使用浏览器，请稍后再查。")
    try:
        with browser_slot(timeout=budget.remaining(ceiling=4)), sync_playwright() as pw:
            browser = pw.chromium.launch(**_chromium_launch_kwargs(), timeout=timeout_ms(budget))
            try:
                context = browser.new_context(
                    storage_state=broker.get_storage_state_path(validate=False),
                    timezone_id="Asia/Shanghai", service_workers="block", accept_downloads=False,
                )
                context.route_web_socket("**/*", _local_socket)
                yield context
                context.close()
            finally:
                browser.close()
    except (TimeoutError, BrowserBusy):
        raise DirectBusinessError("REPORT_TIMEOUT", "原站页面超时，无法确认查询结果。") from None
    except Error:
        raise DirectBusinessError("PLATFORM_UNREACHABLE", "原站页面不可用，请核对登录状态。") from None
    finally:
        _EXCLUSIVE.release()
