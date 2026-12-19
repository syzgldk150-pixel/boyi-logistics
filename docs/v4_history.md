---
module: deployment
type: operations
status: active
updated: 2026-12-19
---

# V4 发布前的在途任务检查

[双槽交接](../agent/deploy/slots/README.md) 只等待尚未结束的任务和仍然占用的执行资源。成功、失败、取消以及最终结果未知的调用，写入结束时间后立即退出调用计数。没有等待期、人工结清或按项目逐笔核对。历史通知和客服回复同样适用。

## 如何判断任务是否仍在执行

[发布检查](../agent/agent/release_history.py) 在同一条只读 SQL 中对三个来源独立计数，不连接项目表、业务正文或原站接口。一次调用可能关联多个资源，不能把这三项相加当作业务笔数。

| 检查项 | 仍阻断发布 | 退出条件 |
|---|---|---|
| 调用 `invocation_rows` | STARTING、RUNNING、CANCELLING 或缺少结束时间 | COMPLETED、FAILED、CANCELLED、WRITE_OUTCOME_UNKNOWN 且有 finished_at |
| 执行租约 `execution_leases` | RUNNING、VERIFYING 或没有释放 | SUCCEEDED、FAILED_BEFORE_WRITE、WRITE_VERIFIED、WRITE_OUTCOME_UNKNOWN 且有 released_at |
| 写入回执 `external_writes` | STARTED | WRITE_VERIFIED、NOT_APPLIED 或 WRITE_OUTCOME_UNKNOWN |

未知的新枚举、数据库异常、缺少任一计数或格式异常都会停止交接。缺少结束或释放标记显示为 MISSING_END，未识别的状态显示为 UNRECOGNIZED。检查时重新读取数据库，不缓存放行结果。任务失败后若仍有线程在提交、写入或收尾，只有该资源完成后才能交接。

[调用管理](../agent/agent/automation_plugins/direct_invocation.py) 和 [请求仓储](../shared/plugin_invocation_repository.py) 保留原请求键和结果。同一请求重试读回原记录，参数冲突会拒绝执行。发布检查不会删除记录、改成成功、自动补发消息或重试原业务。新的定时周期和用户新建的请求仍按原规则执行。

## 日常保留期限

[执行历史清理](../agent/deploy/retention/README.md) 每日 03:30 处理已到期的详情。成功调用和已释放租约的可清理详情保留 7 天，失败、取消、结果未知的调用详情和已结案的写入回执详情保留 30 天。原请求和去重标识长期保留。清理不改变业务终态，也不会重发任务。

## 与其他保护的关系

[Agent 启动检查](../agent/release_composition.py) 允许只有历史 WRITE_OUTCOME_UNKNOWN 告警且无活动租约的已提交代次。执行权、未完成的投影、配置不一致及其他运行故障仍受原检查保护。插件升级、停用、代次清理和业务回滚的写入限制不变。

[渠道交接](v4_channels.md) 仍检查正在通话、正在发送、待确认的预览、未完成的消费与游标、实际消费锁。已经返回的发送失败不会永久占用一个运行中名额。调用结果未知与当前仍有消息需要处理是分开的状态。普通、紧急和回滚都使用同一套在途任务检查。

## 如何验证

初次安装前使用 [Windows 发布器](../agent/deploy/publish_to_ecs.md) 的 `-CheckOnly -Target auto`。有与本地 HEAD 一致的离线版本时，检查该版本的 Agent、共享源码摘要、解释器及原配置入口。缺少匹配版本时报告未核验。没有双槽注册时，即使在途任务为零也需要另行确认首次安装窗口。

运维脚本保留原文件名。使用已核验的 Agent Python 环境和原数据库加载器，可在仓库根目录执行以下命令。

```bash
PYTHONPATH="$PWD/agent:$PWD" python -B -m scripts.release_history --breakdown
```

返回 0 表示这三项无阻断，1 表示仍有在途工作，2 表示检查失败。`blockers` 只含非零计数，`--breakdown` 额外按来源和状态列出数量。输出不包含业务正文、用户、任务编号、项目或历史动作明细。

隔离验证沿用[双槽手册](../agent/deploy/slots/README.md)的专用本机 MySQL 8 实例，在端口 33330 上执行 `python -m pytest -q tests/test_v4_release_history.py`。测试验证失败后即时回收、真实写入结束前仍受保护、同键不重放、原记录不被检查工具修改。
