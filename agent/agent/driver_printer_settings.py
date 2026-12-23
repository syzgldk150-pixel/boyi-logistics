"""Non-secret, station-wide driver print destination shared by both Agent slots."""

import fcntl
import json
import os
from pathlib import Path
import tempfile
import uuid

from shared.driver_dispatch import DriverError, check
from shared.driver_printer import default_printer, validate_host, validate_printer

SETTINGS = Path(__file__).resolve().parents[1] / "runtime" / "driver-printer.json"


def read_settings():
    try:
        if SETTINGS.is_symlink():
            raise DriverError("门店打印设置路径异常，请联系管理员")
        try:
            raw = SETTINGS.read_bytes()
        except FileNotFoundError:
            legacy = default_printer()
            revision = uuid.uuid5(uuid.NAMESPACE_URL, "driver-printer/" + legacy["host"]).hex
            return dict(legacy, revision=revision, source="default")
        data = json.loads(raw)
        check(isinstance(data, dict) and data.keys() == {"host", "printer", "revision"}, "门店打印设置格式异常")
        validate_host(data["host"])
        validate_printer(data["printer"])
        check(isinstance(data["revision"], str) and uuid.UUID(data["revision"]).hex == data["revision"])
        return dict(data, source="saved")
    except (OSError, ValueError, RecursionError) as exc:
        # Never reroute driver documents on corruption or a permissions problem.
        raise DriverError("无法读取门店打印设置，请联系管理员核对配置文件") from exc


def save_settings(host, printer, revision):
    record = dict(host=validate_host(host), printer=validate_printer(printer), revision=uuid.uuid4().hex)
    root = SETTINGS.parent
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (root / "driver-printer.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            check(read_settings()["revision"] == revision, "打印设置已被修改，请重新读取后再保存")
            with tempfile.NamedTemporaryFile(dir=root, mode="w", encoding="utf-8", delete=False) as output:
                temporary = Path(output.name)
                try:
                    json.dump(record, output, ensure_ascii=False)
                    output.flush()
                    os.fsync(output.fileno())
                    os.replace(temporary, SETTINGS)
                finally:
                    temporary.unlink(missing_ok=True)
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            saved = read_settings()
            check(saved == dict(record, source="saved"), "打印设置回读不一致，请重新读取")
            return saved
    except OSError as exc:
        raise DriverError("无法确认门店打印设置已保存，请重新读取核对") from exc
