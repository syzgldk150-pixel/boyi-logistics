"""One bounded request per private station connection, no replay or spool files."""

import json
import socket
import struct
import time

PORT = 18134
VERSION = 1
LIMIT = 512 * 1024
TIMEOUT = 12


def send(sock: socket.socket, packet: dict):
    data = json.dumps(packet, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(data) > LIMIT:
        raise ValueError("oversized message")
    sock.sendall(struct.pack("!I", len(data)) + data)


def receive(sock: socket.socket):
    until = time.monotonic() + TIMEOUT

    def read(size):
        chunks = bytearray()
        while len(chunks) < size:
            left = until - time.monotonic()
            if left <= 0:
                raise TimeoutError()
            sock.settimeout(left)
            chunk = sock.recv(size - len(chunks))
            if not chunk:
                raise EOFError()
            chunks.extend(chunk)
        return chunks

    size, = struct.unpack("!I", read(4))
    if not 0 < size <= LIMIT:
        raise ValueError("invalid message length")
    packet = json.loads(read(size).decode("utf-8"))
    if not isinstance(packet, dict):
        raise ValueError("invalid message")
    return packet
