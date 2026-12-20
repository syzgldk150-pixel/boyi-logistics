---
module: 财务模块
type: 接口契约
tags: [连接器, 标准流水契约, finance.source_batch, 账单文件, 插件, 总账]
related: [../agent/docs/finance_module.md, plugin-platform-v2.md, ../agent/docs/plugin_account_http.md]
status: active
updated: 2026-12-20
---

# 财务连接器开发说明：标准流水契约 v1

本文说明如何为博益财务模块写一个连接器（Service V2 插件），把某个平台账户、银行卡、微信或支付宝商户的流水交给总账。Host 侧已在总账重建 P4 实现（迁移 `071_finance_intake.sql`、`agent/agent/automation_plugins/finance_source_*.py`、`shared/finance/intake/`）。

## 1. 原则

- **分工**　连接器负责取数和解析，提交的流水只作为资金账户对账单保存。在“银行对账”中先与日记账核对。对需要补登的流水，由操作人员勾选并指定收支类型，生成待复核的出纳登记。会计通过[业务数据导入](finance_books.md)复核制证。详见[财务模块](../agent/docs/finance_module.md)的出纳说明。
- **访问限制：** 连接器不能写库，也不能访问外网。在线抓取只能经插件平台账号的 `http.request` 能力；账单文件只能通过下面的 `read_file` 读取。
- **Host 的把关：** Host 只信任契约。结构、金额、去重、证据，以及批次声明的完整性校验全部通过，批次才会被接受。被接受的批次和流水不可修改。
- **金额格式：** 一律用十进制字符串，最多 4 位小数，禁止浮点数。缺失就是缺失，不得补 0。

## 2. 准备工作

1. 在“自动化”页安装连接器 ZIP，取得实例编号。
2. 超级管理员选择[目标账套](finance_books.md)，在财务页“设置 → 连接器来源”中新建来源，填写以下信息。
   - 来源代码 `source_key`，例如 `rh_main`；
   - 接入方式：在线抓取或文件导入；
   - 提供方代码 `provider`，例如 `ronghui`、`wechat`、`bank_icbc`；
   - 负责的连接器实例编号；
   - 资金科目，例如 `101203 融辉主发货`：流水进这个资金账户的“银行对账”。不配置资金科目的来源只接收流水、不核对。
3. 若采用文件导入，在“设置 → 连接器来源”中上传账单（不超过 20 MiB）。在“自动化”页运行连接器。

同一实例可以负责多个来源。[账套选择](../shared/finance/books.py)按该实例的已启用来源查找未归档账套。没有匹配或匹配多个账套时返回 `SOURCE_BOOK_AMBIGUOUS`，无法列出来源、读取文件或提交批次。

## 3. Manifest 声明

以下示例只列出 Manifest 中与来源接口有关的字段。在线读取还需声明账号角色和具体请求。

```json
{
  "capabilities": [
    {"name": "service.invoke", "operations": ["list_sources", "read_file", "submit_batch"], "account_role": null, "resource_role": null},
    {"name": "http.request", "operations": ["read_json"], "account_role": "finance_source_account", "resource_role": null}
  ],
  "requires": [
    {"service": "connector.boyi.finance_sources@1", "binding_kind": "host_internal"}
  ]
}
```

只做文件导入的连接器不需要 `http.request`。在线抓取所用接口的声明方式见 [插件账号请求](../agent/docs/plugin_account_http.md)。

## 4. Host Connector：`connector.boyi.finance_sources@1`

| 操作 | 读写 | 入参 | 结果 |
|---|---|---|---|
| `list_sources` | 只读 | `{}` | `sources`：本实例负责的已启用来源。每项含 `source_key`、`display_name`、`kind`、`provider`、`covered_until`（已接受批次的最晚结束日期，可能为空，不证明中间无缺口），以及待解析文件 `pending_files`（编号、文件名、类型、大小、sha256） |
| `read_file` | 只读 | `{file_id, offset, length}`，`length` 不超过 4 MiB | `{file_id, offset, size_bytes, sha256, data_base64, eof}` |
| `submit_batch` | 内部写 | `{batch}`，格式见第 5 节 | 接受时含 `status="accepted"`、`batch_id`、`replayed` 和 `row_count`。新批次另含 `superseded_batch_id`（无旧批次时为 `null`）和 `closed_period_days`。批次校验拒绝时含 `status="rejected"`、`batch_id`（可能为 `null`）、`error_code` 和 `message`。 |

重投命中原批次时只读取接受结果的公共字段。当前实现不返回 `posted_days` 或 `kept_days`，也不能根据接受状态推断已制证。返回逻辑见[批次仓储](../shared/finance/intake/batches.py)。

`read_file` 的限制：
- 只能读本实例负责的来源下状态为“待解析”的文件；
- 读其他来源的文件返回 `SOURCE_FILE_FORBIDDEN`；
- 批次接受后文件变为“已使用”，再读返回 `SOURCE_FILE_NOT_PENDING`。

```python
import base64


def call(broker, operation, arguments):
    return broker("service.invoke", action=operation, role="__system__",
                  arguments={"service": "connector.boyi.finance_sources@1", "operation": operation, "arguments": arguments})

sources = call(broker, "list_sources", {})["sources"]
for source in sources:
    for item in source["pending_files"]:
        chunks, offset = [], 0
        while True:
            part = call(broker, "read_file", {"file_id": item["id"], "offset": offset, "length": 4 * 1024 * 1024})
            chunks.append(base64.b64decode(part["data_base64"]))
            offset += len(chunks[-1])
            if part["eof"]:
                break
        # 由包内解析器核实账单起止日期、是否覆盖完整期间和每条流水
        period, complete_period, rows = parse_bill(b"".join(chunks))
        result = call(broker, "submit_batch", {"batch": {
            "contract": "finance.source_batch/v1", "source_key": source["source_key"],
            "period": period,
            "declares": {"balance_chain": False, "summary": False, "opening_closing": False, "complete_period": complete_period},
            "rows": rows, "evidence": {"kind": "file", "refs": [item["id"]]},
        }})
        if result["status"] != "accepted":
            raise RuntimeError(f"{result['error_code']}: {result['message']}")
```

