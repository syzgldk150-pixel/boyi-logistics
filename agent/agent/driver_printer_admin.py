"""Signed, super-admin-only management of the station's C-Lodop destination."""

from threading import Lock
from time import monotonic

from agent.driver_printer_settings import read_settings, save_settings
from agent.tms_runtime import driver_delivery as delivery
from shared.async_work import drain_thread
from shared.driver_dispatch import DriverError, check
from shared.driver_printer import validate_request


# A burst of administrative probes must not start a fleet of browser processes.
# Driver print jobs have their own single consumer and never wait for this lock.
_browser = Lock()


def _exclusive(work, *args):
    check(_browser.acquire(blocking=False), "门店打印检测或测试正在进行，请稍后再试")
    try:
        return work(*args)
    finally:
        _browser.release()


def _write(action, data, latest_start):
    if monotonic() > latest_start:
        return {"error": "等待时间过长，未执行本次操作，请重新检查打印机"}
    host, printer = data["host"], data["printer"]
    try:
        if action == "printer-test":
            return _exclusive(delivery.test_printer, host, printer)
        check(read_settings()["revision"] == data["revision"], "打印设置已被修改，请重新读取后再保存")
        names = _exclusive(delivery.printer_names, host)
        check(names.count(printer) == 1, "没有找到唯一匹配的打印机，请重新检测并选择")
        return save_settings(host, printer, data["revision"])
    except DriverError as exc:
        return {"error": str(exc)}
    except Exception:
        # Once a print is attempted a broken connection is not evidence that nothing was printed.
        if action == "printer-test":
            return {"state": "unknown", "reason": "测试打印结果不明，请先核对出纸，未自动重试"}
        return {"error": "无法确认打印设置保存结果，请重新读取核对"}


async def manage(invocations, actor_id, action, data):
    validate_request(action, data)
    if action in ("printer-read", "printer-detect"):
        async def read():
            if action == "printer-read":
                return await drain_thread(read_settings)
            return {"printers": await drain_thread(_exclusive, delivery.printer_names, data["host"])}

        return await invocations.call_read(operation="driver-" + action, handler=read)

    # Bind the signed administrator and browser request to the exact target. The same
    # click gets its original receipt, even after a timeout or a service handover.
    # Leave room for browser startup, C-Lodop and the acknowledgement within the HTTP budget.
    latest_start = monotonic() + 4
    logged = await invocations.call_business(
        operation="driver-" + action,
        request_id=data["requestId"],
        actor_id=str(actor_id),
        source="console",
        arguments={k: v for k, v in data.items() if k != "requestId"},
        resource_keys=(("business", "driver-printer", "station", "admin"),),
        write=True,
        handler=lambda: drain_thread(_write, action, data, latest_start),
        verify=lambda result: result.get("state") == "queued" if action == "printer-test"
        else result.get("source") == "saved",
    )
    result = logged.get("result") or {}
    if result.get("error"):
        raise DriverError(result["error"])
    if action == "printer-test":
        if result.get("state") not in {"queued", "unknown"}:
            return {"state": "unknown", "reason": "未取得测试打印结果，请先核对出纸，未自动重试"}
    else:
        check(result.get("source") == "saved", "无法确认打印设置已保存，请重新读取核对")
    return result
