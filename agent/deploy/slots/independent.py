"""Continuity proof for the original receipt site and independent channel receivers."""
from __future__ import annotations

import ast
import hashlib
import http.client
import os
from pathlib import Path

from shared.release_slot import ReleaseBlocked
from . import release_references as refs, runtime_identity as runtime
from .gateway_bundle import STATE
from .host import request


# Same allowlist and ordinary 404 as remote_release.sh, without its maintenance restart.
GONE_LINK = "/r/AAAAAAAAAAAAAAAAAAAAAA"
RECEIPT_FILES = (
    "console/receipt_share_server.py", "console/templates/share_public.html", "shared/__init__.py",
    "shared/mysql_connection.py", "shared/receipt_nas_store.py", "shared/receipt_share.py",
    "shared/receipt_share_repository.py",
)
INBOX_MODULE = {"feishu": "agent/feishu/gateway_inbox.py", "wechat": "agent/agent/wechat_bot/gateway.py"}


def _require(ok):
    if not ok:
        raise ReleaseBlocked("independent_service_unverified")


def _inode(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def _events(home, package, kind):
    # Only literal declarations from a checked code tree. Never import a receiver,
    # open an inbox, execute a decoder or reconstruct an SDK configuration.
    def syntax(name):
        return ast.parse(runtime._file(package / name, home=home))

    protocol, = [node.value for node in syntax("agent/agent/channel_inbox.py").body
                 if isinstance(node, ast.Assign) and len(node.targets) == 1
                 and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "_PROTOCOL"]
    _require(isinstance(protocol, ast.Constant) and type(protocol.value) is int and protocol.value == 1)
    kinds, = [node.value for node in ast.walk(syntax(INBOX_MODULE[kind]))
              if isinstance(node, ast.keyword) and node.arg == "kinds"]
    values = ast.literal_eval(kinds)
    _require(isinstance(values, tuple) and values and all(isinstance(v, str) and v for v in values))
    return set(values)


def _process(home, service, venv):
    pid = service.pid
    process = refs._PROC / str(pid)
    start = refs._identity(process)
    _require(start and pid > 0)
    cwd = Path(os.readlink(process / "cwd"))
    executable = os.readlink(process / "exe")
    paths = {root for name in refs._process_paths(process, os.fsencode(home) + b"/", executable)
             if name.startswith("/") and (root := refs._root(home, Path(name.removesuffix(" (deleted)"))))}
    if service.venv is not None:
        refs._gateway_process(home, service, cwd, executable, paths)
    else:
        # Receipts can use only stdlib/native modules from the base executable.
        _require(cwd == service.directory and Path(executable) == (venv / "bin/python").resolve(strict=True))
        _require({p for p in paths if p.parent == home / ".boyi-venvs"} <= {venv})
    _require(refs._identity(process) == start)
    return cwd, (pid, start, _inode(cwd), _inode(Path(executable)), _inode(venv))


def capture(home, status, readers):
    """Keep only a digest in the journal. Agent status already verifies heartbeat,
    process birth, wire protocol and MySQL IS_USED_LOCK via Inbox.observe_owner.
    """
    try:
        modes = status["evidence"]["channel_modes"]
        _require(status["state"] == "active" and type(modes) is int and 0 <= modes <= 3)
        _require(not any(value for key, value in status["blockers"].items()
                         if key in ("status_unavailable", "configuration_changed")
                         or key.endswith(("_gateway_unverified", "_inbox_unverified"))))
        protected = set()
        bundles = refs._configured(home, protected)
        services = refs._services(home, protected, bundles, independent=True)
        links = [home / name / ".venv" for name in ("agent", "console")]
        original = runtime.original_environment(home, runtime.lock_digests(home, home, home=home))
        _, identity = _process(home, services["receipt-share"], original)
        evidence = [identity, [(str(p.readlink()), p.lstat().st_ino) for p in links],
                    [runtime._hash(runtime._file(home / name, home=home)) for name in RECEIPT_FILES], modes]
        request(8766, GONE_LINK, expected=(404,))
        for bit, kind in enumerate(("feishu", "wechat")):
            service = services[f"boyi-{kind}-gateway"]
            _require(bool(service.pid) == bool(modes & (1 << bit)))
            if service.directory is None:
                evidence.append((kind, None))
                continue
            package, venv = service.directory.parent, service.venv
            if package in bundles:
                source = (bundles[package]["source_digest"], service.unit_sha256)
            else:
                source = (package.name, runtime._hash(runtime._file(package / "release.json", home=home)),
                          service.unit_sha256)
            state = home / STATE[kind]
            runtime._directory(state, home=home, private=True)
            producers = {package}
            identity = None
            if service.pid:
                cwd, identity = _process(home, service, venv)
                producers.add(cwd.parent)
            events = set().union(*(_events(home, root, kind) for root in producers))
            _require(readers and all(events <= _events(home, tree, kind) for tree in readers))
            evidence.append((kind, identity, _inode(package), source, _inode(venv), _inode(state), sorted(events)))
        _require(services == refs._services(home, protected, bundles, independent=True))
        return hashlib.sha256(runtime._encode(evidence)).hexdigest()
    except (ValueError, TypeError, KeyError, SyntaxError, IndexError, RuntimeError, OSError, http.client.HTTPException):
        raise ReleaseBlocked("independent_service_unverified") from None
