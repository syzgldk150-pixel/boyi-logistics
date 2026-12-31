"""Generate local, aggregate-only acceptance evidence. Does not open TMS pages or grant access."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime, timedelta
from html import escape
import json
import os
from pathlib import Path
import re

from agent.tms_runtime.best_site_views import COUNT_VIEWS, DELAY
from agent.tms_runtime.platform_reports import _adapter
from shared.finance.platform_bills import PLATFORM_BILL_ACCOUNTS
from shared.platform_reports import (
    ACCOUNTS, BEST_BOARD_DAYS, BEST_ROUTE_NAME, DESTINATION, LABELS, PAGE_SIZE, PROBLEM_REPORTS, SCOPE_NOTES, SNAPSHOT_SIZE,
    YUNDA_PROBLEM_PUBLISHED, YUNDA_PROBLEM_QUERY, ZONE, board_period,
)

ROOT = Path(__file__).resolve().parents[2] / "outputs" / "boyi_mcp" / "acceptance"
ACCOUNTS_BY_ID = {account: (p, title) for p, members in ACCOUNTS.items() for account, title in members}
HEADINGS = ("平台", "业务账号", "原站菜单", "报表或专项", "核对状态", "查询日期", "首屏时间（北京）", "原站总数",
            "首页行数", "可见列数", "第二页", "CSV 核对", "单号筛选")
_CHANNELS = {"快件跟踪", "快件跟踪新", "快件跟踪查询"}
_MONEY = {"结算明细查询", "预付款明细查询（新）", "余额查询"}
_OPERATIONS = frozenset((
    "发件扫描 到件扫描 收件扫描 派件扫描 收件-发件扫描 到件-派件扫描 留仓扫描 滞留件扫描 签收录入 运单录入 "
    "工单登记 无头件登记 问题件录入 电子面单充值 运单基础资料修改 结算明细录入 预付款扫码充值 云呼系统 "
    "新发起流程 差错申报 仲裁申报 一键录单 订单转运单 CRM转单 面单补打 签收单打印 惠填仓开单 调拨件发布 "
    "调拨件确认 银行卡管理 自动充值 提现充值 人工充值 费用申请 出站交接单制作 运单库存调整 网点付款二维码 "
    "满帮专线一口价下单 自提点签收 运单修改 退件发起 退件开单 退件签收 运单补打 京东电子面单充值管理 "
    "整车自带车录单 物料商城 举证材料上传 投诉录入 装车质量上报 费用确认登记(收钱方登记) 报价设置 "
    "承包区电子号段申请 虚拟号实名认证管理 网点信息修改 业务员地图绘制"
).split())
_PORTAL = {"首页", "我的应用", "个人中心", "新开网点须知"}


def _check(condition):
    if not condition:
        raise ValueError("验收证据的菜单、账号、时间或条数无效。")


def _account(row):
    account = row["account"]
    _check(account in ACCOUNTS_BY_ID and ACCOUNTS_BY_ID[account][0] == row["platform"])
    return account


def _stamp(row):
    value = datetime.fromisoformat(row["time"])
    _check(value.tzinfo is not None)
    return value.astimezone(ZONE)


def _latest(rows, *, listings=False):
    result = {}
    for row in rows:
        key = _account(row) if listings else (_account(row), row["name"])
        current = _stamp(row)
        if not listings and row.get("date"):
            _check(datetime.strptime(row["date"], "%Y-%m-%d").strftime("%Y-%m-%d") == row["date"])
        if key not in result or _stamp(result[key]) <= current:
            result[key] = row
    return result


_CONDITIONS = {
    "denied": ("原站未授权", "由对应平台管理员核对当前账号的菜单和查询权限，授权后复测同一账号。"),
    "not_found": ("原站页面 404", "核对原站目标页是否恢复，登录默认页与实际菜单要分别检查。"),
    "error": ("原站查询 500", "由平台核查原站查询服务，恢复后按同一机构的实际条件复查。"),
    "unbound": ("原站未绑定", "百世提示当前账号未绑定满帮。账户关系由本人在原站处理。"),
    "claim": ("有接单风险，已拦截", "打开处理页可能产生接单。查记录请使用独立的投诉查询。"),
    "view_failed": ("受控浏览器未加载", "受控环境内原页未加载到可核验的表格，尚未确认原站是否故障。"),
    "map_session": ("地图登录未核验", "需另验原站地图登录和可见范围，禁止转送客户地址。"),
    "map_layer": ("行政区划图层未核验", "百世本人地图登录和图层开关已核对。原页依赖外部地图，未加载第三方脚本或发送地址，未取得区划结果。"),
    "batch_import": ("需导入文件", "原页要求导入地址文件后解析。未上传地址或向地图服务转送资料。"),
    "input_batch": ("缺少原站地址批次", "原页按既有地址批次读结果。未上传地址，未发起新的批量匹配。"),
}
_PERSONAL = frozenset("用户权限 安全日志 满帮账号管理 用户审核 用户管理（网点） 角色管理（网点） 面单脱敏信息查询".split())


def _permission_overview(notes):
    denied = defaultdict(list)
    for platform, account, path, _, status, *_ in notes:
        if status == _CONDITIONS["denied"][0]:
            denied[platform, account].append(path.rsplit("/", 1)[-1])
    if not denied:
        return ""
    count = sum(map(len, denied.values()))
    groups = []
    for (platform, account), menus in denied.items():
        title = account if account.startswith(platform) else f"{platform} · {account}"
        groups.append(f"<li><strong>{escape(title)}（{len(menus)} 项）</strong>　"
                      f"{escape('、'.join(menus))}</li>")
    return (f'<section id="permissions"><h2>原站拒绝读取的 {count} 项菜单</h2><ul>' + "".join(groups)
            + '</ul><p>请对应平台管理员核对以上账号的查询权限。只需核对读取范围，无需开通提交或审批。'
            '权限变更后仍需用同一账号复测。<a href="#filters" id="show-denied">查看这些菜单的完整路径</a></p></section>')


def _unresolved(notes):
    by_status = defaultdict(list)
    for platform, account, path, _, status, *_ in notes:
        by_status[status].append((platform, account, path.rsplit("/", 1)[-1]))
    steps = [
        *_CONDITIONS.values(),
        ("人员与安全管理", "账号、角色、日志和个人信息需单独核定可读字段，未启用访问。"),
        ("待核实查询", "需核对真实输入条件、账号权限和原站结果，尚未计为接入。"),
    ]
    targets = []
    for label, explanation in steps:
        if label not in by_status:
            continue
        by_site = defaultdict(list)
        for platform, account, name in by_status[label]:
            by_site[platform, name].append(account)
        for (platform, name), sites in by_site.items():
            targets.append([platform, "、".join(sites), name, label, explanation])
    if not targets:
        return ""
    return ('<section class="pending"><h2>上线前还需核对</h2><p>以下项目未计入已接报表。'
            '同一菜单可涉及多个账号，详细范围见下方逐项明细。未请求原站改权或修改账号关系。</p>'
            + _table(("平台", "账号", "原站菜单", "当前状态", "复核方式"), targets) + "</section>")


def _outside(name):
    if name in _PERSONAL:
        return "", "人员与安全管理"
    if name in _CHANNELS:
        return "快件跟踪", "专项另验"
    if name in _MONEY:
        return "预付款账单", "专项另验"
    if name in _PORTAL:
        return "", "导航或个人页"
    if name in _OPERATIONS:
        return "", "操作页，未验写入"
    return "", "待核实查询"


def _number(v):
    return type(v) is int and v >= 0


def _result(spec, row, export, exact):
    if not row:
        return ["缺少实测"] + [""] * 8
    when = _stamp(row).strftime("%m-%d %H:%M:%S")
    period = row.get("date") or "无日期筛选"
    if row["platform"] == "best" and spec.name == BEST_ROUTE_NAME:
        _check(isinstance(row.get("destination"), str) and re.fullmatch(DESTINATION["pattern"], row["destination"])
               and row.get("date"))
        period += " · " + row["destination"]
    else:
        _check("destination" not in row)
    if row["platform"] == "best" and spec.name == "今日实时到货":
        period = _stamp(row).date().isoformat() + " 实时"
    if row.get("failed") or row.get("status") not in ("read", "no_data"):
        return ["查询失败", period, when] + [""] * 6
    if row["platform"] == "best" and spec.name in BEST_BOARD_DAYS:
        expected = board_period(spec.name, _stamp(row).date())
        _check(row.get("original_start") == expected["start"] and row.get("original_end") == expected["end"])
        period = f"原站 {expected['start']} 至 {expected['end']}"
    total, count, cols = row["total"], row["rows"], row["cols"]
    _check(_number(total) and _number(count) and _number(cols) and 0 <= count <= total and cols > 0
           and (row["status"] == "no_data") == (total == 0) and bool(count) == bool(total)
           and row["more"] is (total > count) and bool(spec.basis) == bool(row.get("date")))
    status = "有记录" if total else "无数据"
    single = row["platform"] == "best" and spec.name in COUNT_VIEWS
    if single:
        _check(total == count == cols == 1 and _number(row.get("source_count")))
        status = "仅核对计数"
    else:
        _check("source_count" not in row)
    second = "无需翻页" if not row["more"] else ("已核对" if row.get("next_verified") else "未通过")
    exported = "无记录可验" if not total else "未核对"
    if row.get("csv") and total:
        exported = "首页转换" if row["more"] else "单页转换"
    if (export and export.get("date") == row.get("date") and export.get("destination") == row.get("destination")
            and total and _stamp(export) >= _stamp(row)):
        if (export.get("stable") is True and export.get("exported") == total == export.get("total")
                and _number(export.get("pages")) and export["pages"] == (total + count - 1) // count):
            exported = "整表核对"
        else:
            exported = "整表未通过"
    waybill = "不适用"
    if spec.required_number:
        waybill = "带单号查询"
    elif spec.waybill:
        waybill = "缺少样本" if not total else "待核对"
        if exact:
            if exact.get("match") is True and _number(exact.get("samples")) and exact["samples"]:
                waybill = f"部分命中，{exact['skipped']} 行未核实" if exact.get("skipped") else "精确命中"
                if exact.get("date_to") and exact["date_to"] != exact["date"]:
                    waybill += f"（{exact['date']} 至 {exact['date_to']}）"
                elif exact.get("date") and exact["date"] != row.get("date"):
                    waybill += f"（{exact['date']}）"
            elif exact.get("samples") == 0:
                waybill = "无合规样本" if total else "缺少样本"
            else:
                waybill = "未通过"
    return [status, period, when, row["source_count"] if single else total, count, cols, second, exported, waybill]


def _tail_check(row, proof):
    """Test the observed last page separately from contiguous full exports."""
    if not proof or _stamp(proof) < _stamp(row) or proof.get("date") != row.get("date"):
        return ""
    if not proof.get("ok"):
        return "末页未通过"
    size, total = row["rows"], row["total"]
    _check(row.get("next_verified") is True and total > size > 0 and proof.get("ok") is True
           and all(proof.get(k) is True for k in ("consistent", "different", "unchanged", "prior_same"))
           and all(_number(proof.get(k)) for k in ("pages", "total", "rows", "cols", "tail_size"))
           and all(row[key] == proof[key] for key in ("rows", "total", "cols"))
           and proof["pages"] == (total + size - 1) // size and proof["tail_size"] == (total - 1) % size + 1)
    return f"已核对，末页第{proof['pages']}页共{proof['tail_size']}行"


def _paging_rechecks(evidence):
    """Page integrity is a later observation. State-sensitive lists can change for the same business date."""
    results = []
    if not evidence.get("paging_rechecks"):
        return ""
    earlier = _latest(evidence["reads"])
    seen = set()
    for row in evidence["paging_rechecks"]:
        account = _account(row)
        key = account, row["name"]
        platform, label = ACCOUNTS_BY_ID[account]
        _check(platform == "ronghui" and key in earlier and key not in seen)
        seen.add(key)
        old = earlier[key]
        when = _stamp(row)
        _check(when >= _stamp(old) and old["more"] is True and (row.get("date") or "") == (old.get("date") or ""))
        mode, total = row["mode"], row["total"]
        _check(_number(total) and _number(row["pages"]) and row["pages"] == (total + old["rows"] - 1) // old["rows"])
        if mode == "empty":
            _check(total == 0 and row["pages"] == 0)
            check = "本次无数据，未复验多页"
        elif mode == "batch":
            _check(row["pages"] > 1 and row["matched"] is True and total == row["batch_rows"] <= SNAPSHOT_SIZE)
            check = "分页与整批可见行一致"
        elif mode == "filtered":
            _check(row["pages"] > 1 and row["stable"] is True and row["matched"] is True
                   and _number(row["source_rows"]) and total <= row["source_rows"] == row["unique"])
            check = f"来源 {row['source_rows']} 条编号无重复，首尾页与来源一致"
        else:
            _check(mode == "ids" and row["pages"] > 1 and row["stable"] is True and row["unique"] == total
                   and _number(row["unique"]) and row["repeated"] == 0)
            check = "全部页编号无重复，首页复读一致"
        results.append((label, row["name"], row.get("date") or "无日期筛选",
                        _stamp(old).strftime("%m-%d %H:%M:%S"), old["total"], when.strftime("%m-%d %H:%M:%S"),
                        total if total else "无数据", check))
    return ('<section id="paging-rechecks"><h2>融辉多页报表复查</h2>'
            '<p>按初次读取的账号、报表和日期复查。待办及动态目录在两次查询之间可能发生变化。'
            '扫描记录先核对合并来源，再按扫描类型筛选。相同运单可以有多条记录，不按单号去重。'
            '本次复查与初次导出分开记录，均为北京时间。</p>'
            + f'<details><summary>查看 {len(results)} 组复查</summary>'
            + _table(("账号", "报表", "日期", "初查时间", "初查条数", "复查时间", "复查条数", "核对方式及结果"), results)
            + "</details></section>")


def _issue_exports(evidence):
    """Keep the original overlapping read and the subsequent day-by-day cross-check separate."""
    table = []
    for row in sorted(evidence.get("issue_exports", []), key=_stamp):
        platform, label = ACCOUNTS_BY_ID[_account(row)]
        first, last = (datetime.strptime(row[k], "%Y-%m-%d").date() for k in ("date", "date_to"))
        when = _stamp(row)
        total, daily, pages = row["total"], row["daily_rows"], row["pages"]
        _check(platform in {"ronghui", "yunda"} and row["name"] in PROBLEM_REPORTS[platform]
               and (last - first).days == 6 and last <= when.date()
               and all(_number(v) for v in (total, daily, pages))
               and PAGE_SIZE < total == daily and pages == (total + PAGE_SIZE - 1) // PAGE_SIZE)
        if row.get("overlap") is True:
            distinct = row["unique"]
            _check(platform == "ronghui" and _number(distinct) and 0 < distinct < daily
                   and row["distinct_daily"] == daily and row["matched"] is False and not row.get("exported"))
            outcome = f"未通过，原分页只有 {distinct} 个不同编号，重复 {total - distinct} 行"
        else:
            _check(all(row[k] is True for k in ("parsed", "matched", "stable", "fingerprint", "by_day"))
                   and row["days"] == 7 and _number(row["empty"]) and row["empty"] < 7
                   and _number(row["exported"]) and row["exported"] == total)
            if platform == "ronghui":
                _check(row.get("full_identifiers") is True and total <= SNAPSHOT_SIZE)
            outcome = "逐日逐行一致"
        table.append([LABELS[platform], label, row["name"], f"{first} 至 {last}", pages, total, daily,
                      outcome, when.strftime("%m-%d %H:%M:%S")])
    if not table:
        return ""
    return ('<section id="issue-exports"><h2>问题件整周导出与逐日复查</h2>'
            '<p>整周和七次单日查询使用同一账号、同一方向。逐行核对可见字段和每种记录的出现次数，'
            '同一运单可有多条记录。融辉先在原站核对每条记录的编号，再分页。保留旧分页失败记录。'
            '仅在内存转换 CSV，未保存原图、原文或业务文件。</p>'
            + _table(("平台", "账号", "报表", "日期", "页数", "整周行数", "逐日行数", "核对结果", "时间（北京）"), table)
            + "</section>")


def _range_exports(evidence):
    # Multi-day exports are a separate control, never proof for a different day's rows.
    records = []
    for item in evidence.get("ranges", []):
        account = _account(item)
        platform, label = ACCOUNTS_BY_ID[account]
        spec, = (s for s in _adapter(platform).REPORTS if s.name == item["name"])
        first, last = (datetime.strptime(item[k], "%Y-%m-%d").date() for k in ("date", "date_to"))
        total = item.get("total")
        _check(platform == "yunda" and spec.name == "签收扫描表"
               and 0 < (last - first).days < spec.max_days and last <= _stamp(item).date()
               and all(_number(item.get(k)) for k in ("pages", "total", "exported"))
               and 20 < total == item["exported"] and item["pages"] == (total + 19) // 20
               and item.get("fingerprint") is True and item.get("stable") is True)
        records.append([LABELS[platform], label, spec.name, f"{first} 至 {last}", total, item["pages"],
                        _stamp(item).strftime("%m-%d %H:%M:%S")])
    if not records:
        return ""
    return ("<h2>跨日完整导出复核</h2><p>逐页检查表头、记录条数、可见内容校验值和首页稳定性，"
            "只在内存核对 CSV。与单日结果有重叠，不重复计入主表。</p>"
            + _table(("平台", "账号", "报表", "日期", "行数", "页数", "检查时间（北京）"), records))


def _scope_notes(checked):
    items = {}
    for platform, _, menu, report, *_ in checked:
        if menu in SCOPE_NOTES:
            items[platform, report] = SCOPE_NOTES[menu]
    if not items:
        return ""
    rows = [[platform, name, note] for (platform, name), note in sorted(items.items())]
    return ('<section class="pending"><h2>区分登录账号和记录所属网点</h2>'
            '<p>按账号列出的查询记录可能重叠，不能将不同账号的条数直接相加。</p>'
            + _table(("平台", "报表", "原站范围"), rows) + "</section>")


def _station_rechecks(evidence):
    """Make the corrections to earlier unrestricted form defaults explicit."""
    pages = {
        ("ronghui", "登记问题件查询"): "仅本站登记，核对登记网点编码、名称及日期",
        ("ronghui", "回单查询"): "本站寄出或派送，按原记录去重",
        ("ronghui", "打印日志查询"): "本站创建",
        ("ronghui", "网点异常报备"): "按报备网点编码和名称核对",
        ("yunda", "签收扫描表"): "本站扫描，含正常和异常",
        ("yunda", "到付代收"): "按登录网点编码和名称核对",
    }
    current = {(_account(r), r["name"], r.get("date")): r for r in sorted(evidence["reads"], key=_stamp)}
    records = []
    for old in evidence["reads"]:
        if not old.get("superseded_scope"):
            continue
        account, name = _account(old), old["name"]
        platform, title = ACCOUNTS_BY_ID[account]
        _check((platform, name) in pages and old.get("superseded_scope") is True and _number(old["total"]))
        spec, = (s for s in _adapter(platform).REPORTS if s.name == name)
        latest = current[account, name, old.get("date")]
        _check(_stamp(latest) > _stamp(old) and bool(old.get("date")) == bool(spec.basis)
               and latest.get("station_checked") is True)
        status, day, when, total, *_ = _result(spec, latest, None, None)
        records.append([LABELS[platform], title, name, day, old["total"], pages[platform, name],
                        status, total, when])
    if not records:
        return ""
    head = ("平台", "账号", "报表", "日期", "旧筛选条数（弃用）", "复查条件", "结果", "本站条数", "复查时间（北京）")
    return ("<h2>网点范围纠正</h2><p>旧筛选包含其他网点，严禁用于本站统计。韵达原页默认只查异常签收，"
            "新查询按本站核对全部签收，正常与异常可分开查，不能相加到全部签收之上。</p>" + _table(head, records))


def _number_summary(checked):
    categories = ("精确命中", "部分命中", "带单号查询", "缺少样本", "无合规样本", "待核对", "未通过")
    by_site = defaultdict(Counter)
    for row in checked:
        status = row[-1]
        if status in ("", "不适用"):
            continue
        label, = (s for s in categories if status.startswith(s))
        by_site[tuple(row[:2])][label] += 1
    if not by_site:
        return ""
    totals = sum(by_site.values(), Counter())
    rows = [[*key, *(counts[s] for s in categories)] for key, counts in by_site.items()]
    rows.append(["合计", "", *(totals[s] for s in categories)])
    return ('<section id="number-checks"><h2>按运单号查询</h2>'
            f'<p>涉及 {sum(totals.values())} 个账号与报表组合。只统计已取得首屏结果的报表，每组只列一次。'
            '带单号查询表示原页要求先输入单号，不能与从列表选单再精确回查的结果混算。'
            '缺少样本表示尚无可回查的单号。具体时段的失败记录另列，不能算作无数据。</p>'
            + _table(("平台", "业务账号", *categories), rows) + "</section>")


def _sample_checks(evidence):
    """Retain failed attempts, but use the latest result for each exact account, report and interval."""
    if not evidence.get("sampling"):
        return [], ""
    listings = _latest(evidence["lists"], listings=True)
    latest, runs, pending = {}, [], {}
    for row in sorted(evidence["sampling"], key=_stamp):
        account = _account(row)
        platform, title = ACCOUNTS_BY_ID[account]
        name = row["name"]
        _check(account in listings and name in listings[account]["reports"])
        spec, = (s for s in _adapter(platform).REPORTS if s.name == name)
        start, end = (datetime.strptime(row[k], "%Y-%m-%d").date() for k in ("date", "date_to"))
        _check(spec.waybill and not spec.required_number and spec.basis and 0 <= (end - start).days < spec.max_days
               and end <= _stamp(row).date() and row["date"] == start.isoformat() and row["date_to"] == end.isoformat())
        key = account, name, start, end
        when = _stamp(row).strftime("%m-%d %H:%M:%S")
        period = str(start) if start == end else f"{start} 至 {end}"
        item = [LABELS[platform], title, name, period, when]
        result = None
        pending.pop(key, None)
        if row.get("failed"):
            reason = {"ineligible": "单号格式待核对", "mismatch": "回查未通过"}.get(row.get("reason"), "查询失败")
            if reason == "查询失败" and row.get("code") == "PLATFORM_REJECTED":
                reason = "原站拒绝本次查询"
            pending[key] = [*item, reason]
            runs.append([*item, "", "", "", "", reason])
        else:
            _check(row.get("status") in ("read", "no_data") and row.get("field") is True
                   and _number(row["samples"]) and row["samples"] <= row["rows"])
            _result(spec, row, None, None)
            found = row.get("found", "")
            reviewed = row.get("reviewed", 1 if row["samples"] else 0)
            exhaustive = "reviewed" in row
            skipped = row.get("skipped", 0)
            _check(_number(skipped) and (not skipped or exhaustive) and exhaustive == ("original_stable" in row))
            if exhaustive:
                _check(_number(reviewed) and _number(found) and 0 < reviewed == row["samples"] <= found
                       and row["more"] is False and found + skipped == row["total"] and row["original_stable"] is True)
            if row["samples"]:
                _check(_number(found) and all(type(row.get(k)) is bool
                                             for k in ("exact", "known_positive", "snapshot_matches")))
                match = (0 < found <= row["total"] and row["exact"] and row["known_positive"]
                         and (row["more"] or row["snapshot_matches"]))
                result = {**row, "match": match}
                status = ("逐单一致" if exhaustive else "精确命中") if match else "未通过"
                if not match:
                    pending[key] = [*item, "回查未通过"]
                if match and skipped:
                    status = f"合规单号一致，{skipped} 行未核实"
            else:
                _check(not {"found", "exact", "known_positive", "snapshot_matches"} & row.keys())
                status = "无合规样本" if row["total"] else "无数据"
            runs.append([*item, row["total"], row["samples"], reviewed, found, status])
        latest[key] = result
    proofs = [row for row in latest.values() if row is not None]
    head = ("平台", "业务账号", "报表", "选样期间", "发起时间（北京）", "原站总数", "首页合规单号", "回查单号数", "回查条数", "结果")
    counts = Counter(r[-1] for r in runs)
    complete = [r for r in proofs if r["match"] and "reviewed" in r and not r.get("skipped")]
    summary = (f"其中 {len(complete)} 组逐单一致，按报表分别核对 {sum(r['reviewed'] for r in complete)} 个单号，"
               f"回查共 {sum(r['found'] for r in complete)} 行。不同报表的单号可重复。" if complete else "")
    excluded = sum(r.get("skipped", 0) for r in proofs if r["match"])
    if excluded:
        summary += f"另有 {excluded} 行不符合平台单号规则，未发起回查。所在组按部分核实列示。"
    failed = counts["查询失败"] + counts["原站拒绝本次查询"]
    outstanding = ""
    if pending:
        outstanding = (f'<div id="number-gaps"><p class="warn">按相同账号、报表和日期取最后一次结果，'
                       f'仍有 {len(pending)} 组未核实。原站按时段拒绝查询的情况与菜单权限分开记录。</p>'
                       + _table((*head[:5], "待核对原因"), pending.values()) + "</div>")
    details = ("<h2>单号筛选补充核对</h2><p>先查同一账号、报表和期间，再按完整单号回查。"
               "精确命中核对一张单的单号和可见字段。逐单一致还要求所有单号逐一核对，回查合并后与原表逐行一致，"
               f"再读原表无变化。{summary}此项不计入单日条数或整表导出。"
               f"共 {len(runs)} 次记录，含 {failed} 次查询失败。保留每次记录，同条件以后一次为准。</p>{outstanding}"
               f"<details><summary>查看 {len(runs)} 次核对明细</summary>" + _table(head, runs) + "</details>")
    return proofs, details


def assemble(evidence, *, catalogs=None):
    """Group only exact platform, account and full menu matches. Later failures supersede prior successes."""
    listings = _latest(evidence["lists"], listings=True)
    readings, exports = (_latest(evidence[k]) for k in ("reads", "exports"))
    proofs, _ = _sample_checks(evidence)
    exact = _latest([*evidence["exact"], *proofs])
    tails = _latest(evidence.get("tails", []))
    flags = {}
    for item in evidence.get("conditions", []):
        key = _account(item), item["path"]
        _check(item["reason"] in _CONDITIONS and key not in flags)
        flags[key] = _CONDITIONS[item["reason"]][0]
    menus = evidence["menus"]
    _check(len(menus) == len(listings) == len(ACCOUNTS_BY_ID)
           and {_account(r) for r in menus} == set(listings) == set(ACCOUNTS_BY_ID))
    catalogs = catalogs or {p: _adapter(p).REPORTS for p in LABELS}
    result, notes, accounts = [], [], []
    for source in menus:
        account = _account(source)
        platform, label = ACCOUNTS_BY_ID[account]
        prefix = [LABELS[platform], label]
        live = listings[account]
        allowed = live["reports"]
        _check(type(live["count"]) is int and live["count"] == len(allowed) == len(set(allowed)))
        catalog = {spec.name: spec for spec in catalogs[platform]}
        by_path = defaultdict(list)
        paths = []
        for path in source["menus"]:
            _check(isinstance(path, list) and 1 <= len(path) <= 12 and all(
                isinstance(p, str) and re.fullmatch(r"[一-鿿A-Za-z0-9（(][一-鿿A-Za-z0-9（）()&、 _-]{0,78}", p)
                and not re.search(r"[0-9]{5}|cookie|token|session|secret|password", p, flags=re.I) for p in path))
            paths.append("/".join(path))
        for name in allowed:
            _check(name in catalog)
            path = catalog[name].menu
            occurrence = 1
            if paths.count(path) != 1:
                # The INMS and the settlement menu have the same label. Bind by the observed
                # subsystem, never give both entries credit for a single successful lookup.
                _check(platform == "yunda" and path == "客服系统/快件跟踪" and paths.count(path) == 2
                       and name == "快件跟踪")
                occurrence = source.get("tracking_index")
                _check(type(occurrence) is int and occurrence in (1, 2))
                if "relay_index" in source:
                    _check(type(source["relay_index"]) is int and source["relay_index"] == 3 - occurrence)
            by_path[(path, occurrence)].append(catalog[name])
        start = len(result)
        copies = Counter()
        for path in paths:
            copies[path] += 1
            title = path if paths.count(path) == 1 else f"{path}（同名入口 {copies[path]}）"
            entry = path, copies[path]
            if entry not in by_path:
                feature, status = _outside(path.rsplit("/", 1)[-1])
                if (platform == "yunda" and path == "客服系统/快件跟踪" and "快件跟踪" in allowed
                        and paths.count(path) == 2 and source.get("relay_index") == copies[path]):
                    status = "结算页跳转，未另计查询"
                if (account, path) in flags:
                    _check(paths.count(path) == 1)
                    status = flags.pop((account, path))
                notes.append(prefix + [title, feature, status] + [""] * 8)
            for spec in by_path.get(entry, ()):
                key = account, spec.name
                row = _result(spec, readings.get(key), exports.get(key), exact.get(key))
                if key in tails and row[6] == "已核对":
                    row[6] = _tail_check(readings[key], tails[key]) or row[6]
                result.append(prefix + [title, spec.name] + row)
        counts = Counter(row[4] for row in result[start:])
        accounts.append(prefix + [len(paths), len(by_path), len(allowed), counts["有记录"], counts["无数据"],
                                  counts["查询失败"] + counts["缺少实测"], counts["仅核对计数"], len(paths) - len(by_path)])
    _check(not flags and sum(row[2] - row[3] for row in accounts) == len(notes)
           and sum(row[4] for row in accounts) == len(result))
    return accounts, result, notes


def _command_checks(trial):
    """Show diagnostic reads separately. Neither a parsed command nor a preview grants production access."""
    if not trial:
        return ""
    client, bill, problems = (trial[k] for k in ("workstation", "bills", "issues"))
    _check(client["mode"] == "local_only" and client["reason"] == "PRIVATE_READS_NOT_CONFIGURED"
           and all(_number(client[k]) for k in ("tools", "drafts", "refused")) and client["tools"] > 0
           and client["drafts"] == client["refused"] == len(ACCOUNTS_BY_ID))
    _check(all(_number(bill[k]) for k in ("units", "totals", "no_data", "failed", "branches"))
           and bill["units"] == sum(map(len, PLATFORM_BILL_ACCOUNTS.values())) + bill["branches"]
           and bill["units"] == bill["totals"] + bill["no_data"] + bill["failed"]
           and bill["complete"] is (bill["failed"] == 0) and bill["date"] == str(_stamp(bill).date()))
    summary = [
        ("Codex 连接检查", "本机", f"仅 {client['tools']} 个本机工具，未配置私网读取", _stamp(client).strftime("%m-%d %H:%M:%S")),
        ("问题件草稿", "本机模拟", f"{client['drafts']} 个账号完成预览，{client['refused']} 次账号错配均被拒绝",
         _stamp(client).strftime("%m-%d %H:%M:%S")),
        ("查询今天的预付款账单", bill["date"],
         f"{bill['units']} 个范围，{bill['totals']} 个有汇总，{bill['no_data']} 个无数据，{bill['failed']} 个失败",
         _stamp(bill).strftime("%m-%d %H:%M:%S")),
    ]
    scopes = {}
    for row in problems:
        account = _account(row)
        platform, label = ACCOUNTS_BY_ID[account]
        when = _stamp(row)
        total = row["total"]
        key = account, row["name"]
        _check(key not in scopes and row["parsed"] is True and row["name"] in PROBLEM_REPORTS[platform]
               and row["date"] == str(when.date() - timedelta(days=1)) and _number(total)
               and _number(row["rows"]) and row["rows"] == min(total, PAGE_SIZE)
               and row["status"] == ("read" if total else "no_data"))
        scopes[key] = row
        direction = "收到" if row["name"] == PROBLEM_REPORTS[platform][0] else "登记"
        summary.append((f"{label if label.startswith(LABELS[platform]) else LABELS[platform] + label} · 昨天{direction}的问题件",
                        row["date"], row["name"] + (f" · 共 {total} 条" if total else " · 无数据"),
                        when.strftime("%m-%d %H:%M:%S")))
    _check({k[0] for k in scopes} == ACCOUNTS_BY_ID.keys() and len(scopes) in (
        len(ACCOUNTS_BY_ID), 2 * len(ACCOUNTS_BY_ID)))
    if len(scopes) == 2 * len(ACCOUNTS_BY_ID):
        _check(len({row["date"] for row in problems}) == 1)
    caption = ""
    if "yunda_views" in trial:
        views = trial["yunda_views"]
        _check(len(views) == 2 and [r["name"] for r in views] == [YUNDA_PROBLEM_QUERY, YUNDA_PROBLEM_PUBLISHED])
        account = _account(views[0])
        _check(views[0]["platform"] == "yunda" and all((account, n) in scopes for n in PROBLEM_REPORTS["yunda"]))
        received, sent = (scopes[account, name] for name in PROBLEM_REPORTS["yunda"])
        for row in views:
            _check(_account(row) == account and row["parsed"] is True and _number(row["total"])
                   and row["date"] == received["date"] == sent["date"] == str(_stamp(row).date() - timedelta(days=1))
                   and _number(row["rows"]) and row["rows"] == min(row["total"], PAGE_SIZE)
                   and row["status"] == ("read" if row["total"] else "no_data"))
        def count(row):
            return f"{row['total']} 条" if row["total"] else "无数据"
        caption = (f"<p>韵达 {received['date']} 按账号及直属网点查询，收到 {count(received)}，登记 {count(sent)}。"
                   f"原站综合查询 {count(views[0])}，单独的发布页 {count(views[1])}。"
                   "按方向查登记时使用“我发布的”。这些范围可能重叠，不能相加。</p>")
    return ('<section id="commands"><h2>用中文指令核对</h2>'
            '<p>Codex 连接与草稿在 Windows 本机验证。账单和问题件查询在服务器隔离环境使用真实账号，'
            '逐步核对中文解析、原站读取和后台答复。未通过生产入口调用。各账号和分部单列，不能合并计数。</p>'
            + caption + _table(("检查项", "范围或业务日期", "实测结果", "验证时间（北京）"), summary)
            + '</section>')


def _history_checks(items):
    """A same-account negative control never demonstrates a successful registration match."""
    if items is None:
        return ""
    scopes, table = {}, []
    for row in items:
        account = _account(row)
        platform, title = ACCOUNTS_BY_ID[account]
        pair = PROBLEM_REPORTS[platform]
        _check(row["name"] in pair)
        role = pair.index(row["name"])
        start, end = (datetime.strptime(row[k], "%Y-%m-%d").date() for k in ("date", "date_to"))
        when = _stamp(row)
        original, total = row["original"], row["total"]
        _check((account, role) not in scopes and 0 <= (end - start).days < 7 and end <= when.date()
               and row["date"] == str(start) and row["date_to"] == str(end)
               and row["recent"] is (start == when.date() - timedelta(days=6) and end == when.date())
               and all(row[k] is True for k in ("parsed", "matched", "csv", "source_stable"))
               and _number(original) and _number(total) and total <= original
               and row["status"] == ("read" if total else "no_data") and type(row["sample_role"]) is int
               and (row["sample_role"] == role if total else row["sample_role"] == 0 and role == 1 and not original))
        scopes[account, role] = row
        question = "是否收到过问题件" if role == 0 else "有没有登记过问题件"
        result = f"{total} 条，逐行一致" if total else "无数据，仅核对空结果，缺登记样本"
        table.append((LABELS[platform], title, question, f"{start} 至 {end}", original, result, when.strftime("%m-%d %H:%M:%S")))
    _check(set(scopes) == {(key, role) for key in ACCOUNTS_BY_ID for role in (0, 1)})
    for key in ACCOUNTS_BY_ID:
        received, sent = scopes[key, 0], scopes[key, 1]
        if not sent["total"]:
            _check(received["total"] > 0 and all(received[k] == sent[k] for k in ("date", "date_to")))
    return ('<section id="ticket-commands"><h2>按单号查问题件记录</h2>'
            '<p>各方向从本账号原表选取一票，核对中文问句、原站返回、表格转换和助手答复。原表条数覆盖所查时段，'
            '单票结果保留同票多条记录。登记原表为空时，用同账号、同时段收到的一票核对空结果。'
            '无数据不能说明其他时间或账号没有登记。本次未查看附件、上传图片或登记问题件。</p>'
            + _table(("平台", "账号", "问句", "查询时段", "原表条数", "单票结果", "核对时间（北京）"), table)
            + "</section>")


def _service_details(items):
    """A matching list row does not establish the number of attachments or replies on that record."""
    if items is None:
        return ""
    expected = {(key, role) for key, (platform, _) in ACCOUNTS_BY_ID.items()
                if platform in {"ronghui", "yunda"} for role in (0, 1)}
    seen, records = set(), []
    totals = Counter()
    for row in items:
        account, role = _account(row), row["role"]
        platform, title = ACCOUNTS_BY_ID[account]
        first, last = (datetime.strptime(row[k], "%Y-%m-%d").date() for k in ("date", "date_to"))
        when = _stamp(row)
        _check(type(role) is int and (account, role) in expected - seen
               and row["date"] == str(first) and row["date_to"] == str(last)
               and 0 <= (last - first).days < 7 and last <= when.date()
               and row["status"] == "verified" and all(row[k] is True for k in (
                   "authoritative", "site_check", "role_verified", "matched", "stable"))
               and all(_number(row[k]) for k in ("original", "returned", "checked", "positive", "amount"))
               and 0 < row["original"] == row["returned"] == row["checked"] <= 20
               and row["positive"] <= min(row["checked"], row["amount"])
               and bool(row["amount"]) == bool(row["positive"]))
        seen.add((account, role))
        if platform == "yunda":
            _check(row["exact_number"] is True)
            report = YUNDA_PROBLEM_PUBLISHED if role else PROBLEM_REPORTS[platform][0]
            result = f"回复 {row['amount']} 条"
        else:
            report = PROBLEM_REPORTS[platform][role]
            result = f"列出 {row['amount']} 张图片"
        totals[platform] += row["checked"]
        records.append((LABELS[platform], title, report, f"{first} 至 {last}", row["original"],
                        row["checked"], row["positive"], result, when.strftime("%m-%d %H:%M:%S")))
    _check(seen == expected and records)
    return ('<section id="problem-details"><h2>问题件详情逐条核对</h2>'
            f'<p>服务器隔离实测 {len(records)} 组。融辉核对 {totals["ronghui"]} 条记录的图片目录，'
            f'韵达核对 {totals["yunda"]} 条记录的回复数量。每组在同一账号、方向和时段内选一票，'
            '先比对原站报表与客服列表中的全部记录编号，再按每个编号读取两次详情，计数一致。'
            '韵达登记方向采用独立发布页。百世未核实详情。没有下载图片、标记已读或提交业务。</p>'
            '<p>“有图片或回复的记录”按问题件计数。目录条数不能证明附件内容或原图一致。</p>'
            + _table(("平台", "账号", "原站报表", "查询时段", "单票记录", "复核详情", "有图片或回复的记录",
                      "本组详情合计", "核对时间（北京）"), records) + "</section>")


def _branch_title(item):
    """A redacted branch index is local to one query and is never a persistent account ID."""
    _check(item["platform"] == "yunda")
    title = "当次分部 " + item["name"].split("-")[-1]
    if "batch_at" in item:
        batch = _stamp({"time": item["batch_at"]})
        _check(batch <= _stamp(item))
        title += f"（{batch:%m-%d %H:%M:%S} 批次）"
    return title


def _finance(items):
    records = {}
    for idx, item in enumerate(items):
        account = _account(item)
        _check(re.fullmatch("(?:summary|balance|detail)(?:-branch-[1-9][0-9]?)?", item["name"]))
        day = item["date"]
        if day:
            _check(datetime.strptime(day, "%Y-%m-%d").strftime("%Y-%m-%d") == day)
        key = (account, day, item["name"], idx if "-branch-" in item["name"] else None)
        if key not in records or _stamp(item) >= _stamp(records[key]):
            records[key] = item
    rows = []
    for (account, day, name, _), row in sorted(records.items(), key=lambda pair: _stamp(pair[1]), reverse=True):
        platform, title = ACCOUNTS_BY_ID[account]
        action, _, part = name.partition("-branch-")
        if part:
            title = _branch_title(row)
        kind = {"summary": "汇总", "detail": "明细首页", "balance": "余额"}[action]
        status = {"read": "有记录", "no_data": "无数据", "failed": "失败"}[row["status"]]
        number = row.get("total", "")
        _check((status == "失败" and number == "") or (_number(number) and (status == "无数据") == (number == 0)))
        rows.append([LABELS[platform], title, kind, day or "实时", status, number, _stamp(row).strftime("%m-%d %H:%M:%S")])
    return rows


def _bill_timing(items):
    """An earlier exact match is diagnostic only, never verified/exported as a partial ledger."""
    if not items:
        return ""
    records = []
    for item in sorted(items, key=_stamp, reverse=True):
        account = _account(item)
        name, day = item["name"], item["date"]
        _check(item["platform"] == "yunda" and re.fullmatch(r"detail(?:-branch-[1-9][0-9]?)?", name)
               and datetime.strptime(day, "%Y-%m-%d").strftime("%Y-%m-%d") == day)
        scope = _branch_title(item) if "-branch-" in name else ACCOUNTS_BY_ID[account][1]
        _check(all(item.get(key) is True for key in ("daily_same_summary", "summary_stable", "first_stable",
                                                       "dates", "daily_valid", "daily_identity")))
        _check(all(_number(item.get(k)) for k in ("groups", "rows", "mismatch", "matched"))
               and 0 < item["matched"] < item["rows"] and 0 < item["mismatch"] <= item["groups"])
        records.append([scope, day, item["groups"], item["mismatch"], item["rows"], item["matched"],
                        _stamp(item).strftime("%m-%d %H:%M:%S")])
    head = ("范围", "交易日", "汇总分类", "净额不同的分类", "完整流水笔数", "较早吻合笔数", "核对时间（北京）")
    return ("<h2>韵达账单差异记录</h2><p>以下是历史核对，最新结果见上表。"
            "按天和按项目的汇总一致，复查首页和汇总均无变化，但完整流水与汇总不符。"
            "按交易时间排序，同一时刻的流水整组核对。较早吻合笔数只说明差异位置，"
            "不能据此判断原因。未截取部分流水，未生成文件。</p>" + _table(head, records))


def _bill_difference(row):
    """Accept only structured evidence from the full check, never raw source errors."""
    if not {"earlier", "complete_size", "reason"}.intersection(row):
        return ""
    _check(row["status"] == "failed" and not row.get("verified"))
    if "reason" in row:
        notes = {"summary_changed": "核对期间原站汇总已变化", "first_changed": "翻页期间首页流水已变化",
                 "mismatch": "汇总分类与明细净额不符", "summary_unverified": "未通过原站汇总核对，未读取流水",
                 "blank_sides": "原校验拒绝韵达分类收支同时留空，未读取流水"}
        _check(isinstance(row["reason"], str) and row["reason"] in notes
               and "earlier" not in row and "complete_size" not in row
               and (row["reason"] != "blank_sides" or row["platform"] == "yunda"))
        return notes[row["reason"]]
    earlier, size = row.get("earlier"), row.get("complete_size")
    _check(row["platform"] == "yunda" and _number(earlier) and _number(size) and 0 < earlier < size)
    return (f"汇总仅与按交易时间排列的前 {earlier} 笔一致，完整流水为 {size} 笔。"
            "未截取流水或生成文件")


def _bill_checks(items):
    """Keep the latest result per period, while retaining failed full checks in that same scope."""
    latest, failures, notes = {}, defaultdict(list), {}
    for idx, row in enumerate(items):
        account, name, day = _account(row), row["name"], row["date"]
        _check(re.fullmatch("detail(?:-branch-[1-9][0-9]?)?", name) and
               datetime.strptime(day, "%Y-%m-%d").strftime("%Y-%m-%d") == day)
        through = row.get("date_to", day)
        _check(datetime.strptime(through, "%Y-%m-%d").strftime("%Y-%m-%d") == through
               and 0 <= (datetime.fromisoformat(through) - datetime.fromisoformat(day)).days < 31)
        key = account, name, day, through, idx if "-branch-" in name else None
        difference = _bill_difference(row)
        if "offset_groups" in row:
            _check(row["status"] == "verified" and ACCOUNTS_BY_ID[account][0] == "yunda" and _number(row["offset_groups"])
                   and _number(row.get("groups")) and _number(row.get("total"))
                   and row["offset_groups"] <= min(row["groups"], row["total"] // 2))
        if row["status"] == "failed":
            failures[key].append(_stamp(row))
        if key not in latest or _stamp(row) >= _stamp(latest[key]):
            latest[key] = row
            notes[key] = difference
    if not latest:
        return ""
    checks = []
    for key, row in sorted(latest.items(), key=lambda pair: _stamp(pair[1]), reverse=True):
        account, name, day, through, _ = key
        platform, title = ACCOUNTS_BY_ID[account]
        if "-branch-" in name:
            title = _branch_title(row)
            _check("prior_total" not in row)
        prior = ""
        if "prior_total" in row:
            n, distinct = row["prior_total"], row["prior_unique"]
            _check(_number(n) and _number(distinct) and n > distinct
                   and _stamp({"time": row["prior_at"]}) < _stamp(row))
            prior = f"原分页 {n} 条中仅 {distinct} 个不同流水号"
        result, count, pages, note = "核对失败", "", "", notes[key]
        if row["status"] != "failed":
            count, pages = row["total"], row["pages"]
            _check(_number(count) and _number(pages) and pages == max(1, (count + 19) // 20)
                   and row.get("verified") is True)
            zero = row["summary_only_zero"]
            _check(_number(zero) and (platform == "ronghui" or zero == 0))
            if count:
                _check(row["status"] == "verified" and _number(row["verified_rows"])
                       and row["verified_rows"] == count and _number(row["groups"]) and row["groups"] > 0
                       and zero <= row["groups"] and type(row["gross_differs"]) is bool)
                result = "分类和净额一致"
                if row["gross_differs"]:
                    note = "逐笔与分类收支口径不同"
            else:
                _check(row["status"] == "no_data" and not row.get("verified_rows"))
                result = "无数据"
            if zero:
                note = f"{zero} 个零金额分类无明细"
        if row.get("offset_groups"):
            note = "，".join(filter(None, (note, f"{row['offset_groups']} 个分类有实际收支，相抵后净额为 0")))
        if "changed_since_overview" in row:
            _check(type(row["changed_since_overview"]) is bool and row["status"] == "verified")
            if row["changed_since_overview"]:
                note = "，".join(filter(None, (note, "核对时原站汇总已较首次查询更新")))
        period = day if through == day else f"{day} 至 {through}"
        failed = failures.get(key)
        attempts = f"{len(failed)} 次，最近 {max(failed):%m-%d %H:%M:%S}" if failed else ""
        checks.append([LABELS[platform], title, period, result, count, pages, note, prior,
                       _stamp(row).strftime("%m-%d %H:%M:%S"), attempts])
    head = ("平台", "范围", "日期", "全量核对", "明细条数", "页数", "核对说明", "修复前对照",
            "核对时间（北京）", "核对失败记录（北京）")
    return ("<h2>预付款明细逐页核对</h2><p>每个范围独立检查日期、流水重复、前后余额和明细分类净额。"
            "多页查询结束后复查首页，最后再查原站汇总。账号按期间取最新结果并保留失败次数，分部逐次列出。"
            "分部序号仅用于当次核对，原站可能调整顺序，不能用序号关联不同批次。无数据只表示本次条件下明细为空。"
            "韵达按费用项目抵扣后汇总，收支分项可以与逐笔统计不同。一级与分部不能相加。核对期间可能重叠，请勿累加。"
            "此处未保存真实业务 CSV。</p>" + _table(head, checks))


def _command_bills(items):
    """Show individual requests including a mismatch even after a later check passes."""
    rows = []
    for record in sorted((r for r in items if "command" in r), key=_stamp, reverse=True):
        account = _account(record)
        platform, label = ACCOUNTS_BY_ID[account]
        _check(record["command"] is True and record["name"] == "detail" and record.get("file_created") is False
               and account in dict(PLATFORM_BILL_ACCOUNTS[platform]) and "date_to" not in record)
        _bill_checks([record])
        stamp = _stamp(record)
        _check(record["date"] <= str(stamp.date()))
        result = {"failed": "核对未通过", "no_data": "无数据", "verified": "分类和净额一致"}[record["status"]]
        if record["status"] == "failed":
            _check("total" not in record and "verified_rows" not in record and not record.get("verified"))
        rows.append([LABELS[platform], label, record["date"], result, record.get("total", ""),
                     record.get("pages", ""), stamp.strftime("%m-%d %H:%M:%S"), _bill_difference(record)])
    if not rows:
        return ""
    return ('<section class="pending" id="bill-commands"><h2>按账号核对预付款指令</h2>'
            '<p>以下为独立的原站查询。通过时已核对完整流水和两次汇总。失败记录保留当时的原因，'
            '同一账号同一天的最新结果见逐页核对。未导出文件或记账。</p>'
            + _table(("平台", "范围", "业务日期", "当次结果", "明细条数", "页数", "时间（北京）", "差异说明"), rows)
            + "</section>")


def _table(head, records, *, filters=False):
    cells = "".join(f"<th>{escape(k)}</th>" for k in head)
    lines = []
    for row in records:
        _check(len(row) == len(head))
        text = "".join(f"<td>{escape(str(value))}</td>" for value in row)
        lines.append(f"<tr>{text}</tr>")
    ident = ' id="matrix"' if filters else ""
    label = escape("、".join(head[:3])) + "等字段，表格可滚动"
    return (f'<div class="scroll" tabindex="0" role="region" aria-label="{label}">'
            f'<table{ident}><thead><tr>{cells}</tr></thead>'
            f'<tbody>{"".join(lines)}</tbody></table></div>')


_ACCOUNTS = ("平台", "账号", "菜单", "已接菜单", "报表", "有记录", "无数据", "失败或缺测", "仅核对计数", "另列菜单")
_FINANCE = ("平台", "范围", "账单", "日期", "核对状态", "原站条数", "核对时间（北京）")

_STYLE = """
*{box-sizing:border-box}body{margin:0;background:#f4f6f8;color:#202f42;font:15px/1.65 system-ui,'Microsoft YaHei',sans-serif}
main{margin:auto;max-width:1480px;padding:30px 4vw 60px}small,footer{color:#4a6075;letter-spacing:.03em}
h1{font-size:clamp(24px,3.8vw,36px);margin:8px 0 0}h2{font-size:20px;margin:28px 0 8px}
p{max-width:80em;margin:5px 0 12px}.scroll{overflow:auto;max-height:65vh;border:1px solid #d7dfe7;border-radius:8px;
background:white;margin:8px 0 12px}table{border-collapse:separate;border-spacing:0;width:100%;text-align:left}
td,th{padding:9px 12px;border-bottom:1px solid #e6ebef;white-space:nowrap;font-variant-numeric:tabular-nums}
summary{cursor:pointer;font-weight:600;color:#00555a;padding:10px 0}
#permissions{background:white;border:1px solid #d7dfe7;border-radius:8px;padding:14px 18px;margin:18px 0}
#permissions h2{font-size:18px;margin:0}#permissions ul{margin:8px 0;padding-left:1.3em}#permissions p{margin:0}
#permissions a{color:#00555a;text-underline-offset:3px}a:focus-visible,.scroll:focus-visible{outline:3px solid #12618d}
th{background:#213953;color:white;position:sticky;top:0;font-size:13px}td{font-size:14px}
tr:hover td{background:#e7f5f4}tr:last-child td{border-bottom:0}strong{color:#006359}
nav{display:flex;gap:8px;flex-wrap:wrap;margin:12px 0}
nav a{color:#00555a;border:1px solid #b7cecd;background:#fff;border-radius:6px;padding:6px 12px;text-underline-offset:3px}
nav a:hover,nav a:focus-visible{background:#e3f3ef}#commands td:nth-child(3){white-space:normal;min-width:16em}
.metrics,form{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0}
.metrics>div{background:#fff;border:1px solid #d9e2e8;border-radius:8px;padding:12px 18px;flex:1;min-width:145px}
b{display:block;font-size:26px;font-weight:640;color:#064f55}
label{display:flex;flex-direction:column;gap:4px;font-size:13px;max-width:100%;min-width:0}label:first-child{flex-grow:1}
select,input,button{color:inherit;background:white;border:1px solid #a8b6c6;padding:8px 12px;border-radius:6px;
font:inherit;font-size:15px;max-width:100%;min-height:41px}button{align-self:end;cursor:pointer}
.warn{color:#79400e;background:#fff4dc;border-radius:6px;padding:9px 14px;margin-top:15px}
.pending td:last-child{min-width:18em;max-width:40em;white-space:normal}
.pending td:nth-child(2){white-space:normal;min-width:6em}
#matrix tr.issue td:nth-child(5){color:#9b320f;font-weight:650}footer{margin-top:22px}
@media(max-width:767px){nav a,select,input,button,summary,#permissions a{min-height:44px}
nav a,#permissions a{display:inline-flex;align-items:center}main{padding-top:16px}}
@media(max-width:600px){label,select,input,button{width:100%}select,input{min-width:0}}
@media print{.scroll{max-height:none;overflow:visible}nav,form{display:none}td,th{white-space:normal;font-size:9px;padding:3px}}
"""
_SCRIPT = """
const rows = Array.from(document.querySelectorAll('#matrix tbody tr'));
const filters = document.querySelector('form');
const choices = Array.from(filters.querySelectorAll('select'));
const text = document.getElementById('search');
for (const el of choices) {
  const values = new Set(rows.map(r => r.cells[el.dataset.i].textContent).filter(Boolean));
  for (const value of values) el.add(new Option(value, value));
}
const indexed = rows.map(r => {
  if (/失败|未授权|未绑定|未核验|未加载|缺少|待核实|需指定|风险|404|500/.test(r.cells[4].textContent)) r.className = 'issue';
  return [r, r.textContent.toLowerCase()];
});
function refresh() {
  const key = text.value.trim().toLowerCase();
  let visible = 0;
  for(const [r, words] of indexed) {
    r.hidden = !words.includes(key) || choices.some(el => el.value && r.cells[el.dataset.i].textContent !== el.value);
    if (!r.hidden) visible++;
  }
  document.querySelector('output').textContent = '显示 ' + visible + ' 条，共 ' + rows.length + ' 条';
}
document.getElementById('show-denied')?.addEventListener('click', () => {
  filters.reset();
  filters.querySelector('select[data-i="4"]').value = '原站未授权';
  refresh();
});
filters.onsubmit = e => e.preventDefault();
filters.oninput = refresh;
filters.onreset = () => setTimeout(refresh, 0);
refresh();
"""


def _date_comparison(evidence):
    """Retain separate daily outcomes without letting a different day's success erase failures."""
    by_day = defaultdict(dict)
    for item in evidence["reads"]:
        account, name, day = _account(item), item["name"], item.get("date")
        if not day:
            continue
        group = by_day[(account, name)]
        key = (day, item.get("destination", ""))
        if key not in group or _stamp(item) >= _stamp(group[key]):
            group[key] = item
    records = []
    for (account, name), items in sorted(by_day.items()):
        if len(items) < 2:
            continue
        platform, title = ACCOUNTS_BY_ID[account]
        spec = next((s for s in _adapter(platform).REPORTS if s.name == name), None)
        _check(spec and spec.basis and not spec.required_number)
        for _, item in sorted(items.items()):
            status, period, when, total, *_ = _result(spec, item, None, None)
            records.append([LABELS[platform], title, name, period, status, total, when])
    if not records:
        return ""
    head = ("平台", "账号", "报表", "查询日期", "结果", "原站总数", "核对时间（北京）")
    return ("<h2>跨日复测</h2><p>同一账号、报表、日期和目的地取最后一次结果。下方逐项明细按报表只计最近一次，"
            "其他日期的成功不代表失败日期已恢复。</p>" + _table(head, records))


def _rechecks(evidence):
    """Keep one outcome per account, report and requested day, plus the history of failed attempts."""
    groups = defaultdict(list)
    for row in evidence["reads"]:
        groups[(_account(row), row["name"], row.get("date") or "", row.get("destination", ""))].append(row)
    failures = {"AUTH_REQUIRED": "未通过登录核对", "REPORT_TIMEOUT": "页面超时",
                "CHECK_LOADER_FAILED": "验收模块加载失败",
                "PLATFORM_UNREACHABLE": "原站请求失败", "PLATFORM_REJECTED": "原站拒绝",
                "PLATFORM_DATA_INVALID": "数据核对失败", "PLATFORM_PAGE_CHANGED": "页面核对失败"}
    records = []
    for (account, name, day, _destination), values in sorted(groups.items()):
        failed = [v for v in values if v.get("failed") or v.get("status") not in ("read", "no_data")]
        if not failed:
            continue
        platform, title = ACCOUNTS_BY_ID[account]
        spec = next((s for s in _adapter(platform).REPORTS if s.name == name), None)
        _check(spec is not None)
        latest = sorted(values, key=_stamp)[-1]
        last_failure = sorted(failed, key=_stamp)[-1]
        status, period, when, *_ = _result(spec, latest, None, None)
        if not day and platform == "best" and name in BEST_BOARD_DAYS:
            period = "原站默认期间"
        reason = failures.get(last_failure.get("reason"), "查询失败")
        records.append([LABELS[platform], title, name, period, len(failed), reason,
                        _stamp(last_failure).strftime("%m-%d %H:%M:%S"), status, when])
    if not records:
        return ""
    head = ("平台", "账号", "报表", "查询范围", "失败次数", "最近失败原因", "最近失败时间", "最近结果", "最近查询时间")
    return ("<h2>查询异常和复查结果</h2><p>按报表、账号、请求日期和目的地分别核对，时间为北京时间。"
            "原站默认期间取决于打开页面的日期。记录包含修正查询条件前的失败，不能用来计算原站故障率。</p>"
            + _table(head, records))


def _tracking_checks(evidence):
    """Use a non-identifying sample position only within a fixed, scoped source run."""
    groups = {}
    for row in evidence["reads"]:
        if not row.get("source_start") or row.get("failed"):
            continue
        account, name = _account(row), row["name"]
        platform, label = ACCOUNTS_BY_ID[account]
        registration = platform == "best" and name == DELAY.name
        _check(row.get("required") is True and (registration or name in _CHANNELS))
        start, end = (datetime.strptime(row[k], "%Y-%m-%d").date() for k in ("source_start", "source_end"))
        index = row.get("sample_index", 0)
        _check(_number(index) and index < 100 and 0 <= (end - start).days < 7)
        if registration:
            _check(row.get("status") in ("read", "no_data") and row.get("cols") == 6)
            _result(DELAY, row, None, None)
        else:
            _check(row.get("status") == "read" and _number(row["total"]) and _number(row["rows"])
                   and 0 < row["rows"] <= row["total"])
        for field in ("sites", "mentions", "states"):
            _check(_number(row.get(field, 0)) and row.get(field, 0) <= row["rows"])
        key = (account, name, start, end, index)
        if key not in groups or _stamp(row) >= _stamp(groups[key]):
            groups[key] = row
    if not groups:
        return ""
    records = []
    for (account, name, start, end, index), row in sorted(groups.items()):
        platform, label = ACCOUNTS_BY_ID[account]
        period = start.isoformat() if start == end else f"{start} 至 {end}"
        if name == DELAY.name:
            records.append([LABELS[platform], label, name, period, index + 1, row["total"], "", "",
                            "无数据" if not row["total"] else "有登记", _stamp(row).strftime("%m-%d %H:%M:%S")])
            continue
        note = ""
        if name == "快件跟踪新" and "same_visible" in row:
            note = "两页一致" if row["same_visible"] is True else "两页有差异"
        records.append([LABELS[platform], label, name, period, index + 1, row["total"], row["sites"],
                        row.get("mentions", ""), note, _stamp(row).strftime("%m-%d %H:%M:%S")])
    head = ("平台", "业务账号", "查询入口", "样本来源日期", "样本序号", "原站条数",
            "首页可见站点行", "首页涉及网点行", "同单核对", "查询时间（北京）")
    extra = ("百世延期派送按同账号开单列表抽样，只读登记记录。无数据时未核验非空行和导出。"
             if any(name == DELAY.name for _, name, *_ in groups) else "")
    return ("<h2>实单轨迹抽样和按单核对</h2><p>从同一账号指定日期的原站列表取样。日期用于选样，轨迹按单号读取。"
            f"{extra}"
            "融辉两个入口逐行比对同一张运单。韵达涉及网点按原站出现顺序排列，不能据此认定扫描位置。"
            "百世回单独立运输记录不计入货物轨迹。表内序号只在本次账号和来源期间内有效，不能跨行求和。</p>"
            + _table(head, records))


def render(evidence):
    accounts, checked, notes = assemble(evidence)
    finance = _finance(evidence.get("finance", []))
    headers = Counter(r[4] for r in checked)
    cycles = Counter(r[11] for r in checked)
    page_count = sum(row[2] for row in accounts)
    count = sum(row[3] for row in accounts)
    failures = sum(row[7] for row in accounts)
    trial = evidence.get("trial")
    commands = _command_checks(trial)
    questions = _history_checks(trial.get("history") if trial else None)
    history_link = '<a href="#ticket-commands">单票问题件</a>' if questions else ""
    numbers = _number_summary(checked)
    if numbers:
        history_link += '<a href="#number-checks">单号筛选</a>'
    details = _service_details(evidence.get("service_details"))
    if details:
        history_link += '<a href="#problem-details">附件与回复</a>'
    times = [_stamp(r) for k in ("lists", "reads", "exact", "exports", "finance", "finance_full", "finance_timing", "tails", "ranges", "issue_exports", "paging_rechecks", "service_details", "sampling")
             for r in evidence.get(k, [])]
    if trial:
        times.extend(_stamp(r) for r in (trial["workstation"], trial["bills"], *trial["issues"],
                                         *trial.get("yunda_views", []), *trial.get("history", [])))
    stamp = max(times).strftime("%Y-%m-%d %H:%M:%S")
    metrics = (("账号与报表组合", len(checked)), ("有记录", headers["有记录"]), ("无数据", headers["无数据"]),
               ("已接报表失败或缺测", failures), ("仅核对计数", headers["仅核对计数"]), ("多页整表核对", cycles["整表核对"]))
    cards = "".join(f"<div>{label}<b>{n:,}</b></div>" for label, n in metrics)
    filters = "".join(f'<label>{HEADINGS[i]}<select data-i="{i}"><option value="">全部</option></select></label>'
                      for i in (0, 1, 4, 11, 12))
    detail = _table(_FINANCE, finance) if finance else "<p>本次没有账单专项核对记录。</p>"
    matrix = checked + notes
    report = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline';
  base-uri 'none'; form-action 'none'; connect-src 'none'">
<title>博益物流 · 原站只读核对</title><style>{_STYLE}</style></head>
<body><main><small>博益物流 / 私网 MCP　·　证据截至 {stamp} 北京时间</small>
<h1>三平台原站只读核对</h1>
<p class="warn">候选版本实测。未开放生产私网入口，未提交业务写入。仅凭列表通过，不能验收原站详情、完整导出或上线。</p>
<nav aria-label="验收目录"><a href="#accounts">账号覆盖</a><a href="#pending">待核对项</a>
{history_link}<a href="#bills">逐笔账单</a><a href="#filters">筛选明细</a></nav>
{_permission_overview(notes)}
{commands}
{questions}
{details}
{_issue_exports(evidence)}
<h2 id="accounts">按业务账号查看</h2>
<div class="metrics">{cards}</div>
<p>共 {page_count} 条原站菜单记录，其中 {count} 条接入报表查询，{len(notes)} 条另列。同一菜单可有多个页签或扫描类型，所以菜单数与报表数不同。</p>
{_table(_ACCOUNTS, accounts)}
<div id="pending">{_unresolved(notes)}</div>
<div id="bills">{_command_bills(evidence.get("finance_full", []))}{_bill_checks(evidence.get("finance_full", []))}
{_bill_timing(evidence.get("finance_timing", []))}</div>
<h2>预付款账单专项</h2>
<p>汇总条数表示原站分类或分组数。下表只列明细首页与当时原站总条数。逐页核对结果按日期另列。韵达一级和分部各自统计，分部序号只在同一批次内有效，不跨批次合并，不跨层相加。报告不含金额。</p>
{detail}
{_scope_notes(checked)}
{_station_rechecks(evidence)}
{_paging_rechecks(evidence)}
{_range_exports(evidence)}
{_tracking_checks(evidence)}
{numbers}
{_sample_checks(evidence)[1]}
{_date_comparison(evidence)}
{_rechecks(evidence)}
<h2 id="filters">逐项明细</h2>
<p>按日期查询采用北京时间。月表和年表按所选日期所属期间查询。第二页核对表头、总数和页面内容。标有末页行数的检查另查了尾页并回读首页，未逐页时不算整表核对。整表核对另逐页检查 CSV 行列和首页变动，仅在内存转换。无数据只表示指定条件下原站返回空集。百世司机登记数、派件任务单和派件排车的任务返回条数只验原站计数。原站总数栏列出所查计数，首页的一行是统计值。</p>
<form><label>搜索菜单或报表<input type="search" id="search" placeholder="如 预付款、问题件"></label>
{filters}<button type="reset">清除筛选</button></form><output aria-live="polite"></output>
{_table(HEADINGS, matrix, filters=True)}
<footer>不含单号、原始报文或附件。菜单以核对时登录账号可见范围为准。人工操作页、未授权项和专项另验项均不计为报表通过。</footer>
</main><script>{_SCRIPT}</script></body></html>"""
    return report, matrix


def write_report(source, output):
    doc, records = render(source)
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (output / "index.html").open("x", encoding="utf-8") as page:
        page.write(doc)
    with (output / "checks.csv").open("x", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file, quoting=csv.QUOTE_ALL)
        writer.writerow(HEADINGS)
        writer.writerows(records)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evidence", type=Path)
    options = parser.parse_args()
    path = options.evidence.resolve(strict=True)
    if path.name != "read-acceptance.json" or not path.is_file() or path.stat().st_size > 8_000_000:
        parser.error("请输入脱敏的 read-acceptance.json 核对记录。")
    os.umask(0o077)
    target = ROOT / datetime.now(ZONE).strftime("%Y%m%d-%H%M%S-%f")
    try:
        write_report(json.loads(path.read_text(encoding="utf-8")), target)
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        parser.error("核对记录未通过完整性检查。")
    print(target)


if __name__ == "__main__":
    main()
