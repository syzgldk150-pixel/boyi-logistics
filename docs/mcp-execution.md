---
module: 主程序 MCP 工具与业务插件
type: 架构与验收
status: active
authority: canonical
owner: repository
updated: 2026-12-27
---

# 主程序 MCP 工具与插件热更新

日常使用仍从原后台页面进入。单次查询、录入、导出和回放由主程序的工具执行。业务插件决定分批、筛选、分类、复核和下一步操作。已有工具和合同能满足需求时，管理员可以在“自动化”安装、更新、停用和卸载 ZIP，主程序持续运行。新增底层能力、改动数据库或更换公共协议仍需先发布配套核心。

## 从页面到实际操作

| 调用者 | 入口和执行范围 | 结果核验 |
| --- | --- | --- |
| 浏览器 | 路由从[页面工具表](mcp-page-tools.md)选定工具。登录人和 HTTP 响应流留在 Console。页面不能提交任意工具名 | 先检查页面权限，工具再按原业务检查表单、对象、账套与账号。页面可直接返回 HTML、文件、数据或操作回执 |
| Console 调用 Agent 的业务工具 | 由受信后端签名 `POST /internal/v1/mcp/business/{operation}`，路径、请求体、操作名及调用身份一起核对 | 仅接受有请求编号的单条 JSON-RPC 2.0 `tools/call`。核对返回编号、错误标志及结构化结果。绑定的输入与结果必须通过工具校验 |
| [客户共享补图](receipt_share.md) | Agent 在进程内用只读任务身份执行 `tools/call`。与后台共用 `business.waybill-photos` 和 `business.receipt-attachment-image`，仅本任务另有 `business.receipt-public-image` | 核对匹配运单的平台和单号后逐张绑定来源，保留图片白名单、账号占用和发布排空。任务无管理员角色，不开放新的 HTTP 或私网客户端工具 |
| V2 ZIP | 沙箱用 SDK 提交 `tools/call` 或原能力请求。代理按包合同和本次授权投影到已审核工具 | 校验服务版本、操作、角色、调用次数、具体实例与证据。读写限制、预览、提交与回读由 Host 执行 |
| 私网 MCP 客户端 | 仅按[独立接入说明](boyi_mcp.md)访问精确的 `/mcp` | 独立核对人员、设备、客户端、平台和工具授权。只有[运输工作台](transport_automation.md)用到的特定插件操作可绑定实例与包摘要。新增内部工具不会扩大外部授权 |

[工具执行器](../shared/mcp_execution.py)以 MCP SDK 类型和 JSON Schema 注册已知名称，提供受限的工具列表与同步、异步调用。Console、Agent 和沙箱代理分别持有各自允许的投影。上下文与业务参数分开，页面身份、登录态和插件授权不能由参数覆盖。没有将整份内部目录发布成通用 HTTP 入口。

[统一开单](unified_waybill_order.md)使用 `page.post.waybill_order` 和仅本人可达的 `business.waybill-order`。相机用 `page.post.waybill_order_camera` 作电脑端配对。运单工具不开放旧业务路径、通用客户端或插件代确认。

早期内部客户端使用的 `/internal/v1/business/{operation}` 暂时保留。兼容入口将原参数转成同一项 MCP 工具请求，复用身份、参数和结果检查。新版 Console 只向 MCP 业务地址发起请求，调用失败时不会改走兼容入口。

浏览器端不需要持有 MCP 凭据。页面的业务入口由 [PageTool](../console/services/page_tools.py) 统一调度。会话校验、重定向、错误响应、静态资源、隔离原页的代理传输和影音字节传输沿用专用通道。后台管理、上传和流式响应保留各自的底层传输协议。原始视频不经业务工具上传。查单、签发受控回放入口和插件管理动作都先经过页面工具。

同一项业务能力只有一份实际处理逻辑。例如按单查扫码时间，页面与仓库插件都用 `business.warehouse-scan-times`。页面从当前会话取得权限，插件从已启用实例的授权取得权限。插件还用 `business.warehouse-events` 分页读取事件，按同一版本合并证据。入口和校验分别见 [Agent 组合根](../agent/business_composition.py)、[仓库适配器](../agent/plugin_core_adapters/warehouse.py)和[工具合同](../shared/warehouse_tools.py)。

