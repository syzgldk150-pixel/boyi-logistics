"""Offline release check. Does not install a package, open accounts or run business handlers."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

from agent.automation_plugins.connector_compatibility import (
    connector_requirements_from_manifest, evaluate_connector_requirement,
)
from agent.automation_plugins.connector_registry import connector_tool_name
from agent.automation_plugins.developer_v2 import build_service_v2_package, load_verified_local_artifact
from agent.automation_plugins.host_capability_registry import (
    HOST_CAPABILITY_API_VERSION, default_host_capability_registry,
)
from agent.automation_plugins.production_connectors import build_production_connector_registry
from agent.automation_plugins.reviewed_primitives import REVIEWED_HOST_PRIMITIVES
from scripts.release_scope import SERVICE_V2_PLUGIN_IDS, STANDALONE_SERVICE_V2_PLUGIN_IDS
from service_v2_plugins._shared.build_zip import build_plugin_zip
from shared.mcp_execution import qualified_tool_name

ROOT = Path(__file__).resolve().parents[1] / "service_v2_plugins"


def _never_run(*args, **kwargs):
    raise RuntimeError("offline check cannot execute a connector")


def inspect_package(path: Path, registry) -> dict:
    # The local loader verifies ZIP bytes AND compiles the Service V2 project
    # contract (Host API range, role requirements, effect and contribution ceilings).
    verified = load_verified_local_artifact(path)
    manifest = verified.manifest
    requirements = connector_requirements_from_manifest(manifest)
    operations: dict[str, list] = {}
    for requirement in requirements:
        service = requirement.service
        result = evaluate_connector_requirement(registry, requirement, service=service)
        if not result.ready:
            raise ValueError(f"{manifest.plugin_id}: {service} {result.reason_code}")
        for operation in result.descriptor.operations:
            operations.setdefault(operation.name, []).append((service, operation))

    tools: dict[str, str] = {}
    host = default_host_capability_registry()
    for capability in manifest.capabilities:
        kind = capability["name"]
        for action in capability["operations"]:
            if kind != "service.invoke":
                descriptor = host.resolve(api_version=HOST_CAPABILITY_API_VERSION, capability=kind, action=action)
                tools[qualified_tool_name("host." + kind, action)] = descriptor.governance.effect.value
                continue
            if action not in operations:
                raise ValueError(f"{manifest.plugin_id}: unavailable service operation {action}")
            for service, operation in operations[action]:
                name = connector_tool_name(service, action)
                if registry.tool_target(name) != (service, action):
                    raise ValueError(f"{manifest.plugin_id}: {name} does not map back to its exact connector")
                tools[name] = operation.effect.value
    return {
        "id": manifest.plugin_id, "version": manifest.version, "sha256": verified.package_sha256,
        "capabilities": sorted({cap["name"] for cap in manifest.capabilities}),
        "tools": dict(sorted(tools.items())),
    }


def inspect_packages(paths=()) -> list[dict]:
    registry = build_production_connector_registry(dict.fromkeys(REVIEWED_HOST_PRIMITIVES, _never_run))
    if paths:
        return [inspect_package(path, registry) for path in paths]
    rows = []
    with tempfile.TemporaryDirectory(prefix="mcp-v2-") as workspace:
        for plugin_id in sorted(SERVICE_V2_PLUGIN_IDS):
            build = build_service_v2_package if plugin_id in STANDALONE_SERVICE_V2_PLUGIN_IDS else build_plugin_zip
            archive = build(ROOT / plugin_id, Path(workspace) / f"{plugin_id}.zip")
            row = inspect_package(archive, registry)
            if row["id"] != plugin_id:
                raise ValueError(f"{plugin_id}: package identity mismatch")
            rows.append(row)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", nargs="*", type=Path, help="Optional local V2 ZIPs with host-owned requirements")
    args = parser.parse_args()
    print(json.dumps(inspect_packages(args.packages), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
