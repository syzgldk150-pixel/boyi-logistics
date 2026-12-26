"""Read-only local menu inventory. Never use this metadata to authorize or dispatch an action."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path

from jsonschema import Draft202012Validator

from agent.boyi_mcp import ToolProblem
from scripts import tms_page_inventory as inventory

_MENU = Path(__file__).resolve().parents[2] / "outputs" / "boyi_mcp" / "pages.json"
LIST = "list_platform_capabilities"
INSPECT = "inspect_platform_action"
_ID = {"type": "string", "pattern": "^[0-9a-f]{64}$", "maxLength": 64}
_CONTEXT = {"platform": {"type": "string", "enum": list(inventory.PLATFORMS)},
            "scope": {"type": "string", "pattern": "^scope[1-9][0-9]{0,3}$", "maxLength": 9}}
_PAGING = {"page": {"type": "integer", "minimum": 1, "maximum": 10000, "default": 1},
           "page_size": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10}}
_STAGE = {"type": "integer", "minimum": 1, "maximum": 6, "default": 1}
TOOLS = [
    {"name": LIST, "description": "按平台与匿名账号范围分页清点本地菜单。stage 1 全量，2 开单修改，3 打印扫描跟踪，"
     "4 签收回单，5 客服异常，6 其余入口。按页面主业务分组。融辉 scope1 操作场、scope2 网点。只读快照，不代表授权。",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": list(_CONTEXT),
                     "properties": {**_CONTEXT, **_PAGING, "stage": _STAGE}}},
    {"name": INSPECT, "description": "按清单的 platform、scope 和 entry_id 分页查看控件风险、人工边界、对应工具和缺口。"
     "可传 action_id 精确定位。仅供核对，不打开原页、不执行操作。",
     "inputSchema": {"type": "object", "additionalProperties": False, "required": [*_CONTEXT, "entry_id"],
                     "properties": {**_CONTEXT, **_PAGING, "entry_id": _ID, "action_id": _ID}}},
]
_VALIDATORS = {tool["name"]: Draft202012Validator(tool["inputSchema"]) for tool in TOOLS}
NAMES = frozenset(_VALIDATORS)


def _key(*parts):
    raw = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _validate(name, params):
    if (name not in NAMES or not _VALIDATORS[name].is_valid(params)
            or any(type(params[k]) is not int for k in ("page", "page_size", "stage") if k in params)
            or not re.fullmatch(_CONTEXT["scope"]["pattern"], params["scope"])):
        raise ToolProblem("请核对平台、匿名账号范围、编号和分页参数。")


def _load(params, menu_path):
    try:
        path = Path(os.path.abspath(menu_path if menu_path is not None else _MENU))
        if path.resolve() != path:
            raise ValueError
        stamp, pages = inventory.load_evidence(path)
        entries = {}
        paths = {}
        for row in pages:
            if (row["platform"], row["scope"]) != (params["platform"], params["scope"]):
                continue
            # The evidence format permits menu labels only. Reject field/value pairs and contact data as well.
            if any(re.search(r"[:：]|\d{5}|[\u4e00-\u9fff]+省.+市|[\u4e00-\u9fff]路\d+号", value)
                   for value in (*row["path"], *row["actions"])):
                raise ValueError
            route, tag = tuple(row["path"]), row.get("entry", "")
            others = paths.setdefault(route, set())
            if tag in others or (others and (not tag or "" in others)):
                raise ValueError
            others.add(tag)
            identifier = _key(row["platform"], row["scope"], route, tag)
            if identifier in entries:
                raise ValueError
            entries[identifier] = row
    except (OSError, TypeError, ValueError, RecursionError, RuntimeError):
        raise ToolProblem("本机脱敏菜单缺失、格式错误或同名入口无法区分，请重新核验清单。") from None
    if not entries:
        raise ToolProblem("没有该平台和账号范围的菜单证据，无法判断其页面或权限。")
    return stamp.isoformat(), entries


def _resolve(entries, entry_id):
    if entry_id not in entries:
        raise ToolProblem("页面编号与当前平台、账号范围或快照不匹配。")
    return entries[entry_id]


def resolve_entry(params, *, menu_path):
    """Return just the validated evidence row; the caller must separately bind the active page."""
    _validate(INSPECT, params)
    if set(params) != {*_CONTEXT, "entry_id"}:
        raise ToolProblem("页面定位只接受平台、账号范围和页面编号。")
    _, entries = _load(params, menu_path)
    return _resolve(entries, params["entry_id"])


# Main page group only, never an authorization or a code match. Stage 1 spans all entries.
def _stage(row):
    path = row["path"]
    context, leaf = "/".join(path), path[-1]
    if re.search(r"财务|对账|预付款|报价设置|物料管理|系统管理|^设置/|质量控制台|报表统计", context):
        return 6
    if re.search(r"问题件|投诉|工单|仲裁|申诉|理赔|异常|无头件|差错|客服跟单|举证|留言|调拨件确认|网点代取件业务", context):
        return 5
    if re.search(r"打印|补打|跟踪查询|快件跟踪|扫描管理|^基础服务/扫描/|派件扫描|发件扫描|收件扫描|扫描记录", context):
        return 3
    if re.search(r"签收|回单|回执|回箱", leaf):
        return 4
    if re.search(r"录单|开单|运单录入|订单转运单|运单.*修改|更改单|运单调整|寄件运单管理|批量试算", context):
        return 2
    return 6


# Keep read and write scopes separate. A name is a link to a bounded MCP contract, never a button click.
def _link(name, limit, mode="private_read"):
    return {"tool": name, "mode": mode, "limit": limit}


_TRACK = _link("query_tracking", "仅指定平台的明确单票轨迹。")
_RH = "ronghui"
_YD = "yunda"
_BEST = "best"
_READ = {
    (_RH, "客服管理/快件跟踪"): _TRACK,
    (_BEST, "基础服务/日常跟踪/快件跟踪查询"): _TRACK,
    (_RH, "回单管理/寄方回单跟踪"): _link("query_receipts", "仅按主单号查寄件回单，日期不超过 7 天。"),
    (_RH, "回单管理/派方回单处理"): _link("query_receipts", "仅按主单号查派件回单，日期不超过 7 天。"),
    (_YD, "运单管理/回单管理/寄件回单管理"): _link("query_receipts", "仅按主单号查寄件回单，日期不超过 7 天。"),
    (_RH, "问题件管理/收到问题件查询"): _link("query_service_problems", "仅指定单号、日期和收到方向的脱敏摘要。"),
    (_RH, "问题件管理/登记问题件查询"): _link("query_service_problems", "仅指定单号、日期和已发布方向的脱敏摘要。"),
    (_YD, "客服系统/问题件查询"): _link("query_service_problems", "仅指定单号、日期和方向的脱敏摘要。"),
    (_RH, "客服管理/工单管理/工单接收方查询-工单裁定申诉"): _link("query_service_work_orders", "仅超级管理员按近 3 天分类查待办。"),
    (_RH, "投诉管理/投诉方登记"): _link("query_service_cases", "限 complaints_filed 未完结投诉，日期最多 7 天。"),
    (_RH, "投诉管理/被投诉方查询"): _link("query_service_cases", "限 complaints_against 未完结投诉，日期最多 7 天。"),
    (_RH, "投诉管理/申诉登记"): _link("query_service_cases", "限 appeals 未完结申诉，日期最多 7 天。"),
    (_YD, "客服系统/仲裁管理/仲裁查询"): _link("query_service_cases", "限 arbitrations 未完结仲裁，日期最多 7 天。"),
    (_RH, "运单管理/订单管理"): _link("query_service_exceptions", "仅超级管理员查近 3 天待接订单。"),
    (_RH, "运单管理/网点代取件业务"): _link("query_service_exceptions", "仅超级管理员查近 3 天未揽收代取件。"),
    (_YD, "运单管理/调拨件管理/调拨件确认"): _link("query_service_exceptions", "仅超级管理员查近 3 天待接调拨件。"),
}

_LOOKUP = {
    (_RH, "运单管理/运单基础资料修改"): "amend", (_RH, "运单管理/主面单打印"): "print",
    (_RH, "回单管理/回单查询"): "receipt", (_YD, "运单管理/运单管理/寄件运单管理"): "amend",
    (_YD, "运单管理/回单管理/寄件回单管理"): "receipt", (_YD, "运单管理/回单管理/派件回单管理"): "incoming_receipt",
    (_BEST, "基础服务/更改与退件/运单修改"): "amend", (_BEST, "基础服务/其他/运单补打"): "print",
    (_BEST, "基础服务/其他/回单管理"): "receipt", (_BEST, "基础服务/派签/签收查询"): "sign",
    (_BEST, "基础服务/扫描/扫描综合查询"): "scan",
    (_BEST, "考核与异常/其他/本公司问题件处理"): "problem_received / problem_reported",
}
_DRAFT = {(_RH, "运单管理/运单录入"), (_YD, "运单管理/运单管理/运单录入"), (_BEST, "基础服务/录单/运单录入")}
_WRITES = {
    (_RH, "scope2", "运单管理/主面单打印", "打印面单"):
        _link("print_waybill_once", "仅授权门店同步主单的客户联首打，需核实设备、来源和零收费，未知结果不重打。", "private_write"),
    (_RH, "scope2", "签收管理/签收录入", "上传"):
        _link("process_delivery_proof", "仅融辉大祥 S 站司机本人已交原始凭证的正常交付，需先查凭证。禁止代签。", "private_write"),
}
_FINANCE = re.compile(r"报价|价格|计价|保价|款项|货款|对账|平账|预付|资金|余额|银行卡|保证金|发票|运价|货价|"
                      r"交易|账单|赔款|返现|赔付|补贴|返利|成本|佣金|免密|一口价|财会|计费|保费|收费|派费|核销|赔偿|扣罚|试算|测算|余量|货值|赔付|承保|投保")
_SECURITY = re.compile(r"系统管理|用户管理|权限|角色管理|个人中心|账号管理|实名|安全日志|密码|口令|手机号|"
                      r"用户审核|客户资料|收件人信息|客户管理|员工管理|登录|验证码|身份证|隐私|安全查看|解绑|"
                      r"客户信息|收派件员管理|通话记录|云呼|司机管理|收件人管理|面单脱敏|客户审核|安全中心|账号解锁|员工资料|人员维护")
_CRITICAL = re.compile(r"承诺|代签|领号|取号|领取运单号|单号发放|发放面单|正式开单|出单|下单|确认发货|确认价格|"
                      r"撤销|取消投诉|撤回|删除|清空图片|清空内容|启用|禁用|停用|作废|解除锁定|认证|修改姓名|"
                      r"放货|强制|安全查看|关闭订单|上传凭证|提交修改|确认修改|提交申诉|确认解决|下载|导出|"
                      r"支付|罚款|审批|审核|签收确认|订单签收|重推|提货失败|批量确认|继续申报|投诉回复|回复|完结|"
                       r"申诉|通知|提交|客户修改|客户关联|关联客户|电子面单分配|代打卡|外发|确认转发|异地代提|绑定维护|销售|销库")


def _lookup_link(key):
    purpose = _LOOKUP[key]
    if key[0] == _BEST and purpose == "amend":
        limit = "百世改单仅预填单号，不发起查询。"
    elif purpose == "scan":
        limit = "只限已打开的扫描查询页签，返回本页单票扫描条数。"
    elif purpose.startswith("problem_"):
        limit = "仅限已打开的接收方或登记方页签，核对本页单票状态，不回复。"
    else:
        limit = "只可定位已打开查询页的明确单号，不编辑、不提交。"
    return _link("prepare_waybill_lookup", purpose + " · " + limit, "local_preparation")


def _review(row, identifier, label, occurrence, repeated):
    platform, path = row["platform"], "/".join(row["path"])
    key = platform, path
    base = inventory.review_label(tuple(row["path"]), label)
    whole = path + "/" + label
    reason = base["reason"]
    tool = None
    if inventory.FUNDS.search(whole) or _FINANCE.search(whole) or label in {"计算", "测算", "试算", "批量测算"}:
        reason, grade = "涉及报价或资金，价格判断与资金操作仅限人工。", "human_required"
    elif _SECURITY.search(whole) or _CRITICAL.search(label):
        reason, grade = "涉及敏感资料、授权、外部沟通或业务状态变更，保留人工。", "human_required"
    elif (base["review"] == inventory.HUMAN or label in {"开单", "确认开单", "一键录单", "上传并打印", "上传服务器"}
          or (key in _DRAFT and label in {"新增", "刷新", "重置", "选择草稿", "暂存"})
          or (re.search(r"开单|录单|运单录入|转运单|运单登记", path) and re.search(r"保存|上传|提交|确定|确认", label))):
        reason, grade = "可能领号、提交业务变更或正式开单，必须由人决定并操作。", "human_required"
    elif repeated or row.get("entry") or any("/" in part for part in row["path"]):
        reason, grade = "同名入口或控件需按页面结构逐个核实。", "unverified"
    elif (platform, row["scope"], path, label) in _WRITES:
        tool = _WRITES[(platform, row["scope"], path, label)]
        grade, reason = "controlled_write", tool["limit"]
    elif label == "查询" and key in _READ:
        tool = _READ[key]
        grade, reason = "bounded_read", tool["limit"]
    elif label == "查询" and key in _LOOKUP:
        tool = _lookup_link(key)
        grade, reason = "preparation", tool["limit"]
    else:
        grade = "unverified"
    return {"action_id": _key(identifier, label, occurrence), "label": label, "grade": grade, "review": reason,
            "human_required": grade == "human_required", "tool": dict(tool) if tool else None,
            "gap": "尚无核实的控件对应接口。" if grade == "unverified" else None}


def _support(row):
    """Related preparations are not equivalent to the supplier controls."""
    key = row["platform"], "/".join(row["path"])
    result = []
    if any("/" in part for part in row["path"]):
        return result
    if key in _DRAFT:
        result += [_link("prepare_waybill_draft", "仅查非金额草稿和缺项。", "offline"),
                   _link("prepare_form_transfer", "仅预填已打开的指定表单或核对可见报价，不领号、不核价、不提交。", "local_preparation")]
    if key in _LOOKUP:
        purpose = _LOOKUP[key]
        result.append(_lookup_link(key))
        if purpose == "amend":
            result.append(_link("precheck_waybill_update", "仅离线对比修改前后资料，不保存。", "offline"))
    if key == (_YD, "客服系统/快件跟踪") or key == (_RH, "客服管理/快件跟踪新"):
        result.append(_link("query_tracking", "可另查单票轨迹，本页控件绑定待核。"))
    if key in {(_RH, "运单管理/主面单打印"), (_YD, "运单管理/运单管理/面单补打")}:
        result.append(_link("inspect_print_label", "仅检查已同步主面单能否生成，不出纸。"))
    if key == (_RH, "运单管理/主面单打印"):
        result.append(_link("query_waybill_print_status", "仅核对本门店 MCP 首打记录。"))
    if key == (_RH, "签收管理/签收录入"):
        result.append(_link("inspect_delivery_proof", "仅核对融辉大祥 S 站已有交付凭证。"))
    if key in _READ and _READ[key]["tool"] == "query_receipts":
        result.append(_link("review_receipt_evidence", "仅核对唯一回单记录、审核状态和整票可见图片数，不做审核决定。"))
    if key == (_RH, "回单管理/派方回单处理"):
        result.append(_link("inspect_receipt_archive", "仅核对融辉大祥 S 站司机回单归档状态，不审核或上传。"))
    if key in _READ and _READ[key]["tool"] == "query_service_problems":
        result.append(_link("inspect_service_problem", "仅按相同单号和问题件引用重查附件或回复数量。"))
    return result


def _controls(row, identifier):
    seen, counts = Counter(), Counter(row["actions"])
    controls = []
    for label in row["actions"]:
        controls.append(_review(row, identifier, label, seen[label], counts[label] > 1))
        seen[label] += 1
    if len({item["action_id"] for item in controls}) != len(controls):
        raise ToolProblem("控件编号冲突，无法确定唯一操作。")
    return controls


def _summary(row, identifier, controls):
    return {"entry_id": identifier, "path": row["path"], "entry": row.get("entry"), "stage": _stage(row),
            "control_count": len(controls), "controls_complete": row.get("complete", False),
            "grade_counts": dict(Counter(control["grade"] for control in controls)),
            "gap": "未采到控件" if not controls and not row.get("complete") else
                   ("控件是否齐全待核" if not row.get("complete") else None)}


def _page(rows, params):
    page, size = params.get("page", 1), params.get("page_size", 10)
    start = (page - 1) * size
    return {"total": len(rows), "page": page, "page_size": size, "has_more": start + size < len(rows),
            "rows": rows[start:start + size]}


def execute(name, params, *, menu_path=None):
    _validate(name, params)
    stamp, entries = _load(params, menu_path)
    common = {"platform": params["platform"], "scope": params["scope"], "as_of": stamp, "executed": False,
              "evidence": "脱敏菜单快照。工具映射仅说明已有接口的适用范围，当前授权、按钮可用性和实票结果均待核。"
                          "涉及资金和最终开单由人操作。勿自动打开或刷新融辉录入页，可能领号。"}
    if name == INSPECT:
        identifier = params["entry_id"]
        row = _resolve(entries, identifier)
        controls = _controls(row, identifier)
        summary = _summary(row, identifier, controls)
        if "action_id" in params:
            controls = [item for item in controls if item["action_id"] == params["action_id"]]
            if len(controls) != 1 or params.get("page", 1) != 1:
                raise ToolProblem("控件编号与当前页面或分页不匹配。")
        return {**common, **summary, "related_tools": _support(row), **_page(controls, params)}
    stage = params.get("stage", 1)
    entries_by_stage = Counter(_stage(row) for row in entries.values())
    selected = [_summary(row, key, _controls(row, key)) for key, row in sorted(entries.items(),
                key=lambda pair: (pair[1]["path"], pair[1].get("entry", ""))) if stage == 1 or _stage(row) == stage]
    counts = Counter()
    for entry in selected:
        counts.update(entry["grade_counts"])
    return {**common, "stage": stage, "scope_entries": len(entries),
            "scope_entries_by_stage": {str(n): entries_by_stage[n] for n in range(2, 7)},
            "control_count": sum(counts.values()), "grade_counts": dict(counts),
            "controls_complete_entries": sum(row["controls_complete"] for row in selected),
            "entries_without_controls": sum(not row["control_count"] for row in selected),
            **_page(selected, params)}
