"""Station printer data accepted by the delivery desk and the driver print service."""

import ipaddress
import os
import re
import uuid

from shared.driver_dispatch import DriverError, check

DEFAULT_PRINTER = "大标签打印机"
_NETWORK = ipaddress.IPv4Network("100.64.0.0/10")
PRINTER_ACTIONS = frozenset(("printer-read", "printer-detect", "printer-save", "printer-test"))


def validate_host(host):
    message = "请输入门店电脑的 Tailscale IPv4 地址，不含端口或网址"
    check(isinstance(host, str) and 7 <= len(host) <= 15, message)
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        raise DriverError(message) from None
    check(address in _NETWORK and str(address) == host, message)
    return host


def validate_printer(printer):
    check(
        isinstance(printer, str) and 0 < len(printer) <= 255 and printer.strip() and printer.isprintable(),
        "请选择有效的门店打印机",
    )
    return printer


def default_printer():
    # Only the Agent reads the historical deployment setting. Never expose an invalid value.
    host = os.getenv("BOYI_DRIVER_PRINT_HOST", "")
    try:
        validate_host(host)
    except DriverError:
        host = ""
    return {"host": host, "printer": DEFAULT_PRINTER}


def validate_request(action, data):
    fields = {
        "printer-read": set(),
        "printer-detect": {"host"},
        "printer-save": {"host", "printer", "revision", "requestId"},
        "printer-test": {"host", "printer", "requestId"},
    }
    check(action in PRINTER_ACTIONS and isinstance(data, dict) and data.keys() == fields[action], "打印设置参数有误")
    if "host" in data:
        validate_host(data["host"])
    if "printer" in data:
        validate_printer(data["printer"])
    if "revision" in data:
        revision = data["revision"]
        check(isinstance(revision, str) and re.fullmatch("[0-9a-f]{32}", revision), "请重新读取打印设置")
    if "requestId" in data:
        value = data["requestId"]
        try:
            code = uuid.UUID(value) if isinstance(value, str) else None
            valid = code is not None and str(code) == value and code.version == 4
        except ValueError:
            valid = False
        check(valid, "本次打印设置请求编号无效，请重新操作")
