---
module: 自动化插件平台
type: 维护入口
status: active
authority: canonical
owner: repository
updated: 2026-12-27
---

# 当前插件维护入口

现行功能使用 Service V2 独立 ZIP 和 Direct Invocation。Console、定时及飞书固定指令直接调用插件；自然对话由共用会话服务选择已授权能力。每次调用结束返回结果，不产生待领取任务。

新包和旧包通过同一组受限 MCP 工具执行。业务规则独立升级。见[页面挂载及工具调用示例](../docs/service_v2_developer_tooling.md#为既有页面添加功能)和[核心升级顺序](../../docs/mcp-execution.md)。

## 业务规则与 Host 的边界

逐项判断与新增插件写法见 [插件与主程序的边界](../docs/plugin_host_boundary.md)。

插件通过 Host 复用账号登录态、权限、定时、外部接口和结果存储，因此会依赖主系统提供的稳定能力。业务规则独立指筛选、分类、批次、文案和计算只由 ZIP 决定；Host 不再保存一份相同规则。已有能力和合同不变时，业务调整只需升级对应 ZIP；公共协议变化仍需核心更新。

扫描由插件生成 `batch_count/batch_plan_sha256`。Host 将其绑定到同一次预览和确认，不按自己的默认批量重建计划；插件在首个写入前重读来源并复核计划，Host 核验实际提交和独立账本回读。详细合同见[平台手册](../../docs/plugin-platform-v2.md#只读预览与未启用定时)。

扫描 2.0.5 需要配套支持 `skip_station_errors` 的核心。先暂停扫描实例并排空调用，再发布核心、升级原实例 ZIP，核对版本和账号后恢复原入口。未声明该参数的旧包仍采用原本的选站失败处理。新包按批核对实扫、已签收或今日已扫、选站异常三类子单，飞书逐条列出选站异常。详见[扫描业务规则](../docs/agent_automation/module_overview.md#扫描和候选预览的规则归属)。

自提和分批预览显式返回 `selection_limit`（当前分别 250、90）。Host、飞书和后台消费同一值；缺失时拒绝确认并要求更新插件、重新读取。正式问题件查询显式提交单号、类型、责任方、说明摘要和顺延标志，后续写入必须与已绑定计划一致；业务文案及类型规则只在包内维护。

分批分类唯一源码为 `split_pending_problem_upload_v2/payload/split_rules.py`。打包器将它装入分批和到货统计各自的独立 ZIP；修改规则须构建、测试并升级两个包。统计提交已分类快照和完整表格行，Host 原样保存并做独立新鲜回读，不从统计行再次生成分批判断。分类结果为零时仍提交表头并清理旧投影。

`tests/test_plugin_business_boundary.py` 在冻结 Host 上执行真实隔离 ZIP，覆盖改变自提或分批上限、问题件说明和分批分类后的行为，以及空结果清理；UI 回归覆盖超量阻止及重新选择。测试变体不作为生产安装包。

### 空结果与目标清理

到货清单、到货统计、站点寄件、扫描和每日寄件各自判断来源是否完整。只有读取成功、分页完整且能证明结果为零时，才按对应插件的约定清理本次日期和范围内的旧数据。表格按约定保留表头。核验写入目标和零条结果后，才能报告 `no_data_cleared`。读取失败、来源缺失或分页未完成时不得按零条清理。写入结果未知时先核验目标，不自动重放。

### 显式计划协议的协同升级

宿主与自提、分批、到货统计包之间的协议发生变化时，先核对受影响的实例、包版本、账号和定时，保留匹配的原包与核心回滚材料。由管理员暂停受影响实例，待在途调用排空后发布核心，再逐实例升级 ZIP。回读版本、代次和绑定后恢复原启用与定时状态。失败时先恢复兼容组合，再决定是否启用。安装、只读预览和真实写入分别核验。

## 插件清单

名称取自各包 `manifest.json`；版本以 `manifest.json` 为准，线上是否安装、启用及定时以后台实例为准。新增或退役插件时同步维护本表。

| 插件 ID | 名称 | 管理入口 | 说明文档 |
|---|---|---|---|
| `transport_desk_v2` | 运输待办复核 | 后台手动试算，或工作台按已审核的实例和包摘要调用。仅对脱敏事实给出建议 | [运输工作台](../../docs/transport_automation.md) |
| `warehouse_tracking_v2` | 仓库货物追踪 | 后台“自动化”，启用后进入“监控查询 → 卸车追踪” | [操作与复核](../../docs/warehouse_monitor.md#卸车追踪) |
| `sync_scan_codes_v2` | 扫描 | 后台“自动化” | [平台手册](../../docs/plugin-platform-v2.md#只读预览与未启用定时)、本目录 `CLAUDE.md`“扫描” |
| `sync_arrival_stats_v2` | 统计到货数据 | 后台“自动化” | [插件说明](sync_arrival_stats_v2/README.md) |
| `sync_arrive_list_v2` | 到货清单 | 后台“自动化” | [Agent 自动化](../docs/agent_automation/module_overview.md) |
| `sync_site_send_list_v2` | 网点出港清单 | 后台“自动化” | [Agent 自动化](../docs/agent_automation/module_overview.md) |
| `sync_delivery_status_v2` | 查询并更新签收状态 | 后台“自动化” | [Agent 自动化](../docs/agent_automation/module_overview.md) |
| `sync_daily_send_orders_v2` | 获取当日寄件数据（融辉） | 后台“自动化” | [寄件查询](../../docs/direct_waybill_query.md) |
| `sync_yunda_send_waybills_v2` | 韵达寄件运单同步 | 后台“自动化” | [寄件查询](../../docs/direct_waybill_query.md) |
| `sync_yunda_dispatch_forecast_v2` | 韵达应派预报 | 后台“自动化” | [Agent 自动化](../docs/agent_automation/module_overview.md) |
| `sync_ronghui_route_status_v2` | 融辉在途轨迹刷新 | 后台“自动化” | [寄件查询](../../docs/direct_waybill_query.md#融辉在途轨迹2026-10-15) |
| `sync_daily_should_sign_v2` | 每日应签 | 后台“自动化” | [身份与业务规则](../../docs/identity_and_unified_chat.md)、本目录 `CLAUDE.md`“每日应签” |
| `sync_self_pickup_should_sign_v2` | 自提部每日应签 | 后台“自动化” | [自提部每日应签](../docs/self_pickup_daily_sign.md) |
| `self_pickup_problem_upload_v2` | 自提到货问题件 | 后台“自动化” | `../CLAUDE.md`“分批及有发未到问题件” |
| `split_pending_problem_upload_v2` | 分批及有发未到问题件 | 后台“自动化” | `../CLAUDE.md`“分批及有发未到问题件” |
| `clockin_daxiang_v2` | 网点打卡-大祥站 | 后台“自动化” | [插件说明](clockin_daxiang_v2/README.md) |
| `clockin_daxiang_s_v2` | 网点打卡-大祥 S 站 | 后台“自动化” | [插件说明](clockin_daxiang_s_v2/README.md) |
| `r7_vehicle_checkin_v2` | R7车线每日打卡 | 后台“自动化” | [R7 车线打卡](../docs/r7_vehicle_checkin.md) |
| `quote_prices_v2` | 三平台价格查询 | 后台“自动化”（飞书与录单页共用实例） | [三平台报价](../docs/three_platform_quote.md) |
| `customer_problem_auto_reply_v2` | 客服问题件自动回复 | 后台“自动化”（默认停用，可选每隔几分钟） | [客服系统](../docs/customer_service/module_overview.md#阶段-4授权自动处理l3)；1.1.0 起可调整处理流程（[阶段 5](../docs/customer_service/module_overview.md#阶段-5处理流程可调整试点)）；1.2.0（2026-12-04）实时读原平台、每条飞书通知，需主程序含迁移 101；1.2.1 设置页多个账号改为勾选列表；1.2.2 设置页不再提交处理流程（原样保留，在卡片“处理流程”里改）；1.2.3（2026-12-06）定时可选每隔几分钟并设运行时段 |
| `auto_accept_ronghui_orders_v2` | 融辉订单自动接单 | 后台“自动化”（定时默认关闭，可选每隔几分钟） | [消息监控说明](../../docs/monitoring_messages.md#后台自动接单2026-12-02) |
| `auto_accept_yunda_transfers_v2` | 韵达调拨件自动接单 | 后台“自动化”（定时默认关闭，可选每隔几分钟） | [消息监控说明](../../docs/monitoring_messages.md#后台自动接单2026-12-02) |
| `auto_respond_ronghui_work_orders_v2` | 融辉工单自动响应 | 后台“自动化”（回复内容必填，定时默认关闭，可选每隔几分钟） | [消息监控说明](../../docs/monitoring_messages.md#工单自动响应2026-12-04) |
| `auto_respond_yunda_work_orders_v2` | 韵达工单自动响应（接单、立即响应、飞书和微信提醒） | 后台“自动化”（固定响应语，首次回复由人工处理，定时默认关闭） | [消息监控说明](../../docs/monitoring_messages.md#工单自动响应2026-12-04) |

## 源码归属

各包的服务入口以 `manifest.json` 为准。大多数业务编排位于对应包的 `payload/action.py`，每日应签的采集、计算与表格渲染位于 `sync_daily_should_sign_v2/payload/business/`。融辉网点打卡两包由 `payload/plugin.py` 定义站点和插件身份。打包器装入 `_shared/service_main.py` 和 `_shared/clock_runtime.py` 作为入口和共同实现，没有独立的 `payload/action.py`。公共包内结果协议位于 `_shared/result.py`。

构建器 `_shared/build_zip.py` 只从当前插件及明确的共享协议文件取源码。共享的原页字段协议位于仓库根 `shared/ronghui_customer_problem_fields.py`，由 Host 和 ZIP 同源引用；修改这些公共协议仍需要核心更新。`_shared/` 的改动也须检查所有受影响包。

分批问题件登记成功后，分批插件向 Host 显式提交 `upload_complete/before_cutoff/postpones_sign` 判断。Host 校验类型、身份和持久化回读，缺少判断时拒绝写入。顺延规则取自每日应签包内的 `problem_event_flags`，由构建器装入对应 ZIP。修改共享规则须核对并升级受影响的包，不能让 Host 再维护一份类型清单或截止时间。

每日应签 2.3.1 按 R13 截至今天的全部未签收单匹配累计到货快照。插件把同一份普通表的行序、十二列、底色及今日应签、今日免责、未到应签日、自提分类写入应签台账。`future` 表示未到应签日，已到货且符合派送条件的票可提前接单。司机派送功能依赖新版主插件和配套核心，完成首次成功发布后核对后台与手机。自提部独立报表无须变更。升级主插件时须绑定邵阳大祥S站融辉账号，供 `daily_sign_tms.read_problems` 核对当日登记并标红。扫描默认每批 200 单。各插件现行规则见本目录 `CLAUDE.md`，每日应签协议详见[业务说明](../../docs/identity_and_unified_chat.md)。

自提部每日应签 `sync_self_pickup_should_sign_v2` 复用 R13 清单、累计统计和十二列布局，保留原黄色提醒，不查询融辉问题件，仅输出实例绑定的“自提部应签明细”电子表格，不写原每日应签的全局台账或多维表。账号、资源、隔离边界及打包验证见[维护手册](../docs/self_pickup_daily_sign.md)。

各插件当前版本以其 `manifest.json` 为准；线上安装版本和执行结果以后台真实实例记录为准，不从目录名推断。

融辉/韵达寄件 2.1.0 统一“录单运费”字段，并向宿主提交独立的录单成本、客户运费、代收货款、到付款、地址与回单字段。两包与核心/迁移 060 协同升级，先暂停对应实例并排空调用，更新核心和 ZIP 后恢复原账号、资源、启用状态与定时。飞书按原记录 ID 更新，保留非托管列及附件；字段来源、历史回填和原页枚举见[寄件字段与金额](../../docs/direct_waybill_query.md#寄件字段与金额2026-10-14)。

融辉/韵达寄件 2.2.0 在原有同步后把当天数据写成 Excel 存到 NAS `寄件数据/融辉寄件|韵达寄件/<日期>.xlsx`（两个融辉实例合在一张表，按宿主填写的“来源网点”各自替换），需配套含 `export_workbook` 的核心版本；规则见[寄件数据查询](../../docs/direct_waybill_query.md#每日寄件-excel-存-nas2026-11-24)。

融辉/韵达寄件 2.2.1 只改设置页：日期改为日历选择并在保存时校验 `YYYY-MM-DD`（以前能存进 `2026/10/24`，韵达实例因此从 10-31 起每天失败），开关的默认值按说明里的“默认开启/默认关闭”显示（2.2.0 的“写入 NAS”在从未保存过的实例上显示为关闭，一保存就被关掉），业务代码不变，不依赖核心版本。

共享设置页 `_shared/settings.js` / `settings.css` 随各包 ZIP 打包，改动只在该包下次升级时生效。字段中文名写在 `settings.js` 的名称表里；开关默认值写在字段说明里（“默认开启”“默认关闭”），因为 Host 的设置 Schema 检查不接受字段上的 `default`、`format` 或自定义键；名称以 `_date` 结尾的文本字段显示为日历选择；分页、批量和“历史配置保留”等参数折叠在“高级设置”。设置页以桥接客户端 2 自报身份，保存最多等 150 秒，版本冲突时提供“载入最新设置”，并向宿主报告页面高度。

[统一开单](../../docs/unified_waybill_order.md)复用现有实例读取当次报价、分配送方式的加收原文与特殊服务。报价包只读，升级后旧选择必须重查。

三平台报价 `quote_prices_v2` 使用通用账号 HTTP 与最小账号业务上下文；地址解析、产品选择和金额计算只在 ZIP 内。飞书与 Console 共享实例，系统工具报价入口已退役。使用及安装说明见[三平台报价](../docs/three_platform_quote.md)。

融辉在途轨迹 `sync_ronghui_route_status_v2` 用实例选择的融辉账号经通用 `http.request` 批量读取快件跟踪，经宿主 `connector.boyi.ronghui_route_projection@1` 写回未签收单的状态文本；需配套含该 Connector 的核心版本。规则与验证见[寄件数据查询](../../docs/direct_waybill_query.md#融辉在途轨迹2026-10-15)。打包与 R7 相同，使用 `scripts.service_v2_plugin package`。

融辉财务统计查询插件 `sync_ronghui_finance_statement_v2` 已随迁移 067（2026-11）删除；财务模块重建为总账后，财务连接器按 [财务模块说明](../docs/finance_module.md) 的标准流水契约提交数据。

## 测试与升级

仓库根目录使用 Python 3.10：

```bash
PYTHONPATH=agent:. PYTHON_DOTENV_DISABLED=1 python -m scripts.plugin_maintenance describe sync_scan_codes_v2
PYTHONPATH=agent:. PYTHON_DOTENV_DISABLED=1 python -m scripts.plugin_maintenance test sync_scan_codes_v2
PYTHONPATH=agent:. PYTHON_DOTENV_DISABLED=1 python -m scripts.plugin_maintenance package sync_scan_codes_v2 --output .task_tmp/scan.zip --report .task_tmp/scan-report.json
```

上述命令只适用于 `agent/scripts/plugin_maintenance.py` 中 `PLUGIN_TESTS` 收录的插件。`describe` 列出该包的测试节点，未知 ID 会被拒绝。未收录的插件先按各自说明运行专项测试，再使用对应打包器。例如 [R7 车线每日打卡](../docs/r7_vehicle_checkin.md)和[三平台报价](../docs/three_platform_quote.md)使用 `scripts.service_v2_plugin package`，[自提部每日应签](../docs/self_pickup_daily_sign.md)使用 `service_v2_plugins._shared.build_zip` 装入共享规则。

页面接口、参数及核验规则由插件维护，通过通用 `http.request` 复用账号登录态，详见[通用账号请求](../docs/plugin_account_http.md)。超级管理员上传经验证的 ZIP 安装插件，现有实例通过升级入口保留配置和入口。真实隔离 ZIP、MySQL 和两类飞书表回读测试见 `tests/test_daily_sign_v2_packaged_protocol.py`。

## 发布边界

核心发布只复制 `../scripts/release_scope.py` 显式列出的包、`_shared/` 与根说明文件；新增包必须同时加入该清单（`tests/test_release_scope.py` 核对清单与目录一致）。V1 动作包、迁移材料和 `agent/legacy/` 已于 2026-10 删除；已执行 SQL 仅用于解释历史事实。
