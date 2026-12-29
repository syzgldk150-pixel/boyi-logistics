"""Offline TMS page inventory. Never load platform sessions, business records or runtime modules."""

from __future__ import annotations

import argparse
import ast
import json
import re
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = "agent/agent/tms_runtime/"
SCRIPTS = RUNTIME + "scripts/"
ROUTES = SCRIPTS + "original_page_processing.py"
PLATFORMS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
ENTRY = "docs/original_page_read_requests.md"
QUOTE = "agent/docs/three_platform_quote.md"
PRINT = "docs/direct_waybill_query.md"
MONITORING = "docs/monitoring_messages.md"
PROCESSING = "docs/original_page_processing_inventory.md"
RECEIPTS = SCRIPTS + "receipts_sync.py"
AUDIT = SCRIPTS + "receipts_audit.py"
PROBLEMS = SCRIPTS + "customer_service_problem.py"
Y_ENTRY = SCRIPTS + "yunda_waybill_entry.py"
PREPAY = RUNTIME + "platform_prepay_bills.py"
PHOTOS = RUNTIME + "waybill_photos.py"

# Human-reviewed mappings. A logical domain path can cover multiple UI panels.
# No part of this catalogue is a runtime allowlist or an execution instruction.
# platform / domain path / capabilities or clues / actual boundary / source
MAPPINGS = (
    ("ronghui", "运单管理/运单录入", "初始化、网点、称重比例、手工领号、领号后查重",
     "读取与手工入口，领号会占用号码，定价和正式保存仅人工", ENTRY),
    ("ronghui", "运单管理/运单录入", "地址匹配、查网点和路由、自提及派送报价", "只读测算", QUOTE),
    ("ronghui", "运单管理/寄件运单查询", "按日期补查、详情、签收及回单照片",
     "范围补查会更新博益库，照片单独读取", PRINT),
    ("ronghui", "运单管理/主面单打印", "取面单、模板校验、预览、补打、登记打印次数",
     "门店出纸与原站记录分开核对", PRINT),
    ("ronghui", "运单管理/订单管理", "待接单查询、网点和状态检查", "仅有该菜单的网点，涉及收费时人工", MONITORING),
    ("ronghui", "运单管理/网点代取件业务", "列表、编辑入口", "列表可查，编辑仅原页线索", PROCESSING),
    ("ronghui", "客服管理/快件跟踪", "主单轨迹、子单扫描、到货进度", "读取", SCRIPTS + "ronghui_tms_tracking.py"),
    ("ronghui", "客服管理/工单管理/工单接收方查询", "列表、处理记录、附件", "分账号查询，限制网点", MONITORING),
    ("ronghui", "客服管理/公告查询", "未读列表、正文", "读取不标已读", MONITORING),
    ("ronghui", "客服管理/收到问题件查询", "查询、详情、查看图片、回复", "打开回复框可能标已读，回复不可附图", PROCESSING),
    ("ronghui", "客服管理/登记问题件查询", "已登记列表、详情", "按账号和方向查询", PROBLEMS),
    ("ronghui", "客服管理/问题件录入", "发布、上传图片、核对关联", "确认后上传并独立回读", PROCESSING),
    ("ronghui", "投诉管理/投诉方登记", "按日期查询投诉", "限制网点", MONITORING),
    ("ronghui", "投诉管理/被投诉方查询", "查询被投诉记录", "限制网点", MONITORING),
    ("ronghui", "投诉管理/申诉登记", "申诉列表、状态筛选", "涉及索赔时仅人工", MONITORING),
    ("ronghui", "扫描管理/发件扫描", "验单、过滤已签收、查下一站、上传发件扫描、回查",
     "上传会写平台，不能凭上传回执判成功", SCRIPTS + "scan_next.py"),
    ("ronghui", "扫描管理/扫描记录查询", "按扫描类型和时间区间查询", "读取", SCRIPTS + "get_scan.py"),
    ("ronghui", "扫描管理/收件清单", "分页查询收件扫描", "读取", SCRIPTS + "get_wangdiansendlist.py"),
    ("ronghui", "扫描管理/派件预报", "查派件预报", "读取", SCRIPTS + "fetch_dispatch.py"),
    ("ronghui", "签收管理/签收查询", "汇总、明细、分段读取", "查询状态不产生签收", SCRIPTS + "get_sign_records.py"),
    ("ronghui", "签收管理/签收录入", "校验交付事实、核对原图、上传签收联及回单、提交和回查",
     "限既有司机派送场景，收款非零或不明交人工", RUNTIME + "driver_delivery.py"),
    ("ronghui", "回单管理/寄方回单跟踪", "列表、处理记录、附件", "读取", RECEIPTS),
    ("ronghui", "回单管理/派方回单处理", "列表、处理记录、附件", "读取", RECEIPTS),
    ("ronghui", "回单管理/寄方回单跟踪", "审核、回读、完结回单", "需同步本地状态与审计", AUDIT),
    ("ronghui", "回单管理/派方回单处理", "审核、回读", "需同步本地状态与审计", AUDIT),
    ("ronghui", "预付款管理/结算明细查询", "余额、统计、明细、统计下钻", "只读，资金操作仅人工", PREPAY),
    ("yunda", "网点运营系统/运单录入", "客户搜索、面单库存、模板、费用提示、手工领号",
     "当前入口为内嵌原页，定价和正式保存仅人工", ENTRY),
    ("yunda", "网点运营系统/运单录入", "解析地址、查网点、服务限制、计重、保价区间、自提及派送报价",
     "只读测算", QUOTE),
    ("yunda", "网点运营系统/运单录入", "草稿保存及删除、模板维护、地址反馈、费用反馈、线路及限重校验",
     "适配器线索，当前原页及生效入口待核，费用人工", Y_ENTRY),
    ("yunda", "网点运营系统/寄件运单查询", "寄件列表、详情、历史查询", "范围补查会更新博益库", PRINT),
    ("yunda", "网点运营系统/专线", "专线列表", "读取，页面全名待核", SCRIPTS + "yunda_send_waybills.py"),
    ("yunda", "网点运营系统/运单跟踪", "单票主子单轨迹、签收状态、详情", "读取，受身份限制", SCRIPTS + "yunda_waybill_tracking.py"),
    ("yunda", "网点运营系统/主单打印", "模板、预览、打印、登记打印日志",
     "门店出纸单独核实，平台日志无独立回读", PRINT),
    ("yunda", "网点运营系统/子单打印", "打开子单打印", "适配器线索，出纸待验", Y_ENTRY),
    ("yunda", "网点运营系统/三联单打印", "打开三联单打印", "适配器线索，出纸待验", Y_ENTRY),
    ("yunda", "网点运营系统/回单标签", "回单标签提示", "适配器线索，出纸待验", Y_ENTRY),
    ("yunda", "网点运营系统/寄方回单", "列表、详情", "读取，按来源核实方向", RECEIPTS),
    ("yunda", "网点运营系统/寄方回单", "审核、回读", "需同步本地状态与审计", AUDIT),
    ("yunda", "网点运营系统/派方回单", "派方查询路径", "仅适配器线索，当前渠道支持范围待核", RECEIPTS),
    ("yunda", "网点运营系统/寄件运单查询", "签收图、回单图", "查照片不产生签收", PHOTOS),
    ("yunda", "网点运营系统/调拨件确认", "查待接单、异常图片、罚款登记", "罚款仅人工，图片删除与罚款仅原页线索", PROCESSING),
    ("yunda", "报表系统/派件预报", "主单、扫描件数、时间及路由", "读取", SCRIPTS + "yunda_dispatch_forecast.py"),
    ("yunda", "问题件系统/问题件查询", "查询、详情、标已读、回复、附件", "标已读和回复会写平台", PROBLEMS),
    ("yunda", "问题件系统/发布问题件", "已发布列表、发布、上传图片", "发布和上传会写平台", PROBLEMS),
    ("yunda", "快运工单系统/工单处理", "处理列表、详情、处理记录", "立即响应与首次回复分开", MONITORING),
    ("yunda", "快运工单系统/催单", "待回复列表", "读取", MONITORING),
    ("yunda", "仲裁系统/仲裁查询", "仲裁列表、处理记录、图片、留言详情", "其他仲裁页面待核", PROCESSING),
    ("yunda", "快运预付款系统/交易明细及汇总查询", "三个页签、列定义、明细下钻", "只读，资金操作仅人工", PREPAY),
    ("yunda", "快运预付款系统/分部预付款/账户余额(二级网点)", "查询网点余额", "只读，资金操作仅人工", PREPAY),
    ("best", "V5/微信扫码登录", "获取二维码、扫码状态、账号及站点核对、菜单可用性校验",
     "失效后人工重扫，菜单校验不能证明页面功能", RUNTIME + "session_best_adapter.py"),
    ("best", "V5/运单录入", "打开新版录单页、登录辅助、浏览器存储适配", "内嵌入口，正式开单仅人工", ENTRY),
    ("best", "V5/运单录入", "发站、默认产品、服务权限、自提及派送地址、异常区域、保价、费用试算",
     "只读测算，停发或无法唯一匹配时不报价", "agent/service_v2_plugins/quote_prices_v2/payload/best.py"),
    ("best", "V5/开单列表", "按本站开单日期查询寄件，子单归集为主单",
     "只读，按天核对页数和站点，仅输出已核实范围", SCRIPTS + "best_send_waybills.py"),
    ("best", "V5/运单跟踪", "主单查询、子单扫描、计费重量、到付金额", "单号唯一匹配，只读", SCRIPTS + "best_waybill_tracking.py"),
)

