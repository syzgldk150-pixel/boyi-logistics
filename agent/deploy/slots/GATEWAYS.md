---
module: deployment
type: operations
status: active
updated: 2026-12-31
---

# 飞书、微信接收器独立目录

日常 Agent 发布保留接收器进程、消费锁、依赖环境及共享状态。首次迁移沿用每个接收器各自正在运行的完整 Git SHA。两者可以不同，也可以与当前 Agent 不同。

启用[飞书私聊开单](../../../docs/unified_waybill_order.md)需要单独发布支持 `card.action.trigger` 的飞书接收器。仅更换 Agent 槽不会更新接收器。新版包从选定的同一提交打包 `feishu/order_events.py`，接收器只负责解析和接收事件，开单业务仍在 Agent 上执行。旧版的文件清单和摘要保持不变，回退到旧版后须暂停使用开单卡。

## 准备和复核

Python 换构建时，飞书和微信分别执行[独立维护与回退](PYTHON_MIGRATION.md#三个独立维护窗口)。逐包只读验证实际解释器、双锁精确版本、SQLite 和 SDK。带来源摘要的离线验收才覆盖导入，不能据此批准更换 unit 或接管消费。见[验收标准](PYTHON_ACCEPTANCE.md)。

1. 只读核对线上接收器的 systemd 实际工作目录、进程工作目录、唯一消费锁、当前 SHA 和依赖环境。存在差异先排查。首次装机先完成[渠道接管准备](../../../docs/v4_channels.md)，包括归属正确的私有状态目录。首次双槽离线套件中的 `optional-gateways` 只提供 unit 与 drop-in 模板，须先生成相应独立包。
2. 在 WSL 仓库根目录设置 `kind` 为 `feishu` 或 `wechat`，将核验到的完整 40 位 SHA 赋给 `sha`。下列命令从该提交读取白名单文件和 Agent、Console 两份依赖锁，输出 64 位摘要。它忽略工作区文件和 Git 替换对象。

```bash
python3 -I -B agent/deploy/slots/gateway_bundle.py source-digest --kind "$kind" --sha "$sha"
```

3. 使用已经核验的同版本管理脚本 `agent/deploy/slots/gateway_bundle.py`、同目录的 `runtime_identity.py`、`sqlite_runtime.py`、[精确锁校验器](../../scripts/verify_locked_environment.py) `agent/scripts/verify_locked_environment.py` 和 `agent/deploy/{feishu,wechat}-gateway.service.example`，保持其相对路径。旧接收器代码树无需包含新管理脚本。在 ECS 以 boyce 操作，`tool` 指向核验后的脚本，`digest` 使用上一步结果。分别准备和验证每个渠道。

```bash
python=/home/boyce/agent/.venv/bin/python
"$python" -I -B "$tool" prepare --kind "$kind" --sha "$sha" --source-digest "$digest"
"$python" -I -B "$tool" verify  --kind "$kind" --sha "$sha" --source-digest "$digest"
```

`prepare` 非阻塞获取现有发布锁，从指定的 `/home/boyce/releases/<sha>` 核验并复制白名单成员，核对依赖锁联合摘要、原 release 指定的环境和环境标记。新包和已有包均按各自的两锁和环境先做 [SQLite 只读检查](README.md#sqlite-验收范围)。再用绑定的解释器隔离执行管理套件的校验器，按两份锁逐项检查已安装版本。`--check-pins-stdin` 只按[双锁合并规则](README.md#双锁与环境验收)核对精确版本，不导入业务包，完整依赖和 SDK 由接收器另行验证。两个锁中的同名包须同版，缺包、错版、重复安装或锁格式不合法均阻断。随后仍须通过 `pip check` 和接收器隔离导入。导入时复核 SQLite 的实际来源和库版本，禁止打开数据库。全部通过后才原子创建 `/home/boyce/gateways/<kind>/<sha>/`。已有同名目录只验证，不覆盖。任一异常均不改线上 unit，不补齐扩展，不启动服务。

带来源摘要的 `verify` 执行相同的只读检查。核对输出的 `locks_checked=true`、`locks_archived=true`、`sqlite_checked=true`、`import_checked=true`、`services_changed=0`、版本、环境目录名和 unit 摘要。`locks_archived` 单独表示两份原始锁已有可核实的独立副本。省略摘要时三个 `*_checked` 均为 `false`，只核验包、环境元数据和已有副本，不启动子进程。引用清点也只做静态核验。管理探针和校验器不进入接收器包。

包内 `gateway.json` 记录格式版本、渠道、来源 SHA、文件和依赖锁摘要、来源摘要、依赖环境与 unit 摘要。目录中只有受管代码、必要的 SQLite 结构定义、候选 unit、元数据和指向原渠道状态的单个链接。飞书保留 `/home/boyce/agent/feishu/state`，微信保留 `/home/boyce/agent/agent/state/wechat_bot`。无凭据与业务数据副本。SQLite 探测只在内存中运行事务。导入探测不加载业务配置，不连接业务数据库或消息服务，也不执行迁移。

v1 沿用原始两锁算法、文件白名单、来源摘要和 unit 字节。v2 在 `gateway.json` 额外记录来源发布树的 `runtime` 绑定，来源摘要算法不变。unit 明确指向这一实例。即使原发布树已退役，也须按包内两锁和记录核对目录身份、清单及就绪摘要。禁止同锁换绑或改写历史包。换构建须按[兼容顺序](README.md#兼容顺序)使用新提交，另行准备和验收对应渠道。

## 双锁归档与历史包复验

`prepare` 全部检查通过后，在发布锁内将两份原始锁一起原子保存到私有目录 `~/.boyi-deploy/gateway-locks/<双锁联合摘要>/`，文件名为 `agent.lock` 和 `console.lock`。同锁的接收器共用原始字节，每个包仍须分别核验自己的环境。取用时逐份比对已核验的 `gateway.json` 内锁摘要，不按当前槽、原站或已安装包反推。副本不随 release 退役，不改包、unit 或历史摘要。已有归档若异常即停止，禁止覆盖、删掉重建或改用其他来源。

- 历史包尚未归档且原 release 还在时，带摘要的 `verify` 可以核对原锁，返回 `locks_archived=false`，不写入副本。清理保留原 release。再次执行上述带摘要的 `prepare` 补存副本，然后只读复验。
- 若历史包的原 release 已退役且无副本，完整复验会以 `gateway_locks_unavailable` 停止。先从原 SHA 经审查的 Git 对象逐字节导出两份锁，保留换行和编码。按原相对路径放入独立私有目录 `$lock_root` 的 `agent/requirements.lock` 与 `console/requirements.lock`。只允许给这种已有包的 `prepare` 增加 `--lock-root "$lock_root"`，目录须为绝对路径。校验器仍来自受审管理套件，任何一份锁摘要不符都不能补存。缺少可信原件时保留现场。
- 补存后不带 `--lock-root` 执行带摘要的 `verify`。两个锁字段都为 `true` 才证明这次版本已核实且后续复验不依赖原 release。缺失的旧副本不会由交接或引用清点自动补写。

## 下次启动与实际进程

新旧布局的主 unit 均须位于 `/etc/systemd/system/boyi-<kind>-gateway.service`，由 root 持有，是仅有一个硬链接的普通文件，组和其他用户无写权限。核对文件身份及完整字节摘要，要求已加载、无待重载变更、无额外 drop-in。旧布局 `releases/<sha>/agent` 按历史安装模板、渠道、完整 SHA 及已核实的双锁环境推导预期摘要。独立布局按包内已核实的 unit 摘要比对。只请求固定 systemd 元数据，不查询服务环境或启动参数。停用但已配置的接收器也须验证。两次采样间下次启动目标发生变化、进程解释器或已加载环境无法证实，均阻断写入和清理。

双槽交接前后核对 systemd 的实际 PID、下次启动目录、已安装 unit 摘要、进程启动标识、代码及依赖引用、私有状态目录和渠道模式。现役 Agent 通过只读渠道快照核实心跳、进程出生标识、协议与 MySQL 消费锁。运行中和下次启动的事件种类都须能被现役与目标 Agent 接收，包括飞书开单卡。只有渠道明确关闭且 systemd 能证明没有该 unit 及残留配置，才接受未安装状态。证据缺失则阻断交接或在已提交后告警。写入和清理的完整引用检查不放宽。

## 已独立运行的接收器只更新下次启动目录

仅用于已有两个常驻接收器、已核实消费锁、原版与独立包源码和依赖完全相同的目录迁移。先在发布锁内核对槽位、收件、回执、实际 PID 和启动时间。比对已安装 unit 与该提交的模板摘要，确认无额外覆盖。保留原 unit 和目录，并用 systemd-analyze verify 离线检查候选。只允许改变注释、WorkingDirectory 和 PYTHONPATH。

经核对后逐一原子替换对应主 unit，执行 `systemctl daemon-reload` 仅刷新下次启动配置。禁止在此步骤执行 stop、restart、start 或向接收进程发送信号。各次核对配置生效、同一 PID 与启动标识、原工作目录、心跳、消费会话和收件箱。若核验失败，先确认实际进程及持锁状态。确认原进程未变时可还原旧 unit，重新加载配置。检测到进程变更或归属不明先保留两套目录，禁止盲目重启。

此时进程仍从旧目录运行，发布清理同时保护新旧目录。下次自然启动后，须核实实际进程目录已进入独立包、消费锁和渠道健康，再由后续成功发布按[保留规则](README.md#发布后清理)清理无引用的旧版本。空闲快照不能证明 SDK 已停止收帧或长轮询已完整返回，禁止以此为由主动中断。

## 经确认后切换

候选 `boyi-<kind>-gateway.service` 供离线审查。与原服务逐项比较，迁移只改变工作目录、Python 模块搜索路径及注释。**重启接收器或停服前须取得用户确认。** 每次只迁移一个渠道，保留可恢复的原 unit、代码目录与依赖环境。

按[渠道交接要求](../../../docs/v4_channels.md)核查在途交付、发送、预览、通话、回执、心跳和锁。无法证明安全时继续运行原服务。获准后，先确认旧进程已退出且消费锁已释放，再启用候选 unit。核对唯一进程和持锁会话、工作目录、心跳、收件箱、未完成计数、双槽渠道模式与 Agent 健康。发生异常先查实际进程和持锁者，确认候选退出和释放消费锁后才可恢复原 unit。禁止并行启动或自动重发。

发布清理须保留运行中、已配置及已准备的接收器和关联虚拟环境。旧版本仍被进程、配置或回滚引用时继续保留。独立包的后续升级另行准备与确认。
