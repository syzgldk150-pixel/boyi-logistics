---
module: 三平台页面与操作清点
type: 业务接口索引
status: active
updated: 2026-12-29
---

# 韵达、百世、融辉页面与操作清单

本表整理了 101 条业务映射（融辉 53 条、韵达 34 条、百世 14 条）。原页处理模块另有 37 项处理动作和 28 项辅助查询。文末保留 71 个融辉历史菜单入口。同一功能可以同时出现于这三组，不能相加为页面数。目前没有覆盖三个平台全账号及不同业务状态的完整菜单和按钮证据，覆盖率待计算。

**权限边界**　资金变动、调价、承诺赔付、收费确认及最终开单均由人工操作。报价只读。改动可能触发重算运费、收到加收提示或收款金额不明时，暂停该票。能力清点结果不能用于授予 MCP 权限，菜单可见或有代码不代表允许执行或已经验收。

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

按登录账号分别记录 594 个菜单入口。95 个入口取得 368 个可见控件标签，其中 34 个在采集时禁用。同一入口内按标签去重，跨入口分别计数。未点选业务记录，未测试提交、领号、出纸或回写。未采到按钮的入口与依赖选行、弹窗、状态的操作仍待核。

| 平台 | 各账号入口数 | 平台内不同路径 | 有标签入口 | 可见标签 | 采集时禁用 |
|---|---|---:|---:|---:|---:|
| 融辉 | 59、108、107、63 | 127 | 38 | 130 | 0 |
| 韵达 | 135 | 134 | 35 | 165 | 10 |
| 百世 | 122 | 122 | 22 | 73 | 24 |

按完整菜单路径与现行代码、人工核对的别名及历史索引比较。同名多入口单列。337 个入口尚未映射，逐账号分组见本机报告。同一菜单可出现在多个账号下，部分能力也可能通过独立接口或页内按钮实现。

| 平台 | 代码同路径 | 候选关联 | 仅历史同路径 | 同名待核 | 未映射 |
|---|---:|---:|---:|---:|---:|
| 融辉 | 72 | 20 | 142 | 0 | 103 |
| 韵达 | 0 | 12 | 0 | 2 | 121 |
| 百世 | 0 | 9 | 0 | 0 | 113 |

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
| 韵达 | 运单管理/运单管理/批量开单查询 | 导入、打印子单、打印电子面单、上传、编辑、删除 | 按查询入口列出，写入动作须逐项核实 |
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

- 融辉另核对 209 份菜单对应的页面模板，共 825 个模板标签。模板标签单独计数，只有在界面上也看到的才计入可见控件。浏览器中抽查了一个网点账号，其他账号的按钮显示情况仍待核。中心运单查询、中心主面单打印、中心回单查询与网点入口分列。为避免自动领号，未打开运单录入。
- 韵达的 `客服系统/快件跟踪` 有两个不同去向。一个指向网点运营系统，另一个指向不同系统的运单明细页。按同名入口分别保留，不能共用按钮或套用同一查询能力。首页对账确认未处理，问题件查询页弹出提示，未取得该页按钮。
- 韵达[回单同步](../agent/agent/tms_runtime/scripts/receipts_sync.py)保留的派方地址指向派件运单管理。实际派件回单管理另有入口。同步任务已排除韵达派方，保持原页定位限制。
- 百世开单列表归入寄件清单。综合查询、运单补打、派件任务单均有打印线索，分别核对清单、主子单和任务单用途。部分内嵌报表未取得可靠的按钮标签。

保有本次脱敏菜单和补充记录的本机可按文末命令重建逐页报告。离线生成时不会登录原站。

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

```bash
python3.10 agent/scripts/tms_page_inventory.py
python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --format json
python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --control-notes outputs/boyi_mcp/control_notes.json --local-report
```

`--evidence` 可重复，输入 UTF-8 脱敏 JSON，默认输出 Markdown。同一账号有多个同名同路径入口时，分别用 entry 字段指定 e1、e2 等合成编号。`scope` 用合成代号，`complete` 仅表示本页按钮是否全部核实，默认 false。仅有菜单时传空按钮列表并保留 false。勿传网址、账号、客户资料、票号、原始响应或凭据。实采文件限本机保存。`--local-report` 将逐页报告写入 `outputs/boyi_mcp/三平台页面与操作清单.md`。

可选的 `--control-notes` 仅供离线对照。补充文件用相同的 `captured_at`，将 `pages` 换成 `notes`。每条记录保留对应的 `platform`、`scope`、`path` 和已有的 `entry`，另填 `disabled` 和 `template_actions` 两个标签列表。前者只列实见控件中的禁用标签，后者只列模板中的控件标签。无补充文件时省略该参数。以下为虚构菜单示例。

```json
{"captured_at":"2026-12-24T09:00:00+08:00","pages":[
  {"platform":"best","scope":"scope1","path":["示例分组","示例页"],"actions":["查询"],"complete":false}
]}
```