# Each entry maps a reviewed operation family to its parent page for desk research.
# Auxiliary dialogs are not extra menu pages.
FAMILIES = {
    "ronghui": {
        "problem": "客服管理/收到问题件查询",
        "work_order": "客服管理/工单管理/工单接收方查询",
        "complaint_against": "投诉管理/被投诉方查询",
        "complaint_filed": "投诉管理/投诉方登记",
        "appeal": "投诉管理/申诉登记",
        "order": "运单管理/订单管理",
        "pickup": "运单管理/网点代取件业务",
        "site": "客服管理/收到问题件查询",
        "appeal_form": "投诉管理/申诉登记",
        "complaint_form": "投诉管理/投诉方登记",
    },
    "yunda": {
        "cssp": "快运工单系统/工单处理",
        "cssp_cui": "快运工单系统/催单",
        "transfer": "网点运营系统/调拨件确认",
        "arbitration": "仲裁系统/仲裁查询",
        "arbitration_form": "仲裁系统/仲裁查询",
        "problem": "问题件系统/问题件查询",
        "site": "网点运营系统/调拨件确认",
    },
}
LABELS = {
    "mark_seen": "标已查看", "forward": "转发", "respond": "响应", "finish": "完结", "urge": "催工单",
    "appeal": "申诉", "reply": "回复", "create": "新增", "update": "修改", "cancel": "取消", "claim": "理赔",
    "delete": "删除", "revoke": "撤销", "accept": "接单", "prompt_resp": "立即响应", "first_reply": "首次回复",
    "reply_handling": "回复处理", "statement": "结单", "extend": "延长时效", "turn_site": "转站点",
    "appoint": "转人员", "receive": "普通接单", "urgent_receive": "加急接单", "receive_all": "整池接单",
    "transfer": "转单", "abnormal": "异常登记", "delay": "延迟发货", "job": "转业务员", "message": "留言",
    "redeclare": "继续申报", "contact": "联系人", "search": "查网点", "process_types": "处理类型",
    "bill": "查运单", "categories": "类别", "types": "类型", "type_info": "类型详情", "subjects": "附件科目",
    "existing": "查重", "czc_site": "操作场", "collars": "围板箱编号", "side_sites": "被投诉网点",
    "sites": "网点", "depts": "部门", "employees": "员工", "appeal_types": "申诉类型",
    "reply_often": "常用回复", "people": "人员", "salesman": "业务员", "detail": "详情",
    "modules": "模块", "duty_depts": "责任部门", "receive_count": "普通待接数量",
    "urgent_receive_count": "加急待接数量",
}