## 读取自动化列表和切换插件

页面先显示加载状态，完整打开时在样式表之前运行随版本打包的列表读取脚本。通过页签打开时复用同一个脚本文件。两条路径都用当前管理员会话读取一次实时列表。加载期间不挂载插件按钮，不展示旧任务数量。

Console 仍按管理员、角色及查询条件隔离请求。Agent 对每次请求单独验证签名、会话类型和管理员权限。只有同一服务、相同角色、相同渠道和相同模块的管理目录摘要，才可在 90 毫秒内组成一次只读查询。摘要不含调用者信息和可选账号资源列表。开始读取数据库之前关闭本批次，后到的请求始终读取新快照。查询完成后不保留结果。资源刷新、执行、配置写入和插件生命周期操作都不参加合并。

- 若卸载或升级与读取重叠，Console 丢弃变化前的目录，显示提示并重新读取。没有旧按钮可用。权限拒绝不重试。
- 设置保存后，原来已启动的任务可以继续收尾。插件切换未完成时，已有运行状态可查看，新的运行保持禁用。切换完成后重新读取列表即可执行。
- [并发和权限测试](../tests/test_mcp_catalog_summary.py)覆盖不同角色、不同模块、取消、失败恢复以及读取中到达的新请求。[浏览器验收说明](../tests/v32_acceptance/environment.md)列出读写故障、真实控件和耗时的核验方式。

## 识别失败并避免重复提交

- 成功查询无匹配时显示无数据。查询失败或部分失败时返回原因，保留已核实部分和缺口。金额字段缺失时不补成零。
- 权限或工具不可用、参数不符、响应无法核验分别报告。已下线或已换版的按钮必须重新取得当前入口。
- 写请求复用本次操作的稳定编号。以扫描为例，插件提供批次、预览和计划摘要，主程序绑定本人确认、实例、代次及具体目标。提交后用独立结果核验。通信中断、结果不完整或无法确定是否已经写入时先查执行记录和源系统，禁止自动重发。
- 现有包使用的 `service.invoke`、账号 HTTP、浏览器和存储授权继续有效。代理将声明过的动作解析为 MCP 工具。工具缺失、合同不匹配、授权不足时拒绝调用，不改走旧接口。

## 安装前检查

在项目根目录使用锁定的 Python 3.10 环境。下列检查只在本机验证包与已审核的宿主能力映射，不登录业务系统，不执行真实提交。

~~~bash
PYTHONPATH=.:agent python -m scripts.check_mcp_plugins
PYTHONPATH=.:agent python -m scripts.check_mcp_plugins /path/to/installed-version.zip
~~~

无参数时按 [release_scope.py](../agent/scripts/release_scope.py) 构建源码仓库内的包。带参数时可以逐份核对待安装的本地 ZIP。检查输出的包名、版本、SHA-256、能力与工具读写类型。还应通过后台核对实际安装实例、账号、配置版本、依赖、定时与开关。独立上传的 ZIP 和多实例数量只能从目标环境确认。依赖第三方插件的包还需在匹配的实例环境核对实际提供方。

在 `08c1f07a` 中，兼容基线为 `53d734f8` 的 22 个已有包。离线对照确认旧包字节和工具映射保持一致。新增 `warehouse_tracking_v2` 后共有 23 个仓库内包。在隔离环境中，23 个包均可启动并通过宿主代理调用工具。沿用原业务条件，未强行触发日常流程不需要的操作。[接口兼容测试](../tests/test_mcp_legacy_connectors.py)单独验证应签来源范围、平台描述和寄件多维表清理工具。[打卡测试](../tests/test_clockin_daxiang_service_v2_packages.py)从手动和定时入口验证两次提交的回读。所有对外写入均使用测试端口或模拟平台。

