---
module: 项目总览
type: 架构文档
tags: [项目总览, Agent控制平面, OCR, 价格获取, 财务工作台, 财务对账, 车辆调度, AI客服]
related: [code_navigation_index.md, database_migrations.md, ocr/module_overview.md, finance_module.md, dispatch/module_overview.md, ai_service/module_overview.md]
status: active
updated: 2026-12-29
---

# 物流 Agent 项目总览

> 本文件是项目总览的唯一规范副本；仓库根或 `agent/` 根目录不得保留同名重复文档。

## 当前插件、账号与权限

- 当前业务使用 `SERVICE_V2` 独立 ZIP。业务源码在 `agent/service_v2_plugins/`，Host 提供受审核的接口、隔离、持久化和回读；维护入口见[插件 README](../service_v2_plugins/README.md)。V1 运行时、迁移配对与签名发行已于 2026-10 删除，系统只运行 Service V2。
- 超级管理员安装 ZIP 时创建独立实例，默认停用；账号、资源、参数和时间计划在安装后配置。不同实例可独立执行。核心发布只复制 `agent/scripts/release_scope.py` 列出的当前 V2 包。
- 账号登录态由业务账号模块维护；插件只使用管理员明确保存的账号与资源绑定，不选择默认账号或第一项。后台账号、飞书绑定和微信设备都归属“人员”，按人员身份的两组权限判断：后台页面用“后台页面”组（模块可见/可操作），飞书、微信与后台 AI 助手用“机器人”组；超级管理员原生拥有全部权限（财务数据仍仅私聊）。
- Host Capability Registry 定义精确接口 Schema 和 effect；插件不能自报写入成功。缺少身份、字段、结果或独立写后证据时明确失败或报告未知写。
- 全部插件在自动化模块管理（迁移 102 起不再有采集器与数据源页）。Harness contribution 可选，账号引用和平铺参数可用宿主简单设置。

## 当前架构：业务接口与独立插件

- 保留 Console、后台服务与共享 MySQL。普通录入/查询直接走业务接口，博益录单存本地；
  外部平台原页存对应平台。OCR 属于运单录入，不另建任务系统。
- 手动、定时、固定飞书关键词直接调用当前安装插件，记录 Invocation 并返回实际结果；
  不创建 Command/Work Item/Run/Step，也没有等待领取或失败积压。不同插件可并行；
  只有仍在实际执行的同实例/资源受当前并发约束。
- 失败、取消和未知写均结束本次；取消等实际线程/子进程和必要核验停止后才完成。
  旧记录只用于追溯，不阻新触发；登录成功和服务重启均不重新执行业务。
- 账号模块只提供按账号隔离的凭据与登录态。权限、签名、精确账号/资源绑定和写后核验保留；
  账号变更同时核验当前调用使用状态与既有数据库锁。
- 寄件按日期主动查融辉或韵达时，先请求 `POST /waybills/source-refresh`，Agent 核实覆盖范围并完成必要补查后，页面再显示同一范围的列表。无日期的关键词查询先跨日期检索，再核对命中的未签收单。局部补查不删除其他数据，也不能证明整日完整。
- 财务数据经连接器提交、客服问题件实时读原平台，均不自动分析；AI 助手和飞书自然对话共用
  当前 Agent，能力仅包括已注册接口、已开放插件和显式数据分析，不新增通用流程编辑器。业务 AI 任务（客服问题件建议与模板、插件流程调整）另经共用 AI 任务网关，
  只给建议或方案，由人确认；插件流程只能在插件自己声明的积木内调整，不是通用节点编辑器。
- 发布 hold 期间暂停 Scheduler 与 Direct 新调用；健康、身份、迁移和依赖检查通过后才激活。
  财务没有启动自动补拉。

