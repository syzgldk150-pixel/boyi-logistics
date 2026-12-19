#!/usr/bin/python3 -I
"""Install as a root-owned file. Only four fixed routing choices are accepted."""
import http.client
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

PORTS = {"agent": {"A": 9001, "B": 9002}, "console": {"A": 8765, "B": 8767}}
CONFIG = Path("/etc/nginx/conf.d/00-boyi-slots.conf")


def render(agent_slot, console_slot, ports=PORTS, listen=9000):
    if agent_slot not in ("A", "B") or console_slot not in ("A", "B"):
        raise ValueError("invalid route")
    return f"""upstream boyi_console {{ server 127.0.0.1:{ports['console'][console_slot]}; }}
map $http_upgrade $boyi_connection {{
    default upgrade;
    '' close;
}}
server {{
    listen 127.0.0.1:{listen};
    server_name _;
    access_log off;
    client_max_body_size 100m;
    location = /_boyi_slot_pair {{ return 200 "{agent_slot}{console_slot}"; }}
    location = /_boyi_console_slot {{
        proxy_next_upstream off;
        proxy_set_header Host boyi.homes;
        proxy_hide_header X-Boyi-Upstream;
        add_header X-Boyi-Upstream $upstream_addr always;
        proxy_pass http://boyi_console/login;
    }}
    location / {{
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $boyi_connection;
        proxy_buffering off;
        proxy_next_upstream off;
        proxy_read_timeout 1200s;
        proxy_pass http://127.0.0.1:{ports['agent'][agent_slot]};
    }}
}}
"""


def write_config(data):
    with tempfile.NamedTemporaryFile(dir=str(CONFIG.parent), delete=False) as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, str(CONFIG))


def _worker(pid):
    root = Path("/proc") / str(int(pid))
    try:
        if (root / "comm").read_text().strip() != "nginx":
            return False
        return (root / "cmdline").read_bytes().split(bytes([0]), 1)[0] == b"nginx: worker process"
    except (FileNotFoundError, ProcessLookupError):
        return False


def worker_ids(master_pid):
    master = Path("/proc") / str(int(master_pid))
    if (master / "comm").read_text().strip() != "nginx":
        raise RuntimeError("missing nginx master")
    children = (master / "task" / str(int(master_pid)) / "children").read_text()
    workers = {int(pid) for pid in children.split() if _worker(pid)}
    if not workers:
        raise RuntimeError("no serving nginx workers")
    return workers


def wait_closed(workers, timeout=5):
    deadline = time.monotonic() + timeout
    while any(_worker(pid) for pid in workers):
        if time.monotonic() >= deadline:
            raise RuntimeError("old workers still accepting connections")
        time.sleep(.02)


def preflight():
    site = CONFIG.with_name("boyi.homes.conf")
    for path in (CONFIG, site):
        if os.geteuid() != 0 or path.is_symlink() or not path.is_file():
            raise SystemExit("unprovisioned route")
        info = path.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise SystemExit("unsafe route")
    lines = [line.strip() for line in site.read_text().splitlines() if line.strip().startswith("proxy_pass ")]
    if lines != ["proxy_pass http://boyi_console;"] * 5:
        raise SystemExit("incomplete site migration")
    subprocess.run(["/usr/sbin/nginx", "-t", "-q"], check=True, timeout=5)
    return worker_ids(int(Path("/run/nginx.pid").read_text()))


def switch(agent_slot, console_slot):
    data = render(agent_slot, console_slot).encode()
    workers = preflight()
    old = CONFIG.read_bytes()
    write_config(data)
    try:
        subprocess.run(["/usr/sbin/nginx", "-t", "-q"], check=True, timeout=5)
    except BaseException:
        write_config(old)
        raise
    # After a reload signal, a timeout is ambiguous. Never reload the previous
    # route blindly because the new Agent might already own the writer lease.
    subprocess.run(["/usr/bin/systemctl", "reload", "nginx"], check=True, timeout=8)
    wait_closed(workers)
    for _ in range(60):
        client = http.client.HTTPConnection("127.0.0.1", 9000, timeout=1)
        try:
            client.request("GET", "/_boyi_slot_pair", headers={"Connection": "close"})
            reply = client.getresponse()
            if reply.status == 200 and reply.read(10) == (agent_slot + console_slot).encode():
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            client.close()
        time.sleep(.05)
    raise SystemExit("unconfirmed route")


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        preflight()
    else:
        switch(*sys.argv[1:])
