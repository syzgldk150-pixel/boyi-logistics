---
module: repository-documentation
type: index
tags: [documentation, navigation, authority, lifecycle]
status: active
authority: canonical
owner: repository
updated: 2026-12-19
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
- [身份权限与统一对话](identity_and_unified_chat.md)：人员与“后台页面/机器人”两组权限、机器人写操作需确认与财务仅私聊、微信个人号、共用 AI 服务、授权插件执行及当前应签规则。
- [V3.2 维护边界](low_maintenance_v32.md)：所属模块入口、可选 AI、简单设置、局部维护与来源历史。
- [寄件查询与范围覆盖](direct_waybill_query.md)：点查询先问原平台再显示，关键词搜索全部日期后核对未签收单，签收与回单照片来源及完整来源边界。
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

## 模块说明

- [Agent 自动化](../agent/docs/agent_automation/module_overview.md)
- [客服系统](../agent/docs/customer_service/module_overview.md)
- [财务模块](../agent/docs/finance_module.md)
- [运单录入内的 OCR](../agent/docs/ocr/module_overview.md)
- [车辆调度](../agent/docs/dispatch/module_overview.md)
- [客服 AI 辅助](../agent/docs/customer_service/module_overview.md#ai-辅助处理阶段-1ai-建议与案例库)：问题件建议、案例库、处理模板与授权自动回复（内部使用）。
- [插件处理流程](plugin-platform-v2.md#可调整处理流程积木--流程配置)：插件积木、流程规则与一句话调整。
- [AI 客服](../agent/docs/ai_service/module_overview.md) 管理自提通知、电话会话和录音，附设备联调说明。

## 历史、规划与快照

- [近期项目对话与文档核对](recent_project_updates_20261008.md)（2026-10-08）：五个近期项目对话的文档入口、扫描实跑与插件发布的验收区分，以及 R7 保存超时等尚未完成事项。

- [插件职责边界修复与上线记录](plugin_business_boundary_20261008.md)（2026-10-08）：扫描、自提、分批、到货统计和财务的边界修复、核心发布与三个 2.1.0 包安装结果，以及只读预览验收范围。

- [扩展平台原始方案](extension-platform-baseline.md)、[原迁移执行账本](extension-platform-progress.md)：保留阶段性 TASK 与隔离证据，不是当前待办或生产门禁。
- [架构改造验收映射](architecture_refactor_acceptance_mapping.md)、[V3.2 逐组验收要求](low_maintenance_v32_acceptance.json)、[V3.2 复现与发布回退](low_maintenance_v32_release.md)：阶段验收与复现入口，不能据此推断当前线上每次执行都成功。
- [第一轮收尾验收报告](phase1_final_closeout.md)（2026-09-23）、[身份与 V2 插件验证记录](identity_v2_validation_20260911.md)（2026-09-11）：当时的验收证据与状态，不代表现行部署情况。

- [空快照设计](superpowers/specs/2026-08-24-verified-empty-snapshot-design.md)与[历史发布记录](superpowers/plans/2026-08-24-verified-empty-snapshot-plan.md)保留空结果清理规则和发布证据；当前实现仍以插件及宿主代码为准。
- `agent/tms_docs/` 保存原系统页面抓取快照。页面或接口相关改动必须重新从真实来源验证，不能仅凭快照实现。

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
