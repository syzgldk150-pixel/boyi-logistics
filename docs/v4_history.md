---
module: deployment
type: operations
status: active
updated: 2026-12-18
---

# V4 发布前的只读历史核查

[双槽交接](../agent/deploy/slots/README.md) 的 Agent 检查通过 `durable_blockers` 使用同一套分类。普通发布、紧急发布和回滚均保留写入保护。这里的审计分流只影响交接判断，保持原始调用、租约、回执和业务结果不变，无需表结构变更，不重试外部操作。

## 执行检查

在已验证的发布目录中，使用 Agent 的 Python 3.10 环境，并让现有部署加载器选择目标数据库。检查工具验证会话只读模式，单条查询完成关联，随后回滚并关闭连接。可在仓库根执行下列命令。

```bash
PYTHONPATH="$PWD/agent:$PWD" python -B -m scripts.release_history
PYTHONPATH="$PWD/agent:$PWD" python -B -m scripts.release_history --breakdown
```

在独立暂存树运行时，由现有部署流程指定 `MIGRATION_ENV_FILE` 并核对目标库，切勿复制生产凭据。退出码 0 表示这部分无阻断，1 表示有待处理项目，2 表示检查未成功。非零退出、缺少输出和解析错误均不可作为交接许可。后续仍需核验内存、计划窗口、执行权、真实请求、渠道交付、OCR 和路由等条件。

## 如何核对计数

- `observed` 给出三张表中的候选行数，`blockers` 只保留需要阻断的行数。旧字段 `external_writes` 计写入回执行，包含插件内部保存。
- `unique_invocations` 按调用编号去重。一个调用即使有多次写入，也只归入一种分类。`unlinked_rows` 另计缺少调用编号的原始行，不将这些行合并成一个调用。
- `--breakdown` 对阻断项再按内置插件或宿主操作、相对代际和动作集合分组。每次调用只入一组，动作集合去重，回执行数保留原数。逐组相加 `unique_invocations` 可得待核实的调用数，三类行数逐列相加应等于 `blockers`。不在公开清单中的名称归入其他项，不返回用户、任务、应用实例、凭据、请求编号或业务正文。
- `current`、`historical` 和 `uncommitted` 按调用代次与项目当前已提交代次比较。`host` 表示宿主直调，`unresolved` 和 `unlinked` 表示代次证据不足或缺少关联。代次只用于安排核查顺序，历史记录不会自动过期放行。日常门禁不执行清单的动作聚合。

| 分类 | 判据和处置 |
|---|---|
| `active` | 启动、执行、取消、核验或写入尝试仍未完成。等待收尾后重新检查。 |
| `audit_internal_kv` | 读取源数据失败。调用已结束，唯一租约已释放，三层未知状态、Service V2 插件与版本、代次、唯一内部 `storage.kv / put`、请求及回执摘要都相符。按调用和租约双向排除其他写入，包括已终结的兄弟回执。只保留审计。 |
| `audit_print_not_started` | 仅匹配打印通道配置检查在发出打印请求前拒绝的场景。校验任务身份、司机、运单、确定性请求编号、操作来源、双方失败状态和精确拒绝原因，同时排除任何插件租约与回执。只保留审计。 |
| `unresolved_external` | 有未核实的外部或其他写入。优先按动作核对接单、消息、平台记录或目标表的实际结果，保留旧服务，不自动重发。 |
| `unresolved_evidence` | 其他未核实状态，包括仅有调用或租约标记、身份矛盾、无结束时间、回执证据缺失或不一致。须独立核查。 |
| `missing_invocation` | 缺少调用编号，按行计数并阻断，不能自行匹配。 |

代码依据见 [分类查询](../agent/agent/release_history.py)、[Broker 写入回执](../agent/agent/automation_plugins/broker.py)、[内部写入定义](../agent/agent/automation_plugins/host_capability_registry.py) 和 [打印前校验](../agent/agent/tms_runtime/driver_delivery.py)。这些契约变化时须同步复核分类和回归用例。

## 验证

沿用 [双槽隔离环境](../agent/deploy/slots/README.md) 的环境变量，仅在专用的本机 MySQL 8 端口 33330 执行 `python -m pytest -q tests/test_v4_release_history.py`。测试使用一次性迁移库，覆盖证据矛盾、缺失关联、终态兄弟回执、多回执去重、只读核查与失败退出。不得向测试提供生产数据库连接。