def registrations() -> list[dict]:
    """Read only literal keys and literal tuple expansions, never import or eval handlers."""
    tree = ast.parse((ROOT / ROUTES).read_text(encoding="utf-8"))
    result = []
    seen = set()
    for node in tree.body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        table = node.target.id
        if table not in {"PROCESS", "LOOKUP"}:
            continue
        if not isinstance(node.value, ast.Dict):
            raise ValueError("原页注册表结构变化，请核对清点器")
        for key, value in zip(node.value.keys, node.value.values, strict=True):
            if key is not None:
                entries = [ast.literal_eval(key)]
            elif isinstance(value, ast.DictComp) and len(value.generators) == 1:
                loop = value.generators[0]
                if (loop.ifs or not isinstance(loop.target, ast.Name) or not isinstance(value.key, ast.Tuple)
                        or len(value.key.elts) != 3 or not isinstance(value.key.elts[2], ast.Name)
                        or value.key.elts[2].id != loop.target.id):
                    raise ValueError("原页操作生成式变化，请核对清点器")
                platform, kind = map(ast.literal_eval, value.key.elts[:2])
                entries = [(platform, kind, operation) for operation in ast.literal_eval(loop.iter)]
            else:
                raise ValueError("原页操作注册方式变化，请核对清点器")
            for platform, kind, operation in entries:
                identity = table, platform, kind, operation
                if identity in seen or kind not in FAMILIES.get(platform, {}) or operation not in LABELS:
                    raise ValueError("原页操作重复或缺少映射，请核对清点器")
                seen.add(identity)
                result.append(dict(platform=platform, path=FAMILIES[platform][kind], kind=kind,
                                   operation=operation, label=({"complaint_filed": "提交理赔材料", "cssp": "转至理赔"}[kind]
                                          if operation == "claim" else LABELS[operation]), table=table,
                                   source=ROUTES))
    if {row["table"] for row in result} != {"PROCESS", "LOOKUP"}:
        raise ValueError("原页注册表缺失")
    return result


def snapshot_pages() -> list[dict]:
    """Only extract curated menu and button lines. Never publish captured requests or records."""
    base = ROOT / "agent/tms_docs"
    index = (base / "tms_index.md").read_text(encoding="utf-8")
    result = []
    for group, filename, count in re.findall(
        r"^- \[([^\]]+)]\(\./([a-z_]+_management\.md)\)：叶子页 .(\d+). 个", index, re.M
    ):
        subgroups = {}
        for title, children in re.findall(r"^- `([^`]+)`：分组节点，下挂 (.+)$", index, re.M):
            for label in re.findall(r"\x60([^\x60]+)\x60", children):
                subgroups[label] = title
        source = base / filename
        text = source.read_text(encoding="utf-8")
        if "status: snapshot\n" not in text or "captured_at: 2026-03-25\n" not in text:
            raise ValueError("历史快照日期或类型有变化，请复核")
        pages = []
        for section in re.split(r"^### ", text, flags=re.M)[1:]:
            if "- 页面类型：分组节点" in section:
                continue
            path_match = re.search(r"^- 菜单路径：\x60([^\x60\n]+)\x60", section, re.M)
            if not path_match:
                raise ValueError("历史菜单路径缺失")
            parent, name = path_match[1].split(" / ")
            if parent != group:
                raise ValueError("历史菜单分组不匹配")
            path = "/".join(filter(None, (parent, subgroups.get(name), name)))
            labels = []
            for line in re.findall(r"^- (?:查询|保存类)按钮：(.+)$", section, re.M):
                labels.extend(re.findall(r"\x60([^\x60\n]{1,20})\x60", line))
            # Historical DOM scrapes also contain headings, prompts and status labels.
            pages.append(dict(platform="ronghui", path=path, hints=list(dict.fromkeys(labels)),
                              source=source.relative_to(ROOT).as_posix(), captured_at="2026-03-25"))
        if len(pages) != int(count):
            raise ValueError("历史快照页面计数与索引不符")
        result.extend(pages)
    if not result or len(result) != len({row["path"] for row in result}):
        raise ValueError("历史快照索引缺失或页面重复")
    return result


