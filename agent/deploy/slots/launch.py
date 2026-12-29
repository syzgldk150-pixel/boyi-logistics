"""Pinned, stdlib-only systemd entry point, always run with Python -I -B."""
import json
import os
from pathlib import Path
import re
import socket
import sys

HOME = Path("/home/boyce")
ROOT = HOME / ".boyi-deploy/v3"
PORTS = {"agent": {"A": 9001, "B": 9002}, "console": {"A": 8765, "B": 8767}}


def read(path):
    if (path.resolve() != path or not path.is_file() or path.stat().st_mode & 0o077
            or path.stat().st_uid != os.geteuid() or path.stat().st_size > 65536):
        raise RuntimeError("unsafe slot metadata")
    return json.loads(path.read_bytes())


def select(service, slot, current, journal, assigned):
    if current["slot"] == slot and (current != assigned or current["service"] != service):
        raise RuntimeError("current assignment mismatch")
    phase = journal.get("phase", "complete")
    if phase in ("complete", "aborted"):
        return "active" if current == assigned else None
    old, new = journal["old"][service], journal["new"][service]
    if old == new == current == assigned:
        return "active"
    if phase in ("preparing", "ready") and current == old:
        if current == assigned:
            return "active"
        if assigned == new and phase == "preparing":
            return "candidate"
    if phase in ("committed", "draining") and current == new == assigned:
        return "active"
    # Never elect an owner during an ambiguous transfer, including on reboot.
    return None


def verified_runtime(trees):
    try:
        if __package__:
            from .runtime_identity import check_release
        else:
            import runpy
            helper = ROOT / "runtime_identity.py"
            info = helper.lstat()
            if (helper.resolve(strict=True) != helper or not helper.is_file() or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or info.st_mode & 0o022):
                raise RuntimeError("unsafe runtime verifier")
            check_release = runpy.run_path(str(helper))["check_release"]
        data = {name: read(tree / "release.json") for name, tree in trees.items()}
        return check_release(HOME, trees, data, bootstrap=sys)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, ImportError):
        raise RuntimeError("invalid runtime") from None


def launch(service, slot, *arguments):
    if ROOT.resolve() != ROOT or ROOT.stat().st_mode & 0o077 or ROOT.stat().st_uid != os.geteuid():
        raise RuntimeError("unsafe control directory")
    current = read(ROOT / "current.json")
    pair = current
    management = service == "manage"
    if management:
        if slot not in ("check", "resolve", "rollback", "versions"):
            raise RuntimeError("unknown operation")
        service = "agent"
    else:
        if service not in PORTS or slot not in PORTS[service] or arguments:
            raise RuntimeError("invalid service")
        assignment = ROOT / f"{service}-{slot}.json"
        if not assignment.exists() and current[service]["slot"] != slot:
            return
        target = read(assignment)
        journal_path = ROOT / "handover.json"
        journal = read(journal_path) if journal_path.exists() else {}
        role = select(service, slot, current[service], journal, target)
        if role is None:
            return
        if target["service"] != service or target["slot"] != slot or target["epoch"] <= 0:
            raise RuntimeError("invalid assignment")
        if role == "candidate":
            pair = journal["new"]
    if set(pair) != set(PORTS) or any(
        item["service"] != name or not re.fullmatch("[0-9a-f]{40}", item["sha"]) for name, item in pair.items()
    ):
        raise RuntimeError("invalid release")
    trees = {name: HOME / "releases" / item["sha"] for name, item in pair.items()}
    target = pair[service]
    sha, code = target["sha"], trees[service]
    venv = verified_runtime(trees)
    python = str(venv / "bin/python")
    env = dict(os.environ, PYTHONPATH=f"{code}:{code}/agent", PYTHONNOUSERSITE="1",
               PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1")
    if management:
        os.chdir(code)
        os.execve(python, [python, "-B", "-m", "deploy.slots.cli", slot, *arguments], env)
    address = ROOT / f"{service}-{slot}.sock"
    if address.is_socket() and address.lstat().st_uid == os.geteuid() and not address.is_symlink():
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(1)
            try:
                client.connect(str(address))
            except ConnectionRefusedError:
                address.unlink()
            else:
                raise RuntimeError("slot occupied")
    port = str(PORTS[service][slot])
    env.update(BOYI_RELEASE_SLOT=slot, BOYI_RELEASE_EPOCH=str(target["epoch"]),
               BOYI_RELEASE_SHA=sha, BOYI_RELEASE_ROLE=role, BOYI_RELEASE_PORT=port,
               BOYI_RELEASE_CONTROL_DIR=str(ROOT), AGENT_RELEASE_SHA=sha,
               BOYI_AUTOMATION_PLUGIN_RELEASE_SHA=sha,
               BOYI_AUTOMATION_PLUGIN_ROOT=str(HOME / ".boyi-automation-plugins"),
               BOYI_CONSOLE_RUNTIME_DIR=str(HOME / "console/runtime"),
               BOYI_CONSOLE_CONFIG_DIR=str(HOME / "console/config"),
               BOYI_CONSOLE_ASSET_ROOT=str(HOME / "releases"),
               DOCFLOW_AGENT_BASE_URL="http://127.0.0.1:9000", AGENT_HOST="127.0.0.1",
               DOCFLOW_HOST="127.0.0.1", DOCFLOW_PORT=port, DOCFLOW_COOKIE_SECURE="1")
    if service == "agent":
        os.chdir(code / "agent")
        args = ["uvicorn", "main:app", "--host", "127.0.0.1", "--port", port, "--log-level", "info"]
    else:
        os.chdir(code)
        args = ["console.app"]
    os.execve(python, [python, "-B", "-m", *args], env)


if __name__ == "__main__":
    try:
        launch(*sys.argv[1:])
    except Exception:
        raise SystemExit("slot_launch=blocked reason=launch_unverified") from None
