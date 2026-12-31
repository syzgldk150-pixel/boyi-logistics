---
module: deployment
type: operations
status: active
updated: 2026-12-31
---

# 发布到 ECS

## 当前发行方式

[统一开单](../../docs/unified_waybill_order.md)涉及迁移 142、Agent 顶层组合文件、共用模块、飞书事件接收与 Console。首版按核心升级流程验收，按[独立接收器流程](slots/GATEWAYS.md)更新飞书接收器，核对 `order_events.py` 与 `card.action.trigger` 已加载，并在原实例升级报价 ZIP。Paddle 推理服务独立选配，不把权重放进发行包。只推分支不代表已部署。

日常发布依次执行 `-CheckConnection`、`-CheckOnly -Target auto`、`-Target auto`。前两步只连接北京 A，自动范围还读取本地 Git。若显示 `slot_check=unchanged`，本次没有需要切换的服务，并未执行完整业务预检。正式发布确认输出中出现 `release_transport=v4 builder=boyi-b`，再核对 `slot_transaction=complete`、本次变更服务的活动槽和提交号。传输成功只说明包已送达。若提示内存告警或应答中断，先按[双槽交接手册](slots/README.md)确认切换结果，禁止直接重发。

普通和紧急双槽发布默认走 [V4 马来西亚增量传输](v4/README.md)，`-Target auto` 和指定目标均无需加 `-UseV4Builder`。用 `-TestV4Transport` 隔离验证两段链路。构建机故障中止本次发布，不自动直传或转入维护。明确选择本次直传可指定 `-UseV4Builder:$false`。只读检查、回滚、交接恢复与维护发布均不依赖构建机。`-PrepareSlots` 仍需显式添加 `-UseV4Builder` 才经构建机。

北京 A 使用 [V3 单机双槽](slots/README.md)切换服务。先运行 `-CheckOnly` 检查生产条件。首次用 `-PrepareSlots` 生成离线安装材料，实际接管 9000 端口需另行明确维护窗口。未安装时普通和紧急发布均停止。已接管后每个服务独立选择 A 或 B，Agent 与 Console 同时修改时只上传一次并协调交接。切换前保留旧进程，失败先核实实际锁归属。恢复用 `-ResolveHandover`，安全回滚用 `-Rollback`。

涉及 149、150 时先按[迁移与回滚验收](slots/MIGRATION_ROLLBACK.md)证明两套组合都能读扩展后的账本。旧 SHA 拒绝未知迁移时，先评审兼容过渡版。数据库维护单独授权，禁止跳过 `pending=0` 或修改已执行的迁移。

