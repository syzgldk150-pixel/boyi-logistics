"""Supervisor for one private guest. Protocol on stdio is local to the bundled launcher."""

import ctypes
import http.client
import json
import os
import queue
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import threading
import time
from contextlib import closing

GIB = 1024**3
VM_MIB = 8192
START_FREE = 12 * GIB
RUN_FREE = 2 * GIB
MIN_DISK = 12 * GIB
PORT = 18080


def available():
    info = (ctypes.c_uint32 * 16)()
    info[0] = ctypes.sizeof(info)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        raise RuntimeError("无法核对系统可用内存")
    return info[4] | (info[5] << 32)


def emit(status, message):
    try:
        print(status + "|" + message, flush=True)
    except (OSError, ValueError):
        pass  # Parent gone. The stdin watcher still initiates guest shutdown.


def preflight(root, free, disk_free, port_available):
    if free < START_FREE:
        return f"可用内存 {free / GIB:.1f} GiB，启动需至少 12 GiB。AI 电话已暂停，手机仍可人工接听。"
    if disk_free < MIN_DISK:
        return "磁盘余量低于 12 GiB，未启动知识库。"
    if not (root / "vm/maxkb.qcow2").is_file() or not (root / "vm/qemu/qemu-system-x86_64.exe").is_file():
        return "缺少已验证的本地知识库或运行文件。"
    if not port_available:
        return "本机 18080 端口正被占用，未连接其他程序。"
    return ""


def free_port():
    with socket.socket() as sock:
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", PORT))
            return True
        except OSError:
            return False


def command(root):
    return [
        str(root / "vm/qemu/qemu-system-x86_64.exe"),
        "-L",
        "qemu/share",
        "-machine",
        "pc,accel=whpx",
        "-m",
        str(VM_MIB),
        "-smp",
        "4",
        "-display",
        "none",
        "-S",
        "-no-reboot",
        "-serial",
        "none",
        "-qmp",
        "stdio",
        "-netdev",
        f"user,id=lab,restrict=on,hostfwd=tcp:127.0.0.1:{PORT}-:8080",
        "-device",
        "virtio-net-pci,netdev=lab",
        "-drive",
        "file=maxkb.qcow2,format=qcow2,if=virtio",
    ]


def responding():
    try:
        with closing(http.client.HTTPConnection("127.0.0.1", PORT, timeout=2)) as client:
            client.request("GET", "/admin/")
            response = client.getresponse()
            return response.status == 200 and b"maxkb" in response.read(32768).lower()
    except (OSError, http.client.HTTPException):
        return False


def request_stop(stop):
    try:
        for line in sys.stdin:
            if line.strip() == "stop":
                break
    finally:
        stop.set()


class Monitor:
    """Drain asynchronous QMP events and match each command with its own response."""

    def __init__(self, proc):
        self.proc = proc
        self.lines = queue.Queue()
        self.sequence = 0
        self.shutdown = threading.Event()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            for raw in self.proc.stdout:
                msg = json.loads(raw)
                if msg.get("event") == "SHUTDOWN":
                    self.shutdown.set()
                if "event" not in msg:
                    self.lines.put(msg)
        except (ValueError, OSError):
            pass
        finally:
            self.lines.put(None)

    def get(self, end):
        try:
            msg = self.lines.get(timeout=max(0, end - time.monotonic()))
        except queue.Empty:
            raise TimeoutError("控制通道超时") from None
        if msg is None:
            raise OSError("控制通道关闭")
        return msg

    def call(self, op):
        self.sequence += 1
        command = {"execute": op, "id": self.sequence}
        self.proc.stdin.write(json.dumps(command).encode() + b"\r\n")
        self.proc.stdin.flush()
        end = time.monotonic() + 10
        while True:
            msg = self.get(end)
            if msg.get("id") == self.sequence:
                if "return" not in msg:
                    raise OSError("虚拟机控制器拒绝请求")
                return msg["return"]

    def negotiate(self):
        if "QMP" not in self.get(time.monotonic() + 15):
            raise OSError("虚拟机控制器未就绪")
        self.call("qmp_capabilities")


def poweroff(monitor):
    proc = monitor.proc
    emit("BUSY", "正在等待知识库写入磁盘并关闭虚拟机，请保持本机运行。")
    for seconds in (90, 120):
        if proc.poll() is not None:
            break
        try:
            monitor.call("system_powerdown")
        except OSError:
            pass
        try:
            proc.wait(seconds)
            break
        except subprocess.TimeoutExpired:
            emit("WAIT", "虚拟机尚未关机，不能删除目录。请等待系统完成写入。")
    if proc.poll() is None:
        emit("WAIT", "超时仍未关机，请保留目录和当前进程，联系维护人员检查。")
        proc.wait()  # Never force-stop a guest that could be writing the database.
    monitor.reader.join(2)
    if proc.returncode or not monitor.shutdown.is_set():
        raise RuntimeError("无法确认正常关机")


def supervise(root):
    error = preflight(root, available(), shutil.disk_usage(root).free, free_port())
    if error:
        emit("PAUSE", error)
        return 2
    stop = threading.Event()
    threading.Thread(target=request_stop, args=(stop,), daemon=True).start()
    emit("BUSY", "正在启动本机知识库，首次加载可能需要几分钟。")
    env = os.environ.copy()
    cache = root / "cache"
    cache.mkdir(exist_ok=True)
    for key in ("TEMP", "TMP", "HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "APPDATA", "LOCALAPPDATA"):
        env[key] = str(cache)
    with subprocess.Popen(
        command(root),
        env=env,
        cwd=root / "vm",
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        monitor = Monitor(proc)
        try:
            monitor.negotiate()
        except Exception:
            proc.kill()  # -S: the CPUs are still stopped, and no guest disk I/O has begun.
            proc.wait()
            raise
        try:
            monitor.call("cont")
            started, ready, missed = time.monotonic(), False, 0
            while not stop.wait(2):
                if proc.poll() is not None:
                    emit("PAUSE", "知识库进程已退出，AI 电话已暂停。")
                    return 1
                if available() < RUN_FREE or shutil.disk_usage(root).free < 3 * GIB:
                    emit("PAUSE", "内存或磁盘不足，AI 电话已暂停，正在关闭知识库。")
                    return 2
                if responding():
                    if not ready:
                        emit("READY", "本机知识库已启动。开启电话前仍须校验检索授权和发布版本。")
                    ready, missed = True, 0
                elif ready:
                    missed += 1
                    if missed >= 2:
                        emit("PAUSE", "知识库已失去响应，AI 电话已暂停。")
                        return 2
                elif time.monotonic() - started > 420:
                    emit("PAUSE", "知识库未在规定时间内就绪，AI 电话已暂停。")
                    return 2
        finally:
            poweroff(monitor)
    emit("OFF", "知识库已关闭，AI 电话已暂停。")
    return 0


if __name__ == "__main__":
    base = Path(__file__).resolve().parents[2]
    try:
        if sys.argv[1:] == ["check"]:
            reason = preflight(base, available(), shutil.disk_usage(base).free, free_port())
            emit("PAUSE" if reason else "OK", reason or "本机资源检查通过，可手动启动知识库。")
            sys.exit(2 if reason else 0)
        if sys.argv[1:] != ["start"]:
            sys.exit(1)
        sys.exit(supervise(base))
    except Exception:
        emit("PAUSE", "本机运行环境不可用，请检查文件完整性和硬件加速。AI 电话已暂停。")
        sys.exit(1)