def _valid_label(text: object) -> bool:
    """Labels only, no page bodies, URLs, query strings, identifiers, HTML or newlines."""
    return (isinstance(text, str) and 0 < len(text) <= 80 and text.strip() == text
            and text.isprintable() and not re.search(
                r"[:：]//|www\.|\]\(|[\\@<>{}=#?\x60|]|\d{7}|[a-zA-Z0-9_]{32}|"
                r"cookie|bearer|token|authorization|password|sessionid|secret|credentials", text, re.I))


def _unique_object(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("证据含重复字段")
    return obj


def load_evidence(path: Path) -> tuple[datetime, list[dict]]:
    # Bound and validate the path *before* opening a candidate.
    for candidate in (path, path.resolve()):
        if (candidate.suffix.lower() != ".json" or any(
                re.search(r"^\.env|^\.ssh$|credential|secret|private.?key|token|cookie|auth.?state|session.?state",
                          part, re.I) for part in candidate.parts)):
            raise ValueError("仅接收脱敏菜单 JSON")
    if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("证据文件不存在或过大")
    data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or set(data) != {"captured_at", "pages"} or not isinstance(data["captured_at"], str):
        raise ValueError("证据缺少时间或页面")
    stamp = datetime.fromisoformat(data["captured_at"].removesuffix("Z") + (
        "+00:00" if data["captured_at"].endswith("Z") else ""))
    if stamp.utcoffset() is None or not isinstance(data["pages"], list) or not data["pages"]:
        raise ValueError("证据必须有带时区的采集时间和至少一页菜单")
    for row in data["pages"]:
        required = {"platform", "scope", "path", "actions"}
        if not isinstance(row, dict) or set(row) - {"complete", "entry"} != required:
            raise ValueError("证据页面字段不符")
        if ("entry" in row and (not isinstance(row["entry"], str) or not re.fullmatch(r"e[1-9][0-9]{0,3}", row["entry"]))):
            raise ValueError("同名页面仅接受合成入口编号")
        if (not isinstance(row["platform"], str) or row["platform"] not in PLATFORMS
                or not isinstance(row["scope"], str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", row["scope"])
                or not _valid_label(row["scope"]) or not isinstance(row.get("complete", False), bool)
                or not isinstance(row["path"], list) or not 1 <= len(row["path"]) <= 20
                or not isinstance(row["actions"], list) or not all(map(_valid_label, row["path"] + row["actions"]))):
            raise ValueError("仅接受脱敏账号代号、菜单路径及按钮名称")
    return stamp, data["pages"]



# Fully qualified review leads from the menu comparison. Names alone never prove identity.
ALIASES = {
    (platform, tuple(observed.split("/"))): (platform, tuple(reference.split("/")))
    for platform, observed, reference in (
        ("ronghui", "问题件管理/收到问题件查询", "客服管理/收到问题件查询"),
        ("ronghui", "问题件管理/登记问题件查询", "客服管理/登记问题件查询"),
        ("ronghui", "问题件管理/问题件录入", "客服管理/问题件录入"),
        ("ronghui", "客服管理/工单管理/工单接收方查询-工单裁定申诉", "客服管理/工单管理/工单接收方查询"),
        ("yunda", "运单管理/运单管理/运单录入", "网点运营系统/运单录入"),
        ("yunda", "运单管理/运单管理/寄件运单管理", "网点运营系统/寄件运单查询"),
        ("yunda", "运单管理/运单管理/面单补打", "网点运营系统/主单打印"),
        ("yunda", "运单管理/回单管理/寄件回单管理", "网点运营系统/寄方回单"),
        ("yunda", "运单管理/回单管理/派件回单管理", "网点运营系统/派方回单"),
        ("yunda", "运单管理/调拨件管理/调拨件确认", "网点运营系统/调拨件确认"),
        ("yunda", "报表管理/网点派件量预测/网点派件量预测主单表", "报表系统/派件预报"),
        ("yunda", "客服系统/问题件查询", "问题件系统/问题件查询"),
        ("yunda", "客服系统/问题件发布", "问题件系统/发布问题件"),
        ("yunda", "客服系统/仲裁管理/仲裁查询", "仲裁系统/仲裁查询"),
        ("yunda", "财务管理/账户钱包/交易明细及汇总查询", "快运预付款系统/交易明细及汇总查询"),
        ("best", "基础服务/录单/运单录入", "V5/运单录入"),
        ("best", "基础服务/日常跟踪/快件跟踪查询", "V5/运单跟踪"),
    )
}

# Manual review hints only. Never turn menu text into executable permissions.
PRIORITY = {
    "开单": r"开单|录单|运单录入|订单转运单|运单登记",
    "修改": r"运单修改|更改单|运单调整|运单基础资料修改|改单|编辑|提交修改",
    "打印": r"打印|补打|面单重打",
    "签收": r"签收|签单|派签",
    "回单": r"回单|回执",
}
READ = "只读候选"
CHECK = "副作用待核"
HUMAN = "保留人工"
FUNDS = re.compile(r"财务|付款|支付|收款|现金|费用|扣款|退款|代收|到付|调价|调账|充值|提现|结算|赔付|理赔|罚款|运费|派费|定价|赔偿|金额|返款|绑卡|扣费|返利|钱包|收钱")


def review_label(path: tuple[str, ...], label: str) -> dict:
    """One cautious review hint per observed control. This does not validate the operation."""
    context = "/".join(path)
    if FUNDS.search(context + "/" + label):
        category, reason = HUMAN, "涉及资金或财务页面，交人工处理"
    elif label in {"查询", "搜索", "检索", "测算", "批量测算", "试算"}:
        category, reason = READ, "核实查询或试算不会标已读、落库或计费"
    elif re.search(r"开单|下单|一键录单|订单转运单|确认价格|领取运单号|获取电子单号|上传并打印|上传服务器", label) or (
        re.search(r"录单|运单录入|开单|运单登记", context)
        and re.search(r"上传|保存|提交|确认|揽收|导入|打印", label)
    ):
        category, reason = HUMAN, "可能生成正式运单、领号或触发费用"
    elif re.search(r"提交修改|修改提交|取消发货|作废|取消订单|通知放货", label) or (
        label in {"保存", "删除"} and re.search(r"运单|录单|开单|订单", context)
    ):
        category, reason = HUMAN, "确认是否改变价格、货权或正式运单状态"
    elif re.search(r"打印|补打", label):
        category, reason = CHECK, "区分预览、出纸与平台计数，未知结果不重打"
    elif re.search(r"下载|导出", label):
        category, reason = CHECK, "核对数据范围、脱敏与导出任务"
    else:
        category, reason = CHECK, "需核实状态变化、当前账号权限和回读依据"
    return {"label": label, "review": category, "reason": reason}


def _capabilities(platform: str) -> dict[str, str]:
    limits = {
        "开单": "prepare_form_transfer 核对或预填已打开的原页草稿。勿自动打开融辉录入页，可能真实领号。核价和提交仍由人操作",
        "修改": "prepare_waybill_lookup 定位原单，百世仅填查询框。可修订未提交草稿。已出单可做隔离预览及原页值比对，不提交",
        "打印": "inspect_print_label 查已入库寄件面单可生成性，precheck_waybill_print 核对首打和补打。无出纸或回写权限",
        "签收": "query_tracking 查轨迹，query_delivery_photos 查图片数量。不能据此签收",
        "回单": "query_receipts 查寄件回单，precheck_receipt 核对完整结果。无上传或审核权限",
    }
    if platform == "ronghui":
        limits["打印"] = "授权门店可用 print_waybill_once 首打唯一同步主单客户联。核实原站计数、设备及来源，禁止重打"
        limits["签收"] = "大祥 S 站可用 inspect_delivery_proof 检查司机原始凭证，符合条件后 process_delivery_proof 上送正常交付"
        limits["回单"] = limits["回单"].replace("寄件回单", "寄件和派件回单").replace(
            "无上传或审核权限", "正常签收可随附原图，可独立核验并归档已完成回单，无独立审核权限")
    if platform == "best":
        limits["打印"] = "百世原站面单和打印预检未接通，需在平台核实"
        limits["签收"] = "query_tracking 仅查询轨迹。未接入凭证核验或签收提交"
        limits["回单"] = "可在原站回单管理中定位单号。百世回单服务端查询、预检、上传和审核均未接通"
    return limits


def _title(row: dict) -> str:
    return " / ".join(row["path"]) + (f" ({row['entry']})" if row["entry"] else "")


def _review_summary(row: dict) -> str:
    groups = []
    for category in (HUMAN, CHECK, READ):
        labels = [item["label"] for item in row["reviews"] if item["review"] == category]
        if labels:
            groups.append(f"**{category}** " + "、".join(labels))
    return "<br>".join(groups) or ("未见按钮" if row["complete"] else "待核")


def phase_rows(observed: list[dict], platform: str, scope: str, phase: str) -> list[dict]:
    """Find menu leads for manual review without inferring execution permissions."""
    pattern = PRIORITY[phase]
    matches = []
    for row in observed:
        if (row["platform"], row["scope"]) != (platform, scope):
            continue
        if re.search(r"财务|报表|监控|看板|统计|质量控制台", "/".join(row["path"])):
            continue
        # A receipt return order and a printed signature slip are not a new
        # shipment and a confirmed delivery respectively.
        if phase == "开单" and "回单" in row["path"][-1]:
            continue
        if phase == "修改" and not re.search(r"运单|改单|录单|开单|更改", row["path"][-1]):
            continue
        if phase == "签收" and re.search(r"打印|回单", row["path"][-1]):
            continue
        if re.search(pattern, row["path"][-1]):
            matches.append(row)
        else:
            relevant = [a for a in row["reviews"] if re.search(pattern, a["label"])
                        and not (phase == "签收" and "打印" in a["label"])]
            if relevant:
                if phase == "修改":
                    relevant.extend(a for a in row["reviews"] if a["label"] in {"保存", "删除"})
                matches.append({**row, "reviews": relevant})
    return matches


def priority_rows(observed: list[dict]) -> list[str]:
    """Match navigation hints to the transport scope. No name-based execution grant."""
    output = ["", "### 优先五流程的实际菜单、已见控件与 MCP 限制", "",
              "当前 [MCP 工具目录](../agent/agent/boyi_mcp/server.py)支持离线预检，本地还可检索菜单和生成人工交接资料。"
              "轨迹、签收及回单图片数量、回单列表、面单可生成性四项查询只在部署后的私网 HTTP 服务上按授权可用。"
              "**菜单清单不授予写权限**。融辉客户联首打、司机签收与派方回单须单独部署及授权。"
              "下表按末级菜单与控件文字筛选，每页只列与该环节相关的线索，不表示所有按钮都已加载。"
              "财务页、监控和统计报表请查下方完整表。", "",
              "**保留人工** 表示可能涉及资金、收费、货权或正式开单，须先交人工处理。"
              "**副作用待核** 包括导出、打印、提交及性质未明的操作。"
              "**只读候选** 仍须核实后台没有写入、标已读或计费。"
              "三类标注仅供人工复核，不能按名称开放执行。", "",
              "录入页的上传、保存或上传并打印可能同时生成正式运单，统一交人工。只打印已存在的有效运单。"]
    for platform, scope in sorted({(row["platform"], row["scope"]) for row in observed}):
        output.extend(["", f"#### {PLATFORMS[platform]} · {scope}", "",
                       "| 环节 | 实采菜单与子页 | 已见控件及初审 | MCP 可以做到哪一步 |", "|---|---|---|---|"])
        limits = _capabilities(platform)
        for phase in PRIORITY:
            matches = phase_rows(observed, platform, scope, phase)
            if not matches:
                output.append(f"| {phase} | 本次未见匹配入口 | 待核 | {limits[phase]} |")
            matches.sort(key=lambda row: (row["path"][-1] not in {"运单录入", "运单修改", "签收录入"},
                                           not row["reviews"]))
            for index, row in enumerate(matches):
                output.append(f"| {phase} | {_title(row)} | {_review_summary(row)} | "
                              f"{limits[phase] if index == 0 else '同一环节限制相同'} |")
    return output


def build_inventory(evidence: list[Path] | None = None) -> dict:
    rows = []
    for platform, path, operations, boundary, source in MAPPINGS:
        if not (ROOT / source).is_file():
            raise ValueError("清点依据已移动或缺失")
        rows.append(dict(platform=platform, path=path, actions=operations.split("、"),
                         boundary=boundary, source=source))
    routes, historical = registrations(), snapshot_pages()
    current = {(row["platform"], tuple(row["path"].split("/"))) for row in rows + routes}
    past = {(row["platform"], tuple(row["path"].split("/"))) for row in historical}
    actual = []
    # Never infer a permission from a similar-looking label or union the rights of accounts.
    scopes: dict[tuple, dict[tuple, set[str]]] = {}
    for file in evidence or []:
        stamp, pages = load_evidence(file)
        for row in pages:
            platform, scope, path = row["platform"], row["scope"], tuple(row["path"])
            entries = scopes.setdefault((platform, scope), {}).setdefault(path, set())
            entry = row.get("entry", "")
            if entry in entries or (entries and (not entry or "" in entries)):
                raise ValueError("同一账号的菜单路径重复，需核实同名入口")
            entries.add(entry)
            key = platform, path
            if key in current:
                match = "同路径有代码线索"
            elif key in past:
                match = "仅历史同路径"
            elif ALIASES.get(key) in current:
                match = "候选关联 · " + "/".join(ALIASES[key][1])
            else:
                match = "未映射路径"
            actions = list(dict.fromkeys(row["actions"]))
            actual.append(dict(platform=platform, scope=scope, path=list(path), entry=entry, match=match,
                               actions=actions, reviews=[review_label(path, label) for label in actions],
                               complete=row.get("complete", False),
                               captured_at=stamp.isoformat()))
    actual.sort(key=lambda item: (item["platform"], item["scope"], item["path"], item["entry"]))
    gaps = []
    for (platform, scope), paths in sorted(scopes.items()):
        missing = sorted(path for system, path in current | past if system == platform and path not in paths)
        records = [r for r in actual if (r["platform"], r["scope"]) == (platform, scope)]
        gaps.append(dict(platform=platform, scope=scope, observed=len(records),
                         pages_with_labels=sum(bool(r["actions"]) for r in records),
                         labels=sum(len(r["actions"]) for r in records),
                         buttons_unverified=sum(not r["complete"] for r in records),
                         unmatched=sum(r["match"] == "未映射路径" for r in records),
                         absent_hints=[list(path) for path in missing]))
    return {"mappings": rows, "registered": routes, "historical": historical,
            "observed": actual, "gaps": gaps, "platforms_without_evidence": [
                p for p in PLATFORMS if not any(r["platform"] == p for r in actual)]}


def markdown(report: dict) -> str:
    routes = report["registered"]
    counts = {table: sum(row["table"] == table for row in routes) for table in ("PROCESS", "LOOKUP")}
    out = [
        "---", "module: 三平台页面与操作清点", "type: 业务接口索引", "status: active", "updated: 2026-12-29", "---", "",
        "# 韵达、百世、融辉页面与操作清单", "",
        f"本表整理了 {len(report['mappings'])} 条业务映射、原页处理模块的 {counts['PROCESS']} 项处理动作和 "
        f"{counts['LOOKUP']} 项辅助查询。另列 {len(report['historical'])} 个融辉历史菜单入口。"
        "同一功能可以同时出现于这三组，不能相加为页面数。"
        "目前没有覆盖三个平台全账号及不同业务状态的完整菜单和按钮证据，覆盖率待计算。", "",
        "**权限边界**　资金变动、调价、承诺赔付、收费确认及最终开单均由人工操作。"
        "报价只读。改动可能触发重算运费、收到加收提示或收款金额不明时，暂停该票。"
        "能力清点结果不能用于授予 MCP 权限，菜单可见或有代码不代表允许执行或已经验收。", "",
        "## 优先运输流程", "",
        "本机可用 `list_platform_capabilities` 分阶段分页查看实采入口，以 `inspect_platform_action` 核实控件及接口限制。"
        "百世支持已打开的扫描明细与问题件单号定位，融辉、韵达的客服与异常只读查询需独立私网授权。"
        "跨平台查验和受控写入的边界详见[博益 MCP 接入](boyi_mcp.md)与[运输工作台](transport_automation.md)。", "",
        "| 环节 | 融辉 | 韵达 | 百世 | 必须核实 |", "|---|---|---|---|---|",
        "| 开单 | 已有网点录入页可预填，打开可能自动领号 | 独立录入页可预填 | V5 录入子页可预填 | "
        "逐站核实草稿与正式保存是否分离。禁止用领号或试开单探测。人工决定系统价格并正式开单 |",
        "| 人工开单后核对 | 事先登记后关联同日新单 | 事先登记后关联同日新单 | 由本人提供正式主单号 | "
        "收件人、电话、地址、货名、件数、重量、体积逐项核对，歧义转人工 |",
        "| 修改 | 基础资料修改页可查单 | 寄件运单管理可查单 | 单号预填后不触发编辑 | "
        "查清状态、字段及重算条件，不能把修改博益本地记录当作平台已改 |",
        "| 打印 | 客户联首打、司机申请的签收联首打及次数回读，限授权门店 | 主单日志无可靠回读 | 模板与出纸能力待核 | "
        "核实首打、补打、打印设备回执及平台记录。出纸结果不明时不重打 |",
        "| 扫描 | 授权实例可预览并提交本日发件扫描 | 查轨迹 | 查轨迹和扫描明细 | "
        "提交限已核来源，状态不明只查原回执。到货、派送登记仍待验 |",
        "| 客服与接单 | 可核实的普通催派首次响应、无收费待接单 | 无加收等费用提示的待接调拨件 | 问题件原页定位 | "
        "逐次核对原件及账号，不承诺赔付，不自动裁责，需另授工具权限 |",
        "| 签收 | 司机已交原始凭证的正常签收，限大祥 S 站 | 查状态和照片，提交待核 | 可查轨迹，提交待核 | "
        "核实实际交付、原图、主子单和回单号。无证据不签收 |",
        "| 回单 | 寄派查询、正常签收随附派方回单、已核司机原图私有归档 | 寄方查询、派方原页定位 | 原页定位，上传、审核待核 | "
        "分别核实登记、上传、审核、平台回读与本地审计，遇资金动作交人工 |", "",
        "## 按账号核对的菜单证据", "",
    ]
    unknown = report["platforms_without_evidence"]
    if unknown:
        out += ["尚未导入菜单证据的平台包括" + "、".join(PLATFORMS[p] for p in unknown) + "。"
                "缺少证据时，页面数和按钮数均未知。", ""]
    if report["observed"]:
        out += [f"本批实采 {len(report['observed'])} 个账号内菜单入口。"
                f"其中 {sum(row['pages_with_labels'] for row in report['gaps'])} 个入口取得了"
                f" {sum(row['labels'] for row in report['gaps'])} 个控件标签。不同账号的同名入口分别计算。", "",
                "同一平台同一账号代号下按完整路径对照。候选关联仅用于定位代码，不合并页面或推断权限。"
                "按钮完整性沿用采集方标记，未出现的按钮不能视为无权限。", "",
                "同页同名标签去重，跨页分别统计。未见标签的页面可能仍有动态按钮。", "",
                "| 平台和代号 | 已采入口 | 有标签入口 | 已见标签 | 按钮待核入口 | 未映射入口 | 无同路径的基线数（含历史） |",
                "|---|---:|---:|---:|---:|---:|---:|"]
        for row in report["gaps"]:
            missing = len(row["absent_hints"])
            out.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {row['observed']} | "
                       f"{row['pages_with_labels']} | {row['labels']} | {row['buttons_unverified']} | "
                       f"{row['unmatched']} | {missing} |")
        out += priority_rows(report["observed"])
        out += ["", "### 全部实采入口", "",
                "下表所有标签按入口分组。可见控件不代表 MCP 获准执行。"
                "未取得标签时保留待核。逐个控件的初审原因见同一份证据生成的 JSON 中的 reviews。", "",
                "| 平台和代号 | 采集时间 | 入口 | 已见控件及初审 | 完整性 | 基线对照 |", "|---|---|---|---|---|---|"]
        for row in report["observed"]:
            title = _title(row)
            actions = _review_summary(row)
            status = "采集方已核" if row["complete"] else "待核"
            out.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {row['captured_at']} | "
                       f"{title} | {actions} | {status} | {row['match']} |")
        out.append("")
    out += ["## 现行代码与原页线索", "",
            "以下路径用于归类。有些适配器只能定位到功能或子系统，实际菜单层级仍需按账号核对。"
            "同一入口按状态和依据分行。", ""]
    for platform, name in PLATFORMS.items():
        out += ["### " + name, "", "| 入口 | 功能 | 现状及限制 | 依据 |", "|---|---|---|---|"]
        for row in report["mappings"]:
            if row["platform"] == platform:
                source = row["source"]
                out.append(f"| {row['path']} | {'、'.join(row['actions'])} | {row['boundary']} | "
                           f"[{Path(source).name}](../{source}) |")
        out.append("")
    out += ["## 已注册的原页处理和辅助查询", "",
            f"逐项取自 [原页处理分派表](../{ROUTES}) 的注册键。"
            "具体表单和按钮条件见[操作清点](original_page_processing_inventory.md)"
            "和[原页规则](../shared/original_page_actions.py)。处理动作须核实原站权限、当前状态及实际写后证据。"
            "融辉点选未查看的问题件可能写入已查看标记，不能当作无副作用的详情读取。", "",
            "| 平台 | 所属页 | 动作 | 注册键 | 性质与限制 |", "|---|---|---|---|---|"]
    for row in routes:
        kind, op = row["kind"], row["operation"]
        limit = "辅助查询" if row["table"] == "LOOKUP" else "处理"
        if op in {"claim", "appeal", "redeclare"} or (kind == "appeal" and op == "create"):
            limit = "涉及赔付或金额，交人工"
        elif op == "accept":
            limit = "收费或可能加收时交人工"
        out.append(f"| {PLATFORMS[row['platform']]} | {row['path']} | {row['label']} | "
                   f"`{kind}.{op}` | {limit} |")
    out += ["", "## 融辉历史菜单", "",
            "[2026 年 3 月 25 日快照](../agent/tms_docs/tms_index.md)按原索引保留分组下的叶子入口。"
            "云呼系统与客服记录查询当时共用页面。按钮列只摘取快照的短标签，可能混有字段或状态，"
            "不能直接推断读写性质。空白线索仍须查看原页。", "",
            "| 菜单路径 | 当时的控件线索 | 快照依据 |", "|---|---|---|"]
    for row in report["historical"]:
        labels = "、".join(row["hints"]) or "待核"
        out.append(f"| {row['path']} | {labels} | [{row['path'].split('/')[0]}](../{row['source']}) |")
    out += ["", "## 复查与补齐", "",
            "在仓库根运行[离线清点脚本](../agent/scripts/tms_page_inventory.py)。同路径不同角色分别取证。"
            "对登录失败、不可见、菜单未加载、按钮权限未知等情况单独记录原因，不填空页面冒充采集成功。"
            "先查菜单、模板和按钮条件，再核实各状态下的操作、禁用原因、必填项、读写副作用和回读依据。"
            "禁止试点会写入的控件。仅在已有授权和真实业务条件下另做写入验收。", "",
            "```bash", "python3.10 agent/scripts/tms_page_inventory.py",
            "python3.10 agent/scripts/tms_page_inventory.py --evidence .task_tmp/pages.json --format json",
            "python3.10 agent/scripts/tms_page_inventory.py --evidence .task_tmp/pages.json --local-report", "```", "",
            "`--evidence` 可重复，输入 UTF-8 脱敏 JSON，默认输出 Markdown。同一账号有多个同名同路径入口时，分别用 entry 字段指定 e1、e2 等合成编号。"
            "`scope` 用合成代号，`complete` 仅表示本页按钮是否全部核实，默认 false。"
            "仅有菜单时传空按钮列表并保留 false。勿传网址、账号、客户资料、票号、原始响应或凭据。"
            "实采文件仅存本机任务目录。--local-report 将本地报告写入 outputs/boyi_mcp/三平台页面与操作清单.md。以下为虚构示例。", "",
            "```json", '{"captured_at":"2026-12-24T09:00:00+08:00","pages":[',
            '  {"platform":"best","scope":"scope1","path":["示例分组","示例页"],"actions":["查询"],"complete":false}',
            "]}", "```", ""]
    return "\n".join(out)


