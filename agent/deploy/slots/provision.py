"""Build an offline installation kit. Never change active units, listeners or sudoers."""
from pathlib import Path
import re
import shutil

from shared.release_slot import ReleaseBlocked, SlotIdentity
from .coordinator import SERVICES, atomic_json, manifest
from .host import HOME, ROOT, materialize, unit, verify_tree
from .route import render


def service_file(code: Path, name, slot):
    source = (code / name / f"{name}.service").read_text()
    command = (f"ExecStart={HOME}/{name}/.venv/bin/python -I -B "
               f"{ROOT}/launch.py {name} {slot}")
    if source.count("\nExecStart=") != 1 or f"WorkingDirectory={HOME}/{name}\n" not in source:
        raise ReleaseBlocked("unexpected_unit_template")
    return "\n".join(
        command if line.startswith("ExecStart=") else
        "Restart=on-failure" if line.startswith("Restart=") else line
        for line in source.splitlines()
    ) + "\n"


def main_site(code):
    source = (code / "agent/deploy/nginx/boyi.homes.conf").read_text()
    old = "proxy_pass http://127.0.0.1:8765;"
    if source.count(old) != 5:
        raise ReleaseBlocked("unexpected_nginx_template")
    return source.replace(old, "proxy_next_upstream off;\n        proxy_pass http://boyi_console;")


def gateway_kit(code, venv, kit):
    """Build opt-in units only. Existing consumers keep their current ownership."""
    if not re.fullmatch(r"[a-f0-9]{40}", code.name):
        raise ReleaseBlocked("invalid_gateway_revision")
    if venv.parent != HOME / ".boyi-venvs" or not re.fullmatch(r"[A-Za-z0-9._-]+", venv.name):
        raise ReleaseBlocked("invalid_gateway_venv")
    directory = kit / "optional-gateways"
    directory.mkdir(mode=0o700)
    for kind in ("feishu", "wechat"):
        template = (code / f"agent/deploy/{kind}-gateway.service.example").read_text()
        if template.count("ExecStart=") != 1 or "@SHA@" not in template or "@VENV@" not in template:
            raise ReleaseBlocked("invalid_gateway_template")
        unit_data = template.replace("@SHA@", code.name).replace("@VENV@", venv.name)
        (directory / f"boyi-{kind}-gateway.service").write_text(unit_data)
        # Only for both Agent units, never Console. A missing gateway is a blocker.
        (directory / f"{kind}.conf").write_text(
            f"[Unit]\nAfter=boyi-{kind}-gateway.service\n"
            f"[Service]\nEnvironment=BOYI_{kind.upper()}_GATEWAY=1\n"
        )


def prepare(platform):
    if ROOT.exists() or ROOT.is_symlink():
        raise ReleaseBlocked("already_provisioned")
    platform.check_resources(start=True)
    code = materialize(platform.stage, platform.sha, platform.venv)
    slots = {name: SlotIdentity(name, "A", platform.sha, "active", ROOT, 1) for name in SERVICES}
    for target in slots.values():
        verify_tree(target)
    platform.code, platform.python = code, platform.venv / "bin/python"
    if platform._migration("--check") != "migration_check=ok pending=0":
        raise ReleaseBlocked("migration_requires_maintenance")
    kit = platform.stage / "_infrastructure"
    kit.mkdir(mode=0o700)
    registry = kit / "control"
    registry.mkdir(mode=0o700)
    atomic_json(registry / "current.json", manifest(slots))
    shutil.copyfile(code / "agent/deploy/slots/launch.py", registry / "launch.py")
    shutil.copyfile(code / "agent/deploy/slots/route.py", kit / "boyi-slot-route")
    rules = ["/usr/local/sbin/boyi-slot-route --check"]
    for name in SERVICES:
        atomic_json(registry / f"{name}-A.json", slots[name].target())
        for slot in ("A", "B"):
            service = unit(name, slot)
            (kit / service).write_text(service_file(code, name, slot))
            rules.extend(f"/usr/bin/systemctl {action} {service}" for action in ("start", "stop"))
    rules.extend(f"/usr/local/sbin/boyi-slot-route {a} {b}" for a in "AB" for b in "AB")
    (kit / "boyi-slots.sudoers").write_text("boyce ALL=(root) NOPASSWD: " + ", ".join(rules) + "\n")
    (kit / "00-boyi-slots.conf").write_text(render("A", "A"))
    (kit / "boyi.homes.conf").write_text(main_site(code))
    gateway_kit(code, platform.venv.resolve(strict=True), kit)
    print(f"offline_kit={kit} services_changed=0")