## 5. 批次格式

```jsonc
{
  "contract": "finance.source_batch/v1",
  "source_key": "rh_main",                 // 财务页建立的来源代码
  "period": {"start": "2026-10-01", "end": "2026-10-31"},   // 最长 92 天
  "declares": {
    "balance_chain": true,                 // 每行带交易前/后余额，按提交顺序连续
    "summary": true,                       // 附带平台自身的分项汇总
    "opening_closing": true,               // 附带期初、期末余额
    "complete_period": true                // 保证期间内的流水是全量
  },
  "opening_balance": "1000.0000",          // 仅 opening_closing=true 时提交
  "closing_balance": "987.5000",
  "summary": [                             // 仅 summary=true 时提交
    {"item_l1": "运费", "item_l2": "", "direction": "out", "count": 1, "amount": "12.5000"}
  ],
  "rows": [{
    "source_key": "2026100314220500012",   // 来源内稳定唯一（平台流水号最佳），≤191 字
    "business_date": "2026-10-03",         // 业务日期，必须在 period 内
    "posted_at": "2026-10-03T14:22:05+08:00",
    "amount": "-12.5000",                  // 带符号：+ 流入本资金账户，− 流出；不能为 0
    "item_l1": "运费",                     // 平台原始一级项目（原文，不翻译）
    "item_l2": "",                         // 平台原始二级项目
    "counterparty": "…",
    "waybill_no": "…",                     // 能识别时填写，用于按运单号核销
    "reference": "…",
    "balance_before": "1000.0000",         // balance_chain=true 时必填
    "balance_after": "987.5000",
    "raw": {}                              // 原始字段对象，规范化 JSON 最多 16 KiB，计入行内容摘要
  }],
  "evidence": {"kind": "http_observation", "refs": ["<本次 http.request 的 host_evidence_ref>"]}
}
```

字段约束：

- **`source_key`：** 同一来源内永久唯一且稳定，重抓同一笔必须得到同一个键。没有平台流水号时，用能唯一确定该笔的原始字段拼接后取哈希，不要用行号。
- **单批上限：** 最多 50,000 行；超过请按期间拆分。
- **证据 `evidence`：**
  - 在线来源填本次调用中只读 `http.request` 返回的 `host_evidence_ref`，Host 逐个核对确实是本次调用观测到的只读请求；
  - 文件来源填唯一一个待解析文件编号。

## 6. Host 校验（按声明执行）

| 校验 | 何时执行 | 失败码 |
|---|---|---|
| 结构、类型、金额格式；日期在期间内 | 总是 | `INTAKE_SCHEMA` / `AMOUNT_INVALID` |
| 批次内 `source_key` 唯一；与其他期间已接受流水同键 | 总是 | `INTAKE_DUPLICATE` / `INTAKE_CONFLICT`（同键不同内容） |
| 来源存在、已启用、本实例是其生产者 | 总是 | `INTAKE_SOURCE` |
| 证据与本次 Host 观测或待解析文件一致 | 总是 | `INTAKE_EVIDENCE` |
| 与已接受批次的期间部分重叠 | 总是 | `INTAKE_PERIOD_OVERLAP` |
| 前余额 + 金额 = 后余额；行间连续 | `balance_chain` | `INTAKE_BALANCE_CHAIN` |
| 明细按项目、方向合计 = 汇总 | `summary` | `INTAKE_SUMMARY` |
| 期初 + Σ金额 = 期末；有余额链时首尾一致 | `opening_closing` | `INTAKE_OPENING_CLOSING` |

`summary=false` 时省略汇总，`opening_closing=false` 时省略期初和期末余额。未声明的校验不会执行，页面显示“未校验”。`complete_period` 由连接器如实声明。封账前对已启用且配置资金科目的连接器来源逐一检查，要求声明完整的已接受批次连续覆盖整月。页面导入来源（`kind=import`）不参与这项检查。见[期间检查](../shared/finance/periods.py)。

## 7. 接受之后

- **重复提交**时，在线来源以同一来源、同一期间的内容摘要识别重投。文件来源还要求是同一已使用文件，且关联批次仍处于 `accepted`。命中时返回原批次（`replayed=true`）。新上传文件即使内容相同，也不按原文件重投处理。
- **重新提交：** 内容有变化时，新批次替换旧批次，旧批次标记为 `superseded`：
  - 没有变化的流水（同一流水键、同一内容）带着已有的核对转到新批次；
  - 已经核对过的流水变了或不见了，整批拒绝（`INTAKE_RECONCILED`），要先在“银行对账”里取消核对；
  - 已结账月份里有变化的天记一条 `CLOSED_PERIOD_DRIFT` 异常，由人工确认知悉。
- **记账**须由经办人核对或生成日记账。财务第③期起，Host 停用流水自动记账、暂记与待审流程。历史规则表、待审表和既有凭证保留。
- **追溯链：** 对账单生成的日记账能逐级追溯：总账 → 日记账凭证 → 对账单流水 → 批次 → 插件实例与证据（宿主观测或上传文件）。

## 8. 新增一个数据源

使用现有契约时，按第 2 节将来源绑定到目标账套中的连接器实例即可，无需发布或重启核心服务。
