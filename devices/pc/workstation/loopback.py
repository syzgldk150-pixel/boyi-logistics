"""Authorize the loopback listener and accepted socket before sending API credentials."""

import ctypes
import socket
import struct
from pathlib import Path

from . import ROOT

HOST, PORT = "127.0.0.1", 18080
QEMU = ROOT.parent / "vm" / "qemu" / "qemu-system-x86_64.exe"
# MIB_TCPROW_OWNER_PID, AF_INET. Ports and addresses alone are in network byte order.
ROW = struct.Struct("<6I")
LISTEN, ESTABLISHED = 2, 5
LOOPBACK = int.from_bytes(socket.inet_aton(HOST), "little")


def tcp_rows():
    get_table = ctypes.WinDLL("iphlpapi", winmode=0x800).GetExtendedTcpTable
    size = ctypes.c_uint32()
    buf = None
    for _ in range(3):
        status = get_table(buf, ctypes.byref(size), False, socket.AF_INET, 5, 0)  # TCP_TABLE_OWNER_PID_ALL
        if status == 0:
            count = struct.unpack_from("<I", buf)[0]
            if 4 + count * ROW.size > len(buf):
                raise ValueError()
            return ROW.iter_unpack(memoryview(buf)[4 : 4 + count * ROW.size])
        if status != 122 or not 4 <= size.value <= 32 * 1024 * 1024:  # ERROR_INSUFFICIENT_BUFFER
            break
        buf = ctypes.create_string_buffer(size.value)
    raise OSError("TCP table unavailable")


def process_image(pid):
    kernel = ctypes.WinDLL("kernel32", winmode=0x800)
    kernel.OpenProcess.restype = ctypes.c_void_p
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise OSError("Process unavailable")
    try:
        path = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_uint32(len(path))
        if not kernel.QueryFullProcessImageNameW(ctypes.c_void_p(handle), 0, path, ctypes.byref(size)):
            raise OSError("Process image unavailable")
        return Path(path.value)
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


def verify_owner(local_address=None):
    """Reject ambiguous listeners and any socket not owned by this copy of QEMU."""
    if local_address is not None and local_address[0] != HOST:
        raise ValueError()
    listeners = []
    peers = []
    for state, host, port, remote, remote_port, pid in tcp_rows():
        if socket.ntohs(port & 0xFFFF) != PORT:
            continue
        if state == LISTEN:
            listeners.append((host, pid))
        if state == ESTABLISHED and local_address is not None and host == remote == LOOPBACK:
            if socket.ntohs(remote_port & 0xFFFF) == local_address[1]:
                peers.append(pid)
    if len(listeners) != 1 or listeners[0][0] != LOOPBACK:
        raise ValueError()
    pid = listeners[0][1]
    if local_address is not None and peers != [pid]:
        raise ValueError()
    image = process_image(pid)
    if image != QEMU or image.resolve(strict=True) != QEMU:
        raise ValueError()
