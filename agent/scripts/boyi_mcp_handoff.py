"""Create one private, offline operator sheet from a draft passed on stdin.

Run from the repository root with PYTHONPATH=agent python -m scripts.boyi_mcp_handoff.
Also used by the local-only MCP transport. Delete the sheet after use.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import sys
from contextlib import ExitStack
from html import escape
from pathlib import Path
from uuid import uuid4

from agent.boyi_mcp.transport import execute

_ROOT = Path(__file__).resolve().parents[2]
_OUTPUT = Path(".task_tmp/boyi_mcp/handoffs")
_LIMIT = 128 * 1024
_PLATFORM = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
_GROUPS = (
    ("收发信息", (("sender_name", "发货人"), ("sender_phone", "发货电话"), ("receiver_name", "收货人"),
                 ("receiver_phone", "收货电话"), ("receiver_address", "收货地址"))),
    ("运输信息", (("open_date", "开单日期"), ("destination_site", "到站"),
                 ("delivery_method", "送货方式"), ("receipt_required", "需要回单"))),
    ("货物信息", (("goods_name_lines", "货物名称"), ("package_type_lines", "包装类型"),
                 ("quantity_lines", "件数"), ("weight_kg", "重量（kg）"), ("volume_m3", "体积（m³）"))),
)
_STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f5f6f8;color:#14171c;font:16px/1.5 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:780px;margin:auto;padding:1rem 1.25rem 4rem;background:white}
h1{font-size:1.45rem;margin:.5rem 0}h2{font-size:1rem;margin:1.5rem 0 .5rem}
p{margin:.4rem 0;color:#565c66;font-size:.94rem}
strong{color:#a5171d}section{border-top:1px solid #d2d8e0}
.field{display:grid;grid-template-columns:8rem minmax(0,1fr) auto;gap:.5rem;align-items:center;
 padding:.35rem 0;border-bottom:1px solid #e7e9ed}
label,.missing{font-size:.94rem;color:#565c66}
textarea,button{font:inherit;min-height:44px;border:1px solid #656b75;border-radius:6px;padding:.55rem}
textarea{width:100%;resize:vertical;line-height:1.5;color:inherit;background:white}
button{background:#14171c;color:white;cursor:pointer;padding-inline:1rem}
:focus-visible{outline:3px solid #2b7453;outline-offset:2px}
output{display:block;position:sticky;top:0;background:white;color:#2b7453;font-size:.94rem}
output:not(:empty){padding:.5rem 0;border-bottom:1px solid #e7e9ed}
@media(max-width:639px){.field{grid-template-columns:minmax(0,1fr) auto}label{grid-column:1/-1}}
"""
_SCRIPT = """
document.addEventListener("click",async event=>{
  const button=event.target.closest("button[data-field]");
  if(!button)return;
  const field=document.getElementById(button.dataset.field);
  const status=document.getElementById("status");
  try{
    await navigator.clipboard.writeText(field.value);
    status.textContent=field.labels[0].textContent+"已复制。";
  }catch{
    field.focus();
    field.select();
    status.textContent="已选中，请按 Ctrl+C 或使用系统复制。";
  }
});
"""


def _hash(content: str) -> str:
    return base64.b64encode(hashlib.sha256(content.encode("utf-8")).digest()).decode("ascii")


def _field(key, label, entry):
    if key not in entry:
        return f'<div class="field"><span>{label}</span><strong>待补充</strong></div>'
    value = entry[key]
    if isinstance(value, bool):
        value = "是" if value else "否"
    value = value.strip()
    if any((not c.isprintable() and c not in "\r\n") for c in value):
        raise ValueError("交接字段含不可见字符。")
    if key not in ("goods_name_lines", "package_type_lines", "quantity_lines") and len(value.splitlines()) > 1:
        raise ValueError("单行字段含换行。")
    rows = min(8, len(value.splitlines()))
    return (
        f'<div class="field"><label for="{key}">{label}</label>'
        f'<textarea readonly spellcheck="false" autocomplete="off" id="{key}" rows="{rows}">{escape(value)}</textarea>'
        f'<button type="button" data-field="{key}" aria-label="复制{label}">复制</button></div>'
    )


def _render(arguments: dict) -> str:
    result = execute("prepare_waybill_draft", arguments)
    entry = arguments["waybill"]
    if not entry:
        raise ValueError("交接资料为空。")
    sections = "".join(
        f"<h2>{title}</h2><section>" + "".join(_field(key, label, entry) for key, label in items) + "</section>"
        for title, items in _GROUPS
    )
    platform = _PLATFORM[arguments["platform"]]
    missing = len(result["missing_fields"])
    note = f"交接资料还缺 {missing} 项，请核对原始订单。" if missing else "请逐项核对原始订单与平台当前表单。"
    return f"""<!doctype html>
<html lang="zh-CN" translate="no"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none';
style-src 'sha256-{_hash(_STYLE)}'; script-src 'sha256-{_hash(_SCRIPT)}'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="format-detection" content="telephone=no">
<title>博益 · {platform}录单交接</title><style>{_STYLE}</style></head>
<body><main><p>博益物流　·　本地草稿，尚未开单</p><h1>{platform}录单交接</h1>
<p><strong>价格判断、资金操作和最终提交仅限本人在原平台操作。</strong></p>
<p>{note}本页只供逐项复制，未连接平台、未领号、未提交。</p>
<p>本文件含客户资料，仅供本次交接。用完请删除文件并清理剪贴板。</p>
<output id="status" role="status" aria-live="polite"></output>{sections}
</main><script>{_SCRIPT}</script></body></html>
"""


def _save(document: str) -> Path:
    # Validate every opened directory, not a pre-resolved path vulnerable to symlink swaps.
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as opened:
        parent = os.open(_ROOT, directory)
        opened.callback(os.close, parent)
        for part in _OUTPUT.parts:
            try:
                os.mkdir(part, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
            parent = os.open(part, directory, dir_fd=parent)
            opened.callback(os.close, parent)
            info = os.fstat(parent)
            forbidden = 0o077 if part == _OUTPUT.name else 0o022
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & forbidden:
                raise OSError("交接目录权限不符合要求。")
        name = uuid4().hex + ".html"
        fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
                output.write(document)
                output.flush()
                os.fsync(output.fileno())
        except BaseException:
            os.unlink(name, dir_fd=parent)
            raise
    return _OUTPUT / name


def create_sheet(arguments: dict) -> Path:
    """Create a local sheet with no caller-selected path, returning its absolute location."""
    return _ROOT / _save(_render(arguments))


def _unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("提交资料中存在重复字段。")
    return result


def main() -> int:
    if len(sys.argv) != 1 or sys.stdin.isatty() or os.name != "posix":
        print("请在 WSL Ubuntu 本地通过标准输入传入一份开单草稿 JSON，不接受路径或其他参数。", file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.buffer.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError("输入超长。")
        arguments = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        path = create_sheet(arguments).relative_to(_ROOT)
    except (ValueError, RecursionError):
        print("交接资料无效，请核对非金额草稿的字段与格式。", file=sys.stderr)
        return 2
    except OSError:
        print("无法安全生成文件，请检查任务目录权限和存储空间。已有文件不会覆盖。", file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
