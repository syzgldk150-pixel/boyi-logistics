## 每日应签源码归属

自提/分批选择上限来自已持久化预览的 `selection_limit`。问题件查询绑定插件完整计划，统计的分批快照和表格由插件生成。Host 不重算分类、说明、批量或日期切块规则，升级顺序见 `service_v2_plugins/README.md`。

数据库迁移 055 将实体拆为 `agent_db`（运行/配置）、`waybill_db`（平台分表的运单/回单）与 `finance_db`（财务）。部署期备份并核对分表原文、行数及金额，运行库保留不存数据的显式视图；激活前失败按原数据核对后回退。后续 DDL 与备份必须覆盖三个库，详见 [分库说明](../docs/database_domains.md)。

当前 ECS 数据库连接身份为 Agent `agent@%`、Console `console@%`，两者分别核验三个库的实际权限；旧 `n8n` 不再是 Console 连接配置。Console 独立凭据及 systemd 继承处理见 [分库说明](../docs/database_domains.md#当前数据库连接身份)，不得在发布时覆盖为 Agent 或旧账号。

每日应签业务规则、采集和渲染位于 `agent/service_v2_plugins/sync_daily_should_sign_v2/payload/business/`；`agent/tools/daily_sign_store.py` 仅持久化和回读核验，`agent/tools/daily_sign_values.py` 仅数据规范化。

# 物流 Agent 系统

每日应签顺延规则的唯一来源是当前 V2 插件 `payload/business/daily_sign_rules.py`。插件明确提交问题件完整性、截止时间与顺延判断，Host 只验证并保存这些事实，不维护类型清单。具体业务规则与回归见[维护说明](../docs/identity_and_unified_chat.md)。

迁移实测补充：每日应签业务字段投影、Service V2 零写入完成和韵达 INMS 登录初始化见 [维护说明](../docs/identity_and_unified_chat.md)。原失败记录保留；无写入完成仍要求真实来源证据，不伪造写入回执。

每日应签来源失败的运行记录回读由 `automation_plugins/daily_sign_failure_proof.py` 核验，经 `business_failure_proof.py` 同时供执行器和结果核验器调用；禁止把失败记录提升为业务成功。历史问题件分段读取与回归见上述维护说明。

插件内部配置字段（代码拥有字段）由 `automation_plugins/code_owned_fields.py` 按插件身份声明，目录及设置页不展示、保存时拒绝浏览器注入；2026-12-04 迁移 102 退役最后一个采集器后当前清单为空。回归见 `tests/test_automation_plugin_code_owned_fields.py`。

AI 精确运行查询只读取 Invocation；寄件回读按业务日期隔离；V2 实例按声明平台展示。实现与回归边界见 [维护说明](../docs/identity_and_unified_chat.md)。

Service V2 扫描按目录验证的 `super_admin_upload/builtin_bundle` 来源识别，首次 Direct Invocation 执行只读预览，正式扫描仍要求精确预览绑定；预览查询和确认不得进入其他插件类型。详见 `../docs/plugin-platform-v2.md`。

## 当前身份与统一对话边界

发货吨位通过 `plugin_core_adapters/shipment_source.py` 从现有宿主用途唯一账号读取真实完整寄件快照，复用 `waybill_query.collect_ronghui_day`，在 `harness_composition.py` 内登记账号读取生命周期；不新增账本或借用显示重量。计费公斤、开单日期、作废消失、网点复核与验收边界见 `../docs/shipment_knowledge_queries.md`。

Agent 只运行 Service V2：启动按持久 committed generation 恢复 V2 注册，插件目录、执行和调度只投影 `runtime_model=SERVICE_V2` 的实例。V1 运行时、迁移配对、签名发行和 Windows Worker 已于 2026-10 删除；迁移 064 删除了数据库里的旧插件行与旧表，数据库约束只允许 Service V2 版本。详见 `../docs/plugin-platform-v2.md`。

插件清单保存与审计脱敏分离；迁移 048 精确修复统计 V2 已知清单字段损坏，细节和真实数据库回归见[维护说明](../docs/identity_and_unified_chat.md)。

身份与统一对话：`shared/identity_permissions.py`、`shared/identity_repository.py` 是共同权限来源；飞书、微信与后台 AI 助手（`Actor.channel="agent"`）用身份的机器人组，Console 签名的页面接口用后台组；`agent/identity_access.py` 检查实际入口和插件模块。`harness_composition.py` 为后台与飞书注入同一个查询与插件服务，`agent/channel_chat.py` 只做渠道转换。微信个人号设备由 `agent/wechat_bot/`（iLink 客户端、令牌、扫码绑定、长轮询）实现，`wechat_bot_composition.py` 把它接入飞书处理链；顶层组合模块须在 `deploy/publish_to_ecs.ps1` 的 `$AgentFiles` 白名单中。迁移 047 为发布期核心迁移，不能仅回退旧源码。 细节见[维护说明](../docs/identity_and_unified_chat.md)。

V3.2 维护边界以 [../docs/low_maintenance_v32.md](../docs/low_maintenance_v32.md) 为权威索引：所有插件都是功能插件，统一在自动化页（迁移 102 起主程序不再接受采集器包）；AI contribution 可选；账号引用及平铺常用参数使用宿主简单设置；历史包回退须有本实例已提交版本证据。局部入口见 `agent/scripts/plugin_maintenance.py`（仓库根相对路径），整轮入口为 `agent/scripts/accept_low_maintenance_v32.py`。

> Agent 提供业务接口、独立插件执行、账号会话及共用 AI 对话服务；Console 提供录单、查询和管理页面。OCR 属于运单录入功能，货拉拉业务接口尚未完成接入。
> 当前架构见 [业务接口与独立插件调用](../docs/architecture_direct_invocation.md)：最小 Agent 仅接已注册接口、开放插件和显式分析，不新增模型框架。


---

迁移 `051_separate_boyi_waybills.sql` 建立独立 `boyi_waybills` 表并事务迁移历史手工单，保存完整字段及 ID；Console 的博益开单仅写该表。

迁移 `050_normalize_local_waybill_dates.sql` 仅将历史手工/OCR 运单日期统一为 ISO 格式，保留单号、金额及其他业务字段；用于修复寄件日期查询漏单。

## ECS 发布入口

- 开发与发布统一使用 `main`。正式发布前确认工作区干净、HEAD 与 `origin/main` 一致。回滚和终态恢复按[双槽交接历史](deploy/slots/README.md#回滚与终态恢复)核实当前及上一完整组合。证据不一致时禁止写入新交接或报告成功。已接管的双槽仅在[独立回单站隔离检查](deploy/slots/README.md#独立回单站)通过后才能使用新增的 Agent 依赖，不修改原服务环境。

- 发布连接默认使用 Tailscale `boyce@100.107.181.3`；SSH 与 SCP 均以 `HostKeyAlias=123.57.106.70` 校验既有服务器身份，不连接旧公网 SSH。`deploy/publish_to_ecs.ps1 -CheckConnection` 只核验连接、身份和两个服务工作目录，不构包、上传或重启；正常发布也先执行同一预检。

- 默认 `-Target auto` 按当前双槽指纹选择 Agent、Console 或 shared，两个服务均变更时整批交接。详见 [双槽流程](deploy/slots/README.md)。`-Target all` 仍是 shared 的兼容别名。
- `-CheckOnly -Target auto` 预览[当前组合到候选的依赖差异](deploy/slots/README.md#候选依赖差异)。正式发布按当前两端各自的 SHA 在锁内复核，原站增补门禁和上次完整组合的回滚核验保持独立。
- `-CheckOnly` 只读检查。缺少基础设施、业务未完成、消息交付不明、余量不足或版本不兼容时停止，禁止自动降级。首次接管和维护停服必须另有明确窗口，禁止跳过健康检查。独立接收器的旧版故障标记须通过[在线归档升级](../docs/v4_channels.md#接收故障归档)核实，禁止直接清位、改回执或重放。
- 用户说“紧急发布”即授权本次放宽计划时间，预检和发布都加 `-EmergencyUserAuthorizedScheduledWindowOverride`，双槽计划保护缩到前后各一分钟。门禁、受保护写、备份、真实锁与回执检查保持不变，详见 [ECS 发布手册](deploy/publish_to_ecs.md#紧急发布)。普通发布仍走 `-Target auto`。
- 生产控制台固定入口为 `https://boyi.homes`；Nginx 配置、ACME 启动配置和续期 reload 钩子统一维护在 `deploy/nginx/`，公网不得直接暴露 Console `8765` 端口。
- 数据库结构由 `migrations/` 的顺序 SQL 和 `scripts/run_migrations.py` 管理；运行期模块不得新增 `CREATE TABLE`、`ALTER TABLE` 或吞掉迁移异常，详见 `docs/database_migrations.md`。
- V3.2 扫描未知写恢复使用 041 的原快照 journal 和日期所有者 CAS；核心/数据库更新、保留与回滚边界见 `../docs/scan_recovery_v32.md`。
- 生产库为阿里云 RDS，binlog 保留期由 RDS 实例参数固定为 30 天（2026-10-07 核实 `binlog_expire_logs_seconds=2592000`）；迁移 `032` 只校验该参数且不扩大应用数据库账号权限。`deploy/mysql/zz-boyi-binlog-retention.cnf` 只适用于自建 MySQL（原 ECS 本机库已于 2026-09-28 退役）；禁止直接删除 binlog 文件。
- 核心发布在 WSL 从已核验提交生成白名单、文件指纹和单个压缩包，北京校验 SHA-256 与清单后再执行远端发布。按目标保留回滚材料；计时只记录阶段、耗时和计数，不记录 SQL、业务参数或凭据。
- 统一使用 PowerShell 7 的 `agent/deploy/publish_to_ecs.ps1`。依次运行 `-CheckConnection`、`-CheckOnly -Target auto`、`-Target auto`。预检和发布按同一范围比较，纯说明文档不触发自动切换。紧急授权仅缩短计划窗口。禁止为满足内存门槛重启或停服。资源不足时保留旧服务并中止，任何另行重启或停服必须事先取得用户明确确认。
- [V4 协同发布](deploy/v4/README.md) 普通和紧急双槽发布默认经马来西亚 B 增量传输，故障中止，不自动直传或停服。用 `-TestV4Transport` 隔离演练。Windows 固定身份的 OpenSSH 负责两端控制。B 只接收 Git 白名单与内容缓存，北京核验 WSL 原始 tar 摘要后才能暂存。两机时间无可靠证据或误差界达到一秒即阻断。生产渠道、客户资料和运行态始终留在北京。
- 双槽预热前，目标和在用组合各用自身的 Agent 迁移器及解释器只读核对账本，均须零待执行。跨 149、150 按[迁移与回滚验收](deploy/slots/MIGRATION_ROLLBACK.md)先准备经评审的相邻过渡版。禁止双槽执行 DDL 或改写已安装版本。
- 未安装双槽时，`-CheckOnly` 可使用与本地 HEAD 一致的已暂存版本只读检查在途任务。终态任务收尾即退出，不核对历史业务结果，不删除记录或自动重放。详见[在途任务检查](../docs/v4_history.md)。
- [执行历史清理](deploy/retention/README.md) 每日 03:30 只精简到期详情，保留防重标识、未知写回执与租约及业务所需证据，不改变任务状态。
- 发布白名单必须包含受管的 `migrations/` 和 `scripts/`，但不得递归发布业务数据、凭据或运行态目录。
- `scripts/scheduled_write_window.py` 是发布前的定时写窗口只读检查（`scripts/run_migrations.py --check-scheduled-write-window`，输出 `scheduled_write_window=ok checked_schedules=N`）；`run_migrations.py` 仅通过脚本同目录 exact-path loader 加载它，loader 必须完整恢复临时模块及 `shared` 命名空间，禁止裸导入或修改全局 `sys.path`。
- 定时写窗口只读取 Service V2 项目的 `automation.<automation_id>.run` 计划：每个启用项目必须精确绑定当前 committed generation、`PROJECT_FULL_AUTO` 项目策略与 generation 中的治理动作类型，并复用仓库的 scheduler contribution 解析（要求唯一启用且存在编译契约）；宿主当前时间点与已提交代次的定时行必须完整一致，间隔定时包含完整时段与结束整点，只对外部写、财务写和破坏性动作建立发布窗口，结构或绑定不闭合时 fail closed。紧急计划窗口覆盖只能由本地显式 `-EmergencyUserAuthorizedScheduledWindowOverride` 开关发起，远端仅接受代码内固定授权参数；该覆盖只跳过两次计划任务临近时间检查，必须额外先证明 protected writes 为 0，且不得旁路其余预检、备份、服务静默、回滚或健康门禁，并记录 `residual_race_user_authorized=true`。
- 插件安装与运行目录由发布写入的 `BOYI_AUTOMATION_PLUGIN_ROOT`（服务器固定 `/home/boyce/.boyi-automation-plugins`，安装版本在 `installed/`，运行态在 `runtime/`）与本次 `BOYI_AUTOMATION_PLUGIN_RELEASE_SHA` 决定，`automation_plugins/release_config.py` 缺任一值即拒绝启动；回滚恢复上一份环境文件，不移动已安装的插件版本。发布器本地异常提示只能要求复核远端 stage，不能在未读取远端状态时声称恢复目录仍然存在。
- Agent 依赖以 Python 3.10 的 `requirements.txt` 和精确 `requirements.lock` 为准。Agent 与 Console 每个组合共用同一受管环境，逐锁核验精确版本和实际运行能力。同一阶段对该环境执行一次 `pip check`，不同阶段与组合独立复验。双锁联合摘要保留 v1 算法。按[同锁多构建与重建](deploy/slots/README.md#同锁多构建与重建)先完成兼容过渡，v2 只允许按核准清单在全新最终路径构建并原子绑定。同 SHA 禁止换绑，复用与回滚只读。构建策略变化须共享发布。已启用 v2 后按[引导升级顺序](deploy/slots/README.md#v2-引导组件升级)核准新旧整套身份和两端控制器，默认只允许完全一致的引导。更换 Python 前按[迁移方案](deploy/slots/PYTHON_MIGRATION.md)隔离验证两套控制器、插件和独立服务。维护回退使用当次暂存目录中的精确材料。[双槽发布后清理](deploy/slots/README.md#发布后清理)保留当前组合、最近一次完整回滚及依赖，旧页面静态资源在代码退役后至少保留 7 天。清理须在移出前和隔离后核实原目录身份与清单，异常保留现场，不重发。维护备份与数据库快照另行处理。[独立接收器](deploy/slots/GATEWAYS.md)不随核心更新或重启，重启及停服须提前确认。新旧布局均须证明下次启动的 unit 和环境。独立包按受审摘要核验双锁精确版本并在包外保存原始锁，引用清点只读。提交前执行 Ruff、工具清单、仓库卫生、内部 API 契约和运行时导入边界检查，GitHub Actions 会独立验证 Agent 与 Console 的锁文件。

## 本地 WSL 与 ECS 运行隔离

- ECS 是飞书机器人、定时任务和生产自动化的唯一长期运行源；本地 WSL 只用于开发调试和临时验证。
- 本地 WSL 启动 `agent` 或飞书 WebSocket 只允许在测试窗口内运行，测试完成后必须停止，避免与 ECS 同时消费飞书消息。
- 执行“同步 ECS”“发版”“发布到 ECS”“部署到 ECS”前，先确认本地 WSL `agent` 已停止；常用检查是 `curl http://127.0.0.1:9000/health` 不再返回本地实例，必要时执行 `tmux kill-session -t codex-agent`。
- `/health` 只用于存活与发布 SHA 校验；排查组件、实例和工具状态时使用携带内部 Token 的 `/internal/v1/health`，不要把本地 MySQL/TMS 状态误判为 ECS 状态。

## 生产数据库访问约束

- 生产库是杭州 RDS 的公网 TLS 端点，ECS 在北京：2026-10-07 实测单条语句往返约 35.7ms，新建 TLS 连接约 0.27s。任何"每次调用开连接"或"逐行一次往返"的写法都会被成倍放大，详见 [RDS 迁移说明](../docs/mysql_rds_migration.md#跨地域访问的性能约束)。
- 插件调用热路径不得为不变数据重复开 Unit of Work：`automation_plugins/capability_proxy_v2.py` 按调用 lease（automation_id/plugin_id/generation/lease_id/version）缓存已校验的 Service V2 清单，缺少 lease 身份时才逐次读取。
- `executemany` 的 INSERT 在 VALUES 中只能使用占位符，常量也作为参数传入，保证 PyMySQL 合并为多行 INSERT；`tools/phase7_mysql_store.py` 的结构校验按进程和连接目标只做一次成功校验，失败不缓存。
- 运行时健康检查同样按快照读取：`production.py` 的插件健康让目录、排除项和代次检查共用 `runtime_repository.read_scope()`，`generation.py` 用 `generation_lease_outcomes` 每个项目一次读取活动租约/未知写代次，仅对有活动租约的代次调用逐代次读取；不得恢复按历史代次逐条查询。
- 管理目录摘要逐请求鉴权。公共部分只允许同服务、同角色、同渠道和同模块的已授权请求在查库前成批读取。开始查库即封闭批次，执行、写入、资源列表和个人数据不得合并。见 [主程序 MCP 工具与插件热更新](../docs/mcp-execution.md)。
- 插件目录展示同样按快照读取：`shared/automation_plugin_catalog_rows.py` 在同一只读事务内批量读取项目、配置、计划、当前代次、包版本（当前代次与目标版本），`runtime_repository.py` 优先使用这批数据，批外键才逐条读取；同一读取范围内已编译的目录条目直接复用，权限投影经 `catalog_read_transaction` 复用该快照连接。不得恢复逐项目的包版本查询。业务路径直接调用 `catalog.list()` 时必须包在 `catalog.read_scope()` 内：无快照时每个项目各开一次跨地域连接，2026-10-21 实测 21 个启用实例 36s/76 次连接，有快照 1.2s/1 次连接（寄件补查曾因此超过 30 秒准备上限）。

- Agent 的编排事务与身份检查共用 `shared/connection_pool.py` 的进程级连接池（组合根 `main.py` 显式包装 `_orchestration_connection`，2026-11-13）：只回收事务已结束、自动提交关闭且仍然打开的连接，空闲超 2 秒先 `ping`，空闲 60 秒或存活 10 分钟后丢弃，最多保留 8 个空闲连接；停机时关闭。MySQL 命名锁以关闭连接为释放保底，`acquire_account_execution_locks` 固定使用 `factory.unpooled` 原始连接，不得改用池化连接；新代码不得在池化连接上留下会话状态（会话变量、命名锁、临时表）。回归见 `tests/test_connection_pool.py` 与 `tests/test_connection_pool_mysql.py`。
- 插件设置页（settings-context／settings-assets／settings-resources）用 `PluginCatalog.require_in_one_snapshot` 在一个批量快照内完整校验所需实例（1 次连接，原 `require` 为 2 次），不跨请求缓存校验结果：2026-11-13 实测完整校验计算约 5ms，耗时几乎全在跨地域连接与语句往返。回归见 `tests/test_plugin_settings_snapshot_mysql.py`。
- 插件设置页保存（`save_plugin_settings`，含历史恢复）在新代次提交并生效后即返回，旧代次收尾与依赖插件重试交给 `AutomationPluginManagementService` 的单线程后台收尾（`finish_project_transition` → `drain_predecessors`）；收尾完成前项目为 DRAINING，与旧代次仍有租约时一样不接受新调用，服务重启或收尾失败由启动恢复或下一次协调接着完成。其他插件写操作（升级、启停、卸载、配置与定时保存）先等后台收尾结束（最多 60 秒）。卡片 `/configuration` 与 `/schedule` 按响应的 `generation_ready` 刷新调度，仍同步收尾。准备阶段全部部件一次事务登记、一次事务确认并标记 PREPARED（`reserve_generation_effects`、`mark_generation_effects_applied_and_prepared`），协调、驱动与配置保存用 `require_in_one_snapshot` 读目录。2026-11-25 本地以 35ms 往返模拟：一次保存响应由 17.2 秒降到约 8 秒（后台另约 5 秒），线上改前 20–29 秒。回归见 `tests/test_plugin_settings_deferred_finalization_mysql.py`。
- 插件设置页只读资源池：`/internal/v1/automation/instances/{automation_id}/settings-resources`（超级管理员）复用目录同一资源投影，不编译全部实例。飞书资源名称缓存（5 分钟）过期时，`feishu_resource_catalog.py` 对不同文档最多 6 路并行读取、每个文档只读一次，失败文档只影响其资源。

- 客户共享（回单/签收图/寄件单对外链接，迁移 078–080，2026-11-14 上线；对外页 `https://r.boyi.homes` 由独立只读服务 `../console/receipt_share_server.py`（`receipt-share.service`）提供，见 `../docs/receipt_share.md`）：规则在 `../shared/receipt_share.py`，SQL 在 `../shared/receipt_share_repository.py`，NAS 归档读写在 `../shared/receipt_nas_store.py`，免登录图片来源白名单与抓取只在 `../shared/receipt_image_sources.py`（Console 回单页共用）。拉取逻辑 `agent/receipt_share_refresh.py` 无外部副作用，由组合根 `receipt_share_composition.py` 注入：部署期共享配置文件（默认 `~/.boyi-receipt-share/nas.env`，由入口读取，缺失即功能关闭）、由 `agent/tms_runtime/receipt_share_photos.py` 绑定的只读 MCP 运单照片和取图工具（只读本票返回的地址，保留账号占用与发布排空）、每天 12:00/18:00/23:00（中国时间）定时及有积压时每 10 分钟续跑。只读平台、只写 NAS 与 `waybill_db` 的 `receipt_share_*` 表，不在服务器磁盘落图；平台或 NAS 失败保留链接原内容并重试。Console 经签名的 `/internal/v1/admin/receipt-shares/refresh`（`receipt.share` 权限）触发单条链接刷新。回归见 `../tests/test_receipt_share_*.py`。

## HTTP 安全边界

- Agent 固定默认监听 `127.0.0.1:9000`。
- `AGENT_INTERNAL_API_TOKEN` 只鉴别服务连接，不授予管理员角色。Console 管理员操作和账号管理必须额外使用独立 `CONSOLE_AGENT_SIGNING_SECRET`，把 method、精确 path/query、原始 body 哈希、时间戳、一次性 nonce 与真实 MySQL 管理员会话快照绑定；Agent 忽略请求体伪造的 actor、roles、source 和 authenticated_by。
- 普通 reader 与插件执行适配器为当前工具、target 和必要 action 创建短期能力；工具子进程剥离内部 API Token、Console 签名密钥、会话/Webhook/验证 Token，只能用精确能力访问 `/tms/*`。业务入口不能借宽泛查询能力访问写端点。
- 只有 `/health`、飞书事件入口和带独立 Webhook Token 的 `/webhook/*` 属于公开路径。统一策略在 `agent/http_security.py`，不得在各路由重复实现。
- 所有日志和持久化审计通过 `shared/redaction.py` 脱敏；原始请求体、密码、Token、Cookie 和 Authorization 不得落盘。
- `agent/agent/` 不得导入 `tools` 或 `feishu`；直接工具执行器和飞书告警回调统一在 `main.py` 注入，TMS 会话事件通过 `shared/runtime_events.py` 发布。
- 飞书固定关键词、手动和定时使用受信项目 Invocation；客服、回单、物流和寄件查询使用已注册的 MCP 业务工具。兼容 `/tms/*` 仅接受精确短期执行能力，写动作必须提供稳定请求身份并经过对应业务校验，不绕过宿主能力访问第三方。
- 韵达/融辉活动原页不得在 Console 同源上下文执行。仅独立 origin 的 `yunda_waybill_proxy`、`ronghui_waybill_proxy` 可在已验证 Console principal、精确 `proxy_prefix=/original/{provider}` 和受审路径/写入 allowlist 同时满足时调用；旧 `/ocr/*` live、回单前缀及 `yunda_waybill_entry` 仍固定返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`，不得回退到同源代理。
- 登录/验证码仍走账号管理接口；authenticated 状态只更新会话可用性，不恢复 BLOCKED_LOGIN 历史 Run、不重放原工具。新的业务请求由用户或正常定时重新发起。
- `session_broker.py` 只保留稳定门面；provider 执行、adapter、状态持久化和响应验证分别维护在同目录的 `session_provider_base.py`、`session_adapters.py`、`session_persistence.py` 与 `session_validation_service.py`。`fetch_dispatch` 必须从显式所选账号的已认证会话 `userInfo` 唯一解析站点身份；缺失、多候选或调用参数与会话不一致时显式失败，不得硬编码或回落到默认站点码。
- 内部健康接口只读取 `SessionBroker.health_snapshot()` 的无凭据内存快照，不得调用 `describe_status()`、等待 provider/session 锁或触发外部登录态校验；登录态实时验证只属于显式账号操作和 Agent `_monitor_tms_session_alerts` 唯一周期主动检查器，不能阻塞发布身份探针。监控最终结果必须回写 `/admin/accounts` 共享快照，Console `prefer_cached=1` 只能被动读取且即使携带 `force=1` 也不得触发校验；同账号忙锁 `BLOCKED_LOGIN` 只跳过本轮，不改快照、不增加失败计数、不发飞书告警。
- 登录/验证码操作必须在按 `session_profile` 隔离的 staged 子进程中完成，默认 120 秒总期限由 `TMS_BROWSER_ACTION_TIMEOUT_SECONDS` 覆盖；同 profile 登录或业务 Session 打开立即 `BLOCKED_LOGIN`，不同 profile 可并行，旧 token/epoch 结果不得覆盖清空会话或凭据变更。通用 Broker 只核验本地精确绑定且不得联网；普通只读动作直接访问真实目标并由 Session response hook 将登录页转为 `BLOCKED_LOGIN`，受保护的融辉写入只在写回执前执行一次对应 capability 在线鉴权。后台 `validate_health_matrix()` 逐 capability 使用真实只读探针；没有安全探针的写能力必须明确 `UNKNOWN`，监控结果不修改业务 gate。
- 新内部路由只能加入 `/internal/v1/*` 并返回 `ok/data/error`；旧路由只作为已鉴权的 deprecated 兼容层，不得新增调用方。

## 直接调用与插件运行时

- 启停由 `main.py` 的退出栈管理，数据库、插件、调度及消息渠道分别在 `database_composition.py`、`plugin_composition.py`、`scheduler_composition.py` 和 `channel_composition.py` 组合。Agent 须独占运行库对应的 MySQL 命名锁，清理中断调用前复核所有权，停服排空后释放。财务仓储只接收关闭自动提交的连接。

- Webhook/Event 状态中的所有 `READY` 简称都必须解释为“持久注册与当前进程可信 `ServiceV2ManagedIngress` 绑定同时有效”的离线 backend；未绑定调用返回 `PROJECT_RUNTIME_PROJECTION_STALE`。该状态不代表公网入口、外部事件源或可靠投递。
- EXT006 的结构边界固定为：`automation_plugins/production_snapshot.py` 只编译闭合 generation 快照，`automation_plugins/production_projection_identity.py` 只维护进程投影精确 CAS 身份，migration 034 的 activation journal/reverse/block 仓储只位于 `../shared/automation_plugin_generation_transition_repository.py`；禁止把这些职责复制回聚合模块。
- EXT007 的 Service v2 离线开发入口固定为 `scripts/service_v2_plugin.py`，源码/打包、报告和真实本地模拟器职责分别位于 `agent/automation_plugins/developer_v2.py`、`developer_reports_v2.py` 与 `developer_simulator_v2.py`，Manifest 编辑器 Schema 位于 `extension_sdk/schemas/manifest-v2.schema.json`，完整边界见 `docs/service_v2_developer_tooling.md` 与 `../docs/plugin-platform-v2.md`。从仓库根目录以 `PYTHONPATH=agent python -m scripts.service_v2_plugin` 运行 `init/validate/package/inspect/permissions/diff/test`；源码根只允许 `manifest.json + payload/`，以及 Manifest 声明时固定的 `settings/` 静态设置页，必须先按名称拒绝敏感候选再读取，ZIP 必须确定性生成且不可覆盖。`validate/inspect/permissions/diff` 只作已验证工件的离线投影，`diff` 不声明项目兼容；`test` 只接受闭合场景并要求真实 `bwrap + prlimit`、无网络、最小环境、一次性本地 capability 和受信系统 Python 3.10，依赖环境未支持时显式失败。该工具链绝不连接生产、安装插件、创建 grant 或改变授权。
- Service v2 可选声明包内 `settings/index.html`，仅在 Console 无同源 sandbox iframe 中经受控桥读写自身配置和不透明绑定；禁止访问父 DOM、凭据或外网。账号引用和平铺常用参数可用宿主简单设置，复杂配置与资源角色仍需专属设置页。设置保存保留调度，调度保存保留业务配置。Harness contribution 可选，AI 只调用当前身份、渠道及实例获准的能力；需要确认的操作由精确预览和确认入口执行。
- `main.py` 为组合根，委托 `business_composition.py` 和 `harness_composition.py` 注入普通业务接口、Agent reader、DirectPluginInvocationService、ResultVerifier、Broker 和仓储。停止时先关闭 Direct 新调用准入并等待实际调用排空，再关闭其他服务。
- 同实例、执行容量或实际资源暂忙时，本次已受理请求在当前进程内最多等待 30 秒，释放后继续，不要求再次提交；等待可取消，总执行容量不增加，活跃请求总量另有上限。超时、过载、停服和明确业务错误仍显式终结；已结束调用、UNKNOWN 和服务重启不自动重放。 幂等请求返回同一 Invocation，不同无冲突实例可并行。Broker 只在实际宿主写阶段按权威物理目标有界协调，读取不扩大成账号写锁；子进程、代次 lease 和回执以 invocation_id 绑定，真实结束后才释放资源。
- `agent/orchestration/` 的持久化只经 `shared/orchestration_repository.py` 的 Unit of Work（自动化项目策略、插件与飞书身份绑定仓储），运行时结构要求位于 `shared/orchestration_schema.py`。工具目录实现、TMS target、飞书 handler 和 Console 代码不得反向导入编排内部实现。
- 自动化插件的通用清单、代际租约、Broker、安装/卸载与 subprocess 路由位于 `agent/automation_plugins/`；已审核 Host 原语的闭合 handler 门面位于 `agent/automation_plugins/host_primitive_handlers.py`，通用参数校验、脱敏与不透明证据编解码集中在 `host_primitive_common.py`，纯动作常量、写边界声明和到货记录校验集中在 `host_primitive_support.py`，不得在动作 handler 中复制；Connector 可调用的 `(operation, action)` 只来自 `automation_plugins/reviewed_primitives.py` 的静态清单（生产启动按它过滤合并后的 handler，缺项启动失败），原语内部命名空间统一在 `agent/connector_namespaces.py`。当前业务源码位于 `service_v2_plugins/`，真实账号会话、浏览器、投影和飞书等闭合底层端口只可放在 `plugin_core_adapters/`（生产绑定在 `plugin_core_adapters/host_primitives.py`），目标 capability 的单次在线鉴权统一由 `plugin_core_adapters/capability_session.py` 提供。插件包不得导入 `agent`、`shared` 或旧 whole-tool 入口；版本切换只把新租约原子指向新 generation，旧租约排空后才删除旧字节；缺少真实页面、独立写后验证或字段来源证据的动作必须保持 fail closed，当前源码归属以 `service_v2_plugins/README.md` 为准，线上状态以真实实例记录为准。
- 现有生产业务的 Service V2 包及 Connector 已实现，业务算法在独立 ZIP 内执行，宿主只提供已审核接口；隔离测试不能替代实际业务验收。
- 历史插件 venv 精简只使用 `scripts/compact_plugin_venvs.py`：默认只读统计，必须在 Agent 已停止且无活动插件执行的维护窗口中显式传入 `--apply`。只允许删除与 `venv/bin/python` 逐字节一致的 `python3` / `python3.10` 私有普通文件；不得共享 venv、创建软/硬链接或删除每个版本独立的主解释器、签名包、原始 ZIP 和代际目录。
- 新增插件使用 `scripts/service_v2_plugin.py init`。维护现有插件先查 [插件清单](service_v2_plugins/README.md#插件清单)。只有 `scripts/plugin_maintenance.py` 中 `PLUGIN_TESTS` 收录的插件才使用该脚本测试、打包，其他插件按各自说明验证并构建 ZIP，再通过后台安装或升级。
- 核心发布只按 `scripts/release_scope.py` 的显式 V2 包清单复制 `service_v2_plugins/` 的当前包、`_shared/` 和根说明文件，暂存树再次核验精确集合（`verify-staged`），缺包或出现未知目录直接失败；V2 业务修改通过独立 ZIP 升级精确实例，核心更新按 `deploy/publish_to_ecs.md` 操作。
- Service v2 ZIP 插件的 Manifest、无签名超级管理员安装、Host API 和托管存储合同见 `../docs/plugin-platform-v2.md`。v2 必须是受 Bubblewrap、固定 `prlimit` 与无网络命名空间共同约束的 Linux Python 3.10 隔离子进程，服务名固定为 `plugin.<plugin_id>.<service>@<major>`；Provider 操作必须闭合声明 `{name,effect}`，其中 effect 仅限 `read/compute/internal_write/external_write/destructive`。Host capability 的 effect 与 input/output Schema、handler、账号/资源要求和运行限制由 `automation_plugins/host_capability_registry.py` 按精确 `(api_version, capability, action)` 权威定义；Manifest 只能声明 `capabilities[*].operations` 的 action 字符串，不能自行声明 Host effect。风险、锁、Evidence、重试、Harness 与 Broker 投影从 effect 机械派生，禁止名称猜测或复用 lifecycle `effect_kind`。跨插件只经声明依赖和服务注册表的 `service.invoke`；静态 grant 只开放受保护的动态 effect 分发，真正的 effect ceiling 来自当前 contribution 的精确治理，调用前还必须解析并核对 Provider 的精确 effect。读/计算不产生写标记，写操作必须先留下宿主写尝试并以 Python-only Host 调用观测、独立回读 Evidence 和 ResultVerifier 闭环。Registry output Schema 只约束业务 `data`；Host 调用引用只能放在独立 Broker 信封与私有 observation，不得在 Schema 校验后注入 `data`。包不得携带凭据、自定义前端或 SQL/DDL。`browser.session` 只开放逐项受审 action，未注册的 browser/http/file/event 能力必须返回 `CAPABILITY_UNAVAILABLE`，不得旁路直连或旧 whole-tool。托管 collection 支持 CAS、普通索引完整等值查询和事务内 unique 约束；禁止范围、扫描、按 unique 查询与跨项目读取。Provider 停用、卸载或依赖失效必须先持久化关闭消费者 physical Scheduler，再撤销进程内服务/贡献路由；恢复时仅在 stable committed generation、desired schedule 与项目启用状态同时闭合后重新启用。卸载默认把文档标记为 `RETAINED`，永久清除必须是项目卸载后的独立超级管理员操作。运行时贡献投影、生成仓储调度门禁和项目 contribution 路由分别隔离在 `automation_plugins/service_v2_projection.py`、`../shared/automation_plugin_generation_runtime_repository.py` 与 `orchestration/automation_project_service_v2.py`。
- `automation_plugins/service_v2_projection.py` 的受管热投影承载 Service v2 的 Console、Scheduler、Harness、Feishu、Webhook 与 Event contribution。generation CAS 必须同事务写入 `PENDING_PROJECTION` token 和旧项目/策略/任务前镜像；Provider reference、`ManagedContributionRegistry` 与 strict Scheduler reload 共用投影锁，完整刷新成功后才切 exact active generation 并 ACK `ACTIVE`。刷新或 ACK 失败必须以 token/base generation 条件化 reverse CAS，精确恢复旧 durable route 与旧进程投影后才允许重试；目标新代存在任何 lease 历史、未知写或任何并发漂移时不得反向恢复，而要标记 `BLOCKED`、关闭持久 Scheduler gate、撤销全部项目进程路由并 tombstone 动态 Job。权威空 generation 同样必须携带精确 expected registration 空集完成刷新和 active-map 清除；旧代即使仍有 lease 也只进入 DRAINING，不再占用或接收飞书/Webhook/Event 路由。重启恢复对 `COMMITTED/PREPARED/PENDING_PROJECTION` 要求完整 contribution journal；`TARGET/PREPARING/WAITING` 只接受可逐项验证的持久子集，再从 snapshot 原子恢复整代 PREPARED reservation；`DRAINING/DISPOSING/BLOCKED` 只恢复非路由诊断，`ROLLED_BACK` 不恢复 contribution。启动时先构造但不启动 Scheduler、绑定 strict/emergency 投影器并恢复 durable phase，ACK 完成后才启动；`PENDING_PROJECTION/BLOCKED` 不能开启新调用 lease。停用和卸载按相同顺序先刷新物理 Scheduler、再整代 withdraw；纯 service v2 没有已启用 Console/Scheduler/Harness/Feishu/Webhook/Event contribution 时不创建伪注册 marker。动态飞书整代 prepare 必须使用运行时同一 parser 拒绝宿主登录、任务取消、扫描确认、审批绑定与宿主固定命令文本，任何同代或跨项目冲突均不得留下部分 reservation。动态 Webhook 以全局 exact `POST + route` 作为大小写敏感的路由身份，整代 prepare/切换/撤销/恢复均保持原子，冲突不得留下部分 reservation；Dispatcher 只接收 verified method、route 和稳定 `source_event_id`，Policy 在接收 Invocation 前和同一 UOW 内再次核对 exact Registry identity，项目、service、operation、业务参数、账号与资源只从 Registry 和已验证的项目合同派生。Non-durable Event 以全局大小写敏感的 exact event name 作为身份并服从同一整代原子语义；Dispatcher 只接收 verified event name 与稳定 `source_event_id`，调用面零 payload/业务参数，Policy 同样在 Invocation 前和接受 UOW 内重查 Registry，全部目标与参数来自 Registry 和已验证的项目合同。`managed_event_dispatcher READY` 只代表 `durable=false` 的无外部总线离线 best-effort backend，Invocation 接受后才持久化，接受前可能丢失；`durable=true` 仍为 `CAPABILITY_UNAVAILABLE`，不得降级。Harness 从 Registry 私有 immutable active snapshot 读取工具，每次调用前重解 exact active generation；通用只读工具投影必须绑定真实签名 `runtime_permissions`，资格由 `automation_plugins/harness_permissions.py` 逐项核验；不能据此禁止所有受审浏览器操作，或把此投影当成自然对话执行插件的全部能力。自然对话经共用插件会话服务执行获准入口，写操作仍受当前权限和预览确认约束。`agent/harness/` 不得加载环境、数据库、文件、网络、TMS 或飞书；`harness_application.py` 只绑定签名 MySQL 管理员、内存 Session 和可信项目调用 adapter，`harness_api.py` 只承载闭合内部 HTTP 投影。当前 LLM 和固定只读业务网关由组合根接入真实实现，插件经实际隔离执行；持久 Session 未实现，不能把进程内 Session 宣称为持久化。Catalog 只输出闭合 `active_contributions` 与 `ACTIVE/STALE/INACTIVE`，Service v2 的 Console/Scheduler/Harness/Feishu/Webhook/Event 调用只接受 exact active `COMMITTED/READY` 记录；Console 只安全展示 Feishu/Webhook/Event active kind，三者不进入浏览器手工入口。`managed_webhook_router READY` 仅表示无网络 Dispatcher backend；真实公网 namespace/验签/反代/流量，以及真实 event source、payload/version、Outbox fan-out、ACK/retry/dead-letter/replay、跨进程全局仲裁、数据库迁移、部署及生产故障注入均为 `PRODUCTION_GATED`。`shared/runtime_events.py`、Host `event.publish`、Webhook 与 Feishu 路径保持不变。
- TASK-EXT-010 只注册 `waybill_entry.actions` 与 `waybill_entry.validators` 两个 exact Module Slot。Manifest `module_slots` 项字段精确为 `id/slot/title/service/operation/default_enabled`，目标 Provider effect 只允许 `read/compute`；`ManagedContributionRegistry` 只公开 generation-bound `{slot,handle,title}`，Policy 在接收 Invocation 前和同一接受 UOW 内重解 handle 并核对 exact committed/READY identity。签名 Console principal 的 GET `/internal/v1/automation-projects/module-slots/waybill-entry` 只返回该安全投影，单 handle POST `/{slot}/{handle}/invoke` 与权威 active validator POST `/validators/invoke-active` 都只接受 `{request_id,waybill}`；waybill 的 19 个字符串字段只由 `shared.waybill_entry_extensions` 定义，调用方不得提交项目、generation、service、operation、effect、账号、资源、Actor、角色、handle 集合或任意 args。active-set Host 对 validators-only snapshot 前后精确比对并逐个等待单一完成结果，只返回闭合 `{kind:"validator_set",validation:{valid,issues}}`；超时、失败、结果或代际集合漂移关闭失败，稳定空集合才放行。停用/卸载随整代撤销 handle。不得连接真实 TMS/飞书/生产数据库或执行外部写；无数据库迁移，生产写与部署继续 `PRODUCTION_GATED`。
- 生产 Connector 由 `production_connectors.py` 组合已审核的到货、扫描、问题件、寄件、签收、客服和每日应签接口。账号/资源只在 Host 解析；真实操作观测与独立写后验证不能由插件自报替代。打卡使用已审核 browser.session 动作。fixture tracking 只供显式隔离测试，不能注册成生产业务接口。
- 当前激活的 DeepSeek 余额不足时，业务进程每分钟复查，超级管理员可立即刷新。仅在查询成功且仍是原激活配置时更新暂停状态，按配置审计保留恢复事实，见[模型余额与恢复](../docs/identity_and_unified_chat.md#模型余额与恢复)。
- Console AI 与飞书、微信自然对话共用会话服务、当前激活模型和工具目录；固定查询/插件关键词先直接分发，不经过模型。身份权限实时生效：后台 AI 助手与飞书、微信都按人员身份的“机器人”组，“需确认”的写类插件须本人回复“确认”，财务数据默认仅私聊；AI 可调用已授权插件；扫描/自提/分批先精确预览再确认，模型不能自行指定账号、资源或执行身份。对话上下文保存在当前 Agent 进程，刷新可读取，重启后不恢复。清空会话或重启不会删除单独保存的脱敏轮次审计、动作判定和插件调用记录。交互确认状态按各自生命周期管理。模型缺失或失败不得回落旧 Agent。
- 插件协调按项目隔离：项目身份重复或缺失继续整体失败；单个项目的候选包、绑定或 generation 校验失败只把该项目候选标为 `UNAVAILABLE` 并记录脱敏健康原因，稳定 committed last-known-good 路由继续服务，其他插件和核心工具不得被连带阻断。只有候选完整校验成功后才原子切换 generation。
- 自动化插件管理面位于 `agent/automation_plugins/management_api.py`、`management.py`、`management_repository.py` 与 `binding_resolver.py`：浏览器 DTO 必须闭合且身份只取签名 Console principal，生命周期/配置写只允许 `super_admin`；账号、资源和命名设备只精确匹配，不用默认或首项兜底。经安装器验证的原始 ZIP 必须以 `0600` 常规文件复制进不可变 installed 版本目录，插件运行器仅按 plugin/version/digest 安全读取；升级必须以 request UUID 在同一 UoW 注册目标版本、推进 desired generation、撤销旧授权，旧 committed generation 保持执行至新代原子切换，严禁覆盖当前版本或靠重启清场。Console 启用/停用也必须把 request UUID、目标状态、CAS 前后版本和管理员身份写入同一事务的 `PLUGIN_STATE_CHANGED` 事件；相同请求响应丢失时只读回精确结果，不得重复推进状态。
- 启动按持久 committed generation 恢复当前 V2 注册；V2 版本升级由后台对精确实例执行，保留账号、资源、配置和入口；未排空代次、历史结果与未知写证据不删除。代码拥有字段（当前清单为空）只由 `automation_plugins/code_owned_fields.py` 按插件身份声明，保存设置时拒绝浏览器提交并保留实例已有值，Console 不得让用户编辑或因其 Schema 形状阻断整个配置表单。
- 历史未知写回执与租约只读保留，不再提供核验或重放入口。
- 当前 committed generation 发生 WRITE_OUTCOME_UNKNOWN 时保留 Invocation、lease、receipt 与 Evidence，本次调用终结且不重放。新的明确触发建立新 Invocation 和 lease，不被历史结果拦截；代次清理、升级或卸载仍要核实在用字节和未知写证据，不能删除未解决事实。
- Business Account 池与 `workflow_resources` 资源池进入插件目录前只能投影闭合的安全 descriptor；资源固定为 `resource_id/name/kind/status`，不得把 Token、表格 ID、读写范围、文件路径、配置哈希/版本或原始配置送入浏览器。飞书资源的 `name` 必须由服务端按当前文档名与工作表名逐项解析并短时缓存，改单个名称后自动刷新；代码审阅为 `resource_scope=spreadsheet` 的按日期动态工作表集合只显示实时文档名且不得强制绑定任一子表。单项权限、删除、定位或元数据异常只阻断依赖它的项目，整体认证或网络失败才形成全局状态，禁止回退静态业务别名或内部资源 ID。服务启动时只合并代码审阅过的人类可读定位元数据，不得覆盖已经解析并持久化的实时工作表 ID、范围或其他运行配置。旧工作表 ID 只允许用代码审阅过的精确标题在唯一匹配时修复并持久化新配置版本；多个同名工作表只允许再按代码审阅过的表头列约束唯一识别，零个或多个匹配都必须失败，绝不按顺序取第一项。插件目录的 `hidden_automation_ids` 只投影真实持久化且当前发行明确排除的身份，不得用它生成静态项目；Console 只能按签名清单声明的 role 与 kind 精确筛选并保存 ID，不默认选择第一项；所有 V2 项目自动化运行只接受项目当前提交的精确账号绑定，后台改绑后下一次运行使用新 ID，脚本、Broker、调度器均不得按 `is_default`、列表顺序或固定账号补齐；池不可用、descriptor 漂移、必填绑定缺失/停用/类型不符时，配置、运行、启用和完全自动均 fail closed。
- 固定飞书命令（扫描、到货清单、寄件、韵达寄件、韵达派件预测、统计、自提、分批）与既有 Webhook `webhook/sign-status`、`webhook/phase7/scan`、`webhook/phase7/stats` 由宿主解析，归属写死在 `automation_plugins/fixed_entrypoints.py`：每个固定入口只对应一个 V2 插件 ID，调用发往该插件唯一启用、当前 contribution 精确声明该命令的实例，零个或多个都明确失败、不选第一项；分发在 `feishu/fixed_entrypoint_router.py`，扫描/自提/分批的预览与确认流程仍由宿主维护。Service v2 动态文本使用 `orchestration/automation_project_entrypoints.py` 的 `ServiceV2FeishuDispatcher`：只在所有状态流程和固定路由未命中后，按大小写敏感的 exact command 从 active Registry 取得 `automation_id/generation/contribution_id`，只接受已验证 event/sender/chat，并在 Invocation 接受事务内再次核对 exact active identity。两条路径均不接受调用方提交 service、operation、参数、账号或资源；通用 Command/LLM 不得伪造项目上下文。
- 飞书固定短语只在 `agent/direct_tool_router.py` 的只读 `FEISHU_COMMAND_REGISTRATIONS` 注册；命令 ID、route key 和触发工具名必须分别唯一，预览与正式工具只能在同一命令族内共享 route，且始终优先于动态 Dispatcher。Service v2 动态命令只能来自已验证 Manifest 和 committed generation；与任一固定 deterministic 文本或其他项目动态命令冲突时整批 prepare 失败，不得按加载顺序覆盖或保留不可达入口。
- 精确 `builtin.scan_codes` 飞书入口固定为两步：首次“扫描”或菜单点击只显示 Agent 的闭合公共预览，并建立不落盘、最长十五分钟的用户确认态；服务重启、确认态丢失或超时后必须重新预览。只有同一发起人在待确认扫描预览中回复“确认”才把公共 `preview_invocation_id` 作为专用参数提交，正式请求使用该确认消息的新事件 ID；“取消”只清除尚未提交的确认态。同一正式确认结果未知时只允许原事件 ID 读回同一次结果，不得重复确认已消费预览；新的明确扫描触发可以生成新预览，旧未知记录不阻新调用，不得回退旧扫描链路。
- 精确 `webhook/phase7/scan` 验签入口固定为无状态两步：首次请求使用新的 `source_event_id` 且不携带 `preview_invocation_id`，只返回闭合公共预览；调用方明确确认后，第二次请求必须使用新的 `source_event_id`，并只把公共 `preview_invocation_id` 作为保留控制字段提交。HTTP 边界必须在动态参数解析前提取并删除该字段；其他 Webhook 路由、冲突 body/query 值、非规范 UUID 均显式拒绝。网络结果未知只能用同一正式 `source_event_id` 与同一预览精确重放，不得换身份自动重试或回退旧扫描链路。
- 当前调用合同覆盖实际插件版本、committed generation、账号/资源、参数、能力、Evidence 和写后条件；无关插件、账号或页面变化不能使本次调用绑定漂移。
- Scheduler 对持久任务逐行校验并隔离；非法行只进入该行健康告警，其他有效任务继续注册。只有重复启用任务 ID 等真实全局身份冲突才整体失败；刷新失败保留旧 Job 集。
- `tools/registry.yaml` 的每项治理字段都必填；宽泛 `tms_query` 和 `feishu_operation` 不向 LLM 开放，破坏性通用飞书操作禁用。`approval.mode: schedule_allowlist` 仅保留为注册表校验元数据。迁移 `066` 已退役旧任务级免审配置，不得据此授权。
- 历史迁移 `019`–`024`（generation lease 原 Run 绑定、项目完全自动默认、飞书审批队列等）只作建库记录，已执行字节不得改写；当前项目权限由 committed 身份与持久管理员配置验证，配置/账号/依赖不闭合即明确拒绝。
- 迁移 `035` 只允许把“租约已过期、关联 Run 为 `FAILED_TERMINAL/GENERATION_LEASE_INVALID`、且不存在任何 write-attempt receipt”的 `RUNNING/VERIFYING` generation lease 收敛为 `FAILED_BEFORE_WRITE`；任一证据缺失都必须保持原状态，禁止把可能跨过写边界的租约当作写前失败。
- `enabled_entrypoints` 可选择已验证清单所声明入口的任意子集，包括空集。后端必须拒绝已关闭的入口，关闭 Scheduler 时保留时间配置但不注册 Job。`agent/orchestration/feishu_binding_service.py` 按真实事件发送人及当前有效人员身份解析飞书 actor，普通人员和超级管理员的角色不同。绑定码由超级管理员生成，实际业务权限还须逐次核验。
- 保存或清除账号凭据必须登记实际在用账号，与本次 Direct 插件、普通查询及写操作互斥；有调用仍使用该账号或无法核实状态时明确拒绝修改，不能覆盖正在使用的登录态。账号、来源与项目绑定仍由宿主核验，客户端不得自报；持久 PROJECT_FULL_AUTO 管理员意图不随凭据变化改写。缺账号或登录态直接结束本次调用，登录恢复不续跑。
- 原单服务维护发布持有远端互斥锁并保存本次源码、数据库、依赖环境与迁移/marker 前镜像；release hold 同时停止新普通查询、新插件调用和定时触发，等待已开始的读取、写入与业务落库真正结束后才停服务。新进程在 marker 存续时保持 hold，健康（含 Direct 调用为零）、签名身份、迁移与依赖检查通过后才激活 Direct 调用及 Scheduler。marker 删除仍是发布提交点；删除前异常保留 marker，激活请求发出后不得自动回滚可能已开始执行的业务。历史 bootstrap 只撤销本次产生的状态，并依既有发布脚本按逆序恢复，不改写已执行迁移字节。
- 打卡（V2 `clockin_daxiang_v2`、`clockin_daxiang_s_v2`，经已审核的 `ronghui.clock.precheck/submit/verify` 动作调用 `clock_in` 原语）为精确账号/会话配置的外部写：原页为“交接任务管理”：账号必须是该网点目的分拨的登录账号，precheck/submit 均要求当天唯一正班“待打卡”任务（`交件到港`→交件、`接件离港`→接件），按页面“代打卡”以 `TAB_SHIFT_HANDOVER_TASK_UPT` 提交分拨代打；每次提交 ACK 后必须通过 `FIND_TAB_SHIFT_HANDOVER_TASK` 做独立新鲜读回，并唯一匹配网点、交接类型、已打卡、分拨代打、本账号打卡人、打卡结果（及时/迟到）、实际到港时间与 GUID；零条、多条、不完整或不可达均记为未知写且禁止重试。财务启动不补拉历史；采集使用明确的插件调用入口，不能绕过当前项目权限。发布前必须按当前有效策略快照计算外部写静默窗口，窗口内停止发布。

## 快速定位入口

收到“小改动 / 小修复 / 新增一个局部功能”时，**先读 `docs/code_navigation_index.md`，再进入目标目录的 `AGENTS.md` 或 `CLAUDE.md`，最后才打开命中的代码文件**。不要默认全仓扫描。

## 模块清单

| 模块 | 代码路径 | 文档路径 | 状态 |
|------|----------|----------|------|
| 控制台工作区 | `console/` | `docs/project_overview.md` | 与 agent 并列部署 |
| 三平台报价 | `service_v2_plugins/quote_prices_v2/` | `docs/three_platform_quote.md` | 独立 V2 包承载三平台真实报价；飞书与 Console 复用同一实例，线上状态以已安装版本与当前代次为准 |
| 财务模块 | `../shared/finance/`、`agent/business_query.py`、`agent/direct_tool_router.py`、`agent/automation_plugins/finance_source_*.py`、`../console/routes/finance.py` | [财务模块](docs/finance_module.md)、[账套与业务导入](../docs/finance_books.md) | 按公司账套和岗位权限维护复式记账总账。开单与出纳登记经会计复核导入，连接器流水用于对账。AI 与飞书的财务查询读取获授权账套的总账利润表，不按平台拆分。 |
| OCR识别 | `console/`、`agent/waybill_order/` | `docs/ocr/` | 托运单队列沿用千问与人工复核。开单识别默认千问，可选 PaddleOCR-VL-1.8，独立对比，不自动训练 |
| 车辆调度 | `console/` | `docs/dispatch/` | `map_only`：仅地图路线规划与本地试算，无真实派单/车辆/平台接口 |
| Agent 自动化能力 | `agent/ + feishu/ + tools/` | `docs/agent_automation/` | 飞书机器人承载的全部能力都在此（直接插件/reader / 预览确认 / 账号登录） |
| 自动化插件平台 | `agent/automation_plugins/`、`service_v2_plugins/`、`plugin_core_adapters/` | `../docs/plugin-platform-v2.md`、`service_v2_plugins/README.md` | 生产只运行 Service V2 ZIP、Host API 与 Direct Invocation；R7 车线每日打卡独立 V2 包见 `docs/r7_vehicle_checkin.md` |
| 客服 AI 辅助与插件处理流程（内部，AI 阶段 0–5） | `agent/ai_tasks/`、`agent/customer_service_ai.py`、`agent/tms_runtime/problem_live.py`、`agent/plugin_flow_editor.py`、`../shared/ai_tasks/`、`../shared/customer_service_ai.py`、`../shared/plugin_flow.py`、`service_v2_plugins/customer_problem_auto_reply_v2/` | `docs/customer_service/module_overview.md`、`../docs/plugin-platform-v2.md` | 已发布（迁移 074–077）：共用 AI 任务网关；客服建议、案例库、模板、授权自动回复；插件积木流程与一句话调整。自动回复插件尚未在生产启用。2026-12-04 起问题件只认原平台（实时读取、迁移 101、学习扫描、自动回复 1.2.0 飞书通知；采集插件、数据源页与采集表随迁移 102 删除），已于 2026-12-04 发布 |
| AI客服 | `agent/ai_service/`、`voice_composition.py` | `docs/ai_service/` | 电话客服单线试点，设备源码在仓库根目录 `devices/`，本地工作站使用独立的测试线路；MaxKB 试用包仅按当前审核版本检索，未就绪时暂停 AI 电话。接听、外呼及短信默认关闭 |
| 通用规范 | — | `docs/common/` | 活跃 |

---

## 文档结构

```
docs/
├── code_navigation_index.md             # 修改入口索引：按需求类型定位到具体文件
├── project_overview.md               # 项目级架构：模块关系/本地控制台/路由
├── finance_module.md                 # 财务模块：总账、往来、开单记账、连接器接入、封账与报表
├── database_migrations.md            # 部署期顺序迁移与运行时只校验结构
├── plugin_maintenance.md             # V2 插件局部测试、打包与升级
├── service_v2_developer_tooling.md   # Service V2 离线开发 CLI 与 Manifest Schema
├── plugin_account_http.md            # 插件通过宿主通用账号请求访问业务网页
├── plugin_host_boundary.md           # 插件与主程序边界：新增/拆分插件先看
├── three_platform_quote.md           # 三平台报价 V2 包的输入、平台规则与结果展示
├── r7_vehicle_checkin.md             # R7 车线每日打卡 V2 包的账号、定时与原站协议
├── self_pickup_daily_sign.md         # 自提部每日应签 V2 包的账号、资源与隔离边界
├── business_module_lifecycle.md      # 固定模块与旧生命周期只读兼容
├── rules_and_definitions.md          # 业务规则与术语
├── ai_service/
│   └── module_overview.md           # AI 客服启用边界与联调
├── agent_automation/
│   └── module_overview.md           # 模块文档：飞书直接插件/reader / 预览确认 / 账号登录
├── customer_service/
│   └── module_overview.md           # 客服问题件工作台
├── ocr/
│   └── module_overview.md             # 现行 OCR 工作区与实现边界
├── dispatch/
│   └── module_overview.md             # 模块文档：调度地图与独立的司机派送入口
└── common/
    └── finance_data_baseline.md     # 编码规范：Decimal精度/自验证
```

`docs/` 下的模块文档使用 YAML frontmatter，至少包含 `module`、`type`、`status`、`updated`；历史计划、外部页面快照和退役资料必须明确生命周期与不确定性，默认不作为当前事实。

---

## 文档检索协议

### 核心原则

**不全量加载文档，按需检索。** 本层级指令文件是唯一始终加载到上下文的文件。

### 检索流程

1. **接到任务时**：根据任务关键词判断涉及哪个模块
2. **先读定位索引**：优先查看 `docs/code_navigation_index.md`
3. **定位文档**：用 `git grep` 搜索 Git 跟踪的 `docs/` 文档及其 frontmatter `tags`、`module` 和 `status` 字段；默认排除 `historical`、`snapshot`、`superseded` 文档
   ```
    # 按模块搜索
   git grep -n "^module: 三平台报价" -- docs
    # 按标签搜索
   git grep -n "tags:.*共享台账" -- docs
   # 核对生命周期
   git grep -n "^status:" -- docs
   ```
4. **进入目标目录**：读取对应目录下的 `AGENTS.md` 或 `CLAUDE.md`
5. **读取命中文档**：只读取与当前任务相关的文档，不全量加载
6. **跨模块任务**：搜索 `docs/` 全目录
7. **修改代码后**：检查并同步更新 `docs/` 下对应文档

### 搜索优先级

| 场景 | 先搜什么 |
|------|---------|
| 修改某个脚本 | `docs/{模块}/` 下对应模块文档 |
| 理解报价源码与交付状态 | `service_v2_plugins/quote_prices_v2/` 与 `docs/three_platform_quote.md`；输入必须提供 address/weight；volume 省略时仅由 ZIP 默认 0.1 立方米并注明；发布核心后仍须安装、绑定账号并启用独立 ZIP |
| 精度/财务规范 | `docs/common/finance_data_baseline.md` |
| 新建脚本 | 先搜已有同功能文档，检查是否可复用 |

### 文档更新规则

- 修改代码时，同步更新 `docs/` 下对应文档
- 新增脚本时，在对应模块文档中补充文件说明
- 变更数据流时，更新受影响模块的现行说明与 `docs/code_navigation_index.md`，不引用已删除的旧项目资料
- 所有文档更新时同步修改 frontmatter 的 `updated` 字段

---

## 敏感信息

敏感配置只由服务/脚本入口从部署环境加载；文档最多说明变量名称和用途，不得读取、复制或展示 `.env` 内容，详见各模块对应的指令文件。

---

## 项目本地控制台

- 本地入口：`http://127.0.0.1:8765/`
- 实时消息监控大盘：首页 `/`，Console `/monitoring/summary` 与 `/monitoring/stream` 读取 Agent `/internal/v1/admin/monitoring/snapshot`，`/monitoring/items` 与 `/monitoring/detail-link` 代理同名内部入口。正文每页 20 条，来源/profile 由服务器固定为融辉四个博益账号（操作场、大祥、大祥S、自提部）与韵达 `yunda`，沿用超级管理员权限。消息中心的融辉投诉只查操作场账号收到的四站被投诉记录，我方发起的投诉和申诉仅在独立投诉页查询。消息中心将近 30 天仍待我方回复的记录并入近 3 天的问题件，按平台和原问题件编号去重，排除邵阳操作场发布的融辉问题件。分类口径不同不重复相加，未知数量为 `null`，刷新与查看不标已读、不接单或回复（问题件只在用户点“回复”时经客服回复接口提交）。正文只作 55 秒进程内缓存，60 秒刷新；融辉处理历史没有未读标识，不推断为新回复。详见 [消息监控说明](../docs/monitoring_messages.md)。
- OCR 工作区：`http://127.0.0.1:8765/ocr`
- 韵达/融辉录入的旧同源兼容 URL 不创建第三方活动 iframe；`/ocr?mode=yunda`、`/ocr?mode=ronghui` 仍回到博益本地录单壳，`/ocr/yunda/*` 与 `/ocr/ronghui/live/*` 固定返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`。活动原页只能由已验证 Console principal 经 `/original-pages/{provider}/launch` 取得一次性 ticket，再到 `https://www.boyi.homes/original/{provider}/` 独立 origin 兑换受审、路径限定 capability，不能改回同源预填代理。
- 统一回单管理：Console `/receipts/sync` 经普通 receipts-query 接口读取并保存本地结果，审核经 receipts-audit 直接业务动作并独立读后核验；两者不创建 Command/Run/Step，不要求事项中心审批。管理员签名、精确账号和稳定请求 UUID 保留；缺字段、多候选、登录失效或写后状态不一致明确失败。活动原页前缀仍为 410，本地照片、证据和结果页面保留。未缓存的韵达照片经 `agent/tms_runtime/receipts_query.py` 的 `receipt-attachment-image` 只读接口用韵达账号登录态读取，只接受韵达 INMS 图片地址。韵达审核只支持寄件回单：按原页 `mailing/audit.html`（`Id/Audit_Status/Audit_Reason`，1 通过、2 不通过）用默认韵达账号提交，并以列表 `Audit_Status` 回读核验；已是目标状态不重复提交，无需审核或到件回单明确失败。融辉寄方回单另有“审核通过(无需返单)”（2026-12-03 按原页“寄方审核”弹窗）：`TAB_PROCESS_RECORD_UPT` 审核状态 2 并带 `BL_FINISH=1`，读回核对后再以 `TAB_BILL_UPT` 把回单状态改为“已完结”，按运单号（原页只传 `BILL_CODE`、非总部带 `LOGIN_SITE_CODE`）读回 `RETURNBILL_STATUS` 核对；只限融辉寄方，韵达与派方明确拒绝。
- 车辆调度中心：`http://127.0.0.1:8765/dispatch`
- 自动化账号管理：`http://127.0.0.1:8765/automation-accounts`，Console 只代理 Agent `agent/tms_runtime/account_manager.py` 的账号元数据、凭据写入和登录态操作；账号系统按真实外部系统展示，大祥报价、自提问题件、大祥S站等通过 TMS融辉账号用途区分。密码类账号统一提供保存凭据、立即登录、登录状态、退出登录、自动登录开关、三次失败熔断和重新启用；协议差异只留在后端 provider。列表灰色备注来自 `name`，可独立修改且不得影响凭据和状态。业务账号密码不得写入 Console/MySQL 或 GET 响应。三平台报价源码按项目 `ronghui_quote`、`yunda_quote`、`best_quote` 角色绑定精确账号，复用各账号的后台登录态；不把 `price_default` 或 `price` 身份作为报价默认值，公共账号用途保持原约定；R7/R13 使用可持久和在线校验的 SSO Token/Cookie，不得显示“不支持”或只做凭据检查。每个账号仍按 `account_id` 隔离运行态，所有 profile 只使用页面保存的独立凭据，不继承部署级账号密码。自动登录默认关闭，密码类账号只能在页面保存完整凭据后开启；百世快运使用官方微信二维码，扫码后保存独立会话，无需动态密码；其开关仅监控登录态，失效后人工重新扫码，不自动生成二维码。账号管理不得把环境变量凭据计入或展示为已保存凭据。
- 启动脚本：`console/start_backend.sh`
- 停止脚本：`console/stop_backend.sh`

## 固定模块与旧生命周期只读兼容

- `shared/business_modules.py` 定义 17 个固定模块身份；固定模块的新调用 不再查询或锁定旧生命周期行，其可用性只受代码路由、调用方身份权限和各业务自身前置条件约束。`migrations/027_business_module_lifecycle.sql`、历史表和 Lite 审计继续保留且不得改写；历史迁移固定保留 14 行 seed，不得为 Harness 或监控查询改写；`/internal/v1/admin/modules` 只保留签名管理员读取目录、详情和审计，生命周期 POST 已移除。迁移合同仍在 seed 前精确校验结构且只补齐历史缺行。
- `query_automation_operations` 的查询与 direct reader 接线位于 `agent/business_query.py` / `main.py`，只接受闭合中国业务日期，按同一只读快照聚合当前 Invocation 状态和新鲜度；未知写不计成功。飞书“经营摘要/经营情况”由 `agent/direct_tool_router.py` 解析，`agent/chat_text_queries.py` 在模型处理前先查授权财务数据，成功后用同一日期范围查自动化运行。两次读取均须校验当前人员与机器人权限；金额、客户收入和异常历史均不得猜测。


## 分批及有发未到问题件

- 自提到货问题件按绑定网点、运单及完整计划带日期查重。唯一匹配后复核登记编号，跳过保存和顺延，继续下一票。飞书按本次确认顺序反馈每票结果。查询范围与防重要求见[自动化说明](docs/agent_automation/module_overview.md)。

- 飞书文本仅在精确匹配“分批”或自提问题件固定命令时，才经已提交的项目路由（committed project route）执行 `dry_run`，不得调用 `preview_split_pending_problems`、`preview_self_pickup_problems` 或其他 legacy 预览工具。预览完成后必须取得已校验并持久化的 `selection_preview`；“分批问题件”“上报分批差错”“分批差错”和“上传分批/未到问题件”等旧文本只提示发送“分批”，不得执行旧工具或进入 LLM。
- 只在候选 Invocation 被接受后回复受理文案，再用该次预览结果生成编号列表和选择快照。飞书 pending 只保存 `preview_invocation_id`、原发起人、候选/用户选择和到期时间，不保存账号或客户端指纹；确认与取消都必须精确匹配原发起人。确认时服务端重新加载同一已完成候选 Invocation，恢复受信任的 `preview_fingerprint` 与正式参数。原发起人只能在 15 分钟有效期内确认；自提默认选择全部候选，分批保留序号、多选和区间选择。Console 也只允许从已完成且通过校验的候选 Invocation 勾选子集。Scheduler、LLM 和旧同名工具均不能执行正式上传。
- 来源资源固定为 `phase7.split_pending_source_sheet`（每日到货表 A:S），目标资源固定为 `phase7.split_pending_target_sheet`（分批及有发未到表 A:S）。
- `sync_arrival_stats` 每次成功统计后必须用本次内存中的 A:S 统计结果刷新目标 Sheet 与 MySQL 未齐快照，不依赖人工发送“分批”；全部到齐时清空目标旧行并保留表头。自动刷新不得触发融辉问题件上报。
- `sync_arrival_stats` 的当天范围固定为“目标日 arrive-list ∪ 目标日实际扫描主单”；历史已到齐且当天未重扫的重复主单过滤，历史未齐主单以到货 0 保留，当天实际重扫始终保留。累计件数按开单件数封顶，`scan_window_days` 只允许 1，历史回填必须使用独立扫描同步工具。
- 到货、统计、分批与归档表都按原值写入；写后核对时“备注”“收件地址”两列按飞书存储的兼容字符规整比较（如不换行空格存为普通空格），其余列逐字比较，内容真实不同仍为结果未知。回归见 `../tests/test_arrival_production_adapter.py`。历史到货表（统计归档，每天一页）写入并回读后，宿主 `plugin_core_adapters/arrival.py` 的 `_sync_archive_quantity_format` 给该页数据行 `A2:S{N+1}` 维护一条黄色条件格式 `=AND($S2<>"",$E2<>"",VALUE($S2)<>VALUE($E2))`（到货件数与件数不等即没到齐，2026-12-03 用户定，与每日到货表手工设的规则相同）：按精确公式找已有规则只改范围、不重复创建、不动其他规则，写回执丢失只回读不重放；标黄只是展示，失败只记日志、不让统计失败，旧页不补。
- MySQL 表 `split_pending_problem_items` 以问题件 `upload_status` 作为当前执行状态；遗留 `complaint_status` 只为数据库兼容保留，当前快照统一写为 `not_applicable`，不得重新成为执行门禁。同类型刷新保留问题件结果，完整成功单隐藏，失败或未完成问题件继续显示，类型变化才重置。
- 正式模式的 `selected_bill_codes` 与 `preview_fingerprint` 必须由 Agent 从 `preview_invocation_id` 指向的已校验并持久化的候选 Invocation 恢复，宿主确认适配器按该持久化预览的 `selection_limit` 绑定至少一个规范、唯一、有序运单号及指纹（当前分批包上限为 90，不是宿主固定业务限额）；飞书和浏览器都不能上传账号或指纹，旧直接工具已删除，正式上传只经项目入口。
- `0 < 已到 < 应到` 直接在“问题件录入”登记“少货/分批 / 交接异常”，问题件内容严格为 `应到XX件 实际到XX件`；`已到=0` 登记“有发未到 / 通知类（不顺延时效）”。分批链路不得进入投诉方登记。分批插件在任何写入前重读来源和快照、复核指纹并预检全部目标；随后逐单从登记问题件列表独立读回，先写后验每日应签问题事件，最后才把 MySQL 问题件结果标记成功；不能用提交返回的 `saved/success` 代替 Evidence，也不能在事件失败后隐藏候选。
- 自提问题件允许飞书固定命令从同一已校验的候选 Invocation 确认全部候选，也允许 Console 从该 Invocation 勾选子集；确认参数必须由服务端恢复至少一个规范、唯一、有序运单号及 64 位预览指纹，数量不得超过同一持久化预览的 `selection_limit`（当前自提包上限为 250），并调用 `automation.self_pickup_problem_upload.run`。来源运单号只去除前后空白；命中自提规则的行若仍含内部空白必须带行号显式失败，不得删除内部空白或拼接猜测，未命中自提规则的行不应阻断本任务。自提部与大祥S站账号只能来自项目角色绑定，运行时缺任一启用来源账号时必须显式阻塞，禁止固定账号或默认 profile。Scheduler 与 LLM 均不能正式上传。自提插件在首个写入前重读完整来源、复核对候选顺序稳定的指纹并预检全部目标；候选内容漂移时返回 `SELECTION_PREVIEW_EXPIRED` 且零业务写入，随后才逐单写入并分别从问题件列表独立读回。
- 自提问题件的逻辑来源必须保持为已审阅的“大祥到货数据”工作表 `UeBd3I`。该表由 `FILTER` 动态数组生成，而飞书开放接口不返回其溢出单元格；因此专用资源还必须固定记录公式源工作表 `8fc516`，生产适配器以 `FormattedValue` 读取该源后执行与大祥表相同的站点筛选，不得从项目的分批资源绑定动态推断或回退。分批/未到问题件继续读取其独立资源。启动同步必须恢复这组持久化定位；发布启动只把历史遗留的 `phase7.arrive_secondary_sheet` 项目绑定迁移到 `phase7.self_pickup_source_sheet`，已正确或管理员自定义的资源绑定不得覆盖。

## 每日应签共享台账

- 每日应签以 R13 截至今天的全部未签收单为发布集合（无起始日期，含超过30天旧单），按号匹配统计累计到货快照。插件查融辉当日登记问题件，统一决定普通表标色及派送单的今日应签、今日免责、未到应签日分类。未到应签日且已到货的可派送单允许提前接单。保存原行序和十二列，司机派送读取当天核验通过的发布结果。不得改写 R13 展示字段或回灌顺延事件。签收、轨迹和详情不补查。
- 问题件 `(source, external_id)` 是大小写敏感的真实来源身份；迁移 `029_daily_sign_problem_event_binary_identity.sql` 使 MySQL 唯一键与采集层语义一致，禁止按不区分大小写的排序规则覆盖另一条事件。
- 必须显式使用自动化项目业务账号池绑定的 `r13_account_id`，允许后台改绑为任意有效 R13 账号；主插件另须绑定邵阳大祥S站融辉问题件账号。查询失败、网点不符或分页不全时停止发布。R13 查询站点在精确账号登录后按原页协议从 `/gateway/public/aurora/auth` 的真实上下文取得：请求使用 R13 同源 `Origin` 和 `aurora-token`，不得继承 SSO `Origin` 或额外附加 Bearer；中心账号 `siteTypeCode=999` 使用空站点过滤，其他账号使用其 `siteCode`。业务脚本与请求体不得硬编码、猜测或覆盖账号/站点；上下文缺失、刷新后站点漂移或调用方传入站点均显式失败。不读取旧 `phase7.r13_credentials`，不接受内联凭据、隐式账号或多候选。
- 来源不完整、业务失败码、冲突无法核验、字段缺失或账号不唯一必须显式阻塞。R13 结构完整且权威总数为零、统计来源证据有效时，按正常发布流程删除多维表旧记录、清空电子表格旧数据并新鲜回读为零行。登录、HTTP、业务响应、结构或分页异常必须在投影变更前失败，不得伪装成零行。

## 财务数据来源

单一 Agent 调度 `finance.daily-check` 核对上海时间 09:00 到期的上一业务日，发布暂停时不执行。只核对已确认的经营专户，异常提醒默认关闭。迁移 109–114 见 `docs/finance_module.md`。

- 旧融辉统计查询抓取插件已随迁移 067 删除。新的财务数据只经用户自写的连接器（Service V2 插件）按标准流水契约 v1 提交给不绑账号的 `connector.boyi.finance_sources@1`，可调用 `list_sources`、`read_file`、`submit_batch` 三个操作。宿主只核对来源生产者、证据（本次调用的只读 HTTP 观测或待解析账单）和按声明的校验，记账规则全部在 `shared/finance/`。说明见 `../docs/finance_connector_contract.md` 与 `docs/finance_module.md`。

## 寄件查询与验收

- `../docs/direct_waybill_query.md`：普通寄件查询、稳定来源/权限覆盖、精确补查、夜间范围发布与已验证边界；`plugin_core_adapters/waybill_query_scope.py` 观察实际原页当前查询范围，不声明全组织完整；缺证明确 partial。
- [隔离验收环境](../tests/v32_acceptance/environment.md)列出测试库和浏览器准备步骤。完整验收、宿主冻结与插件回退见[维护手册](../docs/low_maintenance_v32.md#复现与发布准备)。

## 验收证据与写入保护

- `scripts/acceptance_evidence.py` 为现有完整验收驱动校验当前 V2 运行结果、维护包摘要、冻结证据与原始性能分布；不另设验收平台。
- `scripts/plugin_maintenance.py` 的 V2 局部测试前后核对实际可打包成员和所选测试摘要，打包再次验证；测试通过但源码变化不能生成可交付 ZIP。
- `053_problem_write_intents.sql` 在 `052_boyi_waybill_receipt_required.sql` 后记录问题件目标的写入事实。回退时不得清空这些记录。旧核心无法保证防重时，暂停相关写入，先核实未决结果。见[部署与回退](deploy/publish_to_ecs.md)。

## 财务账套与业务来源

韵达分部对账使用只读报表和迁移 150 的两张账套表。每次查询须核对原站分页、两级资金流水和运单归属，已确认的处理记录与快照分开保存。见[财务模块](docs/finance_module.md#韵达分部对账)。

迁移 116–122、144–148 与岗位操作见[多账套手册](../docs/finance_books.md)。总账按请求绑定公司，后台任务只用已授权且明确的账套。新增账套表须同步复合键、运行库投影、`book_tables.py` 与隔离测试。开单和出纳登记经会计复核导入，禁用原直记入口。开单确认按账号和日期核对原站清单，自有单和平台单经人工绑定后只计一次。发货、核价、结算和制证分别留痕，平台寄件数据不提供客户收入。附件先入个人暂存区，归档和交接均复核账套、岗位、归属及版本。

## 司机派送

办公室复核的签收请求与司机端共用原件校验、任务领取和签收回查。识别重读只在内存中缩放，全程保存并上送原件。执行条件见[办公室签收复核](../devices/driver/README.md#办公室签收复核)。

迁移 149 增加司机仓库扫码接单与到货上报。内部端点 `/internal/v1/driver/scan-lookup` 仅按 Console 的短期一次性授权查指定主单，融辉读取经 Direct 调用服务。司机点齐上报不写融辉到件，不改变正式统计和应签发布。

`/internal/v1/admin/driver-printer/{action}` 仅供签名的超级管理员管理司机打印。配置由 Agent 保存到双槽共享的 `runtime/driver-printer.json`。试打不调用融辉。司机打印入库后，Console 可通过 `/internal/v1/driver/print-ready` 提前唤起现有定时任务。司机签收联使用原版 printQS 和门店原生打印程序，门店端单独安装。迁移 137 为司机任务记录接单日、送达状态、实际签收日和跨天交接。先备份并迁移，再更新共享包、Agent、Console，最后单独发布同签名 APK。迁移 136 保存回站入口和每段导航点数，手机定位不入库。迁移 135 关联司机联系事件和截图，只有经司机明确提交的两类收货人问题件可写入融辉，须核对登记和原图。迁移 126、127 在运行库维护大祥 S 站的司机设备、接单记录、打印、签收照片、联系异常与截图、派送设置和对账预估。`agent/driver_worker.py` 复用现有调用登记，`agent/driver_fees.py` 与派件账单共用按运单号取融辉明细的接口，不限结算日期。发货网点电话只匹配同票主单轨迹中的同名网点。绑定司机设备后按主单批查融辉问题件，与司机未送达登记分开。无论是否绑定司机设备，均分批补查未签且未交照片的派送单详情（含到付运费和代收货款），并核查历史和新增派送单的融辉主单签收状态，已签收移出待接单。融辉详情确认改派其他网点或转自提时，移出未接单并保留到货与问题件记录，详情失败自动重试。每日应签完整发布后优先复查表外的历史未签结论，移出应签表不能直接认定签收。仅在明确开启后提交正常签收，结果不明只允许回查。

## 司机结算草稿

迁移 130 记录派件账单及司机结算明细的计费日期来源，历史单不补写到货表。迁移 128 为司机结算增设草稿和成员关系。两个表均须纳入运行库视图，旧版不识别草稿占用，回退要求见[数据库迁移](docs/database_migrations.md)。

「新湘对账」通过 `xinxiang-reconciliation` 按日只读韵达普通寄件与寄件填仓，按 `finance:view` 授权。核对取件员和原页总金额后合并。导入时由 `platform-prepay-bills` 按完整运单号只读韵达一级交易明细，逐票实扣使用 `setlm_exp`。财务拉取寄件复用取件员规则，原始运单和流水保留。详见[财务模块](docs/finance_module.md#新湘对账)。

## 司机费用与财务对账

迁移 131–134 扩展固定与临时司机档案、人工填费、发货接货费用、司机申请与月账、后台收付及平台收入。服务只读融辉实结，办公室自行申报。见[迁移手册](docs/database_migrations.md)。

## 博益物流 MCP

[统一物流入口](../docs/boyi_mcp.md#一台电脑一个物流入口)按实际人员、账号和可见菜单查询。预付款分账号保留来源，一级与分部不能相加。原站报表只读，禁止动态地址和代填凭据。问题件核对页不得上传或提交，正式操作按独立授权和逐票确认处理。

百世 V5 寄件清单按开单日和授权站点读取，核对子单分页后按主单归集。财务寄件与手写单识别为只读采集，客户收入由经办人核实。

[统一开单](../docs/unified_waybill_order.md)由本人在后台或绑定飞书私聊操作。独立授权的 Codex 只可传一票非金额草稿和核对本人这次交接，不可询价、选价或提交。独立浏览器预填须本人指定原页，核对所选方案及版本，只填九项并回读。主程序校验人员、原卡、版本和平台回执。按票和网点提示须区分，不能自行计算加收或改写博益运费。三家并发试算，后台逐家可选，飞书普通询价汇总回复。韵达按实际件数复核只读，不得直接当作开单授权。正式提交须本人在后台核对所选平台的开单价并点击确认，先保存或复用博益单，再经已核验的平台端口提交，结果不明只查原单。

[运输工作台](../docs/transport_automation.md)使用[独立授权清单](../docs/mcp-client-tools.md)。插件仅按绑定实例与已审核包摘要调用，待办建议由主程序复核。可能加收、原始证据不全或结果不明时交人工。自动工单响应和取件接单跨客户端与插件实例防重。

内部业务调用、签名请求与旧 ZIP 映射见[主程序 MCP 工具](../docs/mcp-execution.md)。新增内部能力须在组合根注册并核对权限、输入、结果和读写核验，不向私网客户端自动开放。插件挂载只按当前已启用代次投影。

[运输快捷查询与耗时](../docs/identity_and_unified_chat.md#运输快捷查询与耗时)由统一会话按原有身份和手册授权执行。快捷规则只读，复杂对话沿用已有模型。私网批量工具须独立授权并具备对应单票权限，逐票核验，禁止整批重放。

[博益 MCP 接入](../docs/boyi_mcp.md)的本机预检、菜单检索、Chrome DevTools 原页预填与私网服务分开。不要自动打开、刷新或重置融辉录入页，可能真实领号。融辉主单客户联首打、司机正常签收和派方回单仅按已授权门店、人员及可信证据执行，结果不明不得重放。仅在双槽准入内对精确 `/mcp` 使用独立授权，未配置时关闭。人员查询权限、客户端、设备、平台与工具授权同时生效。不得借用后台会话、将内部接口开放给外部或自动发布新增工具。资金操作、接受价格和正式开单仅由人完成。跨平台核验仅逐票读取，原页控件和历史试算不能作为授权或正式开单价。签收与归档须绑定同一份司机凭证，分步回读，归档失败不得重发签收。实采菜单仅在本机保存，[清点结果](../docs/tms_page_inventory.md)不作为执行授权。
