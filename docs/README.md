---
module: repository-documentation
type: index
tags: [documentation, navigation, authority, lifecycle]
status: active
authority: canonical
owner: repository
updated: 2026-12-30
---

# 仓库文档索引

本页是 `boyi-logistics` 的仓库级文档入口。实现检索以 Git 跟踪文件为范围，并按下方索引补充查阅用户指定的本地项目档案；`.task_tmp/`、`tmp/`、缓存、运行态和其他未归档生成物不作为现行项目文档。

## 推荐读取顺序

1. 先读对应工具的根级指令：[AGENTS.md](../AGENTS.md) 或 [CLAUDE.md](../CLAUDE.md)，并查看下方本地项目档案清单，按任务范围选择相关资料。
2. 按需求查 [代码定位索引](../agent/docs/code_navigation_index.md)。
3. 进入目标模块后，只读该模块的指令和命中的少量说明文件。
4. 代码、迁移、测试与发布脚本始终优先于历史说明；发现冲突时修正文档，不以旧说明覆盖当前实现。

## 本地项目档案

用户已将桌面项目资料统一归档到 `C:\Users\DENG\Desktop\博益项目档案`，WSL 路径为 `/mnt/c/Users/DENG/Desktop/博益项目档案`。每次新任务先查看该目录，再按当前任务查阅相关任务书、验收证据或发布记录，不必全量读取。

以下名称均相对于该档案目录：

| 文件或目录 | 用途与查阅入口 |
|---|---|
| `BOYI_CODEX_MASTER_DEVELOPMENT_AND_STAGE_AUDIT_V1_0.md` | 项目总任务书、开发阶段和阶段核查基准。 |
| `BOYI_CODEX_PHASE1_FINAL_CLOSEOUT_R1.md` | 第一阶段收尾任务、执行范围和验收要求。 |
| `BOYI_PHASE1_CLOSEOUT_20260916/` | 第一阶段验收与历史发布资料；先看 `README.md`、`phase1_final_closeout.md`，再查相关证据。 |
| `BOYI_STAGE_AUDIT_20260924/` | 阶段核查结果、证据索引和当时的后续任务；先看 `stage-audit.md`、`next-tasks.md`。 |
| `BOYI_QUERY_KNOWLEDGE_20260924/` | 发货吨位和飞书知识的授权、核对与验收资料；先看 `部署前验收.md`，按需查 `predeployment-evidence/`。 |
| `BOYI_PRODUCTION_RELEASE_20260926/` | 生产发布过程与上线验证；先看 `生产发布记录.md`、`发布状态.json`，按需查 `evidence/`。 |
| `BOYI_CODEX_双槽依赖隔离与回滚兼容性_16d77afd.md` | 双槽依赖与回滚审查，结论对应 `16d77afd`。后续建议须按现行代码重新核实。 |
| `SERVER_B_CODEX_DEPLOYMENT_V2.md` | 马来西亚服务器 B 的独立部署任务书，按服务器 B 相关任务查阅。 |

档案是用户指定的背景与历史证据来源，不随源码发布。引用时核对文档时间、适用范围和实际完成状态；结合本次用户要求、现行代码及必要的线上核实判断，不能把旧任务书中的待办或授权自动沿用到新任务。目录不可达时如实说明，不猜测内容。新增或移动档案时同步维护本索引。

## 现行权威文档

- [主程序 MCP 工具与插件热更新](mcp-execution.md)说明新旧插件、内部业务传输、写入核验与成对升级。[页面工具表](mcp-page-tools.md)按页面列出入口和权限。

