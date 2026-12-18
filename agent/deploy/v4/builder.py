"""Unprivileged, disconnected V4 packaging worker. The caller supplies release_archive."""
import gzip
import hashlib
import os
import socket
import sys
import tempfile
from pathlib import Path


import io
import json
import struct
import tarfile


def members(raw):
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as bundle:
        for entry in bundle:
            if not entry.isfile():
                raise ValueError("non-file input")
            if entry.size >= 1024:
                start, end = entry.offset_data, entry.offset_data + entry.size
                data = memoryview(raw)[start:end]
                yield start, end, hashlib.sha256(data).digest(), data


def make_delta(archive, have, dst):
    # Reference whole members by content only. Literal ranges preserve all
    # headers, padding and metadata, including files added or moved in this SHA.
    with gzip.open(archive, "rb") as source:
        raw = source.read(192 * 1024**2 + 1)
    if len(raw) > 192 * 1024**2:
        raise ValueError("input too large")
    with gzip.open(dst, "xb", compresslevel=4) as out:
        end = 0
        for pos, after, digest, _ in members(raw):
            if digest.hex() in have:
                out.write(struct.pack(">I", pos - end))
                out.write(raw[end:pos])
                out.write(digest)
                end = after
        out.write(struct.pack(">I", len(raw) - end))
        out.write(raw[end:])


def restore_delta(basis, delta, dest):
    with gzip.GzipFile(fileobj=basis, mode="rb") as stream:
        old = stream.read(192 * 1024**2 + 1)
    if len(old) > 192 * 1024**2:
        raise ValueError("basis too large")
    blobs = {key: data for _, _, key, data in members(old)}
    with gzip.GzipFile(fileobj=delta, mode="rb") as source, gzip.open(dest, "xb", compresslevel=1) as out:
        used = 0
        while True:
            size, = struct.unpack(">I", source.read(4))
            used += size
            if used > 192 * 1024**2:
                raise ValueError("oversized delta")
            literal = source.read(size)
            if len(literal) != size:
                raise ValueError("truncated delta")
            out.write(literal)
            ref = source.read(32)
            if not ref:
                break
            if ref not in blobs:
                raise ValueError("missing basis member")
            used += len(blobs[ref])
            if used > 192 * 1024**2:
                raise ValueError("oversized delta")
            out.write(blobs[ref])


def isolated_build(archive, expected, raw_expected, count, out, cache_bytes=0):
    if os.geteuid() == 0 or os.access("/root", os.R_OK):
        raise PermissionError("worker identity")
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        pass
    else:
        sock.close()
        raise PermissionError("worker network")
    with tempfile.TemporaryDirectory(prefix="v4-") as work:
        root = Path(work)
        src = root / archive.ARCHIVE
        basis = io.BytesIO(sys.stdin.buffer.read(cache_bytes))
        patch = root / "input.gz" if cache_bytes else src
        with patch.open("xb") as fh:
            fh.write(sys.stdin.buffer.read(64 * 1024**2 + 1))
        if patch.stat().st_size > 64 * 1024**2 or archive.digest(patch) != expected:
            raise ValueError("source mismatch")
        if cache_bytes:
            with patch.open("rb") as delta:
                restore_delta(basis, delta, src)
            patch.unlink()
            basis.close()
        # Keep the tar byte stream intact, including manifests, modes and member order.
        raw = hashlib.sha256()
        used = 0
        with gzip.open(src, "rb") as data, gzip.GzipFile(filename="", fileobj=out,
                                                        mode="wb", mtime=0, compresslevel=6) as gz:
            for block in iter(lambda: data.read(1024**2), b""):
                used += len(block)
                if used > 192 * 1024**2:
                    raise ValueError("input too large")
                raw.update(block)
                gz.write(block)
        if raw.hexdigest() != raw_expected:
            raise ValueError("tar mismatch")
        archive.unpack(root, archive.digest(src))
        members = archive.read_members(root)
        if len(members) != count:
            raise ValueError("member count")
        for name in members:
            if name.endswith(".py"):
                compile((root / name).read_bytes(), name, "exec", dont_inherit=True)
        # No application startup, DB, plugin execution or production settings.
        import subprocess
        check = subprocess.run(
            [sys.executable, "-I", "-B", str(root / "agent/scripts/release_scope.py"),
             "--repository-root", str(root), "verify-staged"], cwd=root, timeout=20,
            capture_output=True, check=True,
        )
        if check.stdout.strip() != b"release_source_scope=ok":
            raise ValueError("plugin scope")


if __name__ == "__main__" and sys.argv[1:2] == ["delta"]:
    make_delta(Path(sys.argv[2]), set(json.loads(Path(sys.argv[3]).read_text())), Path(sys.argv[4]))
