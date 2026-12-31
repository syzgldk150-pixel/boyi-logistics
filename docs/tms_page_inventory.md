---
module: 三平台页面与操作清点
type: 业务接口索引
status: active
updated: 2026-12-31
---

# 韵达、百世、融辉页面与操作清单

本表整理了 104 条业务映射（融辉 53 条、韵达 37 条、百世 14 条）。原页处理模块另有 37 项处理动作和 28 项辅助查询。文末保留 71 个融辉历史菜单入口。同一功能可以同时出现于这三组，不能相加为页面数。目前没有覆盖三个平台全账号及不同业务状态的完整菜单和按钮证据，覆盖率待计算。

**权限边界**　资金变动、调价、承诺赔付、收费确认及最终开单均由人工操作。报价只读。改动可能触发重算运费、收到加收提示或收款金额不明时，暂停该票。能力清点结果不能用于授予 MCP 权限，菜单可见或有代码不代表允许执行或已经验收。

## 2026-12-31 统一只读查询

[统一物流入口](boyi_mcp.md)按账号读取当前菜单，只开放已逐项核对的列表、页签和筛选条件。下方早期表格记录当时的按钮证据和未完成项。是否可用以账号本次清单和实际调用结果为准。页面标题带“编辑”“审核”“发布”“打印”的报表也只查现有记录，禁止提交、登记已读、打印、领号或触发其他状态变化。

| 平台 | 原站识别和约束 | 表单维护位置 |
|---|---|---|
| 融辉 | 校验当前网点、完整菜单、查询标识及可见表格。子母单要求完整单号。扫描记录按本站类型和日期核对，分拣和分拨统计锁定本账号网点，分拨货量按全天或分时独立查询，派件清单逐行保留。回单按本站寄出或派送合并，打印日志按创建站点核对，异常报备按报备本站核对。云呼通话记录不作本站统计，跨网点目录不相加 | [列表定义](../agent/agent/tms_runtime/ronghui_report_catalog.py)和[网点校验](../agent/agent/tms_runtime/reports_ronghui.py) |
| 韵达 | 校验当前机构、站点、菜单、已知子系统和页签。留言只查列表，差错和仲裁按菜单路径区分。到付代收按本站编码和名称核对，批量试算只查本站指定导入日的历史记录。[网点与分部定价](../agent/agent/tms_runtime/yunda_site_quotes.py)只读本站已有报价列表。[GIS 网点查询](../agent/agent/tms_runtime/yunda_gis.py)只核本站名称和编码。财务表格只取核对过的可见列，单向收支不补零 | [业务列表](../agent/agent/tms_runtime/yunda_report_catalog.py)、[财务页签](../agent/agent/tms_runtime/yunda_template_catalog.py)、[模板查询](../agent/agent/tms_runtime/reports_yunda_finance.py)、[消息计数和代收列表](../agent/agent/tms_runtime/yunda_service_reports.py)和[流程本人计数](../agent/agent/tms_runtime/yunda_workflow.py)、[本站签收扫描](../agent/agent/tms_runtime/yunda_signed_scans.py) |
| 百世 | 通过已登录 V5 上下文校验站点、公司和启用的可见菜单。指定登录站点的报表不得使用全网空筛选。嵌入报表只读原站指定表格。[派件地图历史](../agent/agent/tms_runtime/best_map_history.py)只查本站修改记录，不加载外部地图。路由按唯一目的省市区和查询日期对应的星期查计划。延期派送只核对指定运单的本站登记记录，不新增、不查留仓。本公司问题件处理分接收方和登记方，先核对本站和登记日期再筛单号 | [列表定义](../agent/agent/tms_runtime/best_report_catalog.py)、[分页校验](../agent/agent/tms_runtime/reports_best.py)、[内嵌查询](../agent/agent/tms_runtime/best_embedded.py)、[网点列表](../agent/agent/tms_runtime/best_list_pages.py)、[本站资料和计数](../agent/agent/tms_runtime/best_site_views.py)、[当日实时到货](../agent/agent/tms_runtime/best_arrivals.py)、[质量控制台](../agent/agent/tms_runtime/best_analysis.py)和[预付款](../agent/agent/tms_runtime/best_prepay_bills.py) |

核对范围时区分菜单、可执行查询、原站成功空结果、非空明细、详情下钻、全量分页和导出。带写入副作用的页面和原站未授权页须分别列出，不能借其他账号代查。[逐账号验收记录](../agent/scripts/boyi_mcp_read_acceptance.py)只保留在本机，提交代码不等于生产启用。

## 优先运输流程

本机可用 `list_platform_capabilities` 分阶段分页查看实采入口，以 `inspect_platform_action` 核实控件及接口限制。下表列出[运输工作台](transport_automation.md)的能力边界。后台和独立插件的操作另列在各平台的业务映射中。接入要求见[博益 MCP](boyi_mcp.md)和[客户端工具授权表](mcp-client-tools.md)。

| 环节 | 融辉 | 韵达 | 百世 | 必须核实 |
|---|---|---|---|---|
| 网点与报价 | 按名称或编号查站、按地址试算 | 按名称或编号查站、按地址试算 | 参与三平台地址试算，不能单独按关键词查站 | 核实网点、配送方式、计重和本票提示。历史试算不能作为本次开单价 |
| 开单 | 已有网点录入页可预填，打开可能自动领号 | 独立录入页可预填 | V5 录入子页可预填 | 逐站核实草稿与正式保存是否分离。禁止用领号或试开单探测。人工决定系统价格并正式开单 |
| 人工开单后核对 | 事先登记后关联同日新单 | 事先登记后关联同日新单 | 由本人提供正式主单号 | 收件人、电话、地址、货名、件数、重量、体积逐项核对，歧义转人工 |
| 寄件清单 | 近七日任选单日 | 近七日任选单日 | 按授权站点及开单日查询，子单归集到主单 | `review_shipping_day` 按同一快照翻页，未核实完整范围时不能报告无数据 |
| 修改 | 基础资料修改页可查单 | 寄件运单管理可查单 | 只填单号，不自动查询 | 可预览或比对收件人姓名或手机的一项更正，不保存，不触发重算 |
| 打印 | 客户联首打、司机申请的签收联首打及次数回读，限授权门店 | 只核对面单能否生成 | 仅定位运单补打记录 | 核实首打、补打、打印设备回执及平台记录。出纸结果不明时不重打 |
| 扫描 | 预览并提交当日发件扫描，核对货物是否到齐、是否放货 | 查轨迹 | 查轨迹和本页扫描明细 | 发件仅限授权实例，状态不明只查原回执。未开放到货或派送登记 |
| 客服与接单 | 查待办、首次响应普通催派、接符合条件的订单 | 查待办、接无加收提示的调拨件 | 分接收方和登记方定位问题件 | 写入前复核当日原单与账号，涉及收费确认、赔付或判责交人工 |
| 签收 | 大祥 S 站已发布应签任务，凭司机原件核实正常签收 | 查轨迹与签收图数量 | 对照轨迹、签收状态和件数 | 核实实际交付、原图、主子单和回单号。无证据不签收 |
| 回单 | 寄派查询、正常签收随附派方回单、已核司机原图私有归档 | 寄方查询和图片数量比对、派方原页定位 | 仅核对可见状态和张数 | 分别核实登记、上传、审核、平台回读与本地审计，遇资金动作交人工 |

### 跨页核对与独立来源

- [原页核对](../agent/scripts/boyi_mcp_page_checks.py)仅使用本人选定的已登录页签。`review_waybill_contact` 比对更正前后的收件资料。百世 `review_best_delivery` 可按主单联查指定的扫描、签收和回单页，件数不齐或与轨迹冲突时转人工。
- [按日巡检](../agent/scripts/boyi_mcp_day_sources.py)分开查寄件、登记订单、应签和客服等来源。[财务寄件清单](../agent/agent/shipping_register.py)支持三家，按所选平台、授权账号和开单日核对完整列表，不返回平台价格。客户运费由经办人核实。
- [跨平台核验](../agent/agent/boyi_mcp/workflow.py)和[批量工具](../agent/agent/boyi_mcp/batch.py)复用单票能力。每票分别检查授权和结果，前一票已执行时不得重放整批。
- [共享补图](../agent/agent/tms_runtime/receipt_share_photos.py)按已匹配的融辉或韵达运单读取缺失的签收图和回单图。客户共享刷新与司机原件私有归档分开，详见[客户共享链接](receipt_share.md)。
- 融辉、韵达的[售后查询](../agent/agent/boyi_mcp/after_sales.py)按方向核对问题件及附件或回复数量，按日期查未结投诉、申诉或仲裁。[工作台](../agent/agent/boyi_mcp/service_desk.py)按分类复核最近三天的待办与风险，当日响应和接单须单独授权。
- [自动化插件](../agent/service_v2_plugins/README.md)按实例分别授权。融辉体系的 [R13 应签来源](../agent/agent/tms_runtime/scripts/get_qianshou.py)与 [R7 车线到达待卸打卡](../agent/docs/r7_vehicle_checkin.md)使用各自的账号，不能用网点 TMS 菜单证明这些权限。

## 2026-12-29 原站只读核对

首批按登录账号分别记录 594 个菜单入口。95 个入口取得 368 个可见控件标签，其中 34 个在采集时禁用。同一入口内按标签去重，跨入口分别计数。融辉后续逐账号的页面复查另见下方“融辉账号的菜单与按钮差异”。未点选业务记录，未测试提交、领号、出纸或回写。依赖选行、弹窗或特定业务状态的操作仍待核。

| 平台 | 各账号入口数 | 平台内不同路径 | 有标签入口 | 可见标签 | 采集时禁用 |
|---|---|---:|---:|---:|---:|
| 融辉 | 59、108、107、63 | 127 | 38 | 130 | 0 |
| 韵达 | 135 | 134 | 35 | 165 | 10 |
| 百世 | 122 | 122 | 22 | 73 | 24 |

按完整菜单路径与现行代码、人工核对的别名及历史索引比较。同名多入口单列。补齐已确认的关联后，仍有 334 个入口没有独立代码映射，分类见下表。同一菜单可出现在多个账号下，部分能力也可能通过独立接口或页内按钮实现。

| 平台 | 代码同路径 | 候选关联 | 仅历史同路径 | 同名待核 | 未映射 |
|---|---:|---:|---:|---:|---:|
| 融辉 | 72 | 20 | 142 | 0 | 103 |
| 韵达 | 3 | 12 | 0 | 2 | 118 |
| 百世 | 0 | 9 | 0 | 0 | 113 |

### 菜单入口实现复核

上轮未映射的入口共 337 个，对应 286 条不同的平台菜单路径。同一菜单在不同账号下分别计数。复核范围包括原站适配器、插件、工作台、浏览器脚本和相关测试。通用菜单展示、控件比对、代理转发及测试样例不能证明业务功能已接入。

| 平台 | 入口数 | 不同路径 | 已实现但遗漏 | 尚未实现 | 待核实 |
|---|---:|---:|---:|---:|---:|
| 融辉 | 103 | 52 | 0 | 103 | 0 |
| 韵达 | 121 | 121 | 3 | 118 | 0 |
| 百世 | 113 | 113 | 0 | 113 | 0 |
| 合计 | 337 | 286 | 3 | 334 | 0 |

