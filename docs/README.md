---
module: repository-documentation
type: index
tags: [documentation, navigation, authority, lifecycle]
status: active
authority: canonical
owner: repository
updated: 2026-12-20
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
| `SERVER_B_CODEX_DEPLOYMENT_V2.md` | 马来西亚服务器 B 的独立部署任务书，按服务器 B 相关任务查阅。 |

档案是用户指定的背景与历史证据来源，不随源码发布。引用时核对文档时间、适用范围和实际完成状态；结合本次用户要求、现行代码及必要的线上核实判断，不能把旧任务书中的待办或授权自动沿用到新任务。目录不可达时如实说明，不猜测内容。新增或移动档案时同步维护本索引。

## 现行权威文档

- [业务接口与独立插件调用架构](architecture_direct_invocation.md)：双服务、普通业务直接调用、独立插件 Invocation 和维护归属。
- [当前插件源码、测试与升级入口](../agent/service_v2_plugins/README.md)、[Service V2 平台合同](plugin-platform-v2.md)：现行业务源码、Host 边界、独立 ZIP 与退役发布。
- [身份权限与统一对话](identity_and_unified_chat.md)：人员与“后台页面/机器人”两组权限、机器人写操作的确认与复核、财务数据可见范围、微信个人号、共用 AI 服务、授权插件执行及当前应签规则。
- [V3.2 维护边界](low_maintenance_v32.md)：所属模块入口、可选 AI、简单设置、局部维护与来源历史。
- [寄件查询与范围覆盖](direct_waybill_query.md)：带日期的查询先向原平台核对该范围，再按关键词筛选。只有关键词且未选日期时跨日期搜索库内记录，再核对未签收单。另见签收与回单照片来源。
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
- [Git 工作流](git_workflow.md)与 [ECS 发布手册](../agent/deploy/publish_to_ecs.md)说明 main 的提交、验证和发布。普通和紧急发布默认经[马来西亚 B 增量传输](../agent/deploy/v4/README.md)，由[北京 A 双槽交接](../agent/deploy/slots/README.md)。另见 [Nginx 边界](../agent/deploy/nginx/README.md)。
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
- 本机 `design/财务补齐调研/` 保存界面对照和分期方案。当前财务流程见[财务模块](../agent/docs/finance_module.md)。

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

## 历史、规划与快照

- [近期项目对话与文档核对](recent_project_updates_20261008.md)（2026-10-08）：五个近期项目对话的文档入口、扫描实跑与插件发布的验收区分，以及当时的 R7 保存超时记录。现行处理见 [R7 维护说明](../agent/docs/r7_vehicle_checkin.md)。

- [插件职责边界修复与上线记录](plugin_business_boundary_20261008.md)（2026-10-08）：扫描、自提、分批、到货统计和财务的边界修复、核心发布与三个 2.1.0 包安装结果，以及只读预览验收范围。

- [扩展平台原始方案](extension-platform-baseline.md)、[原迁移执行账本](extension-platform-progress.md)：保留阶段性 TASK 与隔离证据，不是当前待办或生产门禁。
- [架构改造验收映射](architecture_refactor_acceptance_mapping.md)和 [V3.2 复现与发布回退](low_maintenance_v32_release.md)保留原阶段的命令和环境。当前验收见[验收矩阵与当前缺口](#验收矩阵与当前缺口)，当前发布见 [ECS 发布手册](../agent/deploy/publish_to_ecs.md)。
- [第一轮收尾验收报告](phase1_final_closeout.md)（2026-09-23）、[身份与 V2 插件验证记录](identity_v2_validation_20260911.md)（2026-09-11）：原始结论和[分组结果](phase1_final_results.json)仅代表当时的验收版本。

- [空快照设计](superpowers/specs/2026-08-24-verified-empty-snapshot-design.md)与[历史发布记录](superpowers/plans/2026-08-24-verified-empty-snapshot-plan.md)保留空结果清理规则和发布证据；当前实现仍以插件及宿主代码为准。
- [Console 历史问题修复记录](../console/known_issues.md)用于追溯当时的处理情况。
- [TMS 页面快照索引](../agent/tms_docs/tms_index.md)和[预付款对账单接口快照](../agent/tms_docs/prepayment_bills_capture.md)保存当时的原站证据。页面或接口改动须重新核实真实来源。

已无对应实现的旧项目资料、被现行说明替代的建设方案和重复实施清单不再保留在当前文档树中，删除时同步修正索引和引用。仍承担迁移解释、发布回滚、业务验收或未完成事项追踪的记录继续保留；历史资料是否存在不构成恢复旧入口的授权。

## 生命周期字段

- `authority: canonical`：当前事实的权威说明。
- `status: active`：随当前实现维护，可进入默认检索。
- `status: planned` 或 `aspirational`：未来目标，不能解释为已实现。
- `status: implemented`：已完成的设计或计划记录，当前行为仍以代码和现行说明为准。
- `status: superseded`：已被新方案取代，必须提供替代入口。
- `status: historical`：历史记录，不进入默认现行检索。
- `status: snapshot`：外部页面或系统在某次抓取时的证据，必须结合 `captured_at` 与 `verified_at` 判断时效。

`docs/` 与 `agent/docs/` 下的每份 Markdown 都必须在文件头声明 `module`、`type`、`status`、`updated`，`status` 只能取上述值。提交前运行 `python3 agent/scripts/check_documentation.py`，校验本地链接、生命周期元数据和已配置的指令镜像；修改其他层级镜像时也须同步核对。
