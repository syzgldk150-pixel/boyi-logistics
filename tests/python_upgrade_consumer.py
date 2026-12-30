"""Runs inside a disposable locked venv, without pytest or the developer site-packages."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from http.client import HTTPConnection
from http.server import HTTPServer
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from agent.automation_plugins.developer_simulator_v2 import _trusted_manifest_python
from agent.automation_plugins.errors import PluginExecutionError
from agent.automation_plugins.package_v2 import extract_verified_plugin_package_v2, verify_unsigned_plugin_zip_v2
from agent.automation_plugins.sandbox import BubblewrapPluginSandbox
from agent.automation_plugins.storage import LockedVirtualEnvironmentBuilder
from console import receipt_share_server as receipt
from deploy.slots import host, independent
from deploy.slots.coordinator import identities, read_json


def _check_pair(home, revision):
    # The controls run once under each actual interpreter. No systemd or route changes.
    host.HOME, host.ROOT, host.RELEASES = home, home / ".boyi-deploy/v3", home / "releases"
    first = identities(host.ROOT, read_json(host.ROOT / "current.json"))
    second = {s: replace(t, sha=revision, epoch=2, slot="B") for s, t in first.items()}
    reader = host.Host(None, None, None)
    reader.start = reader._migration = Mock(side_effect=AssertionError("unexpected side effect"))
    for old, new in ((first, second), (second, first)):
        reader.verify_recovery(old, new)
        selected = read_json(host.RELEASES / new["agent"].sha / "release.json")
        assert reader.python == Path(selected["venv"]) / "bin/python"
    reader.start.assert_not_called()


def _gone_link(home):
    # A real HTTP handler and template, with a missing record and no DB, NAS or public settings.
    service = SimpleNamespace(
        load=Mock(return_value=(None, "gone")), limiter=receipt.RateLimiter(),
        templates=receipt.Environment(loader=receipt.FileSystemLoader(home / "console/templates"), autoescape=True),
    )
    with HTTPServer(("127.0.0.1", 0), receipt.build_handler(service)) as server:
        server.timeout = 5
        worker = threading.Thread(target=server.handle_request, daemon=True)
        worker.start()
        connection = HTTPConnection(*server.server_address, timeout=5)
        try:
            connection.request("GET", independent.GONE_LINK, headers={"Connection": "close"})
            response = connection.getresponse()
            assert response.status == 404 and response.getheader("Content-Security-Policy")
            assert response.read()
        finally:
            connection.close()
            worker.join(6)
        assert not worker.is_alive()
    service.load.assert_called_once_with(independent.GONE_LINK.split("/")[-1])


async def _smoke(sandbox, root, entrypoint):
    # Only the synthetic, no-effect fixture is invoked here, separately from warmup.
    child = await sandbox.launch(install_root=root, python_relative="venv/bin/python",
                                 entrypoint_relative=entrypoint, environment={}, broker_socket_path=None)
    try:
        stdout, _ = await asyncio.wait_for(child.communicate(), timeout=10)
        assert child.returncode == 0 and stdout == b"fixture-ready\n"
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()


def _plugin(home, label, other):
    root = home / label
    raw = (home / (label + ".zip")).read_bytes()
    package = verify_unsigned_plugin_zip_v2(raw, transport_sha256=sys.stdin.readline().strip())
    # In this two-prefix lab the simulator chooses /usr first, even for the
    # old Agent. A simulator success cannot attest to that Agent's own base.
    assert _trusted_manifest_python(package.manifest.runtime["python"]) == Path("/usr/bin/python3.10")
    if not root.exists():
        extract_verified_plugin_package_v2(package, root / "package")
        LockedVirtualEnvironmentBuilder().build(root, package.manifest)
    sandbox = BubblewrapPluginSandbox("/usr/bin/bwrap")
    sandbox._probe_interpreter = Mock(wraps=sandbox._probe_interpreter)
    if other.exists():
        try:
            sandbox.preflight_environments([(other, "venv/bin/python")])
        except PluginExecutionError as exc:
            assert exc.code == "PLUGIN_EXECUTION_FAILED"
        else:
            raise AssertionError("foreign plugin accepted")
        sandbox._probe_interpreter.assert_not_called()
    sandbox.preflight_environments([(root, "venv/bin/python")] * 2)
    sandbox._probe_interpreter.assert_called_once()
    asyncio.run(_smoke(sandbox, root, package.manifest.runtime["entrypoint"]))


if __name__ == "__main__":
    home, revision, label, other = sys.argv[1:]
    root = Path(home)
    assert label in {"old", "new"} and other in {"old", "new"} and label != other
    assert Path(sys.prefix).parent == root / ".boyi-venvs"
    for stage, args in ((_check_pair, (root, revision)), (_gone_link, (root,)), (_plugin, (root, label, root / other))):
        print(stage.__name__, flush=True)
        stage(*args)
    print("verified")