禁止为满足内存门槛重启或停服。余量不足时保留原服务，停止本次操作。不得清缓存、清 Swap、杀进程或绕过门槛。另行重启或停服必须事先取得用户明确确认。旧 TMS 一次性迁移入口已停用。首次升级前线上检查与回滚仍执行当前 Agent 自带的规则，详见[启动内存](slots/README.md#启动内存)。

首次接管之前，`-CheckOnly -Target auto` 与 Agent、shared 检查会按 WSL 当前 HEAD 核对北京的离线版本，使用原数据库加载器执行[在途任务检查](../../docs/v4_history.md)。缺少匹配版本会显示 `release_activity=unverified`。存在未完成任务时显示 `release_activity=blocked`。仅当在途任务检查通过时显示 `release_activity=clear`，其他维护条件仍须单独复核。这些命令不构包、不上传、不重启，不会自动使用另一个版本。

核心发布只包含 Git 已提交的 Agent、Console、Shared 受管文件（含白名单中的文档）和 `agent/scripts/release_scope.py` 列出的当前 Service V2 包源码；没有签名、退役索引或公钥目录，也不恢复任何 V1 动作包。

V2 业务插件通过后台独立 ZIP 安装或升级。仅改文档或 Host 源码时不重建业务插件；修改插件算法时按[插件维护入口](../service_v2_plugins/README.md)测试、打包并升级对应实例。核心部署不等于已安装插件升级。

在 WSL Ubuntu 中用 `git worktree list` 确认 `main` 工作树，按[Git 工作流](../../docs/git_workflow.md)核对本地提交与 `origin/main`。在 Windows PowerShell 7 中进入该工作树的根目录（`\\wsl.localhost\Ubuntu\` 下对应的路径）。下文命令均相对此目录执行。Git 运行在 WSL Ubuntu 内，SSH 和 SCP 使用 Windows 系统客户端。保持 PowerShell 版本和排序区域一致，以便比较本地历史指纹。

以下为普通发布命令，仅在获得发布授权且连接检查和预检通过后执行。

```powershell
pwsh.exe -NoProfile -ExecutionPolicy Bypass `
  -File ".\agent\deploy\publish_to_ecs.ps1" `
  -Target auto
```

插件安装与运行目录固定为服务器 `/home/boyce/.boyi-automation-plugins`（`installed/` 为已安装版本，`runtime/` 为运行态）；发布为本次 SHA 写入 `BOYI_AUTOMATION_PLUGIN_ROOT` 与 `BOYI_AUTOMATION_PLUGIN_RELEASE_SHA`，Agent 缺任一值或 SHA 不一致即拒绝启动，回滚恢复上一份环境文件。

远端回滚材料按下文保留。

已接管双槽后，先用 `-CheckOnly -Target auto` 查看[候选依赖差异](slots/README.md#候选依赖差异)。`slot_dependency_diff=preview` 按当前两端的 Git 提交预览，正式发布进入依赖准备后输出 `locked`。请核对 `combined` 行的移除和换版计数。即使候选满足原站增补条件，也可能移除现役环境后来新增的包。

双槽路径不改变独立的回单分享站点。回单站源码变化需要明确维护。只在已接管的双槽中允许 Agent 和 Console 单独或同时新增锁定依赖，必须通过[独立回单站隔离检查](slots/README.md#独立回单站)。原单服务维护流程中，客户共享对外服务 `receipt-share.service` 不在回滚范围内：发布提交成功后，其加载的源码或 Console 虚拟环境有变化时由发布脚本自动重启并检查（输出 `receipt_share_restart=`），失败只告警不回滚，细节见[客户共享说明](../../docs/receipt_share.md)。

生产目标固定为：

- SSH/SCP：Tailscale `boyce@100.107.181.3`（普通 OpenSSH 经 Tailscale 传输，不依赖 Tailscale SSH 功能）。
- 主机身份：`HostKeyAlias=123.57.106.70` 复用 Windows `known_hosts` 中已经核验的 A 服务器身份；该值不用于网络连接。
- Agent：`/home/boyce/agent`，`agent.service`
- Console：`/home/boyce/console`，`console.service`
- Shared：`/home/boyce/shared`

普通发布对定时配置复用共享仓储规则，逐项核对代次、配置摘要和完整任务行。按分钟间隔的写任务同时检查时段内的每次触发及单独的结束整点。写入前 60 分钟至写入后 45 分钟均为受保护时间；配置不一致与临近写入分别报告。

## 紧急发布

用户说“紧急发布”即授权本次放宽定时写临近时间检查。先执行 `-CheckConnection` 和 `-CheckOnly -Target auto -EmergencyUserAuthorizedScheduledWindowOverride`，预检通过后执行下方命令。

```powershell
pwsh.exe -NoProfile -ExecutionPolicy Bypass `
  -File ".\agent\deploy\publish_to_ecs.ps1" `
  -Target auto -EmergencyUserAuthorizedScheduledWindowOverride
```

- V3 对紧急发布仍核对计划有效性、前后各一分钟的临近触发和运行中的受保护写。所有业务、锁、版本、备份与健康条件保持不变。原单服务维护路径仅跳过计划临近时间检查。
- 双槽在交接时保留实际的下次调度时刻，候选不提前启动调度。原单服务维护发布期间定时任务处于 release hold，落在这段时间的定时执行被跳过、不补跑（原客服问题件采集的发布后补跑已随迁移 102 删除，2026-12-04）。
- 从干净且已推送的提交构包。保留他人的未提交改动，禁止自动清理或提交。
- WSL Git 访问 GitHub 失败时按[网络预检](../../docs/git_workflow.md#网络预检)核对连接。
- 普通“发布”“同步 ECS”仍使用 `-Target auto`；被定时写窗口拦下时停止并告知用户，由用户决定等待或改为紧急发布。

## Tailscale 连接检查

发布电脑和服务器 A 必须在线并连接同一 Tailscale 网络，访问策略允许该电脑连接 A 的 TCP 22。无需重新开放公网 SSH、设置出口节点或依赖 Clash；GitHub 推送仍使用原有 Git 网络配置。

发布器默认使用 `100.107.181.3`，SSH/SCP 使用同一固定密钥、BatchMode、严格主机身份校验和 10 秒连接超时。连接失败立即停止，不自动回退到公网地址。不要仅将旧命令的地址替换后关闭主机校验。

只验证连接时，在 Windows PowerShell 执行：

```powershell
pwsh.exe -NoProfile -ExecutionPolicy Bypass `
  -File ".\agent\deploy\publish_to_ecs.ps1" `
  -CheckConnection
```

这个选项只调用 Windows 系统 SSH，验证既有主机身份、远端用户为 `boyce`，以及 Agent/Console 的工作目录；不要求发布工件或干净工作区，不运行 Git、创建发布目录、上传文件、迁移或重启。普通发布也执行相同连接预检，再继续原有发行流程。

本机缺少既有主机记录时，必须先核验服务器身份；预检不会自动接受新主机密钥、读取私钥内容或改用密码。更换发布电脑时先配置 Tailscale、合法的 SSH 身份及经核验的主机记录。

## 发布前提

计划换 Python 时，先完成[独立迁移评审](slots/PYTHON_MIGRATION.md)和[隔离验收](slots/PYTHON_ACCEPTANCE.md)。现行发布器维持 3.10。保留原管理解释器与完整回退材料，单独安排回单站、飞书和微信窗口。不得用维护选项绕过双槽兼容检查。

脚本采用失败关闭策略，以下任一条件不满足都会停止：

1. 通过 Tailscale 的 OpenSSH 连接、远端用户及工作目录预检通过；正式发布要求 Git 工作区干净（`git --no-replace-objects status --porcelain --untracked-files=all` 为空，未跟踪文件也算），当前分支必须配置 upstream。当前目录有无关改动时，可从真实上游单独克隆干净的 `main`，核对提交号、跟踪关系和工作区状态后，从该副本运行发布脚本。保留原工作区和新副本的发布记录，不将未提交内容打包。
2. WSL Git 先更新远端引用。正式发布使用 `main`，HEAD 必须与上游 `origin/main` 完全一致。V4 脚本仍兼容跟踪同名上游的旧 `mcp` 分支。回滚与终态恢复按[双槽交接历史](slots/README.md#回滚与终态恢复)核对当前与前一完整组合。遇到登记漂移或缺少上一组合的证明时保留现场，禁止重发或手工拼接版本。网络异常按[网络预检](../../docs/git_workflow.md#网络预检)排查。
3. 本地 `127.0.0.1:9000` 不得有 Agent 监听，避免与 ECS 同时消费飞书任务。
4. Windows `known_hosts` 必须已有以 `123.57.106.70` 标识的、经过核验的 A 服务器主机密钥；发布器通过 HostKeyAlias 复用该记录。
5. SSH 只允许固定私钥、公钥认证、`BatchMode=yes`、`IdentitiesOnly=yes` 和 `StrictHostKeyChecking=yes`；不允许 root、密码回退或跳过主机校验。
6. 远端执行用户必须是 `boyce`，systemd `WorkingDirectory` 必须与上述固定目录一致。
7. 数据库必须是官方 MySQL 8.x（不接受 MySQL 5.7、MariaDB 或未知版本）；迁移预检会在读取迁移历史或执行任何 DDL 前查询并校验服务端版本。
8. Agent 与 Console 的运行环境必须注入同一份非空 `CONSOLE_AGENT_SIGNING_SECRET`，且与 `AGENT_INTERNAL_API_TOKEN` 分离。发布脚本不会生成、读取或打印这两个值；缺少签名密钥时管理员命令、事项审批和账号管理会显式返回 503/403。

## Console 独立数据库账号

当前 ECS 数据库身份为 Agent `agent@%`、Console `console@%`。Console 独立配置由 `/home/boyce/console/.env` 和既有 bootstrap 加载；已安装的 `/etc/systemd/system/console.service.d/60-database-account.conf` 通过 `UnsetEnvironment=DOCFLOW_MYSQL_USER DOCFLOW_MYSQL_PASSWORD` 清除 Agent EnvironmentFile 中可能残留的旧 Console 身份变量。源码发布不得覆盖这份运行配置，也不得把 Console 自动改回旧账号或 Agent 账号。

用户名、权限和服务状态可以核验，密码与凭据文件内容不得输出或进入发布包。数据库迁移/账号调整后分别验证两个服务的真实连接，尤其是 Console 对运单库和财务库跨库视图的访问；只验证 Agent 连接不能发现 Console 权限缺失。切换记录和恢复顺序见[分库说明](../../docs/database_domains.md#当前数据库连接身份)。

## 源码白名单

发布包只从已核验 SHA 的 Git 树读取普通文件，再按 Agent、Console、Shared 明确白名单构建。未跟踪文件即使位于项目目录中也不会上传。

Agent 入口依赖的顶层组合模块 `release_composition.py`、`release_channels.py`、 `business_composition.py`、`waybill_order_composition.py`、`harness_composition.py`、`customer_service_ai_composition.py`、`receipt_share_composition.py` 、`wechat_bot_composition.py` 与 `voice_composition.py` 必须随包发布；发布边界测试会沿 `main.py` 的本地顶层导入检查白名单，防止源码测试通过但安装后缺少启动模块。

Console 顶层模块只发布 `$ConsoleFiles` 中的文件。新增路由依赖的模块（包括延迟导入和专线拍照、导入、裁正、运单逻辑）须同步入列。发布后验证已部署模块能导入，并检查 `/line-camera` 和未登录业务接口的权限响应。

当前 V2 源码还要经过精确过滤：`scripts/release_scope.py` 的显式包清单决定发布 `service_v2_plugins/` 下的哪些包、`_shared/` 及根说明文件；构包后与远端编译前再次核验集合（`verify-staged`），缺包或出现未知目录均失败。

以下内容始终排除：

- `.env`、凭据、Cookie、Token、登录态文件；
- 虚拟环境、日志、缓存、运行态和临时文件；
- 财务 `metadata`、业务表格/PDF、数据库文件、OCR 原图和输出报表；
- 压缩包和其他生成物。

Console `static/` 下已纳入 Git 的面单 PNG 属于明确静态资产例外。

## 压缩传输与计时

发布预检、白名单枚举、依赖预览、指纹计算和构包统一使用 `git --no-replace-objects`。列出文件（`ls-tree`）和读取文件内容（`cat-file --batch`）都按指定提交的原始对象执行。缺少所需对象时中止，不能用 `refs/replace` 或工作区文件补足。此选项只对本次 Git 调用生效，不改本地引用、指纹算法或历史摘要。

发布器将白名单清单交给同目录的 release_archive.py。WSL 通过 Git 批量读取已提交内容，验证插件范围，计算指纹并生成一次 gzip 压缩的 tar 文件。默认向马来西亚发送差分，无缓存或差分不更小时发送全包。北京接收重组后的完整压缩包，核对压缩摘要与本机原始 tar 的 SHA-256。每个目标预留独立的远端私有目录。解包时核实实际传输的压缩包 SHA-256，仅允许相对路径的普通文件且要求三个清单与实际成员完全相符。验证通过才运行远端脚本，上传失败、成员异常或校验失败不会停服务或更新本地发布状态。传输异常时先核实该次暂存目录，不得批量清理。

本地 agent/deploy/state/publish_timings.jsonl 每次记录脱敏的 SHA、目标、状态、总毫秒数、文件数和包大小。remote_total 包含远端子阶段，不能重复相加。Agent 日志 release_phase 记录启动和激活各步骤的耗时、编排与记忆及工作流资源连接的查询计数和累计查询毫秒数。嵌套阶段独立计数，计时有包含关系。业务暂停从停止接收业务到激活成功单独统计，受保护写等待、环境重建和实际 DDL 另列。连接检查不生成发布历史。 同步按模式写入 `publish_timings_normal.jsonl` 和 `publish_timings_emergency.jsonl`。上传前限定两次 Tailscale ping，只记录直连、中继或未知，以及上传速率。单次探测不代表长期链路表现。`release_transport` 显示所选链路，`v4_input` 的 `kind`、`bytes` 和 `archive_bytes` 分别显示实际传输类型、本地发往 B 的字节数与原压缩包大小。

在仓库根目录运行 `python -I -B agent/scripts/summarize_release_timings.py` 读取本地计时总表，只输出汇总。不要拼接正常、紧急和预演分表。按完整记录去重，不按 SHA 合并同一版本的失败和重试。退出码 2 表示计时文件缺失或无法安全解析。分组保留操作、模式、实际策略、结果、探测路线、传输方式、执行范围。历史未记录的字段保留 unknown，无法用旧 SHA 推断发布模式。

- `target`、`strategy` 是调用参数。另记 `effective_strategy`、指纹解析后的 `selected_targets` 和远端已确认的 `completed_targets`。准备、跳过、失败、回滚、恢复与预演均不得计为普通发布。回滚读取实际交接范围。历史成功记录缺少范围时使用已记录的 `sync_scope` 阶段判断。远端结果不明时先按实际交接记录核实，不能用本地统计判定业务执行权。
- 直传的 `upload` 成功后才记录文件字节。速率按本次所有成功直传的总字节和总耗时计算。多个目标共用一份压缩包时，包大小只计一次，成功传输的字节逐次累加。远端账号与目录检查、父目录准备和专用目录创建合并在同一次 SSH 调用中，仍逐项成功后才能上传。[异地构建](v4/README.md#两段传输的观测口径)另列真实差分和两段接收校验。
- 同一发布多目标顺序执行时，按实际选定的目标组合分组。后续目标失败仍保留原组合，完成列表单独记录。同名阶段按本次总耗时统计。阶段可以缺失，不能补零。每组每项独立统计样本数、中位数和范围，至少 20 个样本才计算 P95，否则返回 null。总耗时、远端总时长、交接和分段存在包含关系，不得相加。阶段定义见[双槽手册](slots/README.md#交接观测)。已完成的双槽发布和回滚另列 `missing_handover_samples`。组内缺少任何一次交接耗时就不报告该项 P95。
- `slot_transaction` 记录远端核实的事务终态。独立恢复至旧槽记为 `restored`。切换已完成、激活后内存跌破保护线或采样失败时，保留已确认版本及完成范围，结果记为 `completed-memory-warning`。先核实内存、路由和持锁者，禁止为补记成功而再次发布。两类结果均不计入连续正常发布。

## 原单服务维护流程（双槽已接管时禁用）

以下原单服务流程仅适用于明确授权的 `-Strategy maintenance -MaintenanceWindowConfirmed`。双槽安装后禁止直接覆盖运行服务，按[接管与退出步骤](slots/README.md)操作。

1. 先通过 Tailscale 校验 SSH 主机身份、远端用户和两个服务工作目录，再检查 Git 工作区和远程提交。
2. 检查本地 Agent 已停止。
3. 校验 SSH 主机密钥、远端用户和 systemd 工作目录。
4. 在项目内 `.task_tmp/` 构建白名单暂存包，上传到 `/home/boyce/.boyi-deploy/release-*`；Agent 与 Console 独立发布时各自使用唯一 stage，避免前一服务保留的回滚包阻断后一服务。
5. 在本次 `/home/boyce/.boyi-deploy/release-*/_rollback/` 内建立当前受管源码、发布清单、unit 与旧虚拟环境引用的精确回滚包。
6. 先用 `scripts/release_scope.py verify-staged` 确认 staged 插件源码只含显式清单包，再对远端暂存包执行 `compileall`；存在 SQL 迁移时必须找到受支持的 `--check` 迁移预检入口，并在任何 DDL 前验证官方 MySQL 8.x。
7. 只有 shared、数据库 migration、任一依赖清单或迁移运行器发生变化时，才分别计算 Agent、Console `requirements.lock` 的 SHA-256 并生成联合哈希。两个服务共用唯一的 `runtime-deps-<联合哈希>` 环境；标记和两份锁校验均一致时只读复用。仅在目标目录不存在时独占新建并安装两份锁的并集。未验收或校验失败的同名目录留待隔离重建，回滚不删除共享环境。Agent-only 与 Console-only 不构建、不切换共享虚拟环境。
8. 包含 Agent 的路径在停服务前检查正在运行的插件调用：存在 `PROTECTED_WRITE_RUNNING` 时每 15 秒复查、最多等待 10 分钟，等待过则重新检查写入定时窗口；其他检查失败或超时仍立即失败，停服务后的复核不等待。Console-only 只停止 Console；Agent-only 只停止 Agent；shared/migration 才同时停止两个服务。每条路径都先确认自己负责的 unit 已退出，未选中的服务不停止、不重启。
9. 按 `.deploy-source-manifest` 同步源码，只删除上一版清单中存在而本版已移除的文件；不递归删除未受管业务数据。
10. shared/migration 路径先执行版本化迁移，再安装两个 unit 并按需原子切换共享虚拟环境；Agent-only/Console-only 只安装自己的 unit，且不执行迁移。包含 Agent 的路径写入 `runtime/release_sha` 与本次插件存储环境文件，并创建仅属于本次 SHA 的 release hold；Console-only 不创建或消费 Agent hold。
11. 每条路径只健康检查本次重启的服务：Agent `/health` 必须返回本次 Git SHA，Console 首页必须可访问。shared/migration 额外执行 Agent/Console 签名身份联通和依赖哈希检查；包含 Agent 的路径通过签名激活端点恢复 Direct 新调用及 Scheduler；激活前签名健康检查要求 Direct 调用为零。维护暂停期间跳过的定时调用不会在激活后自动补跑。
12. 提交点之前失败时，只停止和恢复本次路径负责的服务、源码、unit 与发布清单；shared/migration 才恢复两套运行时和共享虚拟环境。包含 Agent 的路径仍保留受保护写检查、release hold 和两阶段稳定健康回滚；shared/migration 额外保留 migration checksum 与数据库恢复门禁。Console-only 不触碰 Agent、插件或数据库。所有路径的回滚材料仍位于本次 stage，删除安全边界和失败保留语义不变。
13. 健康检查成功后仍保留本次远端暂存树、精确回滚包和上一版虚拟环境，直到定时自动化、财务、每日应签与客服问题件完成业务验收。清理必须是验收后的独立、有界管理动作，不得由发布成功路径自动执行；数据库快照同样保留到验收结束。

业务代码频繁提交时，发布只同步受管源码并重启受影响服务，不会重新创建虚拟环境，也不会重复下载 OCR、OpenCV、Playwright、pandas 等依赖。锁文件变化归入 shared 路径，才承担完整依赖安装成本并协调两个服务。

`/health` 是公开的精简存活接口，只返回状态和 `release_sha`。详细组件状态位于带 `X-Agent-Internal-Token` 的 `/internal/v1/health`。

## 回滚材料清理

双槽使用[发布后清理](slots/README.md#发布后清理)。保留当前组合和最近一次完整回滚。更早版本无进程或配置引用才可自动清理，旧页面资源从退役起至少保留 7 天。飞书和微信按[独立目录手册](slots/GATEWAYS.md)维护。日常发布不会重启接收器。

以下仅适用于原单服务维护发布。成功发布后保留的回滚材料在业务验收后经用户明确同意，作为独立的有界操作清理。

- 删除对象：`/home/boyce/.boyi-deploy/release-<sha>-<时间>/`（每次发布的暂存树及其中 `_rollback/` 精确回滚包），以及 `/home/boyce/.boyi-venvs/` 下不再被任何服务引用的旧 `runtime-deps-<hash>` 环境。
- 保留对象：Agent/Console 当前使用的环境（`readlink -f /home/boyce/agent/.venv` 与 `/home/boyce/console/.venv` 指向的目录）、`.boyi-deploy/release.lock`、`receipt-share.fingerprint`，以及 `agent/runtime/migration-backups/` 下迁移导出的业务数据文件（不是回滚包）。
- 删除前确认没有发布在进行、旧环境未被引用；只按上述精确路径删除。删除后核对 `/health` 的 `release_sha`、两个服务 `active` 与 Console 登录页 200。
- 删除后对应版本不能再一键回滚，出问题只能向前修复。2026-11-15 已按用户要求删除当时全部 39 个回滚包和旧环境 `runtime-deps-a23cd…`。

双槽 v2 的就绪记录、依赖目录、历史绑定和离线制品不在上述原单服务清理范围。禁止只凭两条原站链接或文件年龄推断环境闲置。还须核实当前组合、上一完整组合、运行与预备进程、两个渠道的已准备包和下次启动配置。

## 发布范围

[同锁多构建与重建](slots/README.md#同锁多构建与重建)沿用原站管理解释器及历史 v1 目录。默认策略只读复用。切换 v2 之前需单独核准离线制品并完成启动器与两代控制器过渡。策略变化即使没有业务源码或锁的变化也必须发布 shared。维护入口只处理原 v1 目录，不能用它构建、修补或换绑双槽 v2。

维护脚本通过 `verify_locked_environment.py --check-pair agent/requirements.lock console/requirements.lock --python-version 3.10` 一次验收同一环境中的两份锁，保留版本、延迟导入和 `pip check` 门禁。两端独立环境的 CI 仍分别执行原单锁命令。双槽及历史版本处理见[双锁与环境验收](slots/README.md#双锁与环境验收)。

出现 `slot_independent=unverified` 且交易已完成时，记录新版本和登记摘要，按 `completed-independent-warning` 单独核对回单站及渠道。若同时有内存告警，计时结果优先标为 `completed-memory-warning`，两项证据均保留。禁止重复发布或自动回退。

自动模式的只读检查和正式发布均使用 Git 对象，与线上两个服务各自的版本及完整指纹比较。纯说明文档不触发自动切换。只在比较时换回对应线上版本的说明文件摘要，构包、校验和登记仍使用完整清单与原始摘要。缺少 Git 对象或注册表变化时中止，不能猜测线上版本。

[发布清单](release_archive.py)将 `agent/docs/` 和 `agent/deploy/` 下的 Markdown、Agent 和 Console 顶层的 `AGENTS.md`、`CLAUDE.md`、`README.md` 以及 `agent/agent/`、`agent/tools/`、`agent/feishu/` 下的两份指令文件视为说明资料。提示词、知识、业务手册、插件目录（含 README）、静态资源、迁移和共享代码仍参与指纹比较。显式指定目标时仍会请求发布相应服务。

例如只改 `agent/docs/finance_module.md` 时不切换。若还改了 Console 页面且没有其他运行变化，则仅切换 Console。候选服务开始前检查[分范围预算](slots/README.md#启动内存)。交接受阻时，先查看 `slot_failure` 的服务、动作、原因和已知计数，再核验当前槽位、执行锁和实际路由，不能依据失败码自动重放。


默认 `-Target auto` 使用三个独立指纹：Agent、Console、shared/migration。shared 指纹包含
`shared/`、数据库迁移、迁移运行器以及两边依赖清单；只要它变化，`auto` 就优先选择 shared
协调路径。显式 `-Target agent` 或 `-Target console` 若检测到未发布的 shared/migration 变化会
失败关闭，必须改用 `-Target shared`，不能用窄目标绕过迁移或共享依赖发布。

需要显式目标时，使用上面的完整命令并调整 `-Target`：

- `shared`：协调发布 Agent、Console 和共享变更；`all` 为兼容别名。
- `agent`：只发布 Agent。
- `console`：只发布 Console。

通常使用 `auto`。共享变更存在时不能用较小目标绕过迁移或依赖更新。

发布入口拒绝 `-SkipRestart` 和 `-SkipHealthCheck`。下文 hold 仅适用于原单服务维护流程。

迁移后启动失败而旧运行器禁止恢复时，保持两个服务停止和原发布 hold；修复版本走同一 shared 发布流程，额外传入 `-RecoverReleaseHoldSha "<失败发布的40位SHA>"`。发布器持有远端发布锁，仅在原 hold 的身份精确匹配、Agent/Console 均为 inactive 且主进程与控制进程均已退出时原子接管 hold；全程不删除 hold 或启动旧运行器。仍执行全部备份、写入静止、迁移和健康检查。再次失败继续保留 hold 与新旧恢复材料，不自动开放原先已暂停的服务。

先核实实际暂停标记，不能仅根据失败提交推断 hold 仍存在。若回滚日志为 `DATABASE_VERSION_NEWER` 且发布器已清除其自身 hold，两服务仍停止时应使用普通 shared 前向发布；此时传入 `-RecoverReleaseHoldSha` 会因缺少可接管标记而失败。

启动和健康检查读取插件历史时，代次及其 coeffect/effect 日志在同一事务批量读取；没有活动租约的代次不重复加载完整执行快照。所有历史代次、未知写和激活日志校验继续保留，发布启动健康检查时限不变。回归入口为 `tests/test_generation_listing_queries_mysql.py`。

插件进程注册恢复与代次健康检查分别使用单次只读事务，复用连接及一致快照，结束后立即释放；不会跨检查缓存业务状态。写操作继续使用独立提交事务，后续读取必须看到已提交的新配置。这样避免为每个历史代次重新连接 MySQL，同时保留全部租约、未知写和代次完整性检查。

Agent 持有独占租约且尚未开放业务时，在同一条查询内检查未结束调用、活动代次租约和已开始的写回执。三者都为空才跳过历史更新扫描，任一存在即执行原有完整中断结算事务。此检查独立于发布前后的受保护写入核验。

固定路由启动时只批量读取审核清单内的资源并校验摘要。缺失或路由标识不符时单独回读，保留管理员配置。服务注册恢复和健康检查各用四次批量查询读取全部项目的代次、依赖、效果和激活日志，逐项目校验。每个项目的配置、策略和运行时读取在独立快照内完成，写入和恢复前释放快照。

发布暂停期间，停止或暂停的调度器每次严格刷新都从连接池独立读取最新任务并完整校验。仅当任务集合、回调绑定、参数、代次、触发器和运行选项全部一致时保留原任务及下次运行时间。出现差异时走原有完整重建与失败恢复流程，最后一个项目更新调度门禁后再严格复核一次。正常运行期间的刷新方式不变。

已绑定 automation_id 的定时注册直接采用既有插件并发及错过执行策略，不再为每条定时重复查询插件能力目录；实际触发仍经原可信插件入口复核代次、配置和权限。普通工具的能力读取及财务特殊策略不变。

本地范围状态保存在忽略目录 `agent/deploy/state/publish_state.json`。本地上传临时目录在完成后清理；远端当次暂存目录及其 `_rollback` 精确恢复材料在成功发布后保留到业务验收结束。删除 stage 之前发生的回滚失败必须保留该目录并输出 `rollback_incomplete ... recovery_material_preserved=1`；若最终 stage 删除已经开始后失败，则输出 `rollback_cleanup_incomplete ... recovery_material_state=unknown verify_required=1`，不得未经核验声称唯一恢复材料仍完整。

## Nginx 边界

- 正式入口：`https://boyi.homes`
- Console 和 Agent 均只监听回环地址，公网不得直接开放 `8765` 或 `9000`。
- Nginx 配置位于 `deploy/nginx/`；发布脚本只同步源码，不自动修改 `/etc/nginx`、证书或安全组。
- 系统配置切换必须单独备份并通过 `nginx -t` 后执行。
