"""Package the reviewed browser-side original-page adapters from shipped source."""

from __future__ import annotations

import io
import json
from http import HTTPStatus
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


EXTENSION_ROOT = Path(__file__).resolve().parents[1] / "static/browser_extensions/ronghui"
PACKAGE_FILES = (
    "manifest.json", "background.js", "content.js", "layout-host.js", "layout-shell.js", "README.md",
    "original-login.js", "yunda-login.css", "entry-events.js", "best-entry.js", "best-storage.js",
    "cookie-writes.js", "label-host.js", "label-receiver.js", "label-native.js",
)


def build_ronghui_extension_package() -> tuple[bytes, str]:
    # Fixed source list: never archive a runtime directory or caller-provided path.
    sources = {name: (EXTENSION_ROOT / name).read_bytes() for name in PACKAGE_FILES}
    version = json.loads(sources["manifest.json"])["version"]
    output = io.BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, content in sources.items():
            archive.writestr(f"extension/{name}", content)
    return output.getvalue(), f"boyi-ronghui-embed-{version}.zip"


def serve_ronghui_extension_package(app: Any, handler: Any) -> None:
    try:
        payload, filename = build_ronghui_extension_package()
    except (OSError, ValueError, KeyError):
        app._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE,
                       {"ok": False, "message": "浏览器扩展安装包暂不可用。"})
        return
    app._send_bytes(
        handler, HTTPStatus.OK, payload, "application/zip", cache_control="no-store",
        extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


PREFILL_ROOT = EXTENSION_ROOT.with_name("order_prefill")
# Both services are built from the release tree. Read only the reviewed static
# scripts of this SHA, never a different live slot or the user's runtime directory.
FORM_ROOT = Path(__file__).resolve().parents[2] / "agent" / "scripts"


def _prefill_script() -> str:
    template = (FORM_ROOT / "boyi_mcp_forms.js").read_text(encoding="utf-8")
    for marker, name in (("/*@LABELS@*/", "boyi_mcp_forms_labels.js"), ("/*@REVIEW@*/", "boyi_mcp_forms_review.js")):
        if template.count(marker) != 1:
            raise ValueError("incomplete browser template")
        template = template.replace(marker, (FORM_ROOT / name).read_text(encoding="utf-8"))
    placeholder = "const task = /*@TRANSFER@*/null;"
    if template.count(placeholder) != 1 or not template.startswith("async () => {"):
        raise ValueError("invalid browser template")
    # Package static code only. chrome.scripting passes typed arguments to the
    # fixed function. The helper never downloads or evaluates caller-supplied code.
    guard = 'if (!["inspect", "fill", "review"].includes(task?.mode)) return null;'
    return "const runOrderForm = " + template.replace("async () => {", "async (task) => {", 1).replace(placeholder, guard) + ";\n"


def build_order_prefill_package() -> tuple[bytes, str]:
    sources = {name: (PREFILL_ROOT / name).read_bytes()
               for name in ("manifest.json", "popup.html", "popup.css", "popup.js", "README.md")}
    sources["form.js"] = _prefill_script().encode("utf-8")
    version = json.loads(sources["manifest.json"])["version"]
    output = io.BytesIO()
    # Stable member ordering and metadata make the reviewed build comparable to the download.
    with ZipFile(output, "w") as archive:
        for name, content in sorted(sources.items()):
            member = ZipInfo(f"extension/{name}")
            member.create_system = 3
            member.external_attr = 0o100644 << 16
            archive.writestr(member, content, compress_type=ZIP_DEFLATED)
    return output.getvalue(), f"boyi-order-prefill-{version}.zip"


def serve_order_prefill_package(app: Any, handler: Any) -> None:
    try:
        payload, filename = build_order_prefill_package()
    except (OSError, KeyError, ValueError):
        app._send_json(handler, HTTPStatus.SERVICE_UNAVAILABLE,
                       {"ok": False, "message": "原站预填扩展包暂不可用，请联系管理员核对版本。"})
        return
    app._send_bytes(handler, HTTPStatus.OK, payload, "application/zip", cache_control="no-store",
                    extra_headers={"Content-Disposition": f'attachment; filename="{filename}"'})