本轮新增 `transport_desk_v2`，合计 24 个源码包。`auto_accept_ronghui_orders_v2` 和 `auto_accept_yunda_transfers_v2` 升至 1.0.2，可能加收或费用不明时交人工。自动响应、接单与私网客户端共用核心的防重检查。新插件无业务写入能力，按[私网工具清单](mcp-client-tools.md)授权后，主程序仍要复核真实来源再执行。先完成核心配套与迁移，再核实实际安装的插件版本和绑定摘要。

## 核心升级与回退顺序

1. 先保存版本、实例清单和未完成写入，核对两个锁文件、共享模块和发布范围。按[双槽发布手册](../agent/deploy/slots/README.md)准备配套 Agent 和 Console。新旧业务传输不能混搭，禁止失败后改投另一版本。
2. 按原流程备份并应用增量迁移。迁移 [138](../agent/migrations/138_warehouse_events.sql) 新建仓库事件与同步状态表。核对 Agent 读取、Console 接入写入和设备签名配置。仓库业务未启用时基础查单与录像仍可用。后续依次核对 [139 订单跟进](../agent/migrations/139_mcp_transport_watches.sql)、[140 客户端控制](../agent/migrations/140_mcp_client_controls.sql) 和 [141 自动处理防重](../agent/migrations/141_automatic_service_claims.sql)。第 141 号表由定时插件与私网客户端共用，即使未启用私网工作台，已有接单和工单自动响应也需要这张表。
3. 切换前核对已安装解释器和所有启用实例的准备状态。已复现的故障是旧安装的 Python 环境仍指向已经退役的 Agent 虚拟环境。仅在受信布局且复制的解释器通过校验时使用系统基座。未知路径、不同解释器或不完整安装必须阻断并核实，不能放宽校验。详见[插件解释器与双槽切换](plugin-platform-v2.md#插件解释器与双槽切换)。
4. 在配套核心上检查现有实例、基础查询和只读预览，再安装新插件。修改业务规则时升级原实例，核对设置与版本后再恢复之前的入口。已开始的调用按绑定版本收尾。停用或卸载前处理依赖、在途执行和待核验写入。
5. 单个插件异常时先停用，保留运行记录与现场证据，按平台升级约束换回已验规则。核心异常时按双槽手册成对切回可用版本。保留新增表、事件及写入台账，未确认写入不得重放。仓库端可独立停止采样与同步，不动录像服务。

以上为切换步骤。源码提交不会安装 ZIP、启动采样、迁移线上数据库或切换线上服务。生产故障归因还需要当时的实例版本、脱敏错误码及目标槽预检记录。

## 如何复验

| 验证点 | 可重复的用例 |
| --- | --- |
| 页面路径、权限、工具映射与路由直连检查 | [逐页矩阵](../console/tests/test_mcp_page_inventory.py) |
| 内部传输与失败区分 | [MCP 调用](../tests/test_mcp_execution.py)、[签名业务入口](../agent/tests/test_direct_business_http.py)、[业务约束](../agent/tests/test_direct_business_services.py) |
| 客户共享补图、图片来源、隔离与去重 | [任务工具](../tests/test_receipt_share_composition.py)、[共享刷新](../tests/test_receipt_share_refresh_mysql.py) |
| 原有 ZIP、切换 Python 环境与授权 | [沙箱](../tests/test_plugin_venv_home.py)、[代理](../tests/test_automation_plugin_broker_security.py)、[冻结宿主](../tests/test_plugin_business_boundary.py) |
| 同一运行进程热装、升级、停启、卸载 | [实例生命周期](../tests/test_direct_plugin_invocation_mysql.py)、[页面入口](../console/tests/test_page_extension_browser.py) |
| 可重复收货证据、查询、移位与停用 | [仓库联调](../tests/test_warehouse_mount_mysql.py)、[设备验收](warehouse_tracking.md#验证) |

另见[插件写法](../agent/docs/service_v2_developer_tooling.md)和[监控查询](warehouse_monitor.md)。现场模型、画面与校准结果保留在本机，仓库只收录通用实现和虚构测试资料。