def save_local_report(report: dict) -> None:
    """Replace only the task report, after validation and rendering succeed."""
    if not report["observed"]:
        raise ValueError("本地报告需要导入实际菜单")
    destination = ROOT / "outputs/boyi_mcp/三平台页面与操作清单.md"
    scratch = ROOT / ".task_tmp/boyi_mcp"
    if destination.resolve() != destination or scratch.resolve() != scratch:
        raise ValueError("输出目录不应重定向至其他位置")
    # In the checked-in inventory, links are relative to docs/. The local copy is two levels down.
    body = re.sub(r"\]\(([^()]+)\)", lambda m: "](../../" + (
        m[1].removeprefix("../") if m[1].startswith("../") else "docs/" + m[1]) + ")", markdown(report))
    destination.parent.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=scratch, mode="w", encoding="utf-8", delete=False) as temporary:
        tmp = Path(temporary.name)
        try:
            temporary.write(body)
            temporary.close()
            tmp.replace(destination)
        finally:
            tmp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="离线生成三平台菜单、操作及核实缺口清单")
    parser.add_argument("--evidence", type=Path, action="append", default=[])
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--local-report", action="store_true", help="更新本地 Markdown 报告，需导入脱敏证据")
    args = parser.parse_args()
    if args.local_report and (not args.evidence or args.format != "markdown"):
        parser.error("本地报告需要 --evidence，格式为 markdown")
    try:
        report = build_inventory(args.evidence)
        if args.local_report:
            save_local_report(report)
            return
    except (OSError, ValueError, SyntaxError, TypeError, RecursionError):
        parser.error("清点失败。请检查基线映射、脱敏证据格式和路径唯一性。")
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(markdown(report), end="")


if __name__ == "__main__":
    main()
