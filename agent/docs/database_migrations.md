---
module: 数据库迁移
type: 操作规范
tags: [MySQL, SQL迁移, 部署, schema_migrations]
related: [code_navigation_index.md, ../deploy/publish_to_ecs.md]
status: active
updated: 2026-12-31
---

# 数据库迁移

`150_finance_yunda_branches.sql` 在财务库创建分部对账快照与人工记录。按账套和月份查最新快照，人工记录以账套、明细和处理类型防重，原始补收只能被关联处理一次。运行库由 055 的视图清单投影。迁移不改历史凭证和资金流水，见[分部对账](finance_module.md#韵达分部对账)。

`149_driver_scan_claims.sql` 在运行库新增 `driver_scan_requests` 一次性查货授权和 `driver_scan_claims`，按主单及接单版本记录扫码、司机点齐、办公室回查与结案。给 `driver_tasks` 增加可空的 `scan_claim_id`，不回填旧单，不变更每日应签或到货统计。先备份并核对在手任务、排队打印和照片，再迁移、更新共享包与两端服务，最后分发同签名 APK。回退前暂停新接单与自动签收，核对未发布在手单、未结上报及照片。旧版本无法完整显示这些单，保留新字段和记录，由办公室核实交接。见[仓库扫码接单](../../devices/driver/README.md#仓库扫码接单)。

- `145_finance_order_workflow.sql` 给开单增加发货状态、定价、走货、归集批次与核定依据。原有已分配且已有收入或成本的行保留为已确认，其余待复核。增加客户结算及明细、收退款关联、制证差额和承运商往来映射，保留旧凭证和已入账来源。
- `146_finance_scan_inbox.sql` 增加个人暂存页和流转记录，凭证归档仍写入 144 的关联表。文件由财务 NAS 保存，数据库仅记录索引、哈希、页序、裁正参数和归属。
- `147_finance_settlement_defaults.sql` 增加客户可选结算方式与定价依据。在未归档账套中，仅依据有效「收运费」应收明细科目添加缺少的「退客户运费」，不覆盖已有类别。新账套使用标准模板。
- `148_finance_xinxiang.sql` 在财务库新增韵达运单归属、账套内结账单和制证快照。快照用账套复合键分别关联本次导入单和原结账单。费用表增加可空制证关联及复合外键。历史流水不自动分类或改账。迁移后检查运行库视图可读取新列和三张表，配套更新 Agent 与 Console。
- 以上迁移按编号顺序执行。先核对财务实体库与运行库视图、账套权限、原单行数、历史凭证和附件目录。启用前按[账套手册](../../docs/finance_books.md)在隔离账套验证。回退先停止新增财务写入，保留归集、结算和原件记录，核对已入账来源与文件索引后成套恢复，禁止直接清空新增表或重写历史。

`144_finance_voucher_scans.sql` 在财务库新增补件关联表和运行库 INVOKER 视图。按账套、凭证及文件摘要去重，凭证复合外键保护归属。分录快照独立于重建的分录行。回退保留表和 NAS 财务目录，见[财务账簿](../../docs/finance_books.md#迁移和回退)。

`143_receipt_share_controls.sql` 在运单库新增按链接维护的图片补传／移出记录和单票补查请求。运行库提供 INVOKER 视图，供 Agent 和后台使用，公开读服务继续只读原可见清单。见[客户共享](../../docs/receipt_share.md)。

`142_waybill_orders.sql` 为[统一开单](../../docs/unified_waybill_order.md)新增运行库会话、事件、私聊卡绑定与识别引擎配置四张表。会话按版本更新，平台、账号与主单号共同去重。升级前需备份运行库。回退保留这些表和在途记录，可能提交的票只查询原单。此次不修改既有博益单、财务表及运单号序列。

`141_automatic_service_claims.sql` 创建 `automatic_service_claims`。定时插件和私网客户端共用同一业务目标的防重记录。核对[自动处理限制](../../docs/monitoring_messages.md#自动处理的执行限制)时保留结果不明的记录，避免重复接单或回复。

`139_mcp_transport_watches.sql` 创建订单跟进和观察记录表，记录证据，不调度执行。`140_mcp_client_controls.sql` 增加客户端停用状态与操作事件。凭据轮换及槽位切换后仍按客户端身份核对停用状态。接入顺序见[运输工作台](../../docs/transport_automation.md#管理员接入)。

`138_warehouse_events.sql` 新建 `warehouse_observations` 和 `warehouse_sync_status`，分别记录[仓库观察事件](../../docs/warehouse_tracking.md)的元数据与同步状态。同步心跳仅证明链路可达，不能据此认定摄像头覆盖完整。

`137_driver_day_handover.sql` 为运行库 `driver_tasks` 增加接单日、送达进度、最近上报时间、交接状态及原因、签收日和交接检索索引。接单日和签收日按北京时间保存，最近上报时间用 UTC。仅当最后一次接单或改派事件能匹配当前司机和有效版本时回填接单日，重拍不改变归属。缺少可信记录的在手运单交办公室核实。

发布前备份并记录在途打印和签收任务。迁移后核对任务总量、原司机、照片关联和接单日缺失数，再更新共享包、Agent 与 Console。2.4.1 是引入跨天交接时的客户端版本。当前 APK 分发顺序和配套插件要求见[司机端更新说明](../../devices/driver/README.md#236-应用内更新)。回滚保留新字段、签收照和交接记录，先暂停自动签收和派送操作，核对已退回、已重接及待核单。旧版本无法识别交接状态，未核实前不可直接恢复派送或重放任务。

`136_driver_route_settings.sql` 在运行库新增单行 `driver_route_settings`，初始不配置回站入口，每段导航暂设 6 个点。备份后先迁移再升级 Console。超级管理员在「运单业务 → 司机派送 → 派送设置」填写经真机核实的高德 GCJ-02 网点入口经纬度，按实测调整每段点数（1–50，包含本段终点）。回退旧版保留此表。表内不存司机定位、行车路线或高德密钥。

`135_driver_problem_reports.sql` 在运行库新增 `driver_problem_reports`，按事件编号关联 127 的通话截图。依赖 053 的问题件写入记录。仅记录司机明确提交的两类问题件及其审核、登记、回查结果，不回填历史截图。发布前备份，先迁移再更新 Agent 和 Console。回退前停止问题件任务，保留原表和截图，处理中断或结果不明的登记须回查，禁止重新入队。

司机结算升级 131–134 按编号顺序执行，实体放在财务库，迁移器对运行库重建显式视图。先核对财务库备份及两个服务的视图权限。旧版无法识别未填草稿、独立补差和付款归属。有新业务写入后不得直接退回旧代码处理这些单据，先停写并核对新增行、凭证及付款流水，保留单号和付款证据后再按发布手册恢复。

- 131 给司机增加固定或临时类型及业务范围。已有档案默认固定兼任。人工待填行仍占用原单号，未填写的费用允许为空。
- 132 增加接货费用、开单分摊、结算及付款表，以账套复合键约束开单归属。没有重新增加运单面单的接货字段。
- 133 增加司机费用申请、补差及月度对账记录。旧版手机的账户查询保持可用。
- 134 给派件结算单增加账套归属及实付日期，增加司机付款流水占用、融辉收入流水和核对状态。旧付款的操作时间不能推断为实付日，不自动补凭证。

`130_finance_delivery_date_source.sql` 在财务库 `finance_delivery_bill_items` 和 `finance_delivery_driver_settlement_lines` 各加一个可空的 `date_source`。计费日沿用 `arrival_date`，来源为首次到货、融辉结算或人工指定。旧记录保持 NULL，不回填日期和金额，不写到货统计。发布前备份，执行迁移并核对运行库同名视图均包含新列，再发布 Agent 和 Console。回退时保留两列及已有数据，暂停旧版无法识别的历史单写入。详见[派件账单](finance_module.md)。

`129_finance_delivery_adjustments.sql` 为财务库 `finance_delivery_bill_items` 新增录入来源、司机到付金额和司机侧编辑标记，并按来源约束确认字段。原记录保留原来源与金额，司机手工录入不代表存在融辉收入。

`128_finance_delivery_drafts.sql` 只在财务库新增 `finance_delivery_drafts` 和 `finance_delivery_draft_items`，并在运行库建立对应视图。司机名下草稿名唯一，单号唯一，删除分组仅级联删除成员关系。迁移不回填或改写已有扫码、确认、结算记录。发布前备份，升级后核对原单数、金额和结算归属。旧版不识别草稿占用，回退前应暂停派件结算写入，保留两表和视图并核对活跃草稿。操作见[财务模块](finance_module.md)。

`127_driver_contacts.sql` 在运行库 `driver_events` 增加接单归属、接单版本、客户端事件编号、手机点击时间和关联拨号编号，并新增 `driver_event_images` 存储司机自选的通话截图。保留已有派送事件，不回填历史拨号。先备份，迁移后更新 Agent、Console 和安卓端。程序回退时保留字段和截图，不删除记录。详见[联系异常和拨号说明](../../devices/driver/README.md)。

`126_driver_dispatch.sql` 在运行库新增六张派送表，初始关闭自动提交，按已有司机编号关联财务记录。发布前备份，回退时停用自动提交，保留原始照片、凭据摘要和打印结果，不删除任何业务行。详见[司机派送](../../devices/driver/README.md)。

`125_cs_suggestion_reuse.sql` 在运行库 `cs_suggestions` 增加可空 JSON 列 `reuse_json`，用途见[同一问题件复用建议](customer_service/module_overview.md#同一问题件复用建议)。新程序启动前按顺序迁移。既有记录保留 NULL，不批量改写。旧程序写入时可以省略新列，回退程序可保留该列。

`124_voice_workstation.sql` 在运行库新增单行工作站绑定表，只保存配对码与设备凭据摘要、发起人和有效时间。测试来电在原通话表用 `TRIAL` 标记，独立于正式线路。回退前先停用测试窗口并撤销授权，保留通话、录音及绑定表。

`123_ai_service.sql` 在运行库新增 12 张 `voice_*` 表和一行默认关闭的设置。先执行顺序迁移，再启动 Agent。回退程序前先停批次、结束通话，保留表及加密媒体目录。详见 [AI 客服](ai_service/module_overview.md)。

迁移 116–122 将既有账务归入原公司账套，按需留档并另建标准账套。结构扩展、外键重建、运行库投影和回退要求见[多账套迁移手册](../../docs/finance_books.md#迁移和回退)。

`099_finance_delivery_settlement_to_pay.sql`（司机结算单列出到付，2026-12-03）给 `finance_delivery_driver_settlements` 加 `to_pay_total`、给 `finance_delivery_driver_settlement_lines` 加 `to_pay_amount`（都可为 NULL）：生成结算单时取每单确认时存下的融辉“派到付款”取反存入，只列出、不进应付；此前的结算单为 NULL（未记录）。只加列、不改数据。

`103_finance_voucher_review.sql`（财务第①期凭证日常，2026-12-05）：`finance_vouchers` 状态加 `deleted`，加 `attachment_count`、`created_by_id`、`reviewed_by`／`reviewed_by_id`／`reviewed_at`、`deleted_by`／`deleted_at`；新建 `finance_voucher_templates`（凭证模板）与 `finance_opening_balances`（期初余额，按科目＋往来单位唯一，生成列 `party_key`）。只加列和新表，不改已有数据；两张新表登记在 `migration_055_domain_databases.py` 的财务库清单。规则见 [财务模块](finance_module.md) “第①期：凭证日常”一节。

`104_finance_period_transfers.sql`（财务第②期期末结转与结账，2026-12-05）：`finance_vouchers` 类型加 `transfer`，加标错列 `error_note`／`error_flagged_by`／`error_flagged_at`；新建 `finance_transfer_templates`（结转模版，编码与名称各自唯一，预置 S01 计提增值税、S02 计提附加税、S03 计提所得税、S09 结转损益、S10 年末结转）与 `finance_close_rules`（结账检查提醒阈值，单行）；补科目 `5403`、`5801`、`560206`–`560208`，`2221`／`5601` 只在未使用时改为上级并补明细。两张新表登记在 `migration_055_domain_databases.py` 的财务库清单。规则见 [财务模块](finance_module.md) “第②期”一节。

`106_finance_fixed_assets.sql`（财务第④期固定资产，2026-12-10）：凭证类型加 `asset`，结转模版 kind 加 `depreciation`、`asset_clearing`；新科目 `1601 固定资产`、`1602 累计折旧`、`1606 固定资产清理`，`5602`、`5711` 为上级时加 `560209 折旧费`、`571102 非流动资产处置净损失`；报表行 `fixed_assets`、`fixed_assets_clearing`；新建 `finance_asset_categories`（预置 5 类）、`finance_assets`、`finance_asset_changes`、`finance_asset_depreciation`；预置结转模版 S05 计提折旧、S06 结转固定资产清理与收支类型“处置资产收入”“资产清理费用”。四张新表登记在 `migration_055_domain_databases.py` 的财务库清单。规则见 [财务模块](finance_module.md) “第④期”一节。

`115_line_waybills.sql`（2026-12-13）在运单库增加专线运单、变更记录和原单存档队列，在财务库增加平台扣费复核记录。应用后刷新运行库视图，核对四张表的读写权限。回退应用保留表和待上传图片。详见[专线运单管理](../../docs/line_waybills.md)。

财务第⑦期（2026-12-12）依次应用 109–114，均写入财务实体库并刷新运行库视图。启用前核对双服务权限和备份。详见[财务模块](finance_module.md)。

- `109_finance_cash_flow.sql` 增加逐次留存的现金流分配与复核记录。
- `110_finance_cod.sql` 按总账分录关联代收本金渠道和原始编号，补返款类别。
- `111_finance_daily_checks.sql` 增加核对记录、处理意见及默认关闭的每日提醒。
- `112_finance_dimension_snapshots.sql` 增加分维度余额快照，在关账记录中保存核算版本与摘要。旧版记录不补写。
- `113_finance_query_presets.sql` 按后台用户保存个人查询条件，每人至多一个默认方案。
- `114_finance_daily_scope.sql` 为资金账户增加每日核对范围及负责人，初始范围为待确认，不按账户名推断用途。

`108_finance_aux_accounting.sql`（财务第⑥期辅助核算，2026-12-11）：新建 `finance_projects`（项目档案）；`finance_voucher_lines`、`finance_gl_entries` 加 `project_id`（外键、索引）；`finance_accounts` 加 `requires_site`、`requires_business_line`、`requires_project`（默认 0，不追溯以前的凭证）。新表登记在 `migration_055_domain_databases.py` 的财务库清单。规则见 [财务模块](finance_module.md) “第⑥期”一节。

`107_finance_payroll.sql`（财务第⑤期工资，2026-12-10）：凭证类型加 `payroll`，结转模版 kind 加 `payroll_accrual`；`2211` 没用过时改为上级并加 `221101 工资`、`221102 社会保险费`、`221103 住房公积金`（“发工资”收支类型改记 `221101`），加 `224102 代扣个人社保公积金`、`222106 应交个人所得税`；新建 `finance_departments`（预置“办公室”）、`finance_employees`、`finance_payroll_items`（预置基本工资、津贴、绩效、扣款）、`finance_social_items`（七项，基数比例留空）、`finance_payroll_settings`、`finance_payrolls`、`finance_payroll_lines`；预置结转模版 S07 计提工资与四个交款收支类型。七张新表登记在 `migration_055_domain_databases.py` 的财务库清单。规则见 [财务模块](finance_module.md) “第⑤期”一节。

`105_finance_cashier.sql`（财务第③期出纳，2026-12-05）：凭证类型加 `journal`，`finance_sources.kind` 与批次 `evidence_kind` 加 `import`；凭证行加 `cash_category_id`、`counterparty_name`；新建 `finance_cash_categories`（收支类型，预置 21 个）、`finance_fund_accounts`（资金账户，每个账户一个导入来源）、`finance_reconciliations`／`finance_reconciliation_items`（银行对账核对，生成列保证一行只在一组有效核对里）与 `finance_cash_settings`（核对设置，单行）；`1002` 只在没用过时改为上级。`finance_line_rules`、`finance_reviews` 留在库里不再使用。五张新表登记在 `migration_055_domain_databases.py` 的财务库清单。规则见 [财务模块](finance_module.md) “第③期”一节。

`102_retire_customer_problem_collector.sql`（问题件只认原平台第二步，2026-12-04）：采集插件实例已在后台卸载后，删除 `customer_problem_manual_fields`、`customer_problem_records`、`customer_problem_publications`、`module_data_source_accounts`、`module_data_sources` 五张表，以及卸载后残留的“采集器”类插件安装包版本（`manifest.management.purpose='collector'`，没有实例的包一并删包记录）。还有采集器实例时拒绝执行。经 `agent/scripts/migration_row_export.py` 执行，删前逐行导出到迁移备份目录作回退材料。`cs_*` 表的 `source_id` 只是历史字段，不受影响。回归见 `tests/test_migration_102_mysql.py`。

`101_customer_service_ai_live_keys.sql`（问题件只认原平台一个来源，2026-12-04）给 `cs_suggestions`、`cs_cases`、`cs_auto_replies` 加 `account_id`（`cs_suggestions` 另加 `platform`），按“业务账号＋原平台编号＋方向”认问题件：旧记录按采集来源在 `module_data_source_accounts` 唯一绑定的账号补上，来源没有唯一账号的记为 `source:<来源>`（保留，只是不再和实时问题件对上）；`source_id` 改为可空的历史字段；`cs_auto_replies` 主键改为 (`account_id`, `external_id`, `source_direction`)。补数据用临时表，不删任何行。回退旧源码前须确认迁移后没有新写入的记录（旧代码要求 `source_id` 非空的写入会失败）。

`100_finance_delivery_rule_value_added.sql`（每版派送费规则勾选算给司机的增值费，2026-12-04）给 `finance_delivery_fee_rules` 加可为 NULL 的 `value_added_json`：勾选的业务手册费用及对应的融辉结算类型；NULL 沿用设置里的增值费结算类型（此前的规则都是 NULL）。只加列、不改数据。

`098_finance_delivery_extra_fee.sql`（派件账单其他增值费，2026-12-03）给 `finance_delivery_bill_items` 加 `extra_fee`（默认 0，CHECK ≥0 且大于 0 时原因不能为空）、`extra_fee_reason`、`extra_fee_by/at`，给 `finance_delivery_driver_settlements` 加 `extra_fee_total`，给 `finance_delivery_driver_settlement_lines` 加 `extra_fee`、`extra_fee_reason`。只加列、不改数据；回退源码前须确认没有非 0 的其他增值费（旧代码确认时不算它，应付会对不上）。

`097_finance_delivery_drivers.sql`（派件账单分给司机与司机结算单，2026-12-01）在 `finance_db` 新建 `finance_delivery_drivers`（司机名字唯一、active/disabled）、`finance_delivery_driver_settlements`（结算单：司机、单数、派送费/增值费/应付合计、到货表日期起止、settled/paid/void 与经办人时间）、`finance_delivery_driver_settlement_lines`（结算当时每单快照），并登记到 `LATER_FINANCE_TABLES`（重建运行库视图）；给 `finance_delivery_bill_items` 加 `driver_id`、`assigned_by/at`、`settlement_id`（外键到司机与结算单），给 `finance_delivery_fee_rules` 加 `driver_id`（空＝默认规则）与生成列 `driver_scope`，唯一键 `uq_finance_delivery_fee_rules_active` 由 `(active_from)` 改为 `(driver_scope, active_from)`。只建表、加列、换唯一键，不改数据；回退源码前须确认没有司机单独的规则（旧代码会把它当默认规则）、没有生效中的结算单。

`096_finance_delivery_value_added_counting.sql`（2026-11-26）只改数据：派件账单设置的增值费结算类型里还没有“付清点费收入”时补在末尾（版本号加 1），已有的不动。

`095_finance_delivery_bill_income_split.sql`（派件账单按融辉结算明细分项，2026-11-26）给 `finance_delivery_bill_settings` 加 `value_added_types_json`（算作增值费的结算类型，默认“付上楼费收入”“付卸货费”）与 `no_fee_methods_json`（不算派送费的配送方式，默认“自提”），先加可空列、填默认值再改为非空；把 `finance_delivery_bill_items` 的确认约束改为派送费与规则可同时为空（开单自提确认），其余条件不变。只加列、改约束，不删数据；回退源码前须确认没有派送费为空的已确认单（旧代码读到会出错）。

`094_finance_delivery_fee_segments.sql`（派件账单派送费改分公斤段，2026-11-25）给 `finance_delivery_fee_rules` 加 `segments_json`（每段起点重量、首重、首重价、续重单价，数字为文本），把已有版本（若有）原样换成从 0 公斤起的一段（原 `content_json` 计算结果不变），然后删去 093 的 `start_price`、`base_weight`、`extra_price` 及其检查约束，重建运行库视图。含 `DROP COLUMN`，只执行一次；回退源码前须先按新段表确认没有依赖，旧代码读不到这三列。

`093_finance_delivery_bills.sql`（财务 · 派件账单，2026-11-24）在 `finance_db` 新建 4 张表并登记到 `LATER_FINANCE_TABLES`（重建运行库视图）：`finance_delivery_fee_rules`（派送费规则版本：起步价、首重、续重单价、取整、执行日期、引擎内容 JSON、状态 active/retired；生成列 `active_from` 唯一，保证同一执行日期只有一版在用）、`finance_delivery_bill_items`（每单增值费与确认，确认时必须带派送费、规则、应付与融辉金额）、`finance_delivery_bill_fee_lines`（增值费明细，随单级联删除）、`finance_delivery_bill_settings`（单行设置，`INSERT IGNORE` 写入默认往后多查 10 天）。只有建表与默认行，可重复执行；新旧代码兼容，可只回退源码。读写只在 `shared/finance/delivery_bill_repository.py`。发布前核验 Console 与 Agent 账号对这 4 张表及视图的读写权限（写入走 Agent）。

`090_agent_fee_rule_blocks.sql`（内部报价 P1）给 `agent_fee_rule_versions` 加 `fee_name`（每个版本带费用名称，新建费用不再登记在代码里），规则内容改为积木格式（`shared/fee_engine.py`）：把从未生效的旧格式（上楼费专用结构）草稿/待审版本作废并各写一条 RETIRE 记录，以固定编号写入 V6.1 第一批 11 种费用的积木草稿（`INSERT IGNORE`，内容与 `tests/fixtures/fee_rules/v61_first_batch.json` 一致，待核对后由超级管理员带执行日期生效）；新建 `agent_fee_quotes`（每次报价的人、入口、开单日期、费用、参数、结果、合计）。读写只在 `shared/fee_rule_repository.py`。若生产已有生效的旧格式版本，迁移不改它，但它不再能计算，需按新格式重建。

`091_agent_fee_rule_review_lines.sql`（计算规则核对，2026-11-20 方案 A）只改数据：核对改为逐行勾“收费表”（`shared/fee_rule_lines.py`，勾存为 `checks_json` 里的 `{"kind":"line","sig":…}`）和回答“需要拍板”的问题（`{"kind":"question",…}`）后，把迁移 090 的 11 个 V6.1 草稿里仍与种子完全相同（未勾、未改）的待核对事项换掉：“对照第 N 页核对”由收费表代替、“执行日期尚未填写”由基本信息检查代替，上楼费两处和卸货费一处没写清的地方改为问题；已被人动过的草稿不改。

`089_agent_handbook_review.sql` 新建运行库 `agent_handbook_events`（业务手册说明条目的操作记录：新建、保存、编译（含用时）、试跑、确认歧义、提交审核、撤回、退回修改、审核生效、暂停、恢复、作废说明、作废版本；操作人与时间）；说明版本状态增加 PENDING（待审核）与 VOID（已作废的版本），沿用原 VARCHAR(16) 列，不改列；歧义确认改存 `{index, answer, by, at}`，旧的纯编号照常读取。读写只在 `shared/agent_handbook_repository.py`，提交/生效条件在 `shared/agent_handbook.py`。

`088_agent_knowledge_watch.sql` 新建运行库 `agent_knowledge_documents`（业务手册“知识来源”：授权知识库每篇文档的节点编号、空间、标题、类型、最后编辑时间、首次与最近看到、是否仍在列表）与 `agent_knowledge_reminders`（被计算规则引用的文档改动、或出现标题像收费通知的新文档时的提醒：类型 CHANGED/NEW、状态 OPEN/CHECKED、检查人与时间）。读写只在 `shared/knowledge_watch_repository.py`，判断规则在 `shared/knowledge_watch.py`；一次检查的文档状态与提醒在同一事务写入，首次检查只记录现状。

`087_agent_fee_rules.sql` 新建运行库 `agent_fee_rule_versions`（业务手册“计算规则”版本：费用类型、版本名称、状态 DRAFT/PENDING/APPROVED/RETIRED、执行日期、规则内容与待核对事项 JSON、提交/生效/作废人与时间、`row_version`）与 `agent_fee_rule_events`（每次保存、勾选、提交、退回、生效、作废、复制的记录），并以固定编号写入原代码中的上楼费 V6.1 草稿（状态 DRAFT，`INSERT IGNORE`）。读写只在 `shared/fee_rule_repository.py`，校验在 `shared/handbook_fee_rules.py`；已生效版本不改，修改需复制为新草稿；同一费用同一执行日期只能有一个生效版本（生效事务内锁定检查）。

`086_agent_review_requests.sql` 新建运行库 `agent_review_requests`（“需他人复核”请求：6 位编号唯一、类型、状态 PENDING/APPROVED/REJECTED/EXPIRED/EXECUTED/FAILED、计划、发起人、原会话、有效期、处理人与结果）。只有 `CREATE TABLE IF NOT EXISTS`，可重复执行；新旧代码兼容。注意：身份可以设为 `review` 档后若回退旧代码，旧代码的权限校验会拒绝该档位，回退前须先把相关身份改回“需确认”或“直接执行”。

`085_agent_handbook.sql` 新建运行库 `agent_handbook_entries`（业务说明：标题、状态 DRAFT/ACTIVE/PAUSED/RETIRED、最新与生效版本、`row_version`）与 `agent_handbook_versions`（每版正文、编译结果、校验、试跑、歧义确认、审核人）。只有 `CREATE TABLE IF NOT EXISTS`，可重复执行；新旧代码兼容，可只回退源码。说明见 [身份与统一对话](../../docs/identity_and_unified_chat.md#业务手册机器人-agent-层-p2迁移-085)。

`084_agent_conversation_audit.sql` 新建运行库 `agent_conversation_turns`（每轮自然对话一行：人员、渠道、私聊/群聊、脱敏原话、模型、结局、耗时、错误码）与 `agent_action_decisions`（每个动作判定一行，`(turn_id, seq)` 唯一）。只有 `CREATE TABLE IF NOT EXISTS`，可重复执行；新旧代码兼容（旧代码不写这两张表），可只回退源码。写入方为 `shared/agent_action_audit.py`，说明见 [身份与统一对话](../../docs/identity_and_unified_chat.md#对话轨迹与评测机器人-agent-层-p0迁移-084)。

`067_retire_finance_statement_ledger.sql` 退役融辉账户收支账本（用户确认生产从未在业务中使用，不做转换）：先删除运行库 23 个 `finance_*` 视图，再删除 `finance_db` 中 004/009/039/062/063 建立的全部 `finance_*` 实体表，最后删除 `module_data_sources` 中 `module='finance'` 的来源及其 `module_data_source_accounts` 绑定，客服来源不受影响。执行器先绑定实体库名，经 `scripts/migration_row_export.py` 在每条 `DROP TABLE`/`DELETE` 前把将被删除的行写入迁移备份目录的 JSON-lines 导出（`DROP VIEW` 不含数据，不导出），完成后重建运行库视图；`scripts/migration_055_domain_databases.py` 只为仍存在的财务表投影视图。旧融辉统计查询抓取插件仍在运行时拒绝执行。每步可重复执行。总账新表由后续迁移加入。

`068_finance_gl_core.sql` 在 `finance_db` 新建总账内核 8 张表：`finance_accounts`、`finance_settings`、`finance_periods`、`finance_voucher_sequences`、`finance_vouchers`、`finance_voucher_lines`、`finance_gl_entries`、`finance_events`。同时以 `INSERT IGNORE` 预置《小企业会计准则》科目和默认设置（启用月为空）。执行器走 055 之后的通用路径：绑定库名、执行，再按 `LATER_FINANCE_TABLES` 重建运行库视图。全部语句可重复执行。

`069_finance_party.sql` 在 `finance_db` 新建往来 3 张表：`finance_parties`、`finance_party_ledger`、`finance_allocations`。它还会：
- 把应收应付类末级科目设为必填往来单位（已有无往来单位分录的科目跳过）；
- 最后为凭证分录和总账分录的 `party_id` 加外键。

建表与更新可以重复执行；末尾两条 `ALTER TABLE` 加外键是普通 DDL，不能重复执行。迁移器按 `schema_migrations` 记录只执行一次。

`070_finance_doc_posting.sql` 在 `finance_db` 新建 `finance_doc_posting_rules` 和 `finance_doc_postings`。它还会：
- 给 `finance_parties` 增加 `platform_code` 列和唯一键；这一句是普通 DDL，不能重复执行；
- 以 `INSERT IGNORE` 预置平台往来单位、“寄付散客”和三条结算方式规则；
- 补齐同名平台已存在时的 `platform_code`。

`071_finance_intake.sql` 在 `finance_db` 新建连接器接入 8 张表：`finance_sources`、`finance_source_files`、`finance_source_file_chunks`、`finance_source_batches`、`finance_source_lines`、`finance_line_rules`、`finance_reviews`、`finance_anomalies`。最后给 `finance_allocations` 增加 `origin_voucher_id`，这一句是普通 DDL，不能重复执行。

`072_finance_period_close.sql` 在 `finance_db` 新建 `finance_period_closes`、`finance_account_balances`、`finance_report_lines`，并以 `INSERT IGNORE` 预置一级科目到报表项目的对应关系；全部语句可以重复执行。

`073_finance_review_ai_dimensions.sql` 的改动：
- `finance_reviews` 增加 AI 建议三列；
- `finance_sources`、`finance_doc_posting_rules` 增加默认网点和业务线两列。

全部是普通 DDL，迁移器只执行一次。

`083_role_channels.sql` 给 `access_roles` 增加 `console_permissions_json`（后台模块→view/operate）与 `agent_permissions_json`（机器人能力→direct/confirm），由旧 `permissions_json` 按原能力换算后删除旧列；`wechat_bot_devices.allowed_permissions_json` 只保留机器人能力。含 DDL 与数据换算，不可重复执行；与 082 同属身份核心迁移，必须停两个服务后迁移，新旧代码不兼容。换算表见 [身份说明](../../docs/identity_and_unified_chat.md#两组权限迁移-083_role_channelssql)。

`082_persons.sql` 在运行库新建 `persons`（人员：姓名、身份、启用），给 `admin_users`（唯一）、`feishu_admin_bindings`、`feishu_admin_binding_challenges`、`wechat_bot_devices` 增加 `person_id` 并回填：每个后台账号一个人员；继承账号的绑定/设备挂该账号的人员；直接指定身份的各自生成人员；未使用的身份型绑定码作废。之后删除各表的 `access_role_id`/`identity_account_id` 与二选一 CHECK。含 DDL 与数据回填，不可重复执行；必须停两个服务后迁移，新旧代码不兼容，回退只能整库恢复同一次备份。见 [身份说明](../../docs/identity_and_unified_chat.md#管理方式)。

`081_wechat_bot_devices.sql` 在运行库 `agent_db` 新建 `wechat_bot_devices`：每台扫码绑定的微信设备一行，记录 iLink 机器人编号、扫码人编号、备注、权限来源（身份或后台账号，二选一，与飞书绑定相同的外键与检查约束）、可空的功能限制 JSON、连接状态与最近消息时间；`active_bot_id` 生成列保证同一机器人只有一条有效设备。机器人令牌不入库。`CREATE TABLE IF NOT EXISTS` 可重复执行。新代码的后台账号页读取此表，必须先迁移再重启 Console 与 Agent；回退旧代码时该表闲置无害。见 [身份说明](../../docs/identity_and_unified_chat.md#微信个人号官方-ilink-bot--clawbot)。

`080_receipt_share_shipment_no.sql` 给 `waybill_db.receipt_share_items` 增加 `shipment_no`（刷新时从运单备注识别的客户发货单号，如 `1001-2600000001`，多个用 `_` 连接）和 `shipment_seq`、`shipment_of`（同一发货单号下同类图片的序号与张数，供只用 `{发货单号}` 命名时区分重名）。普通 DDL，迁移器只执行一次；已有行取默认值，下一次刷新整体重建；回退旧代码时这些列闲置无害。

`079_receipt_share_access_code_sealed.sql` 给 `waybill_db.receipt_shares` 增加可空的 `access_code_sealed`：访问码用链接密钥派生的密钥加密后的密文，供后台复制链接时一并复制；对外服务仍只比对 `access_code_sha256`。普通 DDL，迁移器只执行一次；旧链接为空，回退旧代码时该列闲置无害。

`078_receipt_shares.sql` 在 `waybill_db` 新建客户共享 7 张表：`receipt_share_customers`（客户与发货人匹配规则）、`receipt_shares`（共享链接，只存链接码与访问码的摘要）、`receipt_share_images`（按运单归档到 NAS 的图片，一图一行）、`receipt_share_items`（每条链接可见的图片，刷新时整体替换）、`receipt_share_waybill_state`（每张运单上次读取平台照片的时间与张数）、`receipt_share_events`、`receipt_share_access_logs`。不设外键，全部语句可重复执行；`migration_055_domain_databases.py` 的 `LATER_WAYBILL_TABLES` 把它们投影为 `agent_db` 同名视图。回退旧代码时这些表闲置无害。

`077_cs_auto_reply.sql` 给运行库 `agent_db.cs_templates` 增加自动处理授权四列（是否授权、授权/取消人与时间、原因），并新建 `cs_auto_replies`：每条问题件最多一条自动回复（主键即问题件身份），在调用平台前写入，状态为进行中、已回读确认、结果未知或平台已有回复。`ALTER TABLE` 为普通 DDL，迁移器只执行一次。客服 AI 与自动回复依赖这些列和表，必须先迁移再重启 Agent；回退旧代码时新增列和表闲置无害。

`076_cs_templates.sql` 在运行库 `agent_db` 新建 `cs_templates`：AI 从处理一致的客服案例总结出的模板草案，以及人审核后的使用状态（草案、使用中、需复核、不采用、已停用）、版本、适用条件、回复模板、依据案例与引用的知识库文档编辑时间。不设外键，可重复执行。客服 AI 接口依赖此表，必须先迁移再重启 Agent；回退旧代码时该表闲置无害。

`075_customer_service_ai.sql` 在运行库 `agent_db` 新建客服 AI 三张表：`cs_scenarios`（模型可选的固定问题场景、分档与案例数，以 `INSERT IGNORE` 预置 9 个场景，破损、丢件/赔付为锁定场景）、`cs_suggestions`（每次 AI 建议一行，主键即 `ai_task_runs.run_id`）、`cs_cases`（每次人工发出的回复一行，按请求 ID 唯一，记录 AI 建议被采纳、修改或未使用）。不设外键，可重复执行。客服 AI 接口依赖这些表，必须先迁移再重启 Agent；回退旧代码时这些表闲置无害。

`074_ai_task_runs.sql` 在运行库 `agent_db` 新建 `ai_task_runs`：共用 AI 任务网关（`agent/agent/ai_tasks/gateway.py`）每次运行一行，记录任务、提示词版本、实际模型、输入的 SHA-256（不存原始输入）、脱敏后的模型输出、校验后的结果、状态、尝试次数与耗时，以及人后续采纳、修改或否决的结果。不设外键，可重复执行。当时财务 AI 科目建议也使用该网关。该功能已在后续的出纳改造中退役，现行行为见[财务模块说明](finance_module.md#当前状态)。

`066_retire_control_plane_tables.sql` 在旧 Command/Run/Step 控制平面代码删除（2026-11-03 发布）后删除其数据库残留：Runner、审批、Outbox、事项中心与事件消费表，任务级审批策略及其事件表、分组审批批次表，014/016/017/043 的一次性快照表，代次租约与写入回执上的 `orchestration_run_id` 列（先删外键），以及启用日志 `automation_project_generation_transition_tasks` 的 11 个退役 `policy_*` 列（检查约束改为只校验代次与配置版本）。Invocation、租约、写入回执、定时任务、项目策略与事件、飞书身份绑定、工具日志及全部业务和财务数据保留。迁移器经 `scripts/migration_row_export.py` 执行：每条 `DROP TABLE` 执行前导出整表，每条 `ALTER TABLE … DROP COLUMN` 执行前导出这些列非空的行，写入迁移备份目录的 `*-migration-066-removed-rows.jsonl`（权限 0600），业务验收后随回滚材料清理。各步可重复执行；066 之后不能回滚到阶段 A 之前的代码。回归见 `tests/test_migration_066_mysql.py`。

`064_retire_pre_v2_plugin_rows.sql` 删除 V1 退役后残留的插件数据：当前安装版本不是 Service V2（或来源不是 `super_admin_upload/builtin_bundle`）的项目、旧逐日财务采集 `sync_finance_bills_v2` 的实例（含已卸载实例的调用、卸载日志等遗留事实），连同它们的代次、配置、策略、调用、租约、写入回执（含未知写）、旧 Command/Run/Step/审批/事件历史、定时行与包版本；非 `automation.*` 的旧工具定时行一并删除。迁移配对三表、018 引导/备份/映射七表和 Windows Worker 五表整表删除。财务账本、运单、回单、客服发布、每日应签与模块数据源不动。之后插件版本与代次只允许 `SERVICE_V2` 和上述两种来源，`runtime_model`/`plugin_api` 不再有默认值。迁移器经 `scripts/migration_row_export.py`（064/066 共用）执行：每条 `DROP TABLE` 和 `DELETE` 执行前先把它要删的行写入迁移备份目录（ECS 为 `/home/boyce/agent/runtime/migration-backups/`）的 `*-migration-064-removed-rows.jsonl`（权限 0600），业务验收后随回滚材料清理。仍有旧项目在运行时迁移拒绝执行；存活项目若仍引用待删版本，外键失败使整个删除事务回滚。各步可重复执行。回归见 `tests/test_migration_064_mysql.py`。

`065_rename_arrive_list_instance.sql` 只把生产到货清单实例（`9ed48d33-…`，插件 `sync_arrive_list_v2`）仍为原名 `arrive-list` 时的显示名改为“到货清单”；其他实例或已改名时不变，可重复执行。

`063_finance_platform_captures.sql` 曾在 `finance_db` 新建统计查询抓取的 4 张表：抓取（每次一行，含两种日期口径的统计合计、明细行数与净额、字段对照、请求口径和内容哈希）、统计行、明细行（原始 JSON 原样保存，另投影单号、流水号、客户、物品等）、按日发布记录；全部经外键挂在抓取行上。这些表和运行库对应视图已由迁移 `067` 删除，不能作为当前启动检查项。参见[原账本退役与现行财务模块](finance_module.md#当前状态)。

`062_finance_period_close.sql` 曾在 `finance_db` 新建月度清点与封账的 5 张表（期间状态、逐项核对、封账版本、快照明细、操作事件），并给 `finance_anomalies` 增加确认知悉的人、时间、原因和确认时的笔数与金额。原账本的表和视图已由迁移 `067` 删除。当前总账的结账规则见[财务模块说明](finance_module.md#当前状态)。

`061_scan_codes_scanned_at.sql` 给运行库 `agent_db.scan_codes` 新增可空 `scanned_at DATETIME` 及索引，保存扫描插件 2.0.3 起提交的融辉扫描来源真实扫描时间（`SCAN_DATE`）；`last_seen_at` 仍是快照时间。历史行保持 NULL，不回填或推算。`phase7_mysql_store.ensure_phase7_tables()` 要求该列存在，因此必须先迁移再重启 Agent；旧扫描插件与统计插件不提交该字段，写入保持 NULL。回退旧代码时该列闲置无害。

`056_drop_boyi_handling_fees.sql` 删除博益运单实体表 `waybill_db.boyi_waybills` 的 `pickup_fee`、`delivery_fee`：博益主单、录单页、OCR 模板与录单扩展草稿已不含接货费、送货费；融辉/韵达平台表保留这两列。发布前须重新核对博益表的行数与费用列使用情况，并保留当次备份。迁移先将原行 ID 与两项费用原样保存在 `waybill_db._migration_056_boyi_handling_fees`，再删除实体列；备份表保留到业务验收完成。它是首个 055 之后的普通迁移，用 `{{waybill_db}}` 引用实体库，`run_migrations.py` 按运行库绑定名称并在执行后重建 `agent_db` 视图投影；须与不再读写这两列的 Console 代码协调发布；迁移后不得回退到仍读写这两列的旧版本。

`057_boyi_waybill_edit_logs.sql` 在 `waybill_db` 新增 `boyi_waybill_edit_logs`，保存博益手工单的修改前后值、操作人、时间和唯一请求 ID；运单更新与留痕在同一事务内完成。迁移通过 `{{waybill_db}}` 绑定实体库，`migration_055_domain_databases.py` 同时将该表投影为 `agent_db` 中的同名视图。发布须核验 Console 对实体表与视图的 SELECT/INSERT 权限，并把新增实体表纳入三个库的备份范围；不改变平台运单或既有运单数据。新代码依赖此表，必须先迁移再重启。

`058_automation_project_schedule_changes.sql` 在运行库 `agent_db` 新增 `automation_project_schedule_changes`：每次只改“每天指定时间”时间点的保存记录一条幂等事实（请求 ID 唯一、操作人、前后定时与摘要、所绑定的代次和配置版本），不设外键，卸载实例后仍保留审计。只新增表，不改动既有表或历史迁移；回退旧版本代码时该表闲置无害。057 与 058 随同一次 shared 发布执行。

`059_boyi_waybill_platform_link.sql` 给 `waybill_db.boyi_waybills` 新增可空的 `linked_platform`、`linked_waybill_no`，记录博益开单绑定的融辉/韵达/百世平台运单；默认均为空，不改动既有行或平台表。执行后 `run_migrations.py` 重建 `agent_db.boyi_waybills` 视图，`waybills` 联合视图不投影这两列。Console 的寄件查询按这两列生成轨迹链接，必须先迁移再重启 Console；Console 账号沿用对博益运单表的既有 SELECT/UPDATE 权限。回退到旧代码时两列闲置无害。

`054_boyi_waybill_sender_address.sql` 为博益手工单新增选填 `sender_address`，历史记录保持 NULL；录入、详情与打印共用已保存值。

`050_normalize_local_waybill_dates.sql` 将手工/OCR 的历史斜杠日期转为 ISO 日期，保持单号、行数、金额与其他业务字段不变；修复日期筛选漏掉本地开单。

`049_plugin_migration_revalidation.sql` 将迁移源/目标的历史唯一约束改为普通历史索引，允许同一插件实例撤回、升级后重新验证。历史批次与请求唯一标识不变，活动批次和已完成来源仍由事务排他检查保护，不改写任何业务结果或旧迁移文件。

## 迁移执行与校验

`agent/migrations/` 顶层保存按版本号排序的 MySQL 迁移，`sqlite/` 子目录单独管理。文件名固定为
`NNN_小写描述.sql`。部署入口运行 `agent/scripts/run_migrations.py`：

- 所有模式都先通过 `SELECT VERSION()` 验证服务端不低于 MySQL 8.0.16；MariaDB、未执行 `CHECK` 约束的旧 8.0 版本或其他主版本会在任何 DDL、迁移历史访问前终止；
- `--check` 在版本门禁通过后只校验已执行版本、文件名和 SHA-256，不改业务表；
- 不带参数才执行尚未记录在 `schema_migrations` 的迁移；
- 已执行迁移不得修改内容；需要调整结构时新增下一个版本文件；
- 迁移在服务重启前由发布流程执行，线上请求、调度器和同步工具不得
  `CREATE` / `ALTER` 表。

当前由迁移统一管理以下运行时结构：

- 工作流配置使用 `scheduled_tasks` 和 `workflow_resources`。运单按平台写入 `waybill_db` 的 `ronghui_waybills`、`yunda_waybills`、`boyi_waybills`，博益修改记录保存在 `boyi_waybill_edit_logs`。运行库的 `waybills` 是跨平台只读联合视图。
- Console 文档、OCR、回单、管理员与专线联系人表；
- 共享财务账本表；
- Agent 会话、消息、工具日志、知识库和 Phase 7 表；
- R7 监控事件/状态及到达、发车打卡日志。
- 每日应签权威账本、来源运行、到货/问题件/主单签收证据与影子差异；
- 定时任务的配置版本（任务级审批策略及其审计事件，以及旧控制平面的 Command、Work Item、Run、Step、
  Approval、Evidence、领域事件与 Outbox 表已由迁移 066 删除）。
- 自动化插件的包、项目、代际、租约、写尝试回执，（迁移 064 起只允许 `SERVICE_V2` 版本与 `super_admin_upload/builtin_bundle` 来源）、
  服务/贡献和托管文档；
- 迁移 `027` 保留 14 个旧业务身份的生命周期和 Lite 审计。当前 17 个固定业务身份由代码登记，详见[业务模块生命周期](business_module_lifecycle.md)。
- 迁移 `009_finance_evolution_llm.sql` 记录早期财务演进与全局 LLM 设置。旧财务账本已由迁移 `067` 退役。
- 迁移 `013_daily_sign_verification_state.sql` 保留历史主单签收核验与退避状态。当前[每日应签](rules_and_definitions.md#每日应签共享台账)不再据此追加历史候选或调用 TMS 补查。

Agent 与 Console 通过 `shared/runtime_repositories.py` 访问共享工作流和运单边界；
财务仓储及 R7/Phase 7/Console 运行时均只做结构校验和业务读写。缺表或缺列必须
明确失败，并要求先执行部署迁移，不能在服务请求中补建或改表。

## 控制平面迁移

> 本节记录当时的迁移行为和恢复约束。旧审批、启动补拉、历史 Run 与 Outbox 不属于现行执行链路。迁移 `064`、`066` 和 `067` 已退役相关数据或结构。当前操作请直接查[现行发布检查](#现行发布检查)，不得用历史恢复流程处理当前实例。

- `041_scan_write_recovery_snapshot.sql`：新增封闭扫描原始快照 receipt 列和日期投影所有者表；日期主键锁保护恢复不覆盖新发布事实，原 receipt 按审计保留、日期所有者与业务历史独立保留，无新增外键。018 恢复后重放 041，旧核心回退保留新增结构。详见 `../../docs/scan_recovery_v32.md`。

- `010_daily_sign_ledger.sql`：建立每日应签权威账本、来源同步运行、到货快照、问题件事件、
  主单签收事件和影子投影对账结构。只有明确完整的来源运行可以驱动事项投影。
- `011_agent_orchestration_core.sql`：建立 `agent_commands`、`work_items`、
  `work_item_entities`、`agent_runs`、`agent_run_steps`、`approval_requests`、
  `approval_decisions`、`evidence_records`、`external_entity_links`，扩展 `tool_logs`，并为
  `admin_users` 增加控制平面角色。迁移可重入；没有任何 `super_admin` 时只确定性提升一名
  启用管理员，空管理员集不猜测创建账号。
- `012_domain_event_outbox.sql`：建立 `domain_events`、`outbox_events` 和
  `event_consumptions`。事件与业务聚合必须通过同一 Unit of Work 提交。
- `013_daily_sign_verification_state.sql`：保存离开当前 R13 的历史候选精确核验结果、
  下一次复核时间和失败退避。该迁移已在线上应用，不得修改文件内容或校验和。
- `014_control_plane_task_cutover.sql`：这是生产已经执行的历史迁移，生产
  `schema_migrations` 记录的原始字节 SHA-256
  `4b447a7c139980369c61eb9c2c5e250a974452b8c80036a1bce0f04a95a4fcdf`
  是唯一权威。该文件只保留当时的遗留任务规范化行为；不得把后续安全收口回写进 `014`，
  也不得改变任何字节、文件名或校验和。后续任务契约修正只能新增迁移。
- `015_scheduled_task_approval_policies.sql`：为 `scheduled_tasks` 增加单调的
  `configuration_version` 与更新时间，建立 `scheduled_task_approval_policies`（当前任务策略）和
  `scheduled_task_approval_policy_events`（不可变策略事件）。模式仅为
  `REQUIRE_EACH_RUN`（默认）与 `EXACT_SCHEDULE_EXEMPT`；请求 ID、任务 ID、CAS 版本与
  审计快照约束保证同一配置请求幂等且不覆盖并发更新。当前策略随任务删除，历史事件则
  独立保留以支持审计和时间槽重配。迁移本身不把任何任务改为免审。
- `016_daily_sign_single_tms_account.sql`：历史上把每日应签任务重复的三个融辉角色收敛为一个
  `account_id` 角色，迁移旧 seed 并保留独立 R13 来源账号；当时两个角色可分别绑定同系统账号。当前主插件所需角色见[每日应签说明](../../docs/identity_and_unified_chat.md#每日应签现行实现)。迁移同时递增任务配置版本使旧审批策略自动失效；
  非已审核的旧/新精确参数形状会在更新前显式阻断迁移。迁移前完整行写入
  `daily_sign_single_tms_backup_016`。旧发布器曾支持按备份恢复原行并清除本次迁移记录，该恢复入口已移除。
- `017_scheduled_task_contract_upgrade.sql`：在不可变 `014` 之后精确升级两条打卡和可选财务任务，
  并负责恢复旧 c7 服务每次启动都会执行的 `finance_startup_catchup` 行为；该启动任务的前向修复
  只归属 `017`，不得回写 `014`。任务缺失时由 `017` 创建启用行并写入精确删除 marker；首次失败
  发布遗留的禁用模板只有在 `015` 文件名/校验和、创建时间窗、完整任务契约以及无审批状态均
  精确匹配时才会被接管，管理员已有行一律阻断而不覆盖。
  清除三条到车列表中经指纹绑定的 `014` 遗留字段，并只对“`014` 备份证明原先启用、当前仍保持
  迁移停用状态且配置版本未变化”的韵达寄件任务恢复启用。迁移只接受已审核的生产过渡形状或当前
  规范形状，完整备份原行后统一到代码审阅的工具、cron 与参数契约，并递增配置版本；任何额外字段、
  类型变化、管理员后续配置版本或备份不匹配都会在更新前阻断。旧发布器曾区分
  `pending_clean`、`pending_dirty` 和 `applied`，并在 bootstrap 清理后处理失败恢复。
  这两个状态查询及恢复入口已移除。当时的恢复过程在同一事务内锁定
  `017` marker、任务和备份，确认启动任务的当前策略、策略事件、完成 marker 及相关
  Domain Event/Outbox 均已清理，才删除 marker-owned 行并恢复完整备份。任何漂移或残留都会回滚，
  保留 `017` 历史、marker 与备份供人工恢复；成功后才清理恢复材料并允许再次应用。
- `018_automation_project_authorization.sql`：为 71 条已审阅历史任务写入精确
  `automation_id`，并建立插件项目、配置、代际、设备和作业持久化结构。资源迁移只接受模板实际引用的
  26 个身份：18 个代码审阅资源可按 `phase7_resource_import.BUILTIN_RESOURCES` 物化，8 个外部目标必须
  预先存在且形状完整；延期的两个 R7 路由不进入映射。已有 Feishu/Webhook 路由不覆盖，但规范化入口
  必须与代码默认精确相等；delivery status 多维表必须同时包含 `base_token/table_id/view_id/view_name`。
  资源备份按身份而非计数验证，兼容旧 14、旧含 pending 的 15、新 26 和新含 pending 的 27 四种精确
  布局；旧 14/15 已哈希而新增 12 行未哈希是唯一允许的升级中间态，完成后必须全部收敛为已哈希。
  恢复只撤销迁移创建行并原样恢复既有行，身份、形状、来源或哈希漂移均 fail closed。迁移同时创建
  `automation_project_bootstrap_items_018/marker_018`；item 的 `source_snapshot_json` 绑定初始 committed
  generation、配置事件元数据哈希、57 条 typed schedule 与对应旧 grant/退休事件。旧失败尝试留下的空表
  可幂等补列；已有 item/marker 却缺证据列时不可重构授权来源，必须在任何后续写前阻断。这些 018 引导、
  备份与映射表已由迁移 064 删除。
- `019_automation_generation_lease_run_binding.sql`：保留 generation lease 与 Run 的精确绑定，
  防止热切换后旧 Run 落到错误代际。
- `020_automation_full_auto_feishu_approvals.sql`：将迁移时尚未由管理员明确选择的现有项目统一为
  持久 `PROJECT_FULL_AUTO`，并建立飞书管理员绑定与串行审批投递结构。
- `021_recover_full_auto_waiting_approvals.sql`：只恢复当前策略已经是完全自动的 typed
  `WAITING_APPROVAL` Run，不覆盖管理员后来显式选择的逐次审批。
- `022_restore_durable_full_auto_after_credentials.sql`：只在最新不可变策略事件严格闭合为旧凭据安全
  降权，或存在唯一且七键元数据哈希闭合的旧插件 `PLUGIN_UPGRADE_STAGED` 降权时，恢复完全自动并唤醒
  typed Run；所有身份、UUID、SHA 与固定文本均大小写敏感，任何较新的管理员事件或字段漂移都不匹配。
  当前凭据/插件变更不再改写项目意图。
- `023_feishu_approval_queue_single_active.sql`：对历史重复 `ACTIVE` 队列先严格证明原
  `agent.approval.requested` Outbox，再在显式事务中将受影响投递全部退回 `QUEUED`、清除歧义通知并重置
  Outbox/消费记录；Agent 重启后只会激活并重新推送一条明确的当前审批。缺失或多份恢复证据由临时表
  `CHECK` 约束 fail closed。随后 generated column 与唯一索引保证每个飞书管理员绑定最多一条活动审批；
  DDL 通过 `information_schema` 条件语句支持部分应用后的安全重试。
- `024_restore_original_plugin_full_auto.sql`：只修复原始插件升级 writer 留下的严格六键
  `PLUGIN_UPGRADE_STAGED` 元数据（不接受 `022` 的七键形状、额外键、坏哈希或伪事件）。当前策略仍为
  `REQUIRE_EACH_RUN`、原降权事件仍为该项目最新策略事件且所有 actor/请求/代际字段闭合时，才以独立
  `MIGRATION_024_PLUGIN_FULL_AUTO` 事件 CAS 恢复完全自动，并失效对应 typed `WAITING_APPROVAL` 审批以唤醒
  Run；任何后续管理员选择优先。
- `025_automation_write_attempt_receipts.sql`：建立不含业务 payload 的自动化写尝试回执，绑定项目、
  generation、lease、Run/Step、精确 Broker operation/action 与参数/目标摘要；只有
  `STARTED/WRITE_VERIFIED/WRITE_OUTCOME_UNKNOWN/NOT_APPLIED` 四种结果，供未知写恢复使用。
- `026_scan_code_daily_identity.sql`：把扫描记录主键升级为 `(snapshot_date, raw_code)`，先从
  `last_seen_at` 回填业务日，再保留按 `raw_code` 查询索引，避免跨日扫描互相覆盖。
- `027_business_module_lifecycle.sql`：建立固定 14 模块的生命周期与 Lite 审计；两个表可从 MySQL
  部分 DDL 提交状态前向重跑，runner 在 seed 前用 `business_module_migration_contract.py` 精确验证结构，
  seed 只补缺行、不覆盖已有状态。该状态现仅供历史目录和审计只读兼容，不再控制固定模块运行可用性。
- `028_repeatable_automation_runs.sql`：保留历史未知写 lease/receipt/Evidence，同时把仍指向当前稳定
  committed generation 且无活动写 lease 的项目恢复为可接收新 Command；它不会重放历史 Run 或 lease。
- `029_daily_sign_problem_event_binary_identity.sql`：将问题件外部 ID 改为二进制排序规则，使来源中仅
  大小写不同的两个真实 ID 在 MySQL 唯一键中保持独立，避免后写事件覆盖前一条。
- `030_feishu_notification_lease.sql`：为飞书审批外部发送增加短事务通知租约、队列唯一占用键和恢复索引；
  所有 DDL 都按 `information_schema` 守卫，以支持 DDL 已提交但迁移历史尚未登记时的安全重试。
- `031_control_plane_retention.sql`：为控制平面 30 天滚动清理增加事件、Outbox 与审批查询索引。
- `032_mysql_binlog_retention.sql`：校验服务端二进制日志保留期严格为 30 天，应用迁移账号不授予
  `SYSTEM_VARIABLES_ADMIN`。生产 RDS 由实例参数设定该值（2026-10-07 核实为 2592000 秒）；
  `deploy/mysql/zz-boyi-binlog-retention.cnf` 只用于自建 MySQL（原 ECS 本机库已于 2026-09-28 退役）。
  超期文件只能由 MySQL 自动过期或正式 `PURGE BINARY LOGS` 清理，禁止直接删除 binlog 文件。
- `033_plugin_service_v2_foundation.sql`：在不改写历史 v1 包的前提下增加 `ACTION_V1/SERVICE_V2`
  运行模型、Service/Contribution 代际类型、v1→v2 migration pair 与业务运行键、托管插件文档及
  digest-only 普通索引/unique 约束表。插件只能通过仓储事务执行 CAS、完整等值索引查询和唯一约束；
  不获得 SQL/DDL 权限。migration pair 从 `PREPARING` 持久互斥态开始，先禁用目标物理任务再复制配置；
  卸载把文档转为 `RETAINED`，独立永久清除同时删除文档索引并保留清除审计。
- `034_runtime_generation_activation_journal.sql`：为 generation 数据库 CAS 到进程 Provider/Console/Scheduler
  投影之间增加 durable activation journal。正向 CAS 同事务保存 transition token、旧项目/项目策略版本、
  旧 `scheduled_tasks` 与完整逐任务审批策略前镜像；strict 投影成功后按 token ACK `ACTIVE`。刷新或 ACK
  失败只在目标新代从未产生任何 lease 且项目、策略、任务 hash 均未漂移时执行 reverse CAS；否则按 token
  标记 `BLOCKED`，由运行时关闭调度门和全部进程路由。回滚后的 target 保持 `PREPARED/ROLLED_BACK`，
  可用新 token 精确重试；跨版本回滚恢复旧插件版本但保留升级意图状态。
- `035_finalize_expired_invalid_generation_leases.sql`：仅收敛已过期、关联 Run 已以
  `FAILED_TERMINAL/GENERATION_LEASE_INVALID` 终止且完全不存在 write-attempt receipt 的
  `RUNNING/VERIFYING` generation lease。该闭合证据证明未跨过外部写边界，迁移只将租约
  幂等标记为 `FAILED_BEFORE_WRITE`；存在任何写回执、非终态 Run 或未过期租约均保持不变。
- `036_self_pickup_formula_source_locator.sql`：保持自提问题件项目逻辑绑定
  `UeBd3I` 不变，仅在完整校验工作簿、工作表、范围、配置版本与哈希后，为受管资源补入其
  `FILTER` 公式明确指向的 `8fc516!A1:S197` 源区域；已有定位缺失时补齐，存在冲突定位时阻断。

## 现行发布检查

截至 2026-12-31，`agent/migrations/` 顶层的 MySQL 迁移从 `001` 连续到 `150`。以 [迁移器](../scripts/run_migrations.py) 的 `discover_migrations()` 返回清单核对仓库版本，`sqlite/` 子目录单独编号。线上已应用版本以目标库 `schema_migrations` 为准。已执行文件的名称与 SHA-256 必须保持不变，不得重写原迁移。按[发布手册](../deploy/publish_to_ecs.md)核对备份、待执行迁移和本次发布的回退条件。

- `--check` 只读核对历史、149 和 150 已登记的扩展对象及待执行数量。缺失前序、未知版本和摘要漂移均阻断。退出成功仍可能有待执行项。双槽要求目标与交接后的回退组合都精确返回 `migration_check=ok pending=0`。普通版本不接受额外历史，过渡版只能只读识别单独审核的相邻一步。详见[迁移与回滚验收](../deploy/slots/MIGRATION_ROLLBACK.md)。
- `--check-scheduled-write-window` 检查定时写入窗口。`--check-running-protected-writes` 检查在途写入，存在 `STARTING`、`RUNNING` 或 `CANCELLING` 的插件 Invocation 时阻止停服交接。
- 常规版本不带参数的迁移执行会按序应用未登记文件。149、150 先检查新增对象尚不存在，完成后复核再登记。发现部分 DDL 必须停下核查。`027` 先校验历史生命周期结构，`055` 起由分库迁移逻辑处理实体库和视图。`064`、`066`、`067`、`102` 对相应退役数据先导出再移除。
- 早期 `018` 上线时曾核对 71 条历史任务身份。旧控制平面清单与一次性 bootstrap 的专用检查已退役，当前发布不再使用旧参数或历史任务数量。

运行时要求 MySQL 8.0.16 或更高版本。部署预检必须验证服务端版本与 `shared/orchestration_schema.py`
列出的必需表列（2026-11 起不再要求旧 Command/Run/Step、审批、Outbox 与定时逐次审批表）；不满足时停止发布。运行连接必须
`autocommit=False`，仓储显式提交或回滚。

`tests/test_migration_runner.py` 校验 MySQL 版本、只读检查和写入窗口等行为。`tests/test_migration_064_mysql.py`、`tests/test_migration_066_mysql.py`、`tests/test_migration_101_mysql.py` 和 `tests/test_migration_102_mysql.py` 分别覆盖相应迁移的数据保留、退役或重复执行。数据库测试只在隔离测试环境运行，执行范围以 `.github/workflows/ci.yml` 和当次测试结果为准。

`051_separate_boyi_waybills.sql` 建立服务器 MySQL 的博益独立运单表，事务内迁移全部 `source=manual` 行，保留 ID、单号、金额、状态、日期及其他字段，再移除通用表中的相同行；失败时整体回滚数据搬迁。该阶段通用表保存 OCR 与承运商同步数据，新单号由 `boyi_manual_waybill` 序列在保存事务内递增。

`055_domain_database_split.sql` 由专用部署执行器配合应用：实体拆为运行 `agent_db`、运单回单 `waybill_db` 和财务 `finance_db`，运单及回单分别按韵达、融辉、博益分表；OCR 进入博益表并保留来源。统一查询保留不存数据的显式视图，写入按平台路由；运单按来源加 ID 定位，回单保持全局 ID 以保留附件关联。备份、逐行/金额核对、权限及激活前回退详见[分库说明](../../docs/database_domains.md)。
