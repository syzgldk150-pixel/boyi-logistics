"""Short-lived helpers supplied over pinned SSH. No daemon, credentials or remote shell input."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from pathlib import Path

MAX_BYTES = 64 * 1024**2
CACHE = Path("/var/cache/boyi-release-v4")
DEPLOY = Path("/home/boyce/.boyi-deploy")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def run(*args):
    return sp.check_output(args, encoding="utf-8", stderr=sp.DEVNULL, timeout=8).strip()


def clock():
    require(run("timedatectl", "show", "-p", "NTPSynchronized", "--value") == "yes", "ntp")
    facts = dict((k.strip(), v.strip()) for k, v in
                 (row.split(":", 1) for row in run("chronyc", "tracking").splitlines() if ":" in row))
    correction = abs(float(facts["System time"].split()[0]))
    bound = correction + abs(float(facts["Root dispersion"].split()[0])) + abs(float(facts["Root delay"].split()[0])) / 2
    require(facts["Leap status"] == "Normal" and 0 < int(facts["Stratum"]) < 16 and bound < 1, "time offset")
    return round(bound * 1000, 3)


def identity(side, addresses):
    ts = json.loads(run("tailscale", "status", "--json"))
    require(ts["BackendState"] == "Running", "tailnet offline")
    for k, ip in addresses.items():
        nodes = [ts["Self"]] if k == side else list(ts["Peer"].values())
        require(any(n.get("HostName") == "boyi-" + k and ip in n["TailscaleIPs"]
                    and n.get("Online") for n in nodes), "tailnet peer")
    if side == "a":
        require(run("id", "-un") == "boyce", "wrong ECS account")
        for app in ("agent", "console"):
            require(run("systemctl", "show", app + ".service", "-p", "WorkingDirectory", "--value")
                    == "/home/boyce/" + app, "wrong ECS unit")
    else:
        require(os.getuid() == 0, "isolating supervisor required")
    return clock()


def capacity(side):
    available = int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1]) // 1024
    require(available >= (1024 if side == "b" else 350), "low memory")
    require(shutil.disk_usage(CACHE.parent if side == "b" else DEPLOY).free >= 5 * 1024**3, "low disk")


def workspace(job, create=False):
    require(re.fullmatch(r"[0-9a-f]{32}", job), "bad job")
    if create:
        CACHE.mkdir(mode=0o700, exist_ok=True)
    require(not CACHE.is_symlink() and CACHE.is_dir() and CACHE.stat().st_uid == 0
            and CACHE.stat().st_mode & 0o077 == 0, "unsafe builder workspace")
    path = CACHE / job
    if create:
        path.mkdir(mode=0o700)
    require(not path.is_symlink() and path.is_dir() and path.stat().st_uid == 0
            and not path.stat().st_mode & 0o077, "bad job directory")
    return path


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            h.update(block)
    return h.hexdigest()


def verify_tar(path, expected):
    h = hashlib.sha256()
    total = 0
    with gzip.open(path, "rb") as data:
        for block in iter(lambda: data.read(1024**2), b""):
            total += len(block)
            require(total <= 192 * 1024**2, "expanded tar too large")
            h.update(block)
    require(h.hexdigest() == expected, "unexpected tar stream")


def worker_command():
    args = ["systemd-run", "--wait", "--pipe", "--quiet", "--collect", "--service-type=exec"]
    for option in (
        "DynamicUser=yes", "NoNewPrivileges=yes", "PrivateNetwork=yes", "IPAddressDeny=any",
        "RestrictAddressFamilies=AF_UNIX", "PrivateDevices=yes", "PrivateTmp=yes", "ProtectSystem=strict",
        "ProtectHome=yes", "ProtectProc=invisible", "ProcSubset=pid", "ProtectKernelTunables=yes",
        "ProtectKernelLogs=yes", "ProtectKernelModules=yes", "ProtectControlGroups=yes",
        "RestrictNamespaces=yes", "RestrictSUIDSGID=yes", "LockPersonality=yes", "CapabilityBoundingSet=",
        "InaccessiblePaths=-/run -/var/lib -/var/cache -/opt -/srv -/usr/local -/etc/ssh -/etc/ssl/private",
        "MemoryMax=384M", "MemorySwapMax=0", "CPUQuota=65%", "TasksMax=12",
        "LimitFSIZE=67108864", "RuntimeMaxSec=120", "UMask=0077", "Nice=12",
    ):
        args.append("--property=" + option)
    return args + ["/usr/bin/python3", "-I", "-B", "-W", "ignore", "-c"]


def previous(root):
    basis = CACHE / "basis.gz"
    if not basis.exists():
        return []
    require(not basis.is_symlink() and basis.is_file() and basis.stat().st_uid == 0
            and basis.stat().st_size <= MAX_BYTES, "unsafe build cache")
    # A hard link pins the exact input, even if another completed job advances the cache.
    pinned = root / "basis.gz"
    os.link(basis, pinned)
    hashes = set()
    with tarfile.open(pinned, "r|gz") as bundle:
        for member in bundle:
            require(member.isfile() and member.offset_data + member.size <= 192 * 1024**2, "invalid cache")
            if member.size >= 1024:
                with bundle.extractfile(member) as content:
                    h = hashlib.sha256()
                    for block in iter(lambda: content.read(1024**2), b""):
                        h.update(block)
                    hashes.add(h.hexdigest())
    return sorted(hashes)


def build(job, cfg, worker):
    root = workspace(job)
    src = root / "source.gz"
    dest = root / "release.gz"
    require(not src.is_symlink() and src.is_file() and 0 < src.stat().st_size <= MAX_BYTES, "source checksum")
    with tempfile.TemporaryFile(dir=root) as source, dest.open("xb") as out:
        if cfg.get("delta"):
            with (root / "basis.gz").open("rb") as cached:
                shutil.copyfileobj(cached, source, 1024**2)
        size = source.tell()
        # Hash the exact worker input as it is copied, with no separate full-file pass.
        checksum = hashlib.sha256()
        with src.open("rb") as data:
            for block in iter(lambda: data.read(1024**2), b""):
                require(source.tell() - size + len(block) <= MAX_BYTES, "invalid source size")
                checksum.update(block)
                source.write(block)
        require(checksum.hexdigest() == cfg["source"], "source checksum")
        source.seek(0)
        result = sp.run(worker_command() + [worker, cfg["source"], cfg["tar"], str(cfg["count"]), str(size)],
                        stdin=source, stdout=out, stderr=sp.DEVNULL, timeout=130)
    require(result.returncode == 0, "isolated builder failed")
    require(0 < dest.stat().st_size <= MAX_BYTES, "invalid build size")
    verify_tar(dest, cfg["tar"])
    return {"sha": digest(dest), "size": dest.stat().st_size}


def send(job, cfg, ips):
    dest = workspace(job) / "release.gz"
    require(not dest.is_symlink() and dest.stat().st_size == cfg["size"]
            and digest(dest) == cfg["sha"], "staged file changed")
    require(32768 <= cfg["port"] <= 65535, "port")
    with socket.create_connection((ips["a"], cfg["port"]), 8, source_address=(ips["b"], 0)) as sock:
        with dest.open("rb") as data:
            sock.sendfile(data)
        sock.shutdown(socket.SHUT_WR)
        require(sock.recv(1) == b"Y", "receiver rejected package")


def receive_stream(sock, dest, cfg):
    remaining = cfg["size"]
    require(0 < remaining <= MAX_BYTES, "invalid size")
    with dest.open("xb") as out:
        while remaining:
            block = sock.recv(min(1024**2, remaining))
            require(block, "truncated payload")
            out.write(block)
            remaining -= len(block)
        require(not sock.recv(1), "trailing data")
    verify_start = time.monotonic()
    require(digest(dest) == cfg["sha"], "payload checksum")
    verify_tar(dest, cfg["tar"])
    return verify_start


def receive(root, cfg, ips):
    require(root.parent == DEPLOY and not root.is_symlink() and root.is_dir() and not list(root.iterdir())
            and root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077, "unsafe ECS stage")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind((ips["a"], 0))
        server.settimeout(20)
        server.listen(1)
        print(json.dumps({"ready": server.getsockname()[1]}), flush=True)
        conn, address = server.accept()
    with conn:
        require(address[0] == ips["b"], "unexpected peer")
        conn.settimeout(12)
        then = time.monotonic()
        part = root / ".receiving"
        try:
            verify_start = receive_stream(conn, part, cfg)
            elapsed = round(1000 * (time.monotonic() - then))
            receive_ms = round(1000 * (verify_start - then))
            clock()
            os.link(part, root / "payload.tar.gz")
            conn.sendall(b"Y")
        finally:
            if part.exists():
                part.unlink()
        return {"verified": cfg["tar"], "transfer_ms": elapsed,
                "receive_ms": receive_ms, "verify_ms": elapsed - receive_ms}


def execute(cfg, worker=""):
    os.umask(0o077)
    op, job, ips = cfg["op"], cfg["job"], cfg["ips"]
    require(set(ips) == {"a", "b"} and ips["a"] != ips["b"], "addresses")
    if op == "clean":
        require(os.getuid() == 0 and run("tailscale", "ip", "-4") == ips["b"], "builder cleanup identity")
        root = workspace(job)
        for name in ("source.gz", "release.gz", "basis.gz"):
            file = root / name
            if file.is_file() and not file.is_symlink():
                file.unlink()
        root.rmdir()
        return {"clean": True}
    side = "a" if op in ("receive", "trial", "check_a") else "b"
    bound = identity(side, ips)
    if op.startswith("check_"):
        return {"bound_ms": bound}
    capacity(side)
    if op == "prepare":
        root = workspace(job, create=True)
        try:
            return {"bound_ms": bound, "hashes": previous(root)}
        except BaseException:
            (root / "basis.gz").unlink(missing_ok=True)
            root.rmdir()
            raise
    if op == "build":
        return build(job, cfg, worker)
    if op == "send":
        send(job, cfg, ips)
        # Only publish the cache after A has acknowledged the WSL tar checksum.
        os.replace(workspace(job) / "release.gz", CACHE / "basis.gz")
        return {"sent": True}
    if op == "trial":
        with tempfile.TemporaryDirectory(dir=DEPLOY, prefix="v4-trial-") as directory:
            return receive(Path(directory), cfg, ips)
    if op == "receive":
        root = Path(cfg["stage"])
        require(re.fullmatch(r"release-[a-f0-9]{12}-[0-9]{14}", root.name), "stage name")
        return receive(root, cfg, ips)
    raise ValueError("operation")


if __name__ == "__main__":
    import base64
    options = json.loads(base64.b64decode(sys.argv[1]))
    signal.alarm(150 if options["op"] == "build" else 45)
    try:
        print(json.dumps(execute(options, options.get("worker", ""))), flush=True)
    except Exception as exc:
        print(json.dumps({"failure": str(exc) if type(exc) is ValueError else type(exc).__name__}), flush=True)
        sys.exit(1)