- [运输工作台](transport_automation.md)说明逐票处理、人工复核和验收方法。使用前按[客户端工具授权清单](mcp-client-tools.md)核对操作范围。
- [博益物流 MCP](boyi_mcp.md)说明统一工作站、原站报表、预付款查询、问题件核对、单票定位、售后查询及融辉门店首打、签收、回单归档。
- [三平台页面清点](tms_page_inventory.md)由[离线清点脚本](../agent/scripts/tms_page_inventory.py)生成，收录[原站菜单和按钮核对结果](tms_page_inventory.md#2026-12-29-原站只读核对)、[未映射入口的实现复核](tms_page_inventory.md#菜单入口实现复核)、[原站与代码逐项对照](tms_page_inventory.md#原站与代码逐项对照)和[融辉四账号的菜单与按钮差异](tms_page_inventory.md#融辉账号的菜单与按钮差异)，按[融辉](tms_page_inventory.md#融辉)、[韵达](tms_page_inventory.md#韵达)、[百世](tms_page_inventory.md#百世)列出原页、后台和插件的功能与限制。百世 V5 开单列表的用法见[按开单日核对百世寄件](transport_automation.md#按开单日核对百世寄件)。
- [业务接口与独立插件调用架构](architecture_direct_invocation.md)：双服务、普通业务直接调用、独立插件 Invocation 和维护归属。
- [当前插件源码、测试与升级入口](../agent/service_v2_plugins/README.md)、[Service V2 平台合同](plugin-platform-v2.md)：现行业务源码、Host 边界、独立 ZIP 与退役发布。
- [身份权限与统一对话](identity_and_unified_chat.md)：人员与“后台页面/机器人”两组权限、机器人写操作的确认与复核、财务数据可见范围、微信个人号、共用 AI 服务、授权插件执行及当前应签规则。
- [V3.2 维护边界](low_maintenance_v32.md)：所属模块入口、可选 AI、简单设置、局部维护与来源历史。
- [寄件查询与范围覆盖](direct_waybill_query.md)：带日期的查询先核对来源和日期范围，补查当日与未完整覆盖的历史日，再按关键词筛选。只有关键词且未选日期时跨日期搜索库内记录，再核对未签收单。另见签收与回单照片来源。
- [仓库端采样与搬运复核](warehouse_tracking.md)说明机位标定、本地采样、断点、证据与可选事件同步。

- [监控查询](warehouse_monitor.md)：按单号读取真实扫描时间并签发局域网回放链接，录像只在仓库局域网内播放，含位置推定边界。
- [发货吨位与飞书知识读取](shipment_knowledge_queries.md)：类型化查询、追问、受限 Wiki CLI 与真实来源核实边界。
- [代码定位索引](../agent/docs/code_navigation_index.md)、[项目总览](../agent/docs/project_overview.md)：代码、测试和模块入口。
- [数据库迁移](../agent/docs/database_migrations.md)：部署期顺序迁移；运行时只做校验和读写。
- [运行、运单回单、财务分库](database_domains.md)、[MySQL 迁往 RDS](mysql_rds_migration.md)：迁移 055 的三库与跨库视图、连接身份，RDS TLS 连接与跨地域性能约束。
- [首页消息与收到工单](monitoring_messages.md)：融辉、韵达消息与工单的来源、分类、分页和不标已读边界。
- [原页处理功能清点](original_page_processing_inventory.md)：消息中心与问题件处理里按原页处理的动作、已做与未做清单和原页依据。
- [客户共享链接](receipt_share.md)：按客户单位生成的回单/签收图/寄件主单只读链接、独立对外服务与 NAS 归档。
- [三平台报价](../agent/docs/three_platform_quote.md)：融辉、韵达、百世报价插件的输入、平台规则与版本记录。
- [财务连接器契约](finance_connector_contract.md)：用户自写财务连接器按标准流水契约 v1 提交批次的接口与校验。
- [原页初始化读取与已有任务追踪](original_page_read_requests.md)：录单原页的真实读取接口、受审手工领号和验证边界。
- [Git 工作流](git_workflow.md)与 [ECS 发布手册](../agent/deploy/publish_to_ecs.md)说明 `main` 的提交、上游核验和发布流程。回滚按双槽记录核对前一完整版本组合。普通和紧急发布默认经[马来西亚 B 增量传输](../agent/deploy/v4/README.md)，由[北京 A 双槽交接](../agent/deploy/slots/README.md)。另见 [Nginx 边界](../agent/deploy/nginx/README.md)。
- [Python 迁移方案](../agent/deploy/slots/PYTHON_MIGRATION.md)与[隔离验收标准](../agent/deploy/slots/PYTHON_ACCEPTANCE.md)列出双槽、插件、回单站和两个接收器的构建证明及回退条件。当前服务仍固定 3.10。
- [扫描未知写恢复](scan_recovery_v32.md)：扫描写入身份与历史未知写只读保留边界。
- [产品原则](../PRODUCT.md)、[设计系统](../DESIGN.md)：产品与界面约束。

## 模块指令与配套资料

各目录的 `AGENTS.md` 和 `CLAUDE.md` 是两种工具的配套指令。按正在使用的工具和目标目录选读，更新共同规则时同步两份。

| 范围 | Codex | Claude |
|---|---|---|
| Agent 服务 | [AGENTS](../agent/AGENTS.md) | [CLAUDE](../agent/CLAUDE.md) |
| Agent 核心 | [AGENTS](../agent/agent/AGENTS.md) | [CLAUDE](../agent/agent/CLAUDE.md) |
| 飞书 | [AGENTS](../agent/feishu/AGENTS.md) | [CLAUDE](../agent/feishu/CLAUDE.md) |
| 工具 | [AGENTS](../agent/tools/AGENTS.md) | [CLAUDE](../agent/tools/CLAUDE.md) |
| Service V2 插件 | [AGENTS](../agent/service_v2_plugins/AGENTS.md) | [CLAUDE](../agent/service_v2_plugins/CLAUDE.md) |
| Console | [AGENTS](../console/AGENTS.md) | [CLAUDE](../console/CLAUDE.md) |

- Agent 提示词见[系统说明](../agent/prompts/system.md)、[业务规则](../agent/prompts/business_rules.md)和[工具选择](../agent/prompts/tool_selection.md)。[知识资料目录](../agent/knowledge/README.md)说明参考资料与运行时知识库的区别。
- 界面开发见[前端工作流程](../.claude/skills/boyi-frontend/SKILL.md)和[字体许可](../console/static/assets/fonts/LICENSES.md)。本机的 `design/frontend-spec/README.md` 指向页面规格，`design/验收结果/` 按批次保存验收记录，旧批次只能证明当次结果。
- 本机 `design/财务补齐调研/` 保存第三方产品界面对照和原图。当前财务流程见[财务模块](../agent/docs/finance_module.md)与[账套及业务导入](finance_books.md)。

## 服务与发布

- 服务入口见 [Agent](../agent/README.md)、[Console](../console/README.md) 和 [固定业务模块与历史生命周期](../agent/docs/business_module_lifecycle.md)。固定业务模块、菜单注册项与实际可见项分别核对。
- [常驻渠道与语音交接](v4_channels.md)、[独立接收器](../agent/deploy/slots/GATEWAYS.md)说明事件交接和接收器运行边界。
- [在途任务检查](v4_history.md)、[候选 Agent 内存测量](v4_memory.md)、[执行历史清理](../agent/deploy/retention/README.md)分别说明发布前检查、资源评估和清理范围。
- [数据路径与性能核验](data_path_performance.md)覆盖司机轮询、调用历史、每日资金核对和语音。

## 插件开发与验收

- 先确认[插件与宿主的职责](../agent/docs/plugin_host_boundary.md)和[通用账号请求](../agent/docs/plugin_account_http.md)，再选择[局部测试与打包](../agent/docs/plugin_maintenance.md)或 [Service V2 开发工具](../agent/docs/service_v2_developer_tooling.md)。
- [新插件上手验收](plugin_onboarding_acceptance.md)覆盖安装到卸载。具体业务见 [R7 车线打卡](../agent/docs/r7_vehicle_checkin.md)、[大祥站打卡](../agent/service_v2_plugins/clockin_daxiang_v2/README.md)、[大祥 S 站打卡](../agent/service_v2_plugins/clockin_daxiang_s_v2/README.md)。
- [每日应签规则](../agent/docs/rules_and_definitions.md)、[自提部每日应签](../agent/docs/self_pickup_daily_sign.md)、[到货统计](../agent/service_v2_plugins/sync_arrival_stats_v2/README.md)区分发布清单、工作表和到货数据来源。

## 模块说明

- [Agent 自动化](../agent/docs/agent_automation/module_overview.md)
- [客服系统](../agent/docs/customer_service/module_overview.md)
- [多公司账套与业务导入](finance_books.md)说明现行财务操作。另见[财务模块](../agent/docs/finance_module.md)和[财务数据分析基准](../agent/docs/common/finance_data_baseline.md)。
- [专线运单与协同拍摄](line_waybills.md)、[司机派送与对账](../devices/driver/README.md)、[电话客服设备](../devices/README.md)及[语音工作站](../devices/pc/README.md)
- [手机后台、飞书私聊与 Codex 本人草稿，三家报价、独立原站预填和手机扫描](unified_waybill_order.md)
- [运单录入内的 OCR](../agent/docs/ocr/module_overview.md)
- [车辆调度](../agent/docs/dispatch/module_overview.md)
- [客服 AI 辅助](../agent/docs/customer_service/module_overview.md#ai-辅助处理阶段-1ai-建议与案例库)：问题件建议、案例库、处理模板与授权自动回复（内部使用）。
- [插件处理流程](plugin-platform-v2.md#可调整处理流程积木--流程配置)：插件积木、流程规则与一句话调整。
- [AI 客服](../agent/docs/ai_service/module_overview.md) 管理自提通知、电话会话和录音，附设备联调说明。

## 验收矩阵与当前缺口

[R1 验收矩阵](low_maintenance_v32_acceptance.json)保留每组原始要求和现行验收条件。[验收驱动](../agent/scripts/accept_low_maintenance_v32.py)按 `tests` 匹配执行证据，并核对 `required_evidence`、场景和轮次。准备环境见[隔离验收说明](../tests/v32_acceptance/environment.md)。

2026-12-20 对 `7e40789e7264` 的静态核对发现，56 组的 `tests` 引用中有 21 组涉及缺失文件，合计 48 处。下面只列文件引用，未把 `probe:` 或 `historical_tests` 当成本地文件。

| 目录 | 缺失的测试文件 |
|---|---|
| `tests/` | `test_collector_navigation.py`、`test_direct_source_switch_mysql.py`、`test_module_data_sources_mysql.py`、`test_finance_statement_plugin_mysql.py`、`test_finance_statement_plugin_zip.py`、`test_finance_validation.py` |
| `agent/tests/` | `test_finance_analysis_policy.py` |
| `console/tests/` | `test_finance_module.py`、`test_finance_service.py` |

A20 还引用了 `tests/test_mysql_orchestration_integration.py` 中已不存在的 `test_json_unique_foreign_key_and_transaction_rollback`。恢复或替换用例时应逐项核实原场景、断言和轮次，联动更新引用及证据要求。缺证据的组不能记为通过，实际结果以本次执行为准。旧收尾报告只证明当时的版本。

## 规划与原站核验

- [TMS 页面快照索引](../agent/tms_docs/tms_index.md)和[预付款对账单接口快照](../agent/tms_docs/prepayment_bills_capture.md)保存当时的原站证据。页面或接口改动须重新核实真实来源。

现行说明直接链接维护入口。已被替代的版本通过 Git 历史查阅。原站快照只用于核对当时的接口和页面，验收输出只证明对应批次的结果。

## 生命周期字段

- `authority: canonical`：当前事实的权威说明。
- `status: active`：随当前实现维护，可进入默认检索。
- `status: planned` 或 `aspirational`：未来目标，不能解释为已实现。
- `status: implemented`：已完成的设计或计划记录，当前行为仍以代码和现行说明为准。
- `status: superseded`：已被新方案取代，必须提供替代入口。
- `status: historical`：历史记录，不进入默认现行检索。
- `status: snapshot`：外部页面或系统在某次抓取时的证据，必须结合 `captured_at` 与 `verified_at` 判断时效。

`docs/` 与 `agent/docs/` 下的每份 Markdown 都必须在文件头声明 `module`、`type`、`status`、`updated`，`status` 只能取上述值。提交前运行 `python3 agent/scripts/check_documentation.py`，检查本地文件链接、生命周期元数据及根目录、`agent/`、`console/` 的指令镜像。另行核对改动涉及的标题锚点和其余四组模块指令镜像。
