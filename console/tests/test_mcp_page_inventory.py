"""Run the published page inventory through the real HTTP and MCP dispatchers."""
from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace

from console.app import LocalDocFlowApp
from console.routes import ConsoleRouteDispatcher
from console.services.llm_settings import LLMSettingsService
from console.services.page_extensions import set_extension_page
from console.services.page_tools import Get, PageTool, Post, page_catalog
from shared.identity_routes import console_permission
from shared.mcp_execution import active_tools
from shared.page_extensions import PAGE_PATHS

ROOT = Path(__file__).resolve().parents[2]
DEVICE_AUTH = {
    "page.post.driver_api": "司机端身份",
    "page.post.sync_events": "仓库设备签名",
    "page.post.line_camera_signal": "相机配对",
}


def test_documented_operations_reach_only_the_named_mcp_tool(monkeypatch):
    app = object.__new__(LocalDocFlowApp)
    app.routes = ConsoleRouteDispatcher()
    app._handle_isolated_original_page_request = lambda *_args, **_kwargs: False
    app._active_original_page_proxy_disabled = lambda *_args: False
    app._ensure_authorized = lambda *_args: True
    catalog = {tool.name: tool for tool in page_catalog().tools}
    bindings = {tool.name: tool for group in (Get, Post) for tool in vars(group).values() if isinstance(tool, PageTool)}
    assert set(catalog) == set(bindings)
    called = []
    signatures = {}
    for name, tool in bindings.items():
        target = tool._target
        if isinstance(target, str):
            owner, _, method = target.rpartition(".")
            receiver = {"": app, "llm_settings": object.__new__(LLMSettingsService)}[owner]
            signatures[name] = inspect.signature(getattr(receiver, method))
        else:
            signatures[name] = inspect.signature(target.__get__(app, type(app)))

    def record(_app, _handler, *args, **kwargs):
        (name,) = active_tools()
        # Check the actual handler signature, including keyword-only arguments,
        # without running any business action from this inventory.
        signatures[name].bind(_handler, *args, **kwargs)
        values = {**dict(zip(bindings[name].fields, args)), **kwargs}
        called.append((name, values.get("action") or values.get("step") or values.get("kind") or "-"))
        return True

    for tool in bindings.values():
        # Keep PageTool.__call__ and ToolSet.call, including MCP schema validation.
        # Stop before a handler can access a database, account or external service.
        monkeypatch.setattr(tool, "_target", record)

    rows = (ROOT / "docs/mcp-page-tools.md").read_text(encoding="utf-8").splitlines()
    paths, reached = set(), set()
    try:
        for row in rows:
            if not row.startswith(("| GET |", "| POST |")):
                continue
            method, path, name, action, permission, effect = (item.strip(" `") for item in row.split("|")[1:-1])
            assert (method, path) not in paths
            paths.add((method, path))
            called.clear()
            getattr(app, "handle_" + method.lower())(SimpleNamespace(path=path, command=method, headers={}))
            assert called == [(name, action)], row
            assert not active_tools()
            assert name.startswith("page." + method.lower() + ".")
            assert permission == DEVICE_AUTH.get(name, console_permission(method, path) or "当前会话"), row
            assert effect == ("读" if catalog[name].annotations.readOnlyHint else "受控"), row
            reached.add(name)
    finally:
        set_extension_page("")
    assert reached == set(catalog)
    for page in PAGE_PATHS:
        assert ("GET", "/page-extensions/" + page) in paths
        assert ("POST", f"/page-extensions/{page}/open") in paths


# Only parsing, asset/session transport and rejection are allowed at this layer.
_TRANSPORT = {
    "_active_original_page_proxy_disabled", "_automation_project_id", "_parse_document_id",
    "_receipt_share_action_route", "_redirect", "_control_plane_error", "_send_json", "_send_text",
    "_finance_error", "_ensure_authorized", "_handle_isolated_original_page_request", "_handle_login",
    "_render_login", "_send_html", "_serve_runtime_file", "_serve_static_file",
    "routes.handle_get", "routes.handle_post", "template_env.get_template",
    "template_env.get_template('line_camera.html').render",
}


def test_route_handlers_do_not_dispatch_backends_outside_mcp():
    console = ROOT / "console"
    paths = [console / "app.py", *sorted((console / "routes").glob("*.py"))]
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if path.name == "app.py":
            # Other methods in the application are implementations behind the page port.
            nodes = [fn for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
                     and fn.name in {"handle_get", "handle_post", "handle_proxy_write"}]
            assert len(nodes) == 3
        else:
            nodes = [tree]
        for node in nodes:
            for call in ast.walk(node):
                if isinstance(call, ast.ImportFrom):
                    assert call.module in {None, "__future__", "http", "typing", "urllib.parse", "shared.finance",
                                           "shared.page_extensions", "console.services", "console.services.page_tools"}
                    if call.module == "console.services":
                        assert all(item.name in {"finance_pickups", "finance_workbench"} for item in call.names)
                if isinstance(call, ast.Import):
                    assert all(item.name == "re" for item in call.names)
                if not isinstance(call, ast.Call):
                    continue
                target = ast.unparse(call.func)
                owner, _, method = target.partition(".")
                if owner in {"app", "self"}:
                    assert method in _TRANSPORT, (path, call.lineno, target)
                if owner in {"finance_pickups", "finance_workbench"}:
                    assert method == "matches"
                assert owner not in {"getattr", "eval", "exec", "__import__"}, (path, call.lineno)
