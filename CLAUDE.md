## 当前插件源码边界

候选数量、问题件分类/说明由 V2 包明确提交。Host 只核验结构、权限、预览绑定、实际写入和独立回读，不重建业务默认值；具体合同与协同升级顺序见 `agent/service_v2_plugins/README.md`。

数据库迁移 055 将实体拆为 `agent_db`（运行/配置）、`waybill_db`（平台分表的运单/回单）与 `finance_db`（财务）。运行库中的业务同名对象是无副本的显式视图；写入按平台路由，运单 ID 必须带来源，回单 ID 保持全局唯一。后续 DDL、备份与跨实例迁移必须覆盖实体库及视图，详见 [分库说明](docs/database_domains.md)。

当前 ECS 数据库连接身份为 Agent `agent@%`、Console `console@%`，两者分别核验三个库的实际权限；旧 `n8n` 不再是 Console 连接配置。Console 独立凭据及 systemd 继承处理见 [分库说明](docs/database_domains.md#当前数据库连接身份)，不得在发布时覆盖为 Agent 或旧账号。

现行算法只在 `agent/service_v2_plugins/<plugin_id>_v2/payload/` 维护。每日应签规则与流程位于其 `payload/business/`，Host 只保存并核验插件明确提交的判断。核心发布只复制 `agent/scripts/release_scope.py` 列出的当前 V2 包。共享原页字段协议 `shared/ronghui_customer_problem_fields.py` 的变更仍属于核心协议更新。详见 `agent/service_v2_plugins/README.md`。

# 最高优先级：Git 版本控制

## 当前身份与统一对话边界

签收插件只更新已有后台运单，缺失单号明确报告未入库，完整资料由寄件同步补齐；不得生成残缺运单或把数据库错误当作缺失。规则与测试见 `docs/identity_and_unified_chat.md`。

系统只运行 Service V2 插件：V1 运行时、迁移配对、签名发行、Windows Worker 和旧逐日财务采集已于 2026-10 删除；迁移 064 删除了数据库中的旧插件行和只被旧代码使用的表，并把插件版本与代次约束为 `SERVICE_V2` 与 `super_admin_upload/builtin_bundle`。详见 `docs/plugin-platform-v2.md`。迁移 067（2026-11）退役融辉账户收支账本、统计查询抓取插件与财务数据源，财务模块已按 `agent/docs/finance_module.md` 重建为复式记账总账（迁移 068–072）。

发布服务身份由 `shared/release_identity.py` 定义，仅在内部 Token 和 Console 签名校验后开放精确健康检查及发布激活；不得作为后台账号或取得业务权限。

身份与 AI 对话：后台账号、飞书绑定和微信设备都归属同一张“人员”表（迁移 082），身份设在人员上，各渠道实时继承；身份分“后台页面”（模块可见/可操作）与“机器人”（飞书、微信、后台 AI 助手的能力，写操作可禁用、需本人确认、需他人复核或直接执行）两组，按请求通道判断（迁移 083）；机器人“需确认”的写类插件须本人在同一会话回复“确认”后才执行，财务数据默认“仅私聊”；有后台账号的人员随账号启停，超级管理员原生拥有全部权限。后台 AI 助手、飞书和微信自然对话共用会话服务、模型和工具目录；固定命令仍直接调用插件。微信个人号（官方 iLink Bot / ClawBot，迁移 081）由系统管理扫码绑定为设备，以 `wechat:<device_id>` 走同一飞书处理链，权限为身份与设备功能限制的交集，令牌只存 Agent 私有目录。权限修改必须同步 HTTP、直接查询、插件实际实例和模型工具调用边界。 细节见[维护说明](docs/identity_and_unified_chat.md)。

首页消息与收到工单保持超级管理员范围，读取融辉四个博益账号（操作场 `default`、大祥 `price_default`、大祥S `daxiang_s`、自提部 `self_pickup_problem_upload`）与韵达 `yunda`。融辉投诉只用操作场查四站被投诉，主动投诉与申诉列表留在独立投诉页。消息中心将近 30 天仍待我方回复的记录并入近 3 天的问题件，按平台和原问题件编号去重，排除邵阳操作场发布的融辉问题件。其他分类保留原账号范围和操作场过滤。分类口径不同不重复相加，未知数量为 `null`，刷新和查看正文不标记已读或处理工单。正文只作进程内短缓存；首页不展示或请求应签统计，应签直接查看飞书表。来源、接口及登录初始化见 [消息监控说明](docs/monitoring_messages.md)。

当前调用边界以 [业务接口与独立插件架构](docs/architecture_direct_invocation.md) 为准：普通页面通过 MCP 工具执行业务，插件使用真实 Invocation，不积压或登录后续跑。旧 Command/Run/Step 控制平面（Runner、审批、Outbox、事项中心）代码已于 2026-11 删除，旧表由迁移 066 删除。


V3.2 维护边界以 [docs/low_maintenance_v32.md](docs/low_maintenance_v32.md) 为权威索引：所有插件都是功能插件，统一在自动化页（2026-12-04 迁移 102 退役最后一个“采集器”类插件，主程序不再接受采集器包）；AI contribution 可选；账号引用及平铺常用参数使用宿主简单设置；历史包回退须有本实例已提交版本证据。局部入口见 `agent/scripts/plugin_maintenance.py`（仓库根相对路径），整轮入口为 `agent/scripts/accept_low_maintenance_v32.py`。

财务第⑦期（迁移 109–114）按 `agent/docs/finance_module.md` 核对。期初与真实收付分开，未确认的现金流阻止结账和正式导出。每日资金核对只纳入已确认的经营专户，飞书提醒默认关闭。

韵达对账单的[分部对账](docs/finance_books.md#韵达分部对账)按账套保存核对结果与人工记录（迁移 150）。派费全额归分部，返货服务费和已扣费用按实账归属。只读平台，未核明细不自动补扣或冲账。

日常开发、提交和正式发布统一使用跟踪 `origin/main` 的 `main`。多个工作树并存时，用 `git worktree list` 定位已检出 `main` 的目录，按分支和上游判断用途。不自动创建分支、Draft PR、恢复引用或备份标签；只有用户另行要求时才使用独立分支。禁止 `git add -A`、强推或覆盖他人提交。不得提交凭据、业务原始资料、运行态和输出报表；同步未完成时不得报告已交付。

## 固定执行流程

1. 开始前执行 `git status -sb`，检查并保留用户已有改动。
2. 执行 `git fetch origin`，确认当前分支是 `main` 且上游为 `origin/main`。只以快进方式更新，遇到未提交改动或分叉时先核对归属。
3. 每次新任务先查看下方「本地项目档案」入口，按任务范围查阅相关资料；修改前读取本文件、目标模块的 `AGENTS.md` 或 `CLAUDE.md`，以及相关索引文档。
4. 执行与风险相称的测试、静态检查和敏感信息扫描。
5. 使用 `git add -- <明确文件列表>` 只暂存本任务文件，并用 `git diff --cached` 复核。
6. 提交并推送到 `origin/main`，核对本地 HEAD 和远端 `main` 的提交号一致。
7. 在交付说明中给出提交 SHA 和验证结果；用户要求 ECS 同步时按发布手册完成并核对线上版本。

详细操作和国内网络处理见 `docs/git_workflow.md`。

## 本地项目档案（新任务先查）

- Windows 位置：`C:\Users\DENG\Desktop\博益项目档案`。
- WSL 对应位置：`/mnt/c/Users/DENG/Desktop/博益项目档案`。
- 该目录集中保存项目总任务书、阶段收尾要求、阶段核查、发货吨位与飞书知识验收、生产发布记录，以及服务器 B 的独立部署任务书。详细清单见 [本地项目档案索引](docs/README.md#本地项目档案)。
- 每次新任务先查看目录清单，再只读取与当前任务相关的文档和证据；目录不可达时如实说明，继续使用可核实的仓库资料，不猜测档案内容。
- 档案用于任务背景与历史追溯；以本次用户要求和现行仓库、线上核实结果判断当前状态，旧任务书不自动构成本次任务的执行授权。原始档案保留在本机，仓库只维护入口和摘要。

# 项目结构与边界

`boyi-logistics` 是公开单仓，目录职责如下：

- `agent/`：Agent 服务、飞书接入、TMS 自动化工具、发布脚本及其模块文档。
- `console/`：Console 服务、模板和静态资源。
- `shared/`：共享领域模型、金额规则、接口契约与仓储抽象；不得读取环境变量或产生导入副作用。
- `shared/plugin_json.py`：已验证插件定义和运行数据的原样 JSON 存储及摘要；日志脱敏不得修改业务配置、参数、代次快照或租约数据。
- `tests/`：跨模块共享测试；模块测试仍保留在各自目录。
- `devices/lab/`：[AI 客服便携试用包](devices/lab/README.md)将本地语音工作站和 MaxKB 客体封装在独立目录。只用已有硬件加速，不注册 WSL 或安装宿主服务。内存不足、知识版本失效或检索不可用时暂停 AI 电话，不降级接听。
- `devices/driver/`：[博益派送安卓端](devices/driver/README.md)手机只安装 APK。门店 Windows 电脑运行 `devices/driver/native_print/`，仅为司机签收联向指定佳博 GP-1334D 发送原生 TSPL。从 2.3.6 起，已登录司机可以在 APP 内检查和安装同签名新版。通过 `devices/driver/publish_update.ps1` 单独发布 APK，核心发布不分发安装包。新站默认只收图核对，超级管理员可直接开启正常单自动签收。异常单交办公室，结果不明不重打、不重签。发货人和发货网点联系方式仅供接单司机查看。可接单及本人运单按主单同步融辉问题件原文，含正文里的联系电话，可加密离线查看。查询失败另行提示。2.4.1 的「送货」按本人和北京时间当天列出运单卡片，可筛选已接单、已签收、待送达和需处理。可直接撤销、联系收货人、导航、拍照或登记送不了。集中拍单和混选首打、补打都在本页。接单只在「接单」页操作，扫码或点单后留在原页。2.4.2 起扫主单或标准子单先看运单，可先拨号，再接单或跳过。仅扫码成功卡上的「撤销本次接单」免二次确认。2.4.5 的接单页分全部、今日应签、今日免责。未到应签日的可派送单仅在全部显示，可提前接单。后台和手机共用 `shared/driver_publication.py` 读取当日已核验的飞书应签明细。历史到期且今天未免责的派送单归入今日应签，今日免责仍可接单。公共清单只列已到货的可接派送单，自提在后台只读，异常签收由办公室核实。2.4.6 起卸货时可独立扫一张子单查本站整票、拨号和接单，司机找货点齐后可上报并派送，由办公室核实并在融辉手动补扫。上报不写到货统计或应签明细。超级管理员在「司机派送 → 派送设置 → 门店打印」选择签收联打印机。待派可按票拨打收货人电话，展示同票司机拨号摘要，有新增同事记录先提醒。点击不表示接通。仅联系不上收件人、客户要求延迟派送允许司机确认说明和截图后提交融辉，其余异常交办公室处理。签收联优先识别原条码，回单核对融辉原回单号，辅助认单只能人工复核。派费与到付、货款分开核对。接单前按飞书明细顺序排列，不请求定位。路线规划只用本人已接、系统到齐或实物点齐已上报且可配送的货，导航前复核版本，分段跳转高德。已送稍后拍同步到后台，不触发签收或计费。迁移 137 支持跨天交接，确认未送的可再派单自动退回，未签且已送或状态不明的票由办公室核实。

原始业务表格/PDF、财务元数据、OCR 原图、生成报表和运行态不属于源码仓库。所有配置凭据只通过环境变量或部署环境注入，禁止写入代码或文档。

公开文档、页面示例和测试资料使用明确虚构的数据，不复制真实客户或联系人的号码、地址、运单记录及经营报价。按实际用途区分访问凭据、资源标识和公开服务地址，不因字符串格式相似就删除有效业务配置。用户明确授权的历史清理及旧副本处理见 `docs/git_workflow.md`。

## 文档与模块规则

- 修改代码前先读取 `agent/docs/code_navigation_index.md`，再读取目标目录的 `AGENTS.md` 或 `CLAUDE.md`。
- 仓库级文档入口为 `docs/README.md`；实现检索默认使用 Git 跟踪且标记为现行的文档，用户指定的本地项目档案按上述入口补充查阅；历史计划、外部页面快照和运行态文件不得直接作为当前事实。
- 结构、入口、业务链路或发布方式变化时，同步更新对应层级的 `AGENTS.md` 与 `CLAUDE.md`，两套规则保持一致。
- 同一业务逻辑只能有一个实现；修改上游字段、公式或常量时必须搜索并检查所有下游引用。
- 线上运行时使用完整包路径，禁止依赖当前工作目录的裸导入或长期修改全局 `sys.path`。
- 旧脚本必须置于明确的 `legacy` 或离线命名空间，并与线上运行路径隔离。
- 数据库结构只由 `agent/migrations/` 的顺序 SQL 和部署期迁移器维护；服务、仓储、同步工具和 Console 请求路径只能校验结构及读写数据，不能运行 DDL。
- Console 保持现有 HTTP 框架；`console/app.py` 只负责组合、生命周期和请求分发，业务实现必须进入 `console/services/`，路由识别进入 `console/routes/`。
- TMS SessionBroker 只保留稳定门面；provider 执行、adapter、状态持久化和响应验证分别位于 `session_provider_base.py`、`session_adapters.py`（百世微信扫码为 `session_best_adapter.py`）、`session_persistence.py` 和 `session_validation_service.py`，调度器只依赖公开接口。
- TMS 登录浏览器必须在按账号隔离的 staged 子进程中运行，总期限由非敏感配置 `TMS_BROWSER_ACTION_TIMEOUT_SECONDS` 控制且默认 120 秒；同账号并发登录或执行立即 `BLOCKED_LOGIN`，不同账号互不阻塞，token/epoch 不匹配的迟到结果不得提交。通用 Broker 只做本地账号/资源绑定检查；业务动作直接访问真实目标并由响应登录页进入 `BLOCKED_LOGIN`，完整 capability 矩阵只用于后台监控且不得成为执行门禁。
- `agent/agent/` 不得依赖 `tools` 或 `feishu`；跨包回调和事件必须由 `agent/main.py` 组合注入，或通过 `shared/runtime_events.py` 的中立契约发布。
- 生产与 CI 固定使用 Python 3.10。服务依赖必须在各自 `requirements.txt` 和 `requirements.lock` 精确固定。Agent 与 Console 每个组合共用同一受管环境，逐锁核验精确版本和实际运行能力。同一阶段对该环境执行一次 `pip check`，不同阶段与组合独立复验。双锁联合摘要保留 v1 算法。按[同锁多构建与重建](agent/deploy/slots/README.md#同锁多构建与重建)先完成兼容过渡，v2 只允许按核准清单在全新最终路径构建并原子绑定。同 SHA 禁止换绑，复用与回滚只读。构建策略变化须共享发布。已启用 v2 后按[引导升级顺序](agent/deploy/slots/README.md#v2-引导组件升级)核准新旧整套身份和两端控制器，默认只允许完全一致的引导。更换 Python 前按[迁移方案](agent/deploy/slots/PYTHON_MIGRATION.md)隔离验证两套控制器、插件和独立服务。维护回退使用当次暂存目录中的精确材料。双槽成功发布保留当前组合、最近一次完整回滚组合及依赖。旧页面静态资源在代码退役后至少保留 7 天。维护回滚包和数据库快照仍需单独验收与清理。
- 提交前运行 Ruff、工具清单、仓库卫生、文档链接/元数据/镜像同步、内部 API 契约与导入边界检查，GitHub Actions 也必须覆盖这些检查。跟踪文本统一 UTF-8 无 BOM，单个 Python 文件不得超过 3,000 行。
- `.env` 只允许由服务或脚本入口通过显式 bootstrap 加载一次；库模块、测试导入和共享模块不得读取 `.env`、创建运行目录或连接数据库。

## 业务接口与插件调用

页面业务入口、[客户共享补图](docs/receipt_share.md)和插件代理共用[主程序 MCP 工具](docs/mcp-execution.md)。补图仅在 Agent 内以任务身份读取已匹配的运单图片，不借用后台会话。页面动作与[工具清单](docs/mcp-page-tools.md)同步维护。已有业务规则随 ZIP 热更新，公共协议、工具和数据库改动仍需配套核心。仓库本地组件在 `devices/warehouse/`，现场资料不得入库。

- Webhook/Event 状态中的所有 `READY` 简称都必须解释为“持久注册与当前进程可信 `ServiceV2ManagedIngress` 绑定同时有效”的离线 backend；未绑定调用返回 `PROJECT_RUNTIME_PROJECTION_STALE`。该状态不代表公网入口、外部事件源或可靠投递。
- EXT006 的结构拆分边界固定为 `agent/agent/automation_plugins/production_snapshot.py`、`agent/agent/automation_plugins/production_projection_identity.py`、`console/services/automation_project_contributions.py` 与 `shared/automation_plugin_generation_transition_repository.py`；它们分别单点承载 generation 快照编译、进程投影精确 CAS 身份、Console active contribution 归一化和 migration 034 activation journal/reverse/block，禁止复制回聚合模块。
- EXT007 的 Service v2 离线开发入口固定为 `agent/scripts/service_v2_plugin.py`，源码/打包、报告和真实本地模拟器职责分别位于 `agent/agent/automation_plugins/developer_v2.py`、`developer_reports_v2.py` 与 `developer_simulator_v2.py`，Manifest 编辑器 Schema 位于 `agent/extension_sdk/schemas/manifest-v2.schema.json`，完整边界见 `agent/docs/service_v2_developer_tooling.md`。从仓库根目录以 `PYTHONPATH=agent python -m scripts.service_v2_plugin` 运行 `init/validate/package/inspect/permissions/diff/test`；源码根只允许 `manifest.json + payload/`，以及 Manifest 声明时固定的 `settings/` 静态设置页，必须先按名称拒绝敏感候选再读取，ZIP 必须确定性生成且不可覆盖。`validate/inspect/permissions/diff` 只作已验证工件的离线投影，`diff` 不声明项目兼容；`test` 只接受闭合场景并要求真实 `bwrap + prlimit`、无网络、最小环境、一次性本地 capability 和受信系统 Python 3.10，依赖环境未支持时显式失败。该工具链绝不连接生产、安装插件、创建 grant 或改变授权。
- Service v2 ZIP 插件的开发、无签名超级管理员安装、能力代理和托管数据合同见 `docs/plugin-platform-v2.md`。只接受 `schema_version=2 + runtime_model=service_v2` 的 Manifest，不得回退解析；插件只允许受 Bubblewrap、`prlimit` 与无网络命名空间共同约束的 Linux Python 3.10 隔离子进程，通过 Host API 使用声明能力，不能携带自定义前端、凭据、SQL/DDL 或直接访问网络/数据库/任意文件。Provider 的每个操作必须以 `{name,effect}` 声明不可变五态 effect；Host capability 的 effect 只由独立 `HostCapabilityRegistry` 按精确 API/capability/action 权威给出，风险、锁、Evidence、重试、Harness 与 Broker `read/write` 投影均由 effect 机械派生，禁止按操作名或 lifecycle `effect_kind` 猜测。跨插件调用只经已声明依赖的 `service.invoke`：静态 grant 只开放受保护的动态 effect 分发，真正的 effect ceiling 来自调用 contribution 的精确治理，分发前还必须解析并核对 Provider 的精确 effect；`read/compute` 不标记写尝试，三类写必须先由宿主标记再调用并用 Host 观测与独立 Evidence 闭环。Registry output Schema 只约束业务 `data`；Service v2 的 Host 调用引用只能放在独立 Broker 信封与 Python-only observation，不得在 Schema 校验后注入 `data`。浏览器只开放逐项受审 action，未注册的 browser/http/file/event 能力固定 `CAPABILITY_UNAVAILABLE`。依赖失效必须撤销进程路由并持久化关闭消费者物理定时，恢复后再按 committed generation 重新准备。运行时贡献投影、生成仓储调度门禁、项目 contribution 路由和 Console 生命周期适配器分别拆分到专用模块，禁止重新堆回超长聚合文件。双打卡 v2 在生产真实提交与独立写后核验前不能视为真跑验收完成。
- Service v2 的 Console/Scheduler/Harness/Feishu/Webhook/Event 热投影只认带 durable activation phase 的 committed generation：generation CAS 同事务保存 `PENDING_PROJECTION` token 和旧项目/策略/任务前镜像，Provider reference、`ManagedContributionRegistry` 与 strict APScheduler reload 共用投影锁，完整刷新后才切 exact active generation 并 ACK `ACTIVE`。刷新或 ACK 失败必须条件化 reverse CAS 并精确恢复旧 durable/process 投影；目标新代存在任何 lease 历史、未知写或并发漂移时不得回滚，而要标记 `BLOCKED`、关闭 Scheduler gate、撤销全部项目进程路由并 tombstone 动态 Job。权威空 generation 也必须经过同一原子切换并立即清除旧 active route；DRAINING 只保留诊断/租约事实，不占全局飞书命令、Webhook route 或 Event name。重启时 `COMMITTED/PREPARED/PENDING_PROJECTION` contribution journal 必须与权威计划精确相等；`TARGET/PREPARING/WAITING` 只允许逐项验证已持久化子集，再从 snapshot 原子恢复整代 PREPARED reservation 续做；`DRAINING/DISPOSING/BLOCKED` 只恢复非路由诊断，`ROLLED_BACK` 不恢复 contribution。启动时先构造但不启动 Scheduler、绑定 strict/emergency 投影器并恢复 durable phase，ACK 完成后才启动；`PENDING_PROJECTION/BLOCKED` 不能开启新调用 lease。停用和卸载同样先严格刷新物理 Job 再撤销贡献；Catalog 只对白名单投影 `active_contributions` 和 `ACTIVE/STALE/INACTIVE`，Console、Harness、动态飞书、动态 Webhook 与 non-durable Event 均只从 exact `COMMITTED/READY` active 贡献开放对应入口，Console 可安全显示 Feishu/Webhook/Event active kind，但三者都不得进入浏览器手工调用清单；仅提供 service、没有已启用 Console/Scheduler/Harness/Feishu/Webhook/Event contribution 的 v2 不得伪造 marker。动态飞书只在 pending、登录、确认和宿主固定命令全部未命中后按大小写敏感的精确命令解析，调用方只提供已验证 event/sender/chat，不得提交项目、服务、操作、参数、账号或资源；宿主无条件拥有的登录、任务取消、扫描确认、审批绑定与宿主固定命令文本使用实际运行 parser 在整批 prepare 时拒绝，跨项目动态命令冲突同样不得留下部分 reservation，Invocation 接受事务还会再次核对 exact registry identity。动态 Webhook 按全局大小写敏感的 exact `POST + route` 整代原子占用；Dispatcher 只接收已验证 method、route 与稳定 `source_event_id`，项目、service、operation、业务参数、账号和资源均由 exact Registry identity 与签名项目合同派生，调用方不得覆盖，Policy 在接收 Invocation 前和同一接受 UOW 内再次核对 Registry；`managed_webhook_router READY` 仅表示无网络宿主 Dispatcher backend 可离线调用。Non-durable Event 按全局大小写敏感的 exact event name 整代原子占用；Dispatcher 只接收已验证 event name 与稳定 `source_event_id`，调用面零 payload/业务参数，Policy 同样在接收 Invocation 前和同一接受 UOW 内核对 exact Registry identity。`managed_event_dispatcher READY` 仅表示 `durable=false` 的无外部总线离线 best-effort backend，Invocation 成功接受后才持久化，接受前事件可能丢失；`durable=true` 仍为 `CAPABILITY_UNAVAILABLE`，绝不降级。真实 event source、payload/version 合同、Outbox fan-out、ACK/retry/dead-letter/replay、跨进程仲裁、数据库迁移、部署和生产故障注入，以及真实 Webhook 公网 namespace/验签/反代/流量均为 `PRODUCTION_GATED`。Harness 是固定不可停用模块，Session 仅内存保存并绑定签名 MySQL 管理员；通用只读工具投影必须绑定真实签名 `runtime_permissions`，只接受 `read/compute + harness_allowed=true + broker_effect=read`；自然对话执行插件另经统一会话服务的已授权插件入口，不能把此只读投影约束当成全部 AI 的能力上限，浏览器与模型不得提交项目、服务、操作、账号或资源身份。该机制不改变 `shared/runtime_events.py`、Host `event.publish`、Webhook 或 Feishu，自定义插件前端继续禁止。
- TASK-EXT-010 的固定模块槽位只允许 `waybill_entry.actions` 与 `waybill_entry.validators`，且只挂载 Console 本地博益手工录单 frame `/ocr/boyi/frame`，不进入韵达/融辉跨域原页。插件只贡献 `read/compute` Provider operation；浏览器只看到 `{slot,handle,title}`，动作按钮的固定 Host JavaScript 只向同源 Console POST `{request_id,waybill}` 并携带一致的 canonical `X-Browser-Request-UUID`。19 个草稿字段统一从 `shared/waybill_entry_extensions.py` 导入，项目、generation、service、operation、effect、账号、资源、Actor、角色及任意参数均由 Registry、项目合同与 Policy 派生。validator 不依赖浏览器门禁：Console 在实际 `/waybills/manual` 落库前从同一表单构造闭合草稿，调用 Agent 的 active-set 端点；Agent 对开始/结束完全一致的当前 active validator 集合逐一执行，invalid、超时、调用失败、响应或集合漂移都阻止本次保存。投影失败不影响页面，稳定 active 集合为空才继续原生保存。禁止插件 HTML/JS/CSS、远程前端、DOM/Cookie/内部接口访问和隐式 fallback；本任务无数据库迁移，真实外部写、生产数据库、真实 TMS/飞书和部署继续 `PRODUCTION_GATED`。
- 生产 Connector 由 `production_connectors.py` 组合已审核的到货、扫描、问题件、寄件、签收、客服和每日应签接口。账号/资源只在 Host 解析；真实操作观测与独立写后验证不能由插件自报替代。融辉网点打卡使用已审核 browser.session 动作；R7 车线打卡通过通用 `http.request` 使用所选账号登录态；具体业务接口、站点规则及回读条件全部在 ZIP 内。新网页业务优先复用通用账号请求，不新增专用 Host 业务分支；边界见 `agent/docs/plugin_account_http.md`。fixture tracking 只供显式隔离测试，不能注册成生产业务接口。
- Console AI 与飞书、微信自然对话共用会话服务、当前激活模型和工具目录；固定查询/插件关键词先直接分发，不经过模型。身份权限实时生效：后台 AI 助手与飞书、微信都按人员身份的“机器人”组，“需确认”的写类插件须本人回复“确认”，财务数据默认仅私聊；AI 可调用已授权插件；扫描/自提/分批先精确预览再确认，模型不能自行指定账号、资源或执行身份。对话上下文保存在当前 Agent 进程，刷新可读取，重启后不恢复。清空会话或重启不会删除单独保存的脱敏轮次审计、动作判定和插件调用记录。交互确认状态按各自生命周期管理。模型缺失或失败不得回落旧 Agent。
- 插件的日常入口是 `/automations`（财务/客服“数据源”页随迁移 102 删除），底层共用同一安装、升级、启停、调用与卸载机制。`/extensions` 仅做 GET 重定向，旧生命周期 POST 返回 410。Service v2 安装意图只含实例名称和权限确认，安装后默认停用。账号引用和平铺常用参数可用宿主简单设置；复杂配置或资源角色使用 Manifest 声明的 `settings/index.html`，仅经隔离 iframe 的受控桥操作自身配置。配置 CAS 与定时 CAS 分开保存并互相保留。“每天指定时间”的时间点属于主系统定时器：只改时间点时在一个事务内改写当前已提交代次的定时行、记录迁移 058 的变更事实，并只同步该插件的定时任务，不新建代次；定时方式与开关仍属于项目配置代次。Harness contribution 可选；声明后才向获准身份和渠道开放 AI 能力，需确认的业务仍先预览再确认。详见 `docs/low_maintenance_v32.md`。
- 现有生产业务的 Service V2 包及 Connector 已实现，业务算法在独立 ZIP 内执行，宿主只提供已审核接口；Connector 可调用的原语只来自 `agent/agent/automation_plugins/reviewed_primitives.py` 的静态清单。固定飞书命令与既有 Webhook 的归属写死在 `agent/agent/automation_plugins/fixed_entrypoints.py`，只发往对应插件唯一启用的实例，零个或多个都明确失败。隔离测试不能替代实际业务验收。
- DeepSeek 余额不足时暂停当前配置，充值后由 Agent 自动复查或超级管理员在“智能模型”刷新。仅恢复后续调用，不切换模型、不重放任务。详见[统一对话](docs/identity_and_unified_chat.md#模型余额与恢复)。
- 业务 AI 能力（AI 阶段 0–5，迁移 074–077）统一经 `agent/agent/ai_tasks/gateway.py` 调用全局唯一激活模型：输入先脱敏，输出须过任务校验，每次运行写 `ai_task_runs` 审计，不得直接调用 `llm_client`。客服问题件 AI 只给建议、提炼模板供人审核；问题件只认原平台一个来源（2026-12-04），建议、存案例、待确认与自动回复候选都由 `agent/agent/tms_runtime/problem_live.py` 实时读原平台（55 秒进程内共用缓存），学习记录按“业务账号＋原平台编号＋方向”保存（迁移 101），每天 21:30 学习扫描把融辉原站人工回复存为案例；自动回复只用于人授权的模板，经 `customer_problem_auto_reply_v2` 插件与宿主写前现读/写后回读，每条飞书通知。插件可在 `config_schema.properties.flow["x-flow"]` 声明积木，流程规则只由 `shared/plugin_flow.py` 在代码里检查，AI 只在积木范围内给方案、不保存。详见 `agent/docs/customer_service/module_overview.md` 与 `docs/plugin-platform-v2.md`。
- 系统保持 Agent + Console 双服务；Agent 提供直接业务接口、独立插件调用、账号会话与模型接口，Console 负责页面和本地业务读写。禁止新增独立 LLM 服务、消息中间件或 Console 侧编排器。当前边界见 `docs/architecture_direct_invocation.md`。
- 插件由 `DirectPluginInvocationService` 创建 Invocation（迁移 044），准入核对账号、资源、权限及 committed generation。相同请求标识和参数返回原记录，参数冲突则拒绝。同一实例的调用互斥，已受理的调用可以在进程内等待。宿主写入按物理目标协调，等待时限受授权有效期约束。总容量已满或发布交接期间拒绝新调用。未知写入仍按业务目标核对，不重放。
- 普通查询/录入经 `business_composition.py` 与 `DirectBusinessService`，插件经 `DirectPluginInvocationService -> PluginExecutionRouter`，固定关键词与定时直接调用该入口。代次租约与写回执只绑定 Invocation；旧 `/internal/v1/commands|runs|work-items|approvals` 接口已删除。
- 登录恢复与服务重启不恢复或补跑旧调用；当前进程的短暂资源等待遵守 30 秒上限，终态不积压。定时使用现有 APScheduler 直接调用插件，不增加持久待领取队列。
- 新 Invocation 的开始/结束时间明确使用 UTC；不修改数据库时区，不把数据库本地时间直接标成 UTC。
- 历史未知写回执与租约只读保留，不提供核验、恢复或重放入口；新调用只按 Direct 自身仍有效的租约协调实际写范围。
- 新调用事实由 `shared/plugin_invocation_repository.py` 保存；业务发布、代次 lease 和写回执使用显式 Unit of Work（`shared/orchestration_repository.py`），连接 `autocommit=False`，运行时禁止 DDL。
- 项目权限、账号范围、签名和写后条件仍须核验。LLM 只可选明确开放的接口；固定指令、手动和定时直接执行当前插件入口。未知写保留事实，新请求创建新 Invocation。
- 生产已经执行的 `014_control_plane_task_cutover.sql` 必须保持与 `schema_migrations` 一致的原始字节，不得把后续修复回写到旧迁移；`015` 建立任务级策略表，`016`/`017` 完成账号与任务合同升级，`018` 建立项目代际和一次性授权证据。这些已执行迁移只作建库记录，当前发布不再核验 018 marker 或旧任务数量。
- 迁移 `035` 只闭合已过期、关联 Run 为 `FAILED_TERMINAL/GENERATION_LEASE_INVALID` 且没有任何 write-attempt receipt 的遗留 generation lease，并将其幂等标记为 `FAILED_BEFORE_WRITE`；不能放宽任一证据条件，也不能处理可能已经跨过外部写边界的租约。
- 保存或清除账号凭据必须登记实际在用账号，与本次 Direct 插件、普通查询及写操作互斥；有调用仍使用该账号或无法核实状态时明确拒绝修改，不能覆盖正在使用的登录态。账号、来源与项目绑定仍由宿主核验，客户端不得自报；持久 PROJECT_FULL_AUTO 管理员意图不随凭据变化改写。缺账号或登录态直接结束本次调用，登录恢复不续跑。
- 原单服务维护发布持有远端互斥锁并保存本次源码、数据库、依赖环境与迁移/marker 前镜像；release hold 同时停止新普通查询、新插件调用和定时触发，等待已开始的读取、写入与业务落库真正结束后才停服务。新进程在 marker 存续时保持 hold，健康（含 Direct 调用为零）、签名身份、迁移与依赖检查通过后才激活 Direct 调用及 Scheduler。marker 删除仍是发布提交点；删除前异常保留 marker，激活请求发出后不得自动回滚可能已开始执行的业务。历史 bootstrap 只撤销本次产生的状态，并依既有发布脚本按逆序恢复，不改写已执行迁移字节。
- 核心发布在 WSL 从已核验提交生成白名单、文件指纹和单个压缩包，北京校验 SHA-256 与清单后再执行远端发布。按目标保留回滚材料；计时只记录阶段、耗时和计数，不记录 SQL、业务参数或凭据。
- 统一使用 PowerShell 7 的 `agent/deploy/publish_to_ecs.ps1`。依次运行 `-CheckConnection`、`-CheckOnly -Target auto`、`-Target auto`。预检和发布按同一范围比较，纯说明文档不触发自动切换。紧急授权仅缩短计划窗口。禁止为满足内存门槛重启或停服。资源不足时保留旧服务并中止，任何另行重启或停服必须事先取得用户明确确认。
- [V4 协同发布](agent/deploy/v4/README.md) 普通和紧急双槽发布默认经马来西亚 B 增量传输，故障中止，不自动直传或停服。用 `-TestV4Transport` 隔离演练。Windows 固定身份的 OpenSSH 负责两端控制。B 只接收 Git 白名单与内容缓存，北京核验 WSL 原始 tar 摘要后才能暂存。两机时间无可靠证据或误差界达到一秒即阻断。生产渠道、客户资料和运行态始终留在北京。
- 双槽预热前，目标和在用组合各用自身的 Agent 迁移器及解释器只读核对账本，均须零待执行。跨 149、150 按[迁移与回滚验收](agent/deploy/slots/MIGRATION_ROLLBACK.md)先准备经评审的相邻过渡版。禁止双槽执行 DDL 或改写已安装版本。
- 未安装双槽时，`-CheckOnly` 可使用与本地 HEAD 一致的已暂存版本只读检查在途任务。终态任务收尾即退出，不核对历史业务结果，不删除记录或自动重放。详见[在途任务检查](docs/v4_history.md)。
- [执行历史清理](agent/deploy/retention/README.md) 每日 03:30 只精简到期详情，保留防重标识、未知写回执与租约及业务所需证据，不改变任务状态。
- 发布默认走 [V3 双槽](agent/deploy/slots/README.md)。按实时指纹选择 Agent、Console 或协调切换。候选只读预热，保留旧版直到核验执行权、激活状态和真实路由。业务忙、消息交付不明、资源不足或不兼容时中止。紧急仅放宽计划时间，首次停服接管及维护发布必须另有明确窗口。常驻网关已恢复且无在途事件的接收异常按[接收故障归档](docs/v4_channels.md#接收故障归档)保留历史，未结业务和回执仍阻断交接。
- Console 管理员操作必须有真实 MySQL 会话、同源校验和服务端签名；Basic Auth 不具备写权限。飞书身份只经 `FeishuBindingService` 的一次性绑定码绑定，实时复核当前有效绑定及其继承权限；权限管理仍要求超级管理员。

## 安全与数据规则

- MySQL 目标迁移与 TLS 连接统一由 `shared/mysql_connection.py` 管理；非敏感运行态目标配置同时覆盖 Agent/Console/迁移器，保留既有凭据加载方式。切换、核验和回退见 [RDS 迁移说明](docs/mysql_rds_migration.md)。
- 生产库是跨地域 RDS（ECS 北京→RDS 杭州公网 TLS，单次往返约 35ms，新建连接约 0.27s）：批量写入的 VALUES 只用占位符，热路径不为不变数据重复建连接或事务；写入回执与写后核验不因性能省略。Agent 编排事务与身份检查复用 `shared/connection_pool.py` 的空闲连接；命名锁仍用独立原始连接。约束与实测见 [跨地域访问的性能约束](docs/mysql_rds_migration.md#跨地域访问的性能约束)。

- 永远不要读取、打印或提交 `.env`、凭据文件、私钥或其他敏感内容。
- 密码、Token、Cookie、Authorization 和原始请求体不得写入日志、审计记录或异常输出。
- 影响财务结算的金额必须使用 `Decimal(str(value))`，明确空值语义和最终舍入规则，并执行行数、总量、极值及关键反算校验。
- 页面和第三方接口逻辑必须来自真实页面、真实请求或官方契约；缺字段、多候选或解析失败必须显式失败，不得猜测或静默回退。
- ECS 发布固定通过 Tailscale 连接 `boyce@100.107.181.3`；Windows 系统 SSH/SCP 以 `HostKeyAlias=123.57.106.70` 复用既有已验证的服务器身份，该别名不是公网连接目标。禁止 `root`、密码回退、跳过主机校验或自动改走公网；连接预检见 `agent/deploy/publish_to_ecs.ps1 -CheckConnection`。

## 博益派送 Android

- [办公室签收复核](devices/driver/README.md#办公室签收复核)仅限司机已确认交付且只待识别核对的本次原件。核对通过后仍由既有签收任务复查融辉。已办理或结果不明只回查，不补签。

- 修改 `devices/driver/` 界面前先读[司机端 UX/UI 规范](devices/driver/DESIGN.md)。以 Material 3 自适应布局为标准，复用博益品牌资产和状态色，按可用窗口、默认大字和司机任务流程验收。

## Console 移动端框架

- Console 的唯一导航目录在 `console/navigation.py`；桌面侧栏、移动底栏、更多面板和后端白名单都从这里读取，禁止在模板或路由中复制导航清单。
- 管理员移动底栏偏好只保存到 `admin_users.ui_preferences_json`，其 schema 迁移必须新增到 `agent/migrations/`。应急 Basic Auth 没有管理员 ID，必须明确拒绝同步，不得以浏览器本地存储回退。
- 通用壳层在 `console/templates/base.html`、`console/static/style.css` 和 `console/static/console_ui.js`；Logo 使用内容哈希命名的 `console/static/assets/boyi-logistics-logo-7e1f2994.webp`，Feather 图标使用锁定版本的本地资源 `console/static/vendor/feather-4.29.2.min.js`。字体按首屏、常用字和完整回退分层存放在 `console/static/assets/fonts/`：中文固定使用思源黑体，英文与数字固定使用 Inter，不得改回在线字体或图标服务。响应式页面必须保留 WCAG 2.2 AA 的键盘、焦点、触控和减弱动效支持。
- 视觉与产品约束见根目录 `PRODUCT.md`、`DESIGN.md` 及 `.impeccable/`；前端新增、修改页面与设计规范变更统一走技能 `.claude/skills/boyi-frontend/SKILL.md`：按 `DESIGN.md` §7.1 统一组件实现，规范变更按 §14 同步全部规范文件（一致性由 `console/tests/test_design_consistency.py` 检查），按 §13 固定验收标准验收。前端规格包与验收结果放在项目内 `design/`（只留本机）。

## 本地与生产隔离

- ECS 是飞书机器人、定时任务和生产自动化的唯一长期运行源；本地 WSL 仅用于开发调试和临时验证。
- 部署前必须确认本地 Agent 已停止，并确认远端用户、工作目录、Git SHA、当次回滚材料、迁移预检、健康检查及失败回滚链路；按[双槽保留规则](agent/deploy/slots/README.md#发布后清理)清理已验收且无引用的更早版本。飞书、微信[独立接收器](agent/deploy/slots/GATEWAYS.md)沿用原状态和固定环境，重启或停服须提前确认。
- 生产服务只监听回环地址，公网入口必须经受控代理和鉴权。双槽默认由 Console A/B 监听 `8765/8767`、Agent A/B 监听 `9001/9002`。Console 通过 Nginx 的 `127.0.0.1:9000` 访问当前 Agent。端口映射见 [槽位路由](agent/deploy/slots/route.py)，当前槽位以实际路由和健康检查为准。

## Agent 内部接口安全基线

- `AGENT_INTERNAL_API_TOKEN` 只证明服务调用方，不代表管理员身份；只允许由运行环境注入，不得写入源码、文档、日志或审计记录。Console 管理员身份必须使用独立 `CONSOLE_AGENT_SIGNING_SECRET` 对精确请求和真实 MySQL 会话快照签名，Agent 不信任请求体中的 actor、roles、source 或 authenticated_by。
- Agent 仅公开精简 `/health`、`/feishu/webhook/event` 和带独立 Webhook Token 的 `/webhook/*`；其他 `/admin`、工具、知识库、调度和账号接口要求 `X-Agent-Internal-Token`。任何业务工具或插件子进程不得继承该 Token，只能使用按工具/target 绑定的短期执行能力访问精确 `/tms/*`。
- 韵达/融辉活动原页不得在 Console 管理员同源上下文运行。旧 `/ocr/yunda/*`、`/ocr/ronghui/live/*`、`/receipts/yunda/live/*` 与 `/receipts/ronghui/live/*` 对 GET/POST/PUT/PATCH/DELETE 固定返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`，且不得调用 Agent。已审核的原页只能从主站已登录会话发起一次性 30 秒 ticket，在独立 `https://www.boyi.homes/original/{yunda|ronghui}/` origin 换取路径限定、HttpOnly、Secure、SameSite=Strict 的短期 capability；主站会话 Cookie 绝不跨 origin 发送，写请求还必须验证该独立 origin。Console 本地 OCR、博益手工运单 CRUD 与已审核的直接业务接口继续可用。
- `/health` 只返回存活状态和 `release_sha`；组件、实例和工具状态只在鉴权后的 `/internal/v1/health` 返回。
- `/internal/v1/*` 使用唯一的 `ok/data/error` 响应契约；Console 调用 Agent 必须使用该接口族。旧内部接口只为兼容保留、继续鉴权并标记 deprecated，不得新增调用方。
- 日志、工具执行输出、MySQL 工具日志、回单审计和异常文本统一使用 `shared/redaction.py`，新增记录入口不得自建较弱的局部脱敏规则。

## 业务模块与经营只读入口

- `shared/business_modules.py` 是 17 个 Console 固定模块身份的唯一不可变目录，其中 Harness 为不可停用核心模块；固定模块只由代码路由、登录和既有用户权限控制，不得读取旧生命周期状态决定菜单、页面、API 或调用可用性。`027_business_module_lifecycle.sql`、历史表和 Lite 审计继续保留；Agent `/internal/v1/admin/modules` GET 保持既有签名管理员读取权限，Console 旧 data/audit 代理路径仅供真实 `super_admin` 只读兼容，生命周期写入口已退役。`/settings/modules` 只重定向到系统管理 `/settings/accounts`；原“系统状态”页已于 2026-10-20 删除，Agent 鉴权 `/internal/v1/health` 继续供发布健康检查使用。
- `query_automation_operations` 只读聚合 `automation_plugin_invocations` 固定日期区间的状态与新鲜度，未知写不计为成功；已绑定飞书管理员的“经营摘要/经营情况”复用闭合财务日期，财务部分读取总账利润表口径并附带未封账、暂记余额和未确认开单等提示，也不推断客户收入或异常历史。

## 阶段一最终收尾合同

- 按 [R1 验收矩阵与当前缺口](docs/README.md#验收矩阵与当前缺口)核验 Direct/V2 关键场景和资源等待修订。保留 `docs/low_maintenance_v32_acceptance.json` 原要求及轮次，缺失测试或证据必须如实标明，历史 Runner 或旧 PASS 文件不能代替当前结果。完整验收及宿主冻结见[复现与发布准备](docs/low_maintenance_v32.md#复现与发布准备)。
- `shared/problem_write_intents.py` 与迁移 `053_problem_write_intents.sql` 保存精确问题件业务目标的写入事实；UNKNOWN/迟到风险仅阻止该目标的新写，权威拒绝才允许新请求，无队列、超时释放或自动重放。运单回执迁移 `052_boyi_waybill_receipt_required.sql` 保持原字节，新迁移不修改历史迁移。
- `shared/async_work.py` 统一同步工作的重复取消排空；Direct 准入数据库事务与控制锁分开，实际资源写锁覆盖真实执行和核验期间。V2 Connector 在绑定解析后按物理资源或已审投影表协调，Host 回执记录实际持有的范围。
- 插件局部测试与权威 ZIP 成员、清单和测试源码绑定；源码漂移拒绝打包。财务/客服迟到发布还须验证当前 Invocation 和生产者身份。隔离验收结果本身不构成 ECS 部署或真实 TMS/飞书写入的授权。

## 财务账套与业务来源

迁移 116–122、144–148 与岗位操作见[多账套手册](docs/finance_books.md)。总账按请求绑定公司，后台任务只用已授权且明确的账套。新增账套表须同步复合键、运行库投影、`book_tables.py` 与隔离测试。开单和出纳登记经会计复核导入，禁用原直记入口。开单确认按账号和日期核对原站清单，自有单和平台单经人工绑定后只计一次。发货、核价、结算和制证分别留痕，平台寄件数据不提供客户收入。附件先入个人暂存区，归档和交接均复核账套、岗位、归属及版本。凭证补件按账套、凭证及分录快照关联，使用独立 NAS 财务目录，客户共享不得访问。

派件账单按运单号核对大祥S站实际付派送费，日期只筛选首次到货运单，不限原目的站。同票多笔“付派送费”合计网点收入，司机按一致的结算重量计费一次。到货时免派费的单须复核融辉当前配送方式，自提改派送仍按首次到货日计费。扫码、批量单号及刷新优先取首次到货日，缺到货记录时取“付派送费”的首次结算日，迁移 130 保存计费日期来源。迁移 129 区分手工结算行和融辉来源。支持按司机保存多份具名结算草稿。迁移 128 只新增分组结构，保留原确认与结算数据。付款前退回草稿的权限和凭证限制见[财务模块](agent/docs/finance_module.md)。

「新湘对账」只读韵达寄件，财务查看权限可预览与导出。系统直导和 Excel 补录另验账套分配权，按原单自动拉取韵达逐票扣退，人工复核后才制证。普通寄件归集剔除新湘，冲突单待核实。筛选、计费与异常核对见[财务模块](agent/docs/finance_module.md#新湘对账)。

## 司机费用与财务对账

司机派件人工计费、费用申请、付款、接货分摊和平台收入使用迁移 131–134。融辉费用由办公室人工申报。接货单归发货成本，派件毛利只用于核对。账套、付款及制证口径见[财务账簿](docs/finance_books.md)。

## 博益物流 MCP

[统一物流入口](docs/boyi_mcp.md#一台电脑一个物流入口)按实际人员、账号和可见菜单查询。预付款分账号保留来源，一级与分部不能相加。原站报表只读，禁止动态地址和代填凭据。问题件核对页不得上传或提交，正式操作按独立授权和逐票确认处理。

百世 V5 寄件清单按开单日和授权站点读取，核对子单分页后按主单归集。财务寄件与手写单识别为只读采集，客户收入由经办人核实。

[统一开单](docs/unified_waybill_order.md)由本人在后台或绑定飞书私聊操作。独立授权的 Codex 只可传一票非金额草稿和核对本人这次交接，不可询价、选价或提交。独立浏览器预填须本人指定原页，核对所选方案及版本，只填九项并回读。主程序校验人员、原卡、版本和平台回执。按票和网点提示须区分，不能自行计算加收或改写博益运费。三家并发试算，后台逐家可选，飞书普通询价汇总回复。韵达按实际件数复核只读，不得直接当作开单授权。正式提交须本人在后台核对所选平台的开单价并点击确认，先保存或复用博益单，再经已核验的平台端口提交，结果不明只查原单。

[运输工作台](docs/transport_automation.md)使用[独立授权清单](docs/mcp-client-tools.md)。插件仅按绑定实例与已审核包摘要调用，待办建议由主程序复核。可能加收、原始证据不全或结果不明时交人工。自动工单响应和取件接单跨客户端与插件实例防重。

[运输快捷查询与耗时](docs/identity_and_unified_chat.md#运输快捷查询与耗时)由统一会话按原有身份和手册授权执行。快捷规则只读，复杂对话沿用已有模型。私网批量工具须独立授权并具备对应单票权限，逐票核验，禁止整批重放。

[博益 MCP 接入](docs/boyi_mcp.md)的本机预检、菜单检索、Chrome DevTools 原页预填与私网服务分开。不要自动打开、刷新或重置融辉录入页，可能真实领号。融辉主单客户联首打、司机正常签收和派方回单仅按已授权门店、人员及可信证据执行，结果不明不得重放。仅在双槽准入内对精确 `/mcp` 使用独立授权，未配置时关闭。人员查询权限、客户端、设备、平台与工具授权同时生效。不得借用后台会话、将内部接口开放给外部或自动发布新增工具。资金操作、接受价格和正式开单仅由人完成。跨平台核验仅逐票读取，原页控件和历史试算不能作为授权或正式开单价。签收与归档须绑定同一份司机凭证，分步回读，归档失败不得重发签收。实采菜单仅在本机保存，[清点结果](docs/tms_page_inventory.md)不作为执行授权。