职责图与维护归属见 [业务接口与独立插件调用](../../docs/architecture_direct_invocation.md)，
接口定位见 [代码索引](code_navigation_index.md)，寄件规则见 [寄件查询](../../docs/direct_waybill_query.md)，
验收入口见[验收矩阵与当前缺口](../../docs/README.md#验收矩阵与当前缺口)。
旧 Command/Run/Step 控制平面（Runner、逐次审批、Outbox、事项中心）代码已于 2026-11 删除，旧表由迁移 066 删除；
014–024 等已执行迁移只作建库记录。

## 架构基线

- 生产与 CI 统一使用 Python 3.10，Agent、Console 依赖分别由精确锁文件约束；ECS 发布按两份锁文件的联合哈希复用唯一共享环境，仅在依赖变化或校验失败时重建。发布成功后仍保留当次精确回滚包、上一版虚拟环境和数据库快照，直到业务验收完成后再以独立、有界操作清理。
- Console 保留 `ThreadingHTTPServer`，`app.py` 是组合入口，业务服务位于 `console/services/`，路由识别位于 `console/routes/`。
- TMS SessionBroker 是稳定门面，provider 执行、适配器、持久化和验证器已分层；`agent/agent/` 不再依赖 `tools` 或 `feishu`。
- Console 到 Agent 的调用全部进入 `/internal/v1/*`，使用统一 `ok/data/error` 契约；旧接口仅作鉴权后的 deprecated 兼容层。
- 数据库 DDL 只由版本化 SQL 迁移执行；仓库卫生、导入边界、接口契约、工具 Schema、Ruff、编译和测试均由 CI 门禁。
- 文本文件统一 UTF-8 无 BOM；聚合测试已按领域拆分，单个 Python 文件上限为 3,000 行。

## 项目定位

博益物流由 Agent 和 Console 两个服务组成。[固定模块目录](../../shared/business_modules.py)定义下表中的 17 个业务模块身份。[导航注册表](../../console/navigation.py)另行登记菜单及子菜单，实际可见入口由用户权限决定。

| 模块代码 | 菜单 | 主页面 | 运行身份 |
|---|---|---|---|
| `overview` | 概览 | `/` | 固定模块 |
| `waybill_entry` | 运单录入 | `/ocr` | 固定模块 |
| `waybill_query` | 寄件运单查询 | `/waybills` | 固定模块 |
| `tracking` | 物流跟踪 | `/tracking` | 固定模块 |
| `receipts` | 回单管理 | `/receipts` | 固定模块 |
| `ai_service` | AI 客服 | `/modules/ai-service` | 固定模块 |
| `customer_service` | 问题件处理（2026-12-02 由“客户服务”改名并归入“运单业务”；子页“投诉/仲裁” `/modules/customer-service/complaints`） | `/modules/customer-service` | 固定模块 |
| `finance` | [财务账簿与各财务子菜单](finance_module.md#当前状态) | `/modules/finance` | 固定模块 |
| `dispatch` | 货拉拉调度地图。运单业务下另设“司机派送”入口 `/dispatch/drivers` | `/dispatch` | 固定模块 |
| `line_haul` | 专线分流维护长沙网点。运单业务下的[专线运单管理](../../docs/line_waybills.md)使用独立权限 | `/line-haul-contacts`、`/line-waybills` | 固定模块 |
| `automations` | 自动化 | `/automations` | 固定模块 |
| `warehouse_monitor` | 监控查询 | `/warehouse-monitor` | 固定模块 |
| `harness` | AI 助手 | `/harness` | 固定模块（已注册只读接口、插件能力与显式分析） |
| `handbook` | 业务手册 | `/handbook` | 固定模块 |
| `automation_accounts` | 业务账号 | `/automation-accounts` | 固定模块 |
| `llm_settings` | 智能模型 | `/settings/llm` | 固定模块 |
| `system_settings` | 系统管理 | `/settings/accounts` | 固定模块 |

固定模块只由代码路由、既有登录/用户权限和业务前置条件控制；旧数据库生命周期状态和版本不能隐藏或阻断它们。
原 `/settings/system-status` 系统状态页已删除。`/settings/modules` 是退役重定向入口（转到 `/settings/accounts`），旧 data/audit 子路径和 Agent 管理 API 只保留历史记录读取；数据库不能动态创造模块、菜单或实现。

## 主要业务数据关系

1. 运单录入支持 OCR 和人工校核。博益自有单保存在独立表，平台原页写入对应平台。[统一开单](../../docs/unified_waybill_order.md)另有后台和飞书私聊入口，正式提交需本人确认并核对平台回执。
2. 每日寄件插件按来源写入对应平台表。[按日查询](../../docs/direct_waybill_query.md#日期及身份规则)补查当天及未完整覆盖的历史日。
3. 跟踪、回单和客服查询复用平台适配器与登录态。Console 通过[页面工具和签名业务接口](../../docs/mcp-execution.md)发起调用。[私网客户端](../../docs/mcp-client-tools.md)另行授权。
4. [财务](finance_module.md)按公司账套和岗位隔离。寄件归集、发货确认、定价、结算与制证分别留痕。平台寄件数据不提供客户收入。经营汇总从授权账套的总账利润表读取。
5. 货拉拉调度当前为高德地图规划和本地试算，真实货拉拉业务接口尚未接入。
6. Agent 只使用已注册接口和开放插件的真实结果；来源缺失、范围不足或核验失败必须明确返回。

## 启停脚本

- `console/start_backend.sh`
  WSL / Linux 下启动项目本地控制台。
- `console/stop_backend.sh`
  WSL / Linux 下停止项目本地控制台。

## 当前实现状态

- 迁移 `027` 保存的 14 行历史生命周期状态和 Lite 审计仅供只读兼容，不参与固定模块菜单、页面、API 或新调用可用性判断。依赖 Agent、账号、资源或其他业务数据的具体操作仍由各自合同独立失败关闭。
- OCR、运单、跟踪、回单、客服、调度、自动化、账号、智能模型和系统管理均沿既有页面与服务边界运行。
- 迁移 067 退役旧融辉收支账本与统计查询抓取插件。现行总账支持[业务数据导入与会计复核](../../docs/finance_books.md#从寄件到入账)，[财务连接器](../../docs/finance_connector_contract.md)负责按契约提交平台或文件流水。
- `车辆调度` 当前为 `map_only`：高德地图、路线规划与本地试算；没有真实货拉拉派单、车辆或平台接口。
- [AI 客服](ai_service/module_overview.md) 管理单线电话接听、到货通知和单号会话。真机联调期间保持对客开关关闭。
- Agent 公开面只保留精简 `/health`、飞书事件入口和带独立 Webhook Token 的 `/webhook/*`；主要管理与业务代理接口位于 `/internal/v1/*`。`/chat`、`/run-tool` 等旧入口只作为继续鉴权的 deprecated 兼容层，不得新增调用方。
- 调度模板、TMS 兼容接口和共享登录态仍由 Agent 承载；Console 通过受控内部接口访问，不把 `/tms/*` 当作新的控制平面写入口。
- Phase 7 迁移所需的飞书表格、Webhook 等资源配置统一保存在 Agent MySQL 的 `workflow_resources` 表中，不再依赖 N8N sqlite；Console 只读取闭合安全 descriptor，不直接读取 Token、表格 ID、范围、路径或原始配置。
- 每日应签主插件须绑定 `daily_sign_r13` 和 `daily_sign_tms`。后者使用邵阳大祥S站融辉账号，只查询当日登记问题件来判断普通表底色。签收、轨迹和地址补全不参与。R13 在精确账号登录后按原页协议从 `/gateway/public/aurora/auth` 读取实际站点范围，请求使用 R13 同源 `Origin` 与 `aurora-token`，不继承 SSO `Origin` 或附加 Bearer；中心账号使用空过滤，其他账号使用其 `siteCode`。缺账号上下文、刷新后范围漂移或请求体覆盖账号/站点都会阻塞。
- 发布集合就是 R13 截至今天的全部未签收单（无起始日期，含超过30天旧单），按本次单号匹配统计累计到货快照。结构完整且权威总数为零的 R13 结果是合法的空发布：删除多维表旧记录、清空电子表格旧数据并回读为零行；真实来源异常在投影变更前失败。不读取旧 `workflow_resources.phase7.r13_credentials`，也不接受请求体内联凭据或隐式默认账号。现行规则详见仓库根 `docs/identity_and_unified_chat.md`。
- `console` 现已与 Agent 统一使用同一套 MySQL，不再在运行时回退 SQLite。
- Agent、Console、定时调度和 Phase 7 共用 MySQL，按[分库说明](../../docs/database_domains.md)区分运行库、运单回单库和财务库。N8N 不参与数据库读写、Webhook 映射或任务调度。
- `sync_daily_send_orders`、`sync_delivery_status`、`sync_daily_should_sign`、`sync_site_send_list`、`sync_arrive_list`、`sync_scan_codes`、`sync_arrival_stats` 已全部并入当前发布仓，由各自 `service_v2_plugins/<id>_v2/payload/` 经 Broker 和 `plugin_core_adapters/` 执行；`agent/tms_runtime/` 负责平台协议，旧 whole-tool 不进入新链；`sync_daily_send_orders` 写入飞书后会同步维护 `waybill_db.ronghui_waybills`，并将明确返回的当前扫描状态写入 `scan_status`，后台 `/waybills` 可按融辉运单号检索。
- `sync_yunda_dispatch_forecast` 按插件实例绑定的韵达账号读取次日“网点派件量预测主单表”并写入绑定的飞书资源。17:00 是历史默认定时说明，不代表当前生产设置；运行时使用已安装实例的实际定时及精确账号绑定，融辉插件同样不回落 `ronghui/default`。
- `sync_yunda_send_waybills` 复用该实例绑定韵达账号的登录态，拉取当天“寄件运单管理”列表，补查快件跟踪详情与小眼睛解密接口后写入绑定的寄件资源；历史按天累积，同一运单号重复同步时更新原记录，并同步维护 `waybill_db.yunda_waybills`，将明确返回的当前扫描状态写入 `scan_status`，后台 `/waybills` 可按韵达运单号检索。
- 旧 R7 到达/发车打卡已删除；R7 车线每日打卡由独立 V2 包 `r7_vehicle_checkin_v2` 承担，见 `r7_vehicle_checkin.md`。
- `sync_arrive_list` 当前拉取 TMS「派件预报」作为到货基础清单；`sync_arrival_stats` 以“目标日 arrive-list ∪ 目标日实际扫描主单”为当天范围，过滤历史已到齐且当天未重扫的重复主单，历史未齐主单以到货 0 保留，当天重扫主单始终保留。
- `sync_arrival_stats` 会将融辉纯数字子单归并到对应主单，并在统计导出时过滤历史缓存中的子单行，避免旧误入库子单继续写入飞书。
- `sync_arrival_stats` 以累计子单扫描数作为到货件数并按主单开单件数封顶；`count_result.quantity_gaps` 记录扫描不足，`quantity_adjustments` 记录超量封顶。
- `scan_codes` 表按 `raw_code` 主键 UPSERT 累积，`scanned_at` 保存扫描插件 2.0.3 起提交的融辉扫描来源真实扫描时间（历史行为空）；`sync_arrival_stats` 的 `scan_window_days` 只允许 1，保证当天范围不被历史扫描污染。首次部署或历史回填必须单独运行 `sync_scan_codes`。
- `sync_arrival_stats` 的「未齐货物」飞书清单是可选输出。迁移生成的插件实例默认使用 `pending_sheet_disabled=true` 且不绑定 `arrival_stats_pending_sheet`，因此不要求存在 `phase7.pending_arrivals_sheet`；只有先在 `workflow_resources` 配置并显式绑定该资源，再把开关改为 false 才会写入。清单仍由 MySQL 视图 `v_arrival_progress` 实时计算（已到件数 < 应到件数 的主单），齐货后自动剔除。
- `sync_arrival_stats_v2` 在包内通过同源 `split_rules.py` 生成未齐快照和 19 列表格行，Host 原样保存、写表并核验；现行链路不使用旧 `tools/split_pending_snapshot.py` 重算分类。合法空结果或全部到齐时清除未齐快照和目标旧行、保留表头；来源失败不得冒充空结果，自动刷新不触发融辉问题件上报。
- `sync_arrival_stats` archive snapshots in `phase7.stats_archive_sheet` are idempotent by date tab. The tool reuses an existing `YYYY-MM-DD` sheet, clears that tab's configured `default_write_range` expanded to cover previous rows, and rewrites the latest stats instead of creating duplicate tabs or failing on `sheet already exists`. Feishu caps a spreadsheet at 300 tabs: when the archive is full, `plugin_core_adapters/arrival.py` deletes the oldest tab whose title is a date earlier than the target date (`YYYY-MM-DD`, or legacy `MMDD`/`MM.DD` read as 2026) before adding the new one, at most 3 per run, and confirms the removal by a fresh tab list (user decision 2026-11-29). Non-date tabs are never deleted; with no candidate the run fails as a full archive, and an explicit Feishu rejection of the new tab fails as not written.
- `query_waybill_detail` 查询主单详情时默认带 `isView=true` 获取解密视图；若接口结果仍缺失或加密，再回退到快件跟踪页 MiniUI 解密按钮补齐。控制台 `/tracking/query` 的融辉运单详情在 `decrypt_masked=true` 且收寄件人姓名/电话缺失或带星号时，也会复用该详情补齐链路覆盖展示字段。`sync_arrival_stats` 会把历史缓存中收件人/电话仍带星号的主单重新纳入补抓。
- 飞书单号查询（`tools/track_waybill_tool.py`）只从本次轨迹及同一单号唯一匹配的实时详情获取融辉收货人、电话、地址和目的站。补查失败或仍脱敏时保留轨迹并如实提示，历史记录只补充货名、件数和到货进度。韵达在同一次查询中通过 `getOriginalData` 补查资料，姓名可能仍有掩码，解密失败不影响轨迹。到付款大于零时另列到付金额，融辉取 `TOPAYMENT`，韵达取 `COD`，不能将韵达的 `Collection_Money`（代收货款）当作到付款。
- TMS 底层 HTTP / 浏览器脚本已并入 `agent/tms_runtime/`，不再依赖 ECS `root` 账户下的 `/root/http_service`。
- 运行库包含 `workflow_resources`、`scheduled_tasks` 和到货统计相关快照及视图。`/waybills` 通过 `waybills` 只读联合视图查询各平台运单，新增和更新按来源路由到对应实体表。
- ECS 的控制台服务与 Agent 独立运行，Nginx 终止 TLS 并将业务流量转给当前活动服务。单服务和双槽的监听地址、切换与回退分别按[发布手册](../deploy/publish_to_ecs.md)和[双槽交接说明](../deploy/slots/README.md)核对。
- `/automation-accounts` 账号编辑弹层支持点击页面其他区域自动收起；已保存密码仅在页面显示为掩码，保存时若未输入新密码会保留 Agent 侧原密码，`凭据已配置` 状态使用成功色展示。
- 融辉 TMS 登录态默认按图片验证码处理；业务账号管理页展示 Agent 返回的验证码图片，自动化页不再显示登录状态或验证码。融辉/大祥报价登录配置不要求手机号，旧短信验证码页仍兼容。
- 自动化业务账号按真实外部系统展示为 TMS融辉、韵达、R7、R13、百世快运；大祥报价、自提问题件和大祥S站作为 TMS融辉账号用途维护，不再作为独立系统展示。
- 账号页统一管理账号、登录态和退出操作。密码类账号的“立即登录”执行真实登录，自动登录控制定时校验与掉线恢复，退出登录同时关闭自动登录，连续失败三次熔断。百世通过官方微信二维码登录并保存独立会话，其开关只监控已有会话，失效后需人工重新扫码，不自动生成二维码。飞书与 Console 共用 `quote_prices_v2` 实例，按 `ronghui_quote`、`yunda_quote`、`best_quote` 三个角色读取明确绑定账号的登录态，不固定使用 `price_default`；R7/R13 接入可持久、可校验、可清理的 SSO Token/Cookie 状态，不再显示“不支持”或把登录降级成凭据检查。每个账号仍按 `account_id` 隔离运行态，避免不同真实账号互相覆盖。

## 自动化配置

- 凭据与登录态只在“业务账号”模块维护；`/automations` 只选择并保存项目的账号与资源绑定。
- Console 不直接操作 `workflow_resources` 的完整配置，只消费 Agent 的安全资源 descriptor。`scheduled_tasks` 由安装后的系统项目定时配置生成和维护。
- V2 项目配置经 `PUT /internal/v1/automation/instances/{automation_id}/configuration` 原子保存，稳定 generation 提交后由 Agent 原子刷新进程内 Scheduler，刷新失败保留旧 Job 集并显式报告；历史 `scheduled_tasks` 分组保存后经 `/internal/v1/admin/reload` 重载调度定义。
