---
module: agent
type: operations
status: active
updated: 2026-12-28
---

# 司机轮询、调用历史、每日资金核对与语音核验

## 观察运行状态

[打印和签收轮询](../agent/agent/driver_worker.py)分别按 3 秒、8 秒调度。司机打印事务提交后，Console 通过 `POST /internal/v1/driver/print-ready` 通知当前 Agent，最多等 0.4 秒。通知仅提前触发原有的单实例打印任务，不带运单、设备或打印内容。通知失败时由下一轮领取，不能重复提交。由 [Agent 组合根](../agent/main.py)注入进程已有的事务连接池，蓝绿切换时使用同一工厂的新会话。预热和暂停期间不领取任务。未改动其他司机任务、长连接、执行权和命名锁的连接来源。

| 每分钟计数 | 含义 |
|---|---|
| driver_print_empty、driver_sign_empty | 锁定查询没有可领取行，包括被其他事务锁住而跳过的情况 |
| driver_print_claimed、driver_sign_claimed | 领取事务完成后交给执行器的任务数，含后续执行失败 |
| pool_new、pool_reused、pool_idle_ping、pool_drop | 整个进程的池计数，其他业务也会使用该池 |

空轮询仍检查超时任务。超时转为未知，领取保留行锁、版本及资格复核。先提交发送意图、归还连接，再进行外部操作，最后独立事务记录结果。核对轮询开销时同时比较新建连接、空闲存活检查和业务 SQL 次数。暂停、排程跳轮、资格不符、数据库报错等情况都可能使空轮与领取合计小于应触发次数。积压时单轮可连续处理最多 10 个任务。

## 数据边界

- [Direct 历史](../shared/plugin_invocation_repository.py)按项目取公开字段、预览关联及严格布尔标记。正式关联优先，仅 JSON 布尔真表示预览。保留活动优先及开始时间、调用 ID 倒序，默认 30 条，限制 1 至 100 条。请求防重、详情和写入核验继续使用原始记录。
- [每日资金核对](../shared/finance/daily.py)按当前账套批量读取现金余额和经营专户流水，每组最多 500 个账号。仅当日没有有效流水的账户才检查覆盖该日的已接收完整期间声明。银行调节继续使用原有核对逻辑。导入核对覆盖当日涉及的整个批次，按批次、业务日和行 ID 排序，只比较相邻有效余额，第一行使用期初。没有可比较的余额且其他检查正常时显示“无法核实”。金额、行数、有效行、重复行、拒绝行和期末余额继续分别核对。
- [语音核验](../agent/agent/ai_service/service.py)手工操作仍实时复核来源账号、到货状态、收件人及停止联系名单。仅手工场景略过原先读取后未使用的已联系历史。自动名单仍按已批准的通知范围检查历史，禁止重复联系。
- [到货快照](../agent/plugin_core_adapters/arrival.py)写入前只传输当天的批次 ID，统计快照仅查活动批次。数据库仍检查原有非空明细是否为 JSON 对象，出现结构异常或身份缺失会中止写入。写后使用新的独立连接全量回读，核验唯一新增批次、状态、行数、指纹和逐项内容。丢失写响应仍需以真实回读为准。
- [应签状态](../agent/tools/daily_sign_store.py)每次调用先在当前库检查所需 9 张表，结束探测事务后，在同一条连接上重新开始业务读。缺表、查询失败均向调用方报告，不缓存上轮校验或旧数据。原有持久化与独立回读分开执行。

## 隔离验证

在仓库根使用 Python 3.10 和项目测试环境，导入路径包含仓库根和 agent。离线测试覆盖一小时加速空轮询、未知结果不重放、历史列表字段、501 个资金账户分组及手工黑名单复核。

```bash
PYTHONPATH=agent:. python -m pytest -q tests/test_driver_polling.py tests/test_direct_invocation_public_metadata.py \
  tests/test_finance_daily.py agent/tests/test_ai_phone.py::test_manual_recheck_skips_history_and_always_reads_current_blocklist
```

仅在项目配置好的本机隔离 MySQL 8 测试环境运行 [事务与历史检查](../tests/test_data_paths_mysql.py) 以及 [每日核对检查](../tests/test_finance_phase7_mysql.py) 中的 test_daily_batched_coverage_and_balance_chain 和 test_daily_reports_and_safe_notification。它们使用独立迁移的测试库，验证切槽切换只读属性、回滚与超时状态、JSON 类型和列表顺序、金额精度与余额中断。

复核性能时使用相同输入对照旧版和新版。空队列按两个调度间隔交错推进虚拟时钟，分别统计连接、探活、事务和 SQL。历史列表分别用空结果、16、64、256 KiB 合成结果逐项比较相同 30 行的公开输出，再取预热后的耗时分位。每日核对按账套比较完整有序结果，语音分别检查手工和自动查询次数。到货写前比较批次 ID 和传输行数，写后逐项比较全部明细。应签分别统计物理连接、结构校验和业务查询次数。数据库往返、锁等待和真实业务延迟需要另行采样。