- **已实现但遗漏** 指有现行代码直接使用该入口，原清单未单列。只有列明的步骤已接入。
- **尚未实现** 指当前仓库中未找到对应入口的独立实现。范围限本项目，原站本身可能已提供该功能。
- **待核实** 指有相近代码、共享接口或停用路径，仍需核实页面、字段或业务范围。

韵达“消息管理 / 待办事项”原先只归在账号登录下。[初始化流程](../agent/agent/tms_runtime/session_provider_base.py)进入该页并等待已读状态筛选控件加载。[业务监控](../agent/agent/tms_runtime/monitoring_yunda.py)仍分别读取问题件、仲裁、调拨件和工单，没有通过此入口读取或处理待办。

#### 原站与代码逐项对照

上轮待核实的 22 个入口对应 15 条路径。本次确认已实现但遗漏 2 个，尚未实现 20 个，仍待核实 0 个。以下结论已计入上表。

上轮核对融辉各账号的菜单和页面模板，并在一个网点账号查看实际控件。韵达和百世核对已登录页面。融辉后续按账号复查初始界面，首批控件计数和下表的代码结论保持独立。未选择业务记录、提交、确认、导出或打印。

| 平台 | 菜单 | 入口数 | 原站所见 | 实现结论 | 代码范围与依据 |
|---|---|---:|---|---|---|
| 融辉 | 客户资料 | 2 | 按客户编码、名称、所属网点和业务员筛选。页面按网点类型选择 FIND_TAB_CUSTOMER 或 FIND_TAB_CUSTOMER_ALL。 | 尚未实现 | 录单代理只把 FIND_TAB_CUSTOMER 列为可缓存查询，未接入客户资料页的筛选、分页及维护。 [ronghui_waybill_proxy.py](../agent/agent/tms_runtime/scripts/ronghui_waybill_proxy.py) |
| 融辉 | 网点管理 | 4 | 网点树用 FIND_TAB_SITE_TREE_OPEN，列表用 FIND_MAG_SITE_PAGE，可按上级网点、财务中心筛选。 | 尚未实现 | 录单按网点编号查详情（FIND_SITE_INFO_BY_SITE_CODE），未接入管理页的网点树或列表。 [manual_entry_contracts.py](../shared/manual_entry_contracts.py) |
| 融辉 | 工单查询 | 4 | 登记方和接收方分表查询，分别使用 FIND_TAB_WORK_ORDER_REGISTER 和 FIND_TAB_WORK_ORDER。 | 尚未实现 | 监控走独立的工单接收方菜单，只查责任方待响应、待处理工单及记录。未接入此双页签查询或登记方列表。 [monitoring_ronghui.py](../agent/agent/tms_runtime/monitoring_ronghui.py) |
| 韵达 | 网点查询 | 1 | 可按编码或名称查网点，另有特殊范围和乡镇派送信息，分别关联 getSpecialRange、coverTownships 等查询。 | 尚未实现 | 调拨件使用 getWebsite 查候选网点，未接入网点查询页的详情、特殊范围或乡镇派送信息。 [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 韵达 | 仲裁留言查询 | 1 | 指定留言使用问题件系统的 arbitration/list，按运单号、发布网点、状态等筛选，显示问题正文与回复数。 | 尚未实现 | 仲裁系统按仲裁标识 declId 调用 getMessage。未接入指定留言列表，未打开记录或触发已读更新。 [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 韵达 | 单号交易明细及汇总 | 1 | 对账报表模板 langbenli_mx_all 有单号交易汇总、按日交易汇总和单号交易明细，可按费用归属筛选。 | 尚未实现 | 预付款查询使用 ac_trade_sum_query 及其日汇总、明细模板，未接入这套按费用归属核对的报表。 [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 韵达 | 一级交易明细(运单号) | 1 | 钱包模板 trade_bill_es 提供运单号、查询类别、时间类型和交易类型等条件。 | 已实现但遗漏 | 2026-12-29 新湘结账单导入和重新拉取接入按单号查询，逐票金额取 setlm_exp。独立交易明细仍使用 ac_trade_detail_es。 [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 韵达 | 账户余额 | 1 | 钱包余额使用 account_bal_rebuild，有网点状态、发件状态、账户状态、账号和网点类型等条件。 | 尚未实现 | 现有分部余额查询使用 account_amount_fb，限定二级网点，不能代替当前钱包余额。 [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 韵达 | 批量开单查询 | 1 | uploadEntry 列表可按开单及打印状态筛选。另见下载模板、导入、打印子单和打印电子面单，打印按钮标明来源为 upload_entry。 | 尚未实现 | 已知子单适配器按录单表单中的运单号构造打印地址，未接入批量列表、勾选或批量打印。 [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 韵达 | 派件运单管理 | 1 | delivery 列表显示运单号、回单号和签收日期，可按派件员、签收状态及是否回单筛选。 | 尚未实现 | 回单同步虽保留 delivery 地址，执行时排除韵达派方。已接入的派件回单定位使用另一个 receipt 页面。 [receipts_sync.py](../agent/agent/tms_runtime/scripts/receipts_sync.py) |
| 韵达 | 首页 | 1 | 点击首页进入 systemlink/systemhome，页面有“快运工单系统”应用入口。 | 已实现但遗漏 | 会话初始化从首页打开快运工单系统并核验身份。未采集首页报表，也不确认通知或对账。 [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 百世 | 综合查询 | 1 | 日常跟踪的 traceOrder/queryAll 区分始发和派送运单，显示打印寄件清单、显示寄件联、批量预览主单。 | 尚未实现 | 寄件清单读取开单列表 showOrderList 的子单分页并归集主单，未接入综合查询或其打印、预览。 [best_send_waybills.py](../agent/agent/tms_runtime/scripts/best_send_waybills.py) |
| 百世 | 派件任务单 | 1 | dispatchCarQuery 按生成日期查任务单，列有任务单号、车辆、驾驶员、票数和打印，另有按运单号补打。 | 尚未实现 | 已有补打定位只绑定运单补打页 printSupplement，未接入派件任务单查询或补打。 [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 百世 | 派件列表 | 1 | dispatchList 列出派送状态和派件员，支持筛选到付及代收货款运单，显示批量指派和批量打印。 | 尚未实现 | 现有补打和签收查询只在各自页面定位运单，未接入派件列表、批量指派或批量打印。 [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 百世 | 网络表查询 | 1 | netListQuery 按网点名称或行政区划查询，页面分列网点派送范围和网点特殊区域。 | 尚未实现 | 轨迹查询按单上的网点标识调用 getSiteWithParentInfo 补电话，未接入按区域查网点或派送范围。 [best_waybill_tracking.py](../agent/agent/tms_runtime/scripts/best_waybill_tracking.py) |

其余入口按平台和判断依据分组。对照代码列用于说明已覆盖的范围。逐账号明细只在本机报告中展示。

#### 融辉入口复核

| 业务范围 | 入口数 | 不同路径 | 分类 | 判断依据或待核事项 | 对照代码 |
|---|---:|---:|---|---|---|
| 中心回单查询 | 1 | 1 | 尚未实现 | 寄方跟踪和派方处理已有读取，未接入中心回单的汇总和明细查询。 | [receipts_sync.py](../agent/agent/tms_runtime/scripts/receipts_sync.py) |
| 代收额度 | 2 | 1 | 尚未实现 | 结算明细和预付款余额查询不包含客户额度配置。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 全国区域与派送区域 | 7 | 2 | 尚未实现 | 报价按单个地址查目的网点和派送范围，未接入全国区域表和派送区域列表。 | [ronghui.py](../agent/service_v2_plugins/quote_prices_v2/payload/ronghui.py) |
| 分拨库位 | 1 | 1 | 尚未实现 | 发件扫描会校验货物，未找到分拨库位的维护入口。 | [scan_next.py](../agent/agent/tms_runtime/scripts/scan_next.py) |
| 员工与权限 | 7 | 2 | 尚未实现 | 录单页可查员工候选，未接入员工资料管理或用户授权。 | [ronghui_waybill_proxy.py](../agent/agent/tms_runtime/scripts/ronghui_waybill_proxy.py) |
| 寄件和收件客户 | 4 | 2 | 尚未实现 | 录单候选使用带 BILL 后缀的查询，未找到原站寄件、收件客户列表的独立查询和维护。 | [ronghui_waybill_proxy.py](../agent/agent/tms_runtime/scripts/ronghui_waybill_proxy.py) |
| 云呼通话记录 | 2 | 1 | 尚未实现 | 客服监控读取工单和通知，未找到云呼通话记录查询。 | [monitoring_ronghui.py](../agent/agent/tms_runtime/monitoring_ronghui.py) |
| 客服数据修改记录 | 1 | 1 | 尚未实现 | 已有工单处理记录，未找到客服数据修改历史查询。 | [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 无头件认领确认 | 1 | 1 | 尚未实现 | 问题件查询和回复未覆盖无头件认领确认。 | [customer_service_problem.py](../agent/agent/tms_runtime/scripts/customer_service_problem.py) |
| 一级网点对账编辑 | 3 | 1 | 尚未实现 | 当前只读结算数据，未实现一级网点对账编辑或提交。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 平台电子面单 | 8 | 4 | 尚未实现 | 现有打印和计数回读未覆盖客户审核、库存、平台取号详情或充值。 | [platform_waybill_print.py](../agent/agent/tms_runtime/platform_waybill_print.py) |
| 交接班次 | 3 | 1 | 尚未实现 | 打卡读取交接任务。班次页使用 FIND_TAB_SHIFT_HANDOVER，未接入班次管理。 | [clock_in_dual.py](../agent/agent/tms_runtime/scripts/clock_in_dual.py) |
| 分拣清单 | 1 | 1 | 尚未实现 | 到件扫描记录和分拣清单使用不同查询，未找到分拣清单采集。 | [get_scan.py](../agent/agent/tms_runtime/scripts/get_scan.py) |
| 装卸车任务 | 2 | 2 | 尚未实现 | 交接任务与装卸车任务的查询不同，未接入装卸车任务列表。 | [clock_in_dual.py](../agent/agent/tms_runtime/scripts/clock_in_dual.py) |
| 卸车与发车清单 | 2 | 2 | 尚未实现 | 现有收件清单未覆盖装卸车清单的查询、增减货物和打印。 | [get_wangdiansendlist.py](../agent/agent/tms_runtime/scripts/get_wangdiansendlist.py) |
| 留仓扫描 | 1 | 1 | 尚未实现 | 轨迹可以出现留仓事件，扫描提交仅接入发件，未实现留仓上传或删除。 | [scan_next.py](../agent/agent/tms_runtime/scripts/scan_next.py) |
| 货物库存 | 1 | 1 | 尚未实现 | 单票轨迹不提供库存台账、盘点或销库。 | [ronghui_tms_tracking.py](../agent/agent/tms_runtime/scripts/ronghui_tms_tracking.py) |
| 网点干线费 | 2 | 1 | 尚未实现 | 报价读取原站试算结果，未接入网点费率维护。 | [ronghui.py](../agent/service_v2_plugins/quote_prices_v2/payload/ronghui.py) |
| 分拨货量 | 2 | 2 | 尚未实现 | 寄件列表可按日计算吨位，未接入原站分拨货量统计和分布表。 | [shipment_source.py](../agent/plugin_core_adapters/shipment_source.py) |
| 网点到件率 | 3 | 1 | 尚未实现 | 现有到货采集未调用网点到件率报表的汇总和明细查询。 | [arrival.py](../agent/plugin_core_adapters/arrival.py) |
| 网点签收率 | 3 | 1 | 尚未实现 | 现有签收查询按汇总行读取签收明细，未接入按到件或派件口径统计的网点签收率报表。 | [get_sign_records.py](../agent/agent/tms_runtime/scripts/get_sign_records.py) |
| 超时罚款 | 6 | 2 | 尚未实现 | 结算明细未覆盖到件和签收超时罚款专项查询。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 开网须知 | 1 | 1 | 尚未实现 | 登录及会话初始化未实现须知内容读取或确认。 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 物料和面单发放 | 10 | 5 | 尚未实现 | 打印已有主单未覆盖物料申请、发放、电子物料查询或面单配发。 | [platform_waybill_print.py](../agent/agent/tms_runtime/platform_waybill_print.py) |
| 网点异常报备 | 9 | 3 | 尚未实现 | 投诉和问题件处理未覆盖网点异常报备、登记记录和审核记录。 | [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 中心主面单及电子标签 | 2 | 2 | 尚未实现 | 打印适配器限定网点主面单菜单。中心主面单和中心电子标签没有对应入口。 | [platform_waybill_print.py](../agent/agent/tms_runtime/platform_waybill_print.py) |
| 中心运单查询 | 1 | 1 | 尚未实现 | 寄件查询使用 FIND_BILL_SEND，未找到中心运单列表使用的 FIND_BILL_CENTER 查询。 | [Send_order.py](../agent/agent/tms_runtime/scripts/Send_order.py) |
| 修改申请与变更历史 | 4 | 2 | 尚未实现 | 更正预览只对照当前原值，未查询网点修改申请或平台修改历史。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 车辆信息 | 1 | 1 | 尚未实现 | 交接任务按车次打卡，未提供车辆档案查询、导入或维护。 | [clock_in_dual.py](../agent/agent/tms_runtime/scripts/clock_in_dual.py) |
| 中心问题件 | 1 | 1 | 尚未实现 | 已有登记方和接收方查询，未接入中心列表及确认转发。 | [customer_service_problem.py](../agent/agent/tms_runtime/scripts/customer_service_problem.py) |
| 到付款查询结果 | 1 | 1 | 尚未实现 | 可读取单票到付款或结算项目，未接入到付款专项查询。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |

#### 韵达入口复核

| 业务范围 | 入口数 | 不同路径 | 分类 | 判断依据或待核事项 | 对照代码 |
|---|---:|---:|---|---|---|
| 待办事项页初始化 | 1 | 1 | 已实现但遗漏 | 登录后进入待办事项并检查已读状态筛选框。未读取待办列表，业务监控另查问题件、仲裁、调拨件和工单。 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 个人中心与我的应用 | 2 | 2 | 尚未实现 | 登录流程通过指定入口打开快运工单系统，未实现个人资料或应用列表管理。 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 商家客户与单号 | 3 | 3 | 尚未实现 | 网点寄件采集未接入商家大客户列表、客户单号发放或客户运单列表。 | [yunda_send_waybills.py](../agent/agent/tms_runtime/scripts/yunda_send_waybills.py) |
| 商家业务与余量报表 | 4 | 4 | 尚未实现 | 现行报表适配器只读网点派件量预测主单表，未接入商家业务量、余量和时效报表。 | [yunda_dispatch_forecast.py](../agent/agent/tms_runtime/scripts/yunda_dispatch_forecast.py) |
| 第三方电子面单 | 4 | 4 | 尚未实现 | 现有网点运单录入不包含第三方商家审核、余量和订单管理。 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 网点付款二维码 | 1 | 1 | 尚未实现 | 预付款接口仅查账，未实现商家收款码生成或维护。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 地图与业务员分区 | 2 | 2 | 尚未实现 | 单票地址解析和网点匹配未接入地图检索或业务员区域绘制。 | [yunda.py](../agent/service_v2_plugins/quote_prices_v2/payload/yunda.py) |
| 入仓资料 | 1 | 1 | 尚未实现 | 未发现独立仓库资料查询，不能由录入页支持入仓相关字段推断。 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 到付代收配置 | 1 | 1 | 尚未实现 | 可查单票到付与代收信息，未实现基础数据中的代收配置。 | [yunda_waybill_tracking.py](../agent/agent/tms_runtime/scripts/yunda_waybill_tracking.py) |
| 员工和客户管理 | 2 | 2 | 尚未实现 | 转业务员和录单时的候选查询不包含档案维护。 | [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 导出服务 | 1 | 1 | 尚未实现 | 待办事项和导出服务不能互相代替。未发现导出任务中心的查询或下载流程。 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 批量网点匹配与试算 | 2 | 2 | 尚未实现 | 已有按地址试算。未接入批量页的文件上传、成批匹配或结果导出。 | [yunda.py](../agent/service_v2_plugins/quote_prices_v2/payload/yunda.py) |
| 站点管理与网点基础配置 | 2 | 2 | 尚未实现 | 网点候选查询不包含站点维护或配置写入。 | [site_lookup.py](../agent/agent/boyi_mcp/site_lookup.py) |
| 仲裁初次申报与网点申诉 | 2 | 2 | 尚未实现 | 处理代码基于已存在的仲裁单继续申报。独立初次申报和网点申诉走其他入口，未接入。 | [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 客服待办弹窗与报备报表 | 2 | 2 | 尚未实现 | 监控读取四类业务来源，未读取客服报表的弹窗或网点报备表。 | [monitoring_yunda.py](../agent/agent/tms_runtime/monitoring_yunda.py) |
| 差错查询、申报和申诉 | 3 | 3 | 尚未实现 | 差错和仲裁有不同路由。仲裁查询页的继续申报不能用于差错单。 | [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 差错留言与通用留言 | 2 | 2 | 尚未实现 | 单票仲裁留言接口不覆盖差错留言检索或指定留言收件箱。 | [original_page_processing.py](../agent/agent/tms_runtime/scripts/original_page_processing.py) |
| 无头件登记与认领 | 3 | 3 | 尚未实现 | 问题件发布、查询和回复均未接入无头件待登记、登记和认领。 | [customer_service_problem.py](../agent/agent/tms_runtime/scripts/customer_service_problem.py) |
| 待办平台与流程审批 | 4 | 4 | 尚未实现 | 业务待办监控未接入流程发起、审批或网点人员及资料维护。 | [monitoring_yunda.py](../agent/agent/tms_runtime/monitoring_yunda.py) |
| 入仓件寄派报表 | 2 | 2 | 尚未实现 | 入仓件报表有独立寄件和派件路径，现有寄件数据源只有普通寄件和寄件填仓。 | [yunda_send_waybills.py](../agent/agent/tms_runtime/scripts/yunda_send_waybills.py) |
| 应到应派报表 | 1 | 1 | 尚未实现 | 派件量预测主单表不覆盖应到应派报表及其签收运单打印。 | [yunda_dispatch_forecast.py](../agent/agent/tms_runtime/scripts/yunda_dispatch_forecast.py) |
| 扫描记录与签收统计 | 4 | 4 | 尚未实现 | 单票轨迹可含收件和签收事件，未接入收件表、签收表、扫描报表及签收统计。 | [yunda_waybill_tracking.py](../agent/agent/tms_runtime/scripts/yunda_waybill_tracking.py) |
| 标签及签收打印监控 | 2 | 2 | 尚未实现 | 生成面单和登记打印日志不提供监控报表或明细导出。 | [platform_waybill_print.py](../agent/agent/tms_runtime/platform_waybill_print.py) |
| 派件量预测子单表 | 1 | 1 | 尚未实现 | 当前报表路径固定为预测主单表，仅有主单行上的扫描件数。未接入子单明细报表。 | [yunda_report.py](../agent/agent/tms_runtime/yunda_report.py) |
| 用户和角色管理 | 2 | 2 | 尚未实现 | 会话核验未包含原站用户、角色和权限维护。 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 代收货款业务 | 5 | 5 | 尚未实现 | 读取单票代收信息未覆盖到件提醒、应收应付、扣款和代收货款签收管理。 | [yunda_waybill_tracking.py](../agent/agent/tms_runtime/scripts/yunda_waybill_tracking.py) |
| 对账和经营报表 | 8 | 8 | 尚未实现 | 预付款交易及分部余额适配器未接入寄派账单、乡镇签收、二级对账、成本收入、返利及营销报表。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 网点发票 | 3 | 3 | 尚未实现 | 未接入发票申请、派费发票登记或保证金管理。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 充值、提现和银行卡 | 5 | 5 | 尚未实现 | 现有查账接口未接入充值记录、手工或自动充值、提现和银行卡操作。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 费用、分部调账与定价 | 7 | 7 | 尚未实现 | 预付款查询未覆盖费用申请、确认、一次性或周期调账、分部定价、货量指标和考核。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 发件扫描 | 1 | 1 | 尚未实现 | 工作台提交只支持指定融辉发件扫描，未实现韵达发件扫描登记。 | [dispatch_scan.py](../agent/agent/boyi_mcp/dispatch_scan.py) |
| 国补件运单 | 1 | 1 | 尚未实现 | 寄件清单未覆盖国补件专用运单管理页面。 | [yunda_send_waybills.py](../agent/agent/tms_runtime/scripts/yunda_send_waybills.py) |
| 惠填仓开单 | 1 | 1 | 尚未实现 | 已接入寄件填仓列表查询，惠填仓新建运单另有页面，未接入。 | [yunda_send_waybills.py](../agent/agent/tms_runtime/scripts/yunda_send_waybills.py) |
| 订单、补录与转单 | 6 | 6 | 尚未实现 | 普通运单录入未接入订单列表、电子面单补录、一键录单、订单转换及超时订单查询。 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 调拨件发布与报表 | 3 | 3 | 尚未实现 | 网点确认和待接单查询不含调拨件发起、预罚款或异常申报报表。 | [monitoring_yunda.py](../agent/agent/tms_runtime/monitoring_yunda.py) |
| 运单号发放 | 1 | 1 | 尚未实现 | 录入页校验单号未覆盖号段或单号发放管理。 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 签收单打印 | 1 | 1 | 尚未实现 | 主单、子单、三联单和回单标签适配器未包含独立签收单打印。 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 运单调整与返货 | 2 | 2 | 尚未实现 | 寄件单定位及更正预览未接入调整审批、驳回或返货申请。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 进出站交接与差异 | 5 | 5 | 尚未实现 | 轨迹记录不覆盖交接单制作、管理、进站查询或差异确认。 | [yunda_waybill_tracking.py](../agent/agent/tms_runtime/scripts/yunda_waybill_tracking.py) |
| 运单库存 | 3 | 3 | 尚未实现 | 普通寄件清单未覆盖网点库存、库存调整及审批查询。 | [yunda_send_waybills.py](../agent/agent/tms_runtime/scripts/yunda_send_waybills.py) |
| 网点交取件与车牌 | 6 | 6 | 尚未实现 | 网点派件量预测未覆盖交取件记录、汇总、维护及车牌档案。 | [yunda_dispatch_forecast.py](../agent/agent/tms_runtime/scripts/yunda_dispatch_forecast.py) |
| 路由查询 | 1 | 1 | 尚未实现 | 已有预测主单的路由字段，未接入独立路由检索。 | [yunda_dispatch_forecast.py](../agent/agent/tms_runtime/scripts/yunda_dispatch_forecast.py) |

#### 百世入口复核

| 业务范围 | 入口数 | 不同路径 | 分类 | 判断依据或待核事项 | 对照代码 |
|---|---:|---:|---|---|---|
| 京东电子面单充值 | 1 | 1 | 尚未实现 | 百世登录与菜单校验不包含京东电子面单充值。 | [session_best_adapter.py](../agent/agent/tms_runtime/session_best_adapter.py) |
| 仓线展示与维护 | 2 | 2 | 尚未实现 | 开单草稿可核对仓线计划字段，未接入独立仓线展示或维护。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 信息采集与周边代派 | 2 | 2 | 尚未实现 | 已有按单定位和状态读取，未实现信息采集管理或周边代派分配。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 商家查询与维护 | 3 | 3 | 尚未实现 | 运单预填未接入百世商家查询、商家维护或平台客户管理。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 提货和等通知送货 | 2 | 2 | 尚未实现 | 现有接单处理限融辉和韵达，未接入百世提货或通知送货。 | [service_pickup.py](../agent/agent/boyi_mcp/service_pickup.py) |
| 橙必达线路 | 1 | 1 | 尚未实现 | 产品可见性和报价不提供橙必达线路展示。 | [best.py](../agent/service_v2_plugins/quote_prices_v2/payload/best.py) |
| 外部订单与菜鸟订单 | 3 | 3 | 尚未实现 | 已开运单的寄件清单查询未覆盖外部订单、订单管理和菜鸟自联订单。 | [best_send_waybills.py](../agent/agent/tms_runtime/scripts/best_send_waybills.py) |
| 满帮专线 | 2 | 2 | 尚未实现 | V5 普通录单草稿未接入满帮专线下单和专线订单管理。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 发件、到件、滞留与派件扫描 | 4 | 4 | 尚未实现 | 扫描综合查询只核对可见明细，未实现四类扫描登记。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 整车和拼车业务 | 4 | 4 | 尚未实现 | 按正式主单核对寄件资料不包含整车开单、处理、订单查询、订单打印或拼车。 | [best_order.py](../agent/agent/boyi_mcp/best_order.py) |
| 代收货款订单 | 1 | 1 | 尚未实现 | 运单跟踪可读到付信息，未接入代收货款订单管理。 | [best_waybill_tracking.py](../agent/agent/tms_runtime/scripts/best_waybill_tracking.py) |
| 全链路时效 | 1 | 1 | 尚未实现 | 单票轨迹未覆盖全链路汇总看板。 | [best_waybill_tracking.py](../agent/agent/tms_runtime/scripts/best_waybill_tracking.py) |
| 客服跟单新旧入口 | 2 | 2 | 尚未实现 | 本公司问题件可定位单票，未接入新旧客服跟单页面。 | [service_desk.py](../agent/agent/boyi_mcp/service_desk.py) |
| 更改单受理与查询 | 2 | 2 | 尚未实现 | 原页改单只填运单号和核对可见资料，未接入更改单受理、查询及附件查看。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 退件全流程 | 4 | 4 | 尚未实现 | 普通录单预填和签收核对未覆盖退件发起、退件开单、退件签收或管理。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 到件和接件预报 | 3 | 3 | 尚未实现 | 单票到件事件未覆盖实时到货、到件预报或次日接件预报。 | [best_waybill_tracking.py](../agent/agent/tms_runtime/scripts/best_waybill_tracking.py) |
| 自提点签收 | 1 | 1 | 尚未实现 | 工作台仅核实指定主单的签收状态，未接入自提点签收登记。 | [boyi_mcp_page_checks.py](../agent/scripts/boyi_mcp_page_checks.py) |
| 批量地图与网点行政区划 | 2 | 2 | 尚未实现 | 按单个地址解析和试算未覆盖批量地图解析或网点行政区划查询。 | [best.py](../agent/service_v2_plugins/quote_prices_v2/payload/best.py) |
| 路由查询 | 1 | 1 | 尚未实现 | 已有运单扫描轨迹，未接入独立路由检索。 | [best_waybill_tracking.py](../agent/agent/tms_runtime/scripts/best_waybill_tracking.py) |
| 寄件和派件评价 | 2 | 2 | 尚未实现 | 原页签收和回单查询未接入客户评价。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 导出导入、消息与脱敏信息 | 3 | 3 | 尚未实现 | 单票定位未覆盖导入导出任务、消息列表或面单脱敏信息检索。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 物料商城与申请 | 2 | 2 | 尚未实现 | 已实现登录和菜单核验，未找到物料商城或物料申请查询。 | [session_best_adapter.py](../agent/agent/tms_runtime/session_best_adapter.py) |
| 橙运箱与网点设备 | 4 | 4 | 尚未实现 | 未找到橙运箱、自营箱及提货网点设备的查询、使用和维护流程。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 网点车辆、司机与班次 | 5 | 5 | 尚未实现 | 订单接单未覆盖百世司机、班次、派车、请车或车辆审批记录。 | [service_pickup.py](../agent/agent/boyi_mcp/service_pickup.py) |
| 延期派送 | 2 | 2 | 尚未实现 | 未接入百世延期派送申请、管理或审核。 | [service_desk.py](../agent/agent/boyi_mcp/service_desk.py) |
| 异常、货物备案与质量上报 | 4 | 4 | 尚未实现 | 问题件单票查询不包含异常、促销货物、豁免货物备案或装车质量上报。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 无头件与问题件登记 | 2 | 2 | 尚未实现 | 登记方子页可查已登记的单票，未实现问题件新建或无头件管理。 | [boyi_mcp_lookup.js](../agent/scripts/boyi_mcp_lookup.js) |
| 投诉、理赔与仲裁 | 9 | 9 | 尚未实现 | 原站投诉页可见查询和分配等控件，售后处理未接入百世投诉、举证、仲裁、理赔、申报和异议流程。 | [after_sales.py](../agent/agent/boyi_mcp/after_sales.py) |
| 时效、签收与质量看板 | 8 | 8 | 尚未实现 | 单票扫描、签收和件数核对未实现网点质量看板及分析报表。 | [boyi_mcp_page_checks.py](../agent/scripts/boyi_mcp_page_checks.py) |
| 网点稽查与申诉 | 4 | 4 | 尚未实现 | 未接入百世网点考核、质量汇总或订单和问题件申诉。 | [after_sales.py](../agent/agent/boyi_mcp/after_sales.py) |
| 客户资料与常发信息 | 3 | 3 | 尚未实现 | 原页录单预填未覆盖平台客户档案、常发货物及收件人信息维护。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 人员、派件地图与实名 | 3 | 3 | 尚未实现 | 未接入收派人员档案、派件地图或虚拟号实名管理。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 账户、角色和安全日志 | 5 | 5 | 尚未实现 | 登录身份与站点校验未覆盖满帮账号、网点人员审核、角色维护和安全日志。 | [session_best_adapter.py](../agent/agent/tms_runtime/session_best_adapter.py) |
| 网点信息与排车 | 2 | 2 | 尚未实现 | 登录时读取站点信息，未接入网点资料修改或旧考勤排车。 | [session_best_adapter.py](../agent/agent/tms_runtime/session_best_adapter.py) |
| 提现和费用确认 | 3 | 3 | 尚未实现 | 未实现百世提现、收钱方费用登记或接收网点费用确认。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 网点对账、通讯费与预付款 | 4 | 4 | 尚未实现 | 现有预付款查询适配融辉和韵达，未覆盖百世余额、预付款明细、通讯费及网点对账。 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 客户报价单 | 1 | 1 | 尚未实现 | 按票试算系统费用未接入客户报价单维护。 | [best.py](../agent/service_v2_plugins/quote_prices_v2/payload/best.py) |
| 电子号段 | 2 | 2 | 尚未实现 | 录单草稿不提供承包区号段申请或电子号段明细查询。 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |

### 本次补齐的入口与按钮

下表摘列需区分的菜单和操作。可见、禁用和已接入分别记录。完整账号清单仅存本机。

| 平台 | 原站菜单 | 实见按钮摘录 | 复核结论 |
|---|---|---|---|
| 融辉 | 运单管理/寄件运单查询 | 查询、导出、查询测试、通知放货 | 通知放货涉及货权。查询测试的行为待核 |
| 融辉 | 运单管理/运单基础资料修改 | 查询、删除、编辑 | 原页出现写入入口，工作台仅预览单项更正 |
| 融辉 | 运单管理/订单管理 | 揽收、接单、撤销登记、重推、取消申请 | 接单受授权及收费条件限制 |
| 融辉 | 运单管理/网点代取件业务 | 新增、编辑、撤销、打印面单、打印预览 | 需分清预览、出纸和状态变更 |
| 融辉 | 运单管理/主面单打印 | 查询、打印面单、打印预览 | 模板另有测试新打印，本次界面未见 |
| 融辉 | 运单管理/电子标签打印 | 打印面单、打印面单-预览 | 与主面单打印和中心电子标签补打分列 |
| 融辉 | 扫描管理/交接任务管理 | 查询、新增加班任务、导出 | 新增任务的前置条件待核 |
| 融辉 | 扫描管理/到件预报查询 | 查询、到件、导出 | 到件登记可能修改状态 |
| 融辉 | 回单管理/寄方回单跟踪 | 登记、审核、导出 | 独立审核需另行授权 |
| 融辉 | 回单管理/派方回单处理 | 登记、开单、导出 | 此处开单属于回单流程，须人工处理 |
| 韵达 | 运单管理/运单管理/寄件运单管理 | 编辑、保存、删除、打印电子面单 | 编辑和保存当时禁用，另见主单、子单、三联单及回单、回箱标签打印 |
| 韵达 | 运单管理/惠填仓管理/寄件填仓管理 | 查询、导出、打印主单、打印子单、打印三联单、打印回单标签、打印回箱标签 | 对应寄件填仓列表。填仓打印仍待验收 |
| 韵达 | 运单管理/运单管理/面单补打 | 打印主单、打印子单、打印三联单、打印回单标签、打印回箱标签、电子回单上传 | 所列按钮当时均禁用，未点选运单 |
| 韵达 | 运单管理/运单管理/批量开单查询 | 下载模板、导入、打印子单、打印电子面单、上传、编辑、删除 | 复查补见下载模板。未下载、导入、选单或打印 |
| 韵达 | 运单管理/运单管理/签收单打印 | 查询、打印、清空 | 仅作为打印线索 |
| 韵达 | 运单管理/调拨件管理/调拨件确认 | 接单、确认开单、异常登记、转单、延迟发货、转业务员 | 接单与确认开单分开，正式开单由人操作 |
| 韵达 | 运单管理/回单管理/寄件回单管理 | 签收确认、审核不通过、批量下载 | 签收确认出现在回单页，不能据此认定货物已签收 |
| 韵达 | 运单管理/回单管理/派件回单管理 | 查询、编辑、保存、导出、批量下载 | 保存当时禁用。工作台仅在已打开的原页定位单号 |
| 韵达 | 运单管理/运单管理/派件运单管理 | 查询、导出、清空 | 与派件回单管理分属不同入口 |
| 百世 | 基础服务/日常跟踪/开单列表 | 清空、查询、发件、留仓 | 关联 V5/开单列表。发件和留仓可能改变业务状态，须另核 |
| 百世 | 基础服务/日常跟踪/综合查询 | 开启安全查看、异步导出、打印寄件清单、显示寄件联、批量预览主单 | 打印寄件清单、显示寄件联和批量预览主单当时禁用 |
| 百世 | 基础服务/其他/运单补打 | 批量打印主单、批量打印子单、批量打印主单和子单、打印标签 | 所列按钮当时均禁用，工作台仅定位记录 |
| 百世 | 基础服务/其他/回单管理 | 打印寄出标签、打印返回标签、下载返回回单、下载寄出回单 | 所列按钮当时均禁用，寄出和返回分开核对 |
| 百世 | 基础服务/派签/派件列表 | 查询、批量指派、批量打印 | 批量指派和批量打印当时禁用 |
| 百世 | 基础服务/派签/派件任务单 | 查询、按运单号补打 | 补打涉及出纸与平台计数 |
| 百世 | 基础服务/更改与退件/更改单查询 | 查询、查看详情、附件查看 | 查看详情和附件查看当时禁用，与运单修改分开 |
| 百世 | 考核与异常/投诉(新)/投诉查询 | 查询、分配、导出当前页 | 跨域页可读到控件，分配当时禁用，未验收投诉处理 |

### 仍需区分的入口

- 融辉另核对 209 份菜单对应的页面模板，共 825 个模板标签。模板标签不计入可见控件。首批只抽查了一个网点账号，后续复查覆盖四个账号的菜单。中心运单查询、中心主面单打印、中心回单查询与网点入口分列。为避免自动领号，未打开运单录入。
- 韵达的 `客服系统/快件跟踪` 有两个不同去向。一个指向网点运营系统，另一个指向不同系统的运单明细页。按同名入口分别保留，不能共用按钮或套用同一查询能力。首页对账确认未处理，问题件查询页弹出提示，未取得该页按钮。
- 韵达[回单同步](../agent/agent/tms_runtime/scripts/receipts_sync.py)保留的派方地址指向派件运单管理。实际派件回单管理另有入口。同步任务已排除韵达派方，保持原页定位限制。
- 百世开单列表归入寄件清单。综合查询、运单补打、派件任务单均有打印线索，分别核对清单、主子单和任务单用途。部分内嵌报表未取得可靠的按钮标签。

保有本次脱敏菜单和补充记录的本机可按文末命令重建逐页报告。离线生成时不会登录原站。

## 融辉账号的菜单与按钮差异

共核对 4 个账号的 337 个入口。按完整路径合并后有 127 个菜单，其中 34 个出现在所有受查账号中。对照范围为登录后打开页面时的初始界面。未选中业务记录，未测试保存、审核、打印等操作。菜单未列、按钮隐藏或禁用不能证明服务端拒绝操作，按钮可见也不代表获准执行。

| 账号 | 菜单入口 | 仅此账号 | 已查看 | 受限 | 跳过 | 有可见按钮的入口 | 可见标签 | 其中禁用 | 隐藏标签 | 被遮挡标签 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 操作场 | 59 | 16 | 58 | 1 | 0 | 58 | 226 | 0 | 109 | 7 |
| 大祥站 | 108 | 1 | 105 | 2 | 1 | 104 | 384 | 0 | 174 | 7 |
| 大祥 S 站 | 107 | 0 | 104 | 2 | 1 | 104 | 389 | 0 | 175 | 7 |
| 自提部 | 63 | 3 | 61 | 2 | 0 | 61 | 206 | 0 | 118 | 7 |
| 合计 | 337 | 20 | 328 | 7 | 2 | 327 | 1205 | 0 | 576 | 28 |

已查看、受限和跳过三列合计为菜单入口数。已查看仅表示能核对初始界面，受限页仍记录实际看到的按钮。每个入口按标签去重。隐藏标签来自已渲染但初始界面未显示的控件，包括其他页签、弹窗和首屏以外的控件。被提示层遮挡的标签单列。隐藏和被遮挡的标签均不计入可见数。

| 账号甲 | 账号乙 | 仅甲 | 仅乙 | 共同菜单 | 可比较 | 可见按钮或禁用状态不同 | 暂不比较 |
|---|---|---:|---:|---:|---:|---:|---:|
| 操作场 | 大祥站 | 16 | 65 | 43 | 42 | 9 | 1 |
| 操作场 | 大祥 S 站 | 16 | 64 | 43 | 42 | 8 | 1 |
| 操作场 | 自提部 | 25 | 29 | 34 | 33 | 7 | 1 |
| 大祥站 | 大祥 S 站 | 1 | 0 | 107 | 104 | 4 | 3 |
| 大祥站 | 自提部 | 48 | 3 | 60 | 58 | 10 | 2 |
| 大祥 S 站 | 自提部 | 47 | 3 | 60 | 58 | 8 | 2 |

共同菜单中，双方都已查看的入口按可见标签和禁用状态比较。标签顺序和隐藏区差异不计入。受限或跳过的入口暂不比较。按完整路径去重后，共 18 个菜单在不同账号间存在按钮差异。

### 四个账号的主要区别

- **操作场**独有中心运单查询、中心主面单打印、分拣清单和装卸车任务等入口。交接任务管理中的“代打卡”、有到未发查询和有发未到查询中的“导出”仅在操作场可见。寄件运单查询、派件运单查询和发件清单显示“导出-加密”，两个网点的对应页面显示“导出”。
- **大祥站**比**大祥 S 站**多“新开网点须知”，该说明页未见按钮。两站可比较的共同页面中，大祥 S 站在回单查询多“重置”，在围板箱管理、预付款充值申请多“导出”，在客户资料多“下载导入模板”和“批量导入”。
- **自提部**独有数据修改记录查询、留仓扫描和到付款查询结果。未列寄件运单查询和运单录入。派方回单查询、申诉登记显示“导出”，两个网点均未见。到件清单和代收货款查询结果则是两个网点有“导出”，自提部未见。
- **预付款与结算**方面，预付款账户管理在自提部只见“查询”，两个网点还显示“修改”和“平账”。网商结算账户维护中的“查子户余额”也只在两个网点可见。
- **员工管理**中，只有两个网点显示“删除”。操作场和两个网点均显示“新增”“重置密码”“账号解锁”和“导出”，自提部未见。无头件认领的“导出”则在操作场和自提部可见，两个网点均未见。

本轮在 2026-12-29 使用四个已登录的账号核对初始界面。受限的 7 个入口包含 3 个跳转外站的云呼系统和 4 个问题件录入。前者未跟随跳转，后者因初始化读取受限，提示层遮住操作区。两站的运单录入可能自动领号，均未打开。未按业务记录测试按钮，未调用打印组件。完整菜单、逐页标签和复查时间仅保存在本机。

## 现行代码与原页线索

以下路径用于归类。有些适配器只能定位到功能或子系统，实际菜单层级仍需按账号核对。同一入口按状态和依据分行，字段核验和辅助弹窗归在所属页下。本机原页定位只检查指定页签。填入单号、查到记录和提交业务操作须分别核实。

### 融辉

| 入口 | 功能 | 现状及限制 | 依据 |
|---|---|---|---|
| 账号登录 | 登录网点核对、图片验证码识别与人工补录 | 限所选业务账号，后台会话与本机原页登录分开维护 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 运单管理/运单录入 | 原页登录辅助、初始化、网点、称重比例、电子主单领号与查重 | 打开或重载页面可能领号，禁止用试开单核验，定价和正式保存仅人工 | [original_page_read_requests.md](../docs/original_page_read_requests.md) |
| 运单管理/运单录入 | 地址匹配、网点与计划路由、产品与计重、保价与折扣、自提及派送试算 | 只读，按配送方式区分本票提示和网点资料 | [three_platform_quote.md](../agent/docs/three_platform_quote.md) |
| 运单管理/运单录入 | 预填或修订未提交草稿、比对可见字段和原页系统报价 | 仅用已打开的页签，有号时须核实本次自动领号和原站查重结果，不重新领号 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 运单管理/运单基础资料修改 | 按主单定位、收件人姓名或手机更正预览、原值比对 | 仅预览或核对可见原值，不改原页字段，不能据此认定平台已保存 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 运单管理/寄件运单查询 | 按日期或单号补查、详情、签收及回单照片 | 范围补查会更新博益库，照片单独读取 | [direct_waybill_query.md](../docs/direct_waybill_query.md) |
| 运单管理/寄件运单查询 | 按开单日分页、核对来源网点、发货计费吨位统计 | 只读，按日核实完整来源，不用旧重量补缺 | [shipment_source.py](../agent/plugin_core_adapters/shipment_source.py) |
| 运单管理/寄件运单查询 | 按运单号批量查询签收状态 | 原站只读，状态同步另行更新博益记录和业务表 | [Delivery_status.py](../agent/agent/tms_runtime/scripts/Delivery_status.py) |
| 运单管理/寄件运单查询 | 按开单日核对寄件清单、登记后匹配同日新单、复核唯一主单详情 | 清单限近七日，只跟进本人在本客户端开单前登记的订单，不代开单 | [order_watch.py](../agent/agent/boyi_mcp/order_watch.py) |
| 运单管理/主面单打印 | 按主单定位待打印记录 | 原页仅查询，不触发打印 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 运单管理/主面单打印 | 取面单、模板校验、预览、补打、登记打印次数 | 后台出纸与原站记录分开核对，工作台不补打 | [direct_waybill_query.md](../docs/direct_waybill_query.md) |
| 运单管理/主面单打印 | 核对客户联首打状态、授权门店客户联首打 | 限唯一已同步主单，核对款项和设备，结果不明只查原记录 | [printing.py](../agent/agent/boyi_mcp/printing.py) |
| 运单管理/主面单打印 | 检查司机已申请的签收联、按申请首打、回查打印次数 | 限指定门店设备，未到齐或款项不明时停止，入队不能证明出纸 | [fulfillment_print.py](../agent/agent/boyi_mcp/fulfillment_print.py) |
| 运单管理/订单管理 | 待接单查询、核实网点和状态、插件接单并回读 | 只接本网点符合规则的订单，需确认收费的来源交人工 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 运单管理/订单管理 | 工作台逐单接单与回执查询 | 仅限当日已复核且无收费确认或加收风险的待接单，结果不明不重试 | [service_pickup.py](../agent/agent/boyi_mcp/service_pickup.py) |
| 运单管理/网点代取件业务 | 查未揽收的代取件、编辑入口 | 列表可查，编辑仅原页线索 | [original_page_processing_inventory.md](../docs/original_page_processing_inventory.md) |
| 客服管理/快件跟踪 | 主单轨迹、子单扫描、到货进度、运单详情与到付款 | 客户资料受登录网点及原站权限限制 | [ronghui_tms_tracking.py](../agent/agent/tms_runtime/scripts/ronghui_tms_tracking.py) |
| 客服管理/快件跟踪 | 批量核对运单详情与签收状态 | 只读，按请求单号核对返回明细 | [query_waybill_detail.py](../agent/agent/tms_runtime/scripts/query_waybill_detail.py) |
| 客服管理/快件跟踪 | 分批读取未签收运单的主子单最新扫描、刷新在途进度 | 只读原站，插件另行更新博益寄件记录 | [action.py](../agent/service_v2_plugins/sync_ronghui_route_status_v2/payload/action.py) |
| 客服管理/快件跟踪 | 按主单查签收及异常扫描、问题件、发货网点电话、到齐和放货状态 | 司机派送核对，电话须匹配轨迹网点，不登记扫描或放货 | [driver_delivery.py](../agent/agent/tms_runtime/driver_delivery.py) |
| 客服管理/快件跟踪 | 查询签收图片及回单附件 | 按票读取，两类图片分别判断是否取全 | [waybill_photos.py](../agent/agent/tms_runtime/waybill_photos.py) |
| 客服管理/工单管理/工单接收方查询 | 待响应与处理中列表、处理记录、附件、插件按配置响应 | 按账号和网点筛选，插件不接单，响应后核对原站记录 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 客服管理/工单管理/工单接收方查询 | 工作台首次响应普通催派、查询响应回执 | 仅限当日未答的明确催派，固定回复，涉及费用或判责时停止 | [service_ack.py](../agent/agent/boyi_mcp/service_ack.py) |
| 客服管理/公告查询 | 未读列表、正文 | 读取不标已读 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 客服管理/收到问题件查询 | 查询、详情、查看图片、回复 | 打开回复框可能标已读，回复不可附图 | [original_page_processing_inventory.md](../docs/original_page_processing_inventory.md) |
| 客服管理/收到问题件查询 | 按名称或编号查网点、合并跨账号候选 | 每账号最多 20 个，不自动选站，不能据此判断派送范围或价格 | [site_lookup.py](../agent/agent/boyi_mcp/site_lookup.py) |
| 客服管理/收到问题件查询 | 实时读取未回复问题件、按模板自动回复、复核我方历史回复 | 须有模板授权并重查原单，条件不符时不自动发送 | [module_overview.md](../agent/docs/customer_service/module_overview.md) |
| 客服管理/登记问题件查询 | 已登记列表、详情 | 按账号和方向查询 | [customer_service_problem.py](../agent/agent/tms_runtime/scripts/customer_service_problem.py) |
| 客服管理/问题件录入 | 发布、上传图片、核对关联 | 确认后上传并独立回读 | [original_page_processing_inventory.md](../docs/original_page_processing_inventory.md) |
| 客服管理/问题件录入 | 自提到货、分批及有发未到问题件预览与登记、查重与回读 | 按已授权插件及候选范围提交，未确认结果时只回查 | [problem_actions.py](../agent/plugin_core_adapters/problem_actions.py) |
| 客服管理/问题件录入 | 司机确认问题类型、登记问题件、核对通话截图与原登记 | 限已分派主单和真实截图，同类结果不明时不重提 | [driver_problem.py](../agent/agent/tms_runtime/driver_problem.py) |
| 投诉管理/投诉方登记 | 按日期查询投诉 | 限制网点 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 投诉管理/被投诉方查询 | 查询被投诉记录 | 操作场查四站，处理须核对被投诉网点 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 投诉管理/申诉登记 | 申诉列表、状态筛选 | 涉及索赔时仅人工 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 扫描管理/发件扫描 | 验单、过滤已签收、查下一站、上传发件扫描、回查 | 上传会写平台，不能凭上传回执判成功 | [scan_next.py](../agent/agent/tms_runtime/scripts/scan_next.py) |
| 扫描管理/发件扫描 | 工作台预览当日批次、按原预览提交、查逐票回执 | 限已授权的全自动实例和本客户端预览，批次变化或结果不明时停止 | [dispatch_scan.py](../agent/agent/boyi_mcp/dispatch_scan.py) |
| 扫描管理/扫描记录查询 | 按类型和时段查扫描记录、提取到件明细 | 统计使用已获取的到件记录，不登记到件 | [get_scan.py](../agent/agent/tms_runtime/scripts/get_scan.py) |
| 扫描管理/收件清单 | 分页查询收件扫描 | 只读 | [get_wangdiansendlist.py](../agent/agent/tms_runtime/scripts/get_wangdiansendlist.py) |
| 扫描管理/收件清单 | 按单补查包装类型、整理网点出港清单 | 原站只读，发布清单另核对目标 | [host_primitives.py](../agent/plugin_core_adapters/host_primitives.py) |
| 扫描管理/派件预报 | 按登录网点和日期读取派件预报、生成到货清单 | 预报不代表实际到件 | [fetch_dispatch.py](../agent/agent/tms_runtime/scripts/fetch_dispatch.py) |
| 扫描管理/交接任务管理 | 查询当日交件和接件任务、分拨代打卡、逐次回读 | 限已绑定站点的待打卡任务，每次提交均写原站 | [clock_in_dual.py](../agent/agent/tms_runtime/scripts/clock_in_dual.py) |
| 签收管理/签收查询 | 汇总、明细、分段读取 | 查询状态不产生签收 | [get_sign_records.py](../agent/agent/tms_runtime/scripts/get_sign_records.py) |
| 签收管理/签收录入 | 复核今日应签清单、逐票检查派送任务和凭证、按需衔接签收与归档 | 仅限当日完整发布的应签任务，逐票重查授权和原件 | [delivery_desk.py](../agent/agent/boyi_mcp/delivery_desk.py) |
| 签收管理/签收录入 | 核对交付事实与条码、上传签收联及回单、提交签收、核验扫描和图片 | 限既有司机派送场景，异常签收或收款非零、不明时交人工 | [driver_delivery.py](../agent/agent/tms_runtime/driver_delivery.py) |
| 回单管理/回单查询 | 按主单定位回单记录 | 仅查已打开的原页，不登记或审核 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 回单管理/寄方回单跟踪 | 列表、处理记录、附件 | 读取 | [receipts_sync.py](../agent/agent/tms_runtime/scripts/receipts_sync.py) |
| 回单管理/派方回单处理 | 列表、处理记录、附件 | 读取 | [receipts_sync.py](../agent/agent/tms_runtime/scripts/receipts_sync.py) |
| 回单管理/寄方回单跟踪 | 按主单与回单号核对登记、审核状态及整票可见图片数量 | 工作台只读，图片数量达到上限时不认定总数，不作审核决定 | [receipt_review.py](../agent/agent/boyi_mcp/receipt_review.py) |
| 回单管理/派方回单处理 | 按主单与回单号核对登记、审核状态及整票可见图片数量 | 工作台只读，图片数量达到上限时不认定总数，不作审核决定 | [receipt_review.py](../agent/agent/boyi_mcp/receipt_review.py) |
| 回单管理/寄方回单跟踪 | 审核、回读、审核通过且无需返单时完结回单 | 后台操作，需同步本地状态与审计 | [receipts_audit.py](../agent/agent/tms_runtime/scripts/receipts_audit.py) |
| 回单管理/派方回单处理 | 审核、回读 | 后台操作，需同步本地状态与审计 | [receipts_audit.py](../agent/agent/tms_runtime/scripts/receipts_audit.py) |
| 回单管理/派方回单处理 | 核验司机回单原图与平台凭证、私有归档、回读归档文件 | 限已核实的派方回单，另需归档授权，不覆盖原件或发布共享链接 | [fulfillment_archive.py](../agent/agent/boyi_mcp/fulfillment_archive.py) |
| 预付款管理/结算明细查询 | 余额、统计与明细下钻、笔数和最近结算日、结算类型、按运单分批核对派费明细 | 只读，按单查派费限大祥 S 站，资金操作仅人工 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |

### 韵达

| 入口 | 功能 | 现状及限制 | 依据 |
|---|---|---|---|
| 账号登录 | 图片和短信验证、初始化网点运营、报表、问题件、消息及工单会话 | 按所选账号核实各子系统登录状态，本机页签与后台会话分开 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 首页 | 从客户端首页启动快运工单系统、核验工单子系统身份 | 仅供工单会话初始化，不读取首页报表或确认通知、对账 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 消息管理/待办事项 | 登录后初始化消息子系统、检查待办页筛选控件是否已加载 | 仅核验会话初始化，不读取、确认或处理待办。业务监控单独查询四类来源 | [session_provider_base.py](../agent/agent/tms_runtime/session_provider_base.py) |
| 网点运营系统/运单录入 | 登录辅助、客户搜索、面单库存、模板、行政区与优惠提示、手工领号 | 当前入口为内嵌原页，定价和正式保存仅人工 | [original_page_read_requests.md](../docs/original_page_read_requests.md) |
| 网点运营系统/运单录入 | 解析地址、查网点、服务限制、计重与保价、一口价和非一口价试算 | 只读，按原页条件核对韵重货及自提、派送提示 | [three_platform_quote.md](../agent/docs/three_platform_quote.md) |
| 网点运营系统/运单录入 | 预填或修订未提交草稿、比对可见字段和原页系统报价 | 须选独立原页，已有单号时停止，不保存或领号 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 网点运营系统/运单录入 | 草稿存取与删除、模板下载与维护、地址和费用反馈、反馈图片与电子回单附件上传、单号与线路限重校验 | 适配器线索，旧代理已停用，不据此开放上传、保存或收费 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 网点运营系统/寄件运单查询 | 寄件列表、历史查询、详情及授权收寄信息核对 | 范围补查会更新博益库，按授权账号和单号匹配明细 | [direct_waybill_query.md](../docs/direct_waybill_query.md) |
| 网点运营系统/寄件运单查询 | 寄件运单管理单票定位、收件人姓名或手机更正预览、原值比对 | 仅预览或核对可见原值，不改原页字段，不能据此认定平台已保存 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 网点运营系统/寄件运单查询 | 按开单日核对寄件清单、登记后匹配同日新单、复核唯一主单详情 | 清单限近七日，只跟进本人在本客户端开单前登记的订单，不代开单 | [order_watch.py](../agent/agent/boyi_mcp/order_watch.py) |
| 网点运营系统/寄件填仓 | 按寄件日期分页查填仓列表（专线来源） | 只读，原页可见打印入口，实际出纸待核 | [yunda_send_waybills.py](../agent/agent/tms_runtime/scripts/yunda_send_waybills.py) |
| 网点运营系统/寄件填仓 | 新湘对账核对寄件和填仓详情、取件员及计费字段 | 只读，同号归属冲突或详情不全时提示复核 | [xinxiang_reconciliation.py](../agent/agent/xinxiang_reconciliation.py) |
| 网点运营系统/运单跟踪 | 单票主子单轨迹、签收状态、回单号、到付款与代收货款 | 读取，受身份限制，区分应签时限和实际签收 | [yunda_waybill_tracking.py](../agent/agent/tms_runtime/scripts/yunda_waybill_tracking.py) |
| 网点运营系统/主单打印 | 核对面单可生成性、取模板、预览、打印、登记打印日志 | 后台核实出纸，平台日志无独立回读，工作台只预检 | [direct_waybill_query.md](../docs/direct_waybill_query.md) |
| 网点运营系统/子单打印 | 打开子单打印 | 适配器线索，出纸待验 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 网点运营系统/三联单打印 | 打开三联单打印 | 适配器线索，出纸待验 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 网点运营系统/回单标签 | 回单标签提示 | 适配器线索，出纸待验 | [yunda_waybill_entry.py](../agent/agent/tms_runtime/scripts/yunda_waybill_entry.py) |
| 网点运营系统/寄方回单 | 寄件回单管理单票定位 | 在已打开的原页查询，不审核 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 网点运营系统/寄方回单 | 列表、详情、回单附件 | 只读，按来源核实方向 | [receipts_sync.py](../agent/agent/tms_runtime/scripts/receipts_sync.py) |
| 网点运营系统/寄方回单 | 按主单与回单号核对登记、审核状态及整票可见图片数量 | 工作台只读，图片数量达到上限时不认定总数，不作审核决定 | [receipt_review.py](../agent/agent/boyi_mcp/receipt_review.py) |
| 网点运营系统/寄方回单 | 审核通过或不通过、回读 | 后台操作，不通过须填原因，需同步本地状态与审计 | [receipts_audit.py](../agent/agent/tms_runtime/scripts/receipts_audit.py) |
| 网点运营系统/派方回单 | 派件回单管理单票定位 | 仅查已打开的原页，派方回单未接入服务端查询。本次可见编辑与保存，未核实审核能力 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| 网点运营系统/寄件运单查询 | 读取快件跟踪签收图和寄件回单附件 | 分别核对来源，查照片不产生签收 | [waybill_photos.py](../agent/agent/tms_runtime/waybill_photos.py) |
| 网点运营系统/调拨件确认 | 查待接单、异常图片、罚款登记 | 罚款仅人工，图片删除与罚款仅原页线索 | [original_page_processing_inventory.md](../docs/original_page_processing_inventory.md) |
| 网点运营系统/调拨件确认 | 按名称或编号查网点、合并跨账号候选 | 每账号最多 20 个，不自动选站，不能据此判断派送范围或价格 | [site_lookup.py](../agent/agent/boyi_mcp/site_lookup.py) |
| 网点运营系统/调拨件确认 | 插件接单、回读和通知 | 特殊区域、自提或仓库提示可能加收时交人工 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 网点运营系统/调拨件确认 | 工作台逐票接单与回执查询 | 仅限当日已复核且无收费确认或加收风险的待接单，结果不明不重试 | [service_pickup.py](../agent/agent/boyi_mcp/service_pickup.py) |
| 报表系统/派件预报 | 主单、扫描件数、时间及路由 | 读取，预报不代表实际派送 | [yunda_dispatch_forecast.py](../agent/agent/tms_runtime/scripts/yunda_dispatch_forecast.py) |
| 问题件系统/问题件查询 | 查询、详情、标已读、回复、附件 | 标已读和回复会写平台 | [customer_service_problem.py](../agent/agent/tms_runtime/scripts/customer_service_problem.py) |
| 问题件系统/问题件查询 | 实时读取未回复问题件、按模板自动回复 | 须有模板授权并重查原单，条件不符时不自动发送 | [module_overview.md](../agent/docs/customer_service/module_overview.md) |
| 问题件系统/发布问题件 | 已发布列表、发布、上传图片 | 发布和上传会写平台 | [customer_service_problem.py](../agent/agent/tms_runtime/scripts/customer_service_problem.py) |
| 快运工单系统/工单处理 | 列表、正文、处理记录、插件接单和立即响应、响应后通知 | 立即响应与首次回复分开，插件不做首次回复 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 快运工单系统/催单 | 待回复列表 | 读取 | [monitoring_messages.md](../docs/monitoring_messages.md) |
| 仲裁系统/仲裁查询 | 按申报和处理时间核对仲裁列表、处理记录、图片、留言详情 | 其他仲裁页面待核 | [original_page_processing_inventory.md](../docs/original_page_processing_inventory.md) |
| 财务管理/账户钱包/一级交易明细(运单号) | 新湘结账单按运单号读取逐票扣款、补扣和退款 | 原站只读，制证由会计确认 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 快运预付款系统/交易明细及汇总查询 | 三个页签、列定义、明细下钻 | 只读，资金操作仅人工 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |
| 快运预付款系统/分部预付款/账户余额(二级网点) | 查询网点余额 | 只读，资金操作仅人工 | [platform_prepay_bills.py](../agent/agent/tms_runtime/platform_prepay_bills.py) |

### 百世

| 入口 | 功能 | 现状及限制 | 依据 |
|---|---|---|---|
| V5/微信扫码登录 | 获取二维码、扫码状态、账号及站点核对、菜单可用性校验 | 失效后人工重扫，菜单校验不能证明页面功能 | [session_best_adapter.py](../agent/agent/tms_runtime/session_best_adapter.py) |
| V5/运单录入 | 打开新版录单页、登录辅助、浏览器存储适配 | 内嵌入口，正式开单仅人工 | [original_page_read_requests.md](../docs/original_page_read_requests.md) |
| V5/运单录入 | 发站、默认产品、服务权限、自提及派送地址、异常区域、保价、费用试算 | 只读测算，停发或无法唯一匹配时不报价 | [best.py](../agent/service_v2_plugins/quote_prices_v2/payload/best.py) |
| V5/运单录入 | 预填或修订未提交草稿、比对可见字段和原页系统报价 | 限运单录入子页，避开草稿箱，已有单号时停止，不提交 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| V5/开单列表 | 按本站开单日期查询寄件，子单归集为主单 | 只读，按天核对页数和站点，仅输出已核实范围 | [best_send_waybills.py](../agent/agent/tms_runtime/scripts/best_send_waybills.py) |
| V5/运单跟踪 | 主子单轨迹、扫描记录、计费重量与到付金额、派送和首末扫描网点电话 | 按单号和网点标识核实，只读，不支持独立关键词查站 | [best_waybill_tracking.py](../agent/agent/tms_runtime/scripts/best_waybill_tracking.py) |
| V5/运单跟踪 | 按正式主单号比对收件资料、货物、件数、重量和体积 | 仅核对本人提供的主单详情，字段遮蔽或冲突转人工，不凭轨迹认定开单 | [best_order.py](../agent/agent/boyi_mcp/best_order.py) |
| V5/运单修改 | 预填主单号、收件人姓名或手机更正预览、原值比对 | 填号不回车，预览仅比对已打开的原单，不写修改框或保存 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| V5/运单补打 | 按主单定位补打记录 | 只查询，不生成面单、不打印或回写次数 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| V5/扫描综合查询 | 在扫描查询子页核对主单、统计本页可见扫描行 | 全部可见行须匹配，不代表全量，不登记扫描 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| V5/签收查询 | 按主单定位、读取可见签收状态和件数 | 只读，缺失件数不补零，不登记签收 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| V5/签收查询 | 联查指定的扫描、签收和回单页，核对件数与最新轨迹 | 只查指定主单及已打开的空结果页，页内状态不能代替交付凭证 | [boyi_mcp_page_checks.py](../agent/scripts/boyi_mcp_page_checks.py) |
| V5/回单管理 | 按主单定位、读取可见回单状态和张数 | 只读，不证明图片有效，不上传或审核 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |
| V5/本公司问题件处理 | 在“我是接收方”和“我是登记方”子页分别核对单票可见行及状态 | 仅核对本页，不读取全量收件箱，不回复或确认处理 | [boyi_mcp_forms.py](../agent/scripts/boyi_mcp_forms.py) |

## 已注册的原页处理和辅助查询

逐项取自 [原页处理分派表](../agent/agent/tms_runtime/scripts/original_page_processing.py) 的注册键。具体表单和按钮条件见[操作清点](original_page_processing_inventory.md)和[原页规则](../shared/original_page_actions.py)。处理动作须核实原站权限、当前状态及实际写后证据。融辉点选未查看的问题件可能写入已查看标记，不能当作无副作用的详情读取。

| 平台 | 所属页 | 动作 | 注册键 | 性质与限制 |
|---|---|---|---|---|
| 融辉 | 客服管理/收到问题件查询 | 标已查看 | `problem.mark_seen` | 处理 |
| 融辉 | 客服管理/收到问题件查询 | 转发 | `problem.forward` | 处理 |
| 融辉 | 客服管理/工单管理/工单接收方查询 | 响应 | `work_order.respond` | 处理 |
| 融辉 | 客服管理/工单管理/工单接收方查询 | 完结 | `work_order.finish` | 处理 |
| 融辉 | 客服管理/工单管理/工单接收方查询 | 催工单 | `work_order.urge` | 处理 |
| 融辉 | 客服管理/工单管理/工单接收方查询 | 申诉 | `work_order.appeal` | 涉及赔付或金额，交人工 |
| 融辉 | 投诉管理/被投诉方查询 | 回复 | `complaint_against.reply` | 处理 |
| 融辉 | 投诉管理/被投诉方查询 | 申诉 | `complaint_against.appeal` | 涉及赔付或金额，交人工 |
| 融辉 | 投诉管理/申诉登记 | 新增 | `appeal.create` | 涉及赔付或金额，交人工 |
| 融辉 | 投诉管理/投诉方登记 | 新增 | `complaint_filed.create` | 处理 |
| 融辉 | 投诉管理/投诉方登记 | 修改 | `complaint_filed.update` | 处理 |
| 融辉 | 投诉管理/投诉方登记 | 取消 | `complaint_filed.cancel` | 处理 |
| 融辉 | 投诉管理/投诉方登记 | 申诉 | `complaint_filed.appeal` | 涉及赔付或金额，交人工 |
| 融辉 | 投诉管理/投诉方登记 | 提交理赔材料 | `complaint_filed.claim` | 涉及赔付或金额，交人工 |
| 融辉 | 投诉管理/申诉登记 | 删除 | `appeal.delete` | 处理 |
| 融辉 | 运单管理/网点代取件业务 | 撤销 | `pickup.revoke` | 处理 |
| 融辉 | 运单管理/订单管理 | 接单 | `order.accept` | 收费或可能加收时交人工 |
| 韵达 | 快运工单系统/工单处理 | 立即响应 | `cssp.prompt_resp` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 首次回复 | `cssp.first_reply` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 回复处理 | `cssp.reply_handling` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 转至理赔 | `cssp.claim` | 涉及赔付或金额，交人工 |
| 韵达 | 快运工单系统/工单处理 | 结单 | `cssp.statement` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 延长时效 | `cssp.extend` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 转站点 | `cssp.turn_site` | 处理 |
| 韵达 | 快运工单系统/催单 | 回复 | `cssp_cui.reply` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 转人员 | `cssp.appoint` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 普通接单 | `cssp.receive` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 加急接单 | `cssp.urgent_receive` | 处理 |
| 韵达 | 快运工单系统/工单处理 | 整池接单 | `cssp.receive_all` | 处理 |
| 韵达 | 网点运营系统/调拨件确认 | 接单 | `transfer.accept` | 收费或可能加收时交人工 |
| 韵达 | 网点运营系统/调拨件确认 | 转单 | `transfer.transfer` | 处理 |
| 韵达 | 网点运营系统/调拨件确认 | 异常登记 | `transfer.abnormal` | 处理 |
| 韵达 | 网点运营系统/调拨件确认 | 延迟发货 | `transfer.delay` | 处理 |
| 韵达 | 网点运营系统/调拨件确认 | 转业务员 | `transfer.job` | 处理 |
| 韵达 | 网点运营系统/调拨件确认 | 回复 | `transfer.reply` | 处理 |
| 韵达 | 仲裁系统/仲裁查询 | 留言 | `arbitration.message` | 处理 |
| 韵达 | 仲裁系统/仲裁查询 | 继续申报 | `arbitration.redeclare` | 涉及赔付或金额，交人工 |
| 融辉 | 客服管理/收到问题件查询 | 联系人 | `problem.contact` | 辅助查询 |
| 融辉 | 客服管理/收到问题件查询 | 查网点 | `site.search` | 辅助查询 |
| 融辉 | 投诉管理/申诉登记 | 处理类型 | `appeal_form.process_types` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 查运单 | `complaint_form.bill` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 处理类型 | `complaint_form.process_types` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 类别 | `complaint_form.categories` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 类型 | `complaint_form.types` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 类型详情 | `complaint_form.type_info` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 附件科目 | `complaint_form.subjects` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 查重 | `complaint_form.existing` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 操作场 | `complaint_form.czc_site` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 围板箱编号 | `complaint_form.collars` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 被投诉网点 | `complaint_form.side_sites` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 网点 | `complaint_form.sites` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 部门 | `complaint_form.depts` | 辅助查询 |
| 融辉 | 投诉管理/投诉方登记 | 员工 | `complaint_form.employees` | 辅助查询 |
| 融辉 | 投诉管理/申诉登记 | 申诉类型 | `appeal_form.appeal_types` | 辅助查询 |
| 韵达 | 网点运营系统/调拨件确认 | 查网点 | `site.search` | 辅助查询 |
| 韵达 | 问题件系统/问题件查询 | 常用回复 | `problem.reply_often` | 辅助查询 |
| 韵达 | 快运工单系统/工单处理 | 人员 | `cssp.people` | 辅助查询 |
| 韵达 | 网点运营系统/调拨件确认 | 业务员 | `transfer.salesman` | 辅助查询 |
| 韵达 | 仲裁系统/仲裁查询 | 详情 | `arbitration_form.detail` | 辅助查询 |
| 韵达 | 仲裁系统/仲裁查询 | 类型 | `arbitration_form.types` | 辅助查询 |
| 韵达 | 仲裁系统/仲裁查询 | 类别 | `arbitration_form.categories` | 辅助查询 |
| 韵达 | 仲裁系统/仲裁查询 | 模块 | `arbitration_form.modules` | 辅助查询 |
| 韵达 | 仲裁系统/仲裁查询 | 责任部门 | `arbitration_form.duty_depts` | 辅助查询 |
| 韵达 | 快运工单系统/工单处理 | 普通待接数量 | `cssp.receive_count` | 辅助查询 |
| 韵达 | 快运工单系统/工单处理 | 加急待接数量 | `cssp.urgent_receive_count` | 辅助查询 |

## 融辉历史菜单

[2026 年 3 月 25 日快照](../agent/tms_docs/tms_index.md)按原索引保留分组下的叶子入口。云呼系统与客服记录查询当时共用页面。按钮列只摘取快照的短标签，可能混有字段或状态，不能直接推断读写性质。空白线索仍须查看原页。

| 菜单路径 | 当时的控件线索 | 快照依据 |
|---|---|---|
| 运单管理/运单录入 | 寄件人查询、收件人查询、保存当前勾选项、、 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/订单推送查询 | 查询时间范围、查询 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/订单管理 | 查询时间范围、查询、查询结果、撤销登记 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/运单基础资料修改 | 查询时间范围、查询 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/寄件运单查询 | 查询时间范围、查询、查询测试 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/派件运单查询 | 查询时间范围、查询 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/延迟扣款管理/延迟扣款申请 | 查询时间范围、查询、审核确认网点 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/延迟扣款管理/延迟扣款确认 | 查询时间范围、查询、审核确认网点、审核确认 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/主面单打印 | 查询时间范围、查询、打印模板、打印面单、打印预览 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/电子标签打印 | 查询时间范围、查询、打印面单、win7打印面单、打印面单-预览 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/回单打印 | 查询时间范围、查询、打印模板、打印回单、打印预览 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/子单绑定主单查询 | 查询 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/打印日志查询 | 查询时间范围、查询、打印网点、打印数据来源、打印类型、打印单类型 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 运单管理/运单数据修记录 | 查询 | [运单管理](../agent/tms_docs/waybill_management.md) |
| 扫描管理/收件扫描 | 上传 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/发件扫描 | 上传 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/到件扫描 | 上传 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/派件扫描 | 上传 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/收件-发件扫描 | 上传 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/到件-派件扫描 | 上传、上传-新 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/扫描记录查询 | 查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/到件预报查询 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/派件预报 | 查询时间范围、查询、打印模板、打印、打印预览 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/收件清单 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/发件清单 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/到件清单 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/留仓件清单 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/派件清单 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/对比监控/有到未发查询 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/对比监控/有发未到查询 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/对比监控/应到件查询 | 查询时间范围、查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/网点到离港时间 | 查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 扫描管理/网点到离港记录-新 | 查询、网点查询 | [扫描管理](../agent/tms_docs/scan_management.md) |
| 签收管理/签收录入 | 查询、提示：回车保存本地、上传 | [签收管理](../agent/tms_docs/sign_management.md) |
| 签收管理/签收查询 | 查询时间范围、查询 | [签收管理](../agent/tms_docs/sign_management.md) |
| 签收管理/是否签收查询 | 查询时间范围、查询 | [签收管理](../agent/tms_docs/sign_management.md) |
| 预付款管理/预付款账户管理 | 查询、新增 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/预付款余额查询 | 查询时间、查询 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/结算明细录入 | 保存 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/结算明细查询 | 预付款余额查询、明细查询、统计查询、查询 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/固定费用设置 | 查询、新增 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/预付款充值申请 | 查询、新增 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/预付款提现申请 | 查询、审核状态 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/预付款扫码充值 | 查询、新增 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/网商结算账户维护 | 查询、查询结果 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/代收货款查询结果 | 查询时间范围、查询、查询结果 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 预付款管理/代收额度明细查询 | 查询 | [预付款管理](../agent/tms_docs/prepayment_management.md) |
| 客服管理/工单管理/工单登记 | 查询时间范围、查询、查询结果、登记网点、响应超时、完结超时、新增、确认解决 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/工单管理/工单接收方查询 | 查询时间范围、查询、查询结果、登记网点、响应超时、完结超时、响应、完结 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/快件跟踪 | 按单号查询、查询、保存 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/快件跟踪新 | 按单号查询、查询、保存 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/费用调整/费用调整登记 | 查询时间范围、查询、、 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/费用调整/费用调整接收方查询 | 查询时间范围、查询、审核状态、确认、批量确认 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/公告查询 | 接收消息查询、已发送消息查询、查询 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/无头件登记 | 上传图片1、上传图片2、上传图片3、保存 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/无头件认领 | 查询、认领状态、认领、未认领、已认领 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/客服记录查询 | 查询时间范围、查询、登记网点、登记人 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 客服管理/云呼系统 | 查询时间范围、查询、登记网点、登记人 | [客服管理](../agent/tms_docs/customer_service_management.md) |
| 投诉管理/投诉方登记 | 查询时间范围、查询、查询结果、新增 | [投诉管理](../agent/tms_docs/complaint_management.md) |
| 投诉管理/被投诉方查询 | 查询时间范围、查询、查询结果、新增申诉 | [投诉管理](../agent/tms_docs/complaint_management.md) |
| 投诉管理/申诉登记 | 查询时间范围、查询、新增 | [投诉管理](../agent/tms_docs/complaint_management.md) |
| 回单管理/回单查询 | 查询时间范围、查询 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/寄方回单查询 | 收单日期查询（31天内）、查询 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/派方回单查询 | 收单日期查询（31天内）、查询 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/寄方回单跟踪 | 查询时间范围、查询、查询结果、登记、审核 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/派方回单处理 | 查询时间范围、查询、查询结果、登记、开单 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/围板箱管理 | 查询、库存查询 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/围板箱调拨发起 | 查询、明细查询、开单 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/围板箱调拨确认 | 查询、明细查询 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/寄方回箱跟踪 | 查询时间范围、查询、查询结果 | [回单管理](../agent/tms_docs/receipt_management.md) |
| 回单管理/派方回箱处理 | 查询时间范围、查询、查询结果、开单 | [回单管理](../agent/tms_docs/receipt_management.md) |

## 复查与补齐

在仓库根运行[离线清点脚本](../agent/scripts/tms_page_inventory.py)。业务映射按实现和权限人工核对，处理与辅助查询从分派表提取。新增原页入口时同步核对[菜单绑定](../agent/scripts/boyi_mcp_catalog.py)和[表单用途](../agent/scripts/boyi_mcp_forms.py)。同路径不同角色分别取证。对登录失败、不可见、菜单未加载、按钮权限未知等情况单独记录原因，不填空页面冒充采集成功。先查菜单、模板和按钮条件，再核实各状态下的操作、禁用原因、必填项、读写副作用和回读依据。禁止试点会写入的控件。仅在已有授权和真实业务条件下另做写入验收。

[实现复核表](../agent/scripts/tms_menu_review.json)保存判断依据和脱敏路径标识。`--format json` 在 `observed` 中提供 `path_id` 和 `implementation`。复查时逐路径记录原站所见（`origin`）和对照代码后的判断（`finding`）。按平台和完整路径匹配，相同路径的代码结论可跨账号复用，按钮及权限仍须逐账号核对。同名编号入口不套用路径结论。标识由平台及路径分段的紧凑 JSON 数组经 UTF-8 编码后计算 SHA-256，不包含账号或控件。新增菜单时先核实真实调用，再登记对应标识和入口数。更新已实现项时同步维护业务映射和依据文件。

```bash
python3.10 agent/scripts/tms_page_inventory.py
python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --format json
python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --control-notes outputs/boyi_mcp/control_notes.json --ronghui-controls outputs/boyi_mcp/ronghui_controls.json --local-report
```

用本次完整菜单重现复核时，可加 `--verify-review`。脚本在写报告前逐项核对复核表的路径和出现次数，遇到缺失、多余或新增的未映射入口即停止。导入融辉复查文件时还会校验逐页记录的摘要、账号统计及两两比较结果。局部核对或新一轮采集时省略该参数。

可选的 `--ronghui-controls` 只读取本机脱敏复查文件。根字段 `menu_captured_at` 对应首批菜单的时间，`checks` 中每条记录含 `scope`、`path_id`、带时区的 `checked_at`，以及可见、禁用、隐藏、遮挡标签和限制原因五个列表（`visible`、`disabled`、`hidden`、`obscured`、`limits`）。禁用标签必须可见，可见、隐藏和遮挡三类互斥。只有已正常显示、未见操作控件的说明页可加 `content_only: true` 并将五个列表都留空。复查应覆盖所导入的全部融辉入口，每个账号的路径须唯一。对不上账号、路径或批次时不写报告。没有此文件时省略该参数，脚本不会用历史汇总补齐当前账号的按钮。

`--evidence` 可重复，输入 UTF-8 脱敏 JSON，默认输出 Markdown。同一账号有多个同名同路径入口时，分别用 entry 字段指定 e1、e2 等合成编号。`scope` 用合成代号，`complete` 仅表示本页按钮是否全部核实，默认 false。仅有菜单时传空按钮列表并保留 false。勿传网址、账号、客户资料、票号、原始响应或凭据。实采文件限本机保存。`--local-report` 将逐页报告写入 `outputs/boyi_mcp/三平台页面与操作清单.md`。

可选的 `--control-notes` 仅供离线对照。补充文件用相同的 `captured_at`，将 `pages` 换成 `notes`。每条记录保留对应的 `platform`、`scope`、`path` 和已有的 `entry`，另填 `disabled` 和 `template_actions` 两个标签列表。前者只列实见控件中的禁用标签，后者只列模板中的控件标签。无补充文件时省略该参数。以下为虚构菜单示例。

```json
{"captured_at":"2026-12-24T09:00:00+08:00","pages":[
  {"platform":"best","scope":"scope1","path":["示例分组","示例页"],"actions":["查询"],"complete":false}
]}
```
