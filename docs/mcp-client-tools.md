---
module: 私网客户端授权清单
type: 工具索引
status: active
updated: 2026-12-31
---

# 私网客户端工具授权表

管理员在「系统管理 → 后台账号管理 → MCP 客户端」核对当前客户端。下表列出代码允许配置的 59 项，包含 43 项只读和 16 项执行。登记跟进、停止跟进等改变本地状态的工具也按执行管理。最终可用范围还取决于客户端、人员、平台、实例、站点及实时权限。后台页面工具和本机浏览器工具不在此表。

**授权方法**　只选任务所需的工具，从最后一列逐级补齐依赖。每种涉及的插件只绑定一个已审核实例及允许的包摘要。例如给跟进订单授权时还须允许登记、状态查询和查轨迹。给查轨迹授权不会自动获得跟进能力。空缺的插件栏表示无需配置私网项目绑定，仍须满足该工具的人员与业务条件。

[本人草稿](boyi_mcp.md#仅转交本人草稿)使用独立客户端，同时授权 `stage_order_draft` 和 `inspect_order_draft`，不能混入其他工具或插件。交接只新建或核对本人的草稿，不询价、不操作原站。

详见[运输工作台与操作边界](transport_automation.md)及[私网接入](boyi_mcp.md)。[一致性检查](../tests/test_boyi_mcp_plugin_bridge.py)逐行核对下表和服务端清单。

| 后台名称 | 工具 | 权限 | 需要的插件 | 直接依赖 |
|---|---|---|---|---|
| 整理开单草稿 | `prepare_waybill_draft` | 只读 | — | — |
| 核对运单修改资料 | `precheck_waybill_update` | 只读 | — | — |
| 核对面单打印条件 | `precheck_waybill_print` | 只读 | — | — |
| 核对签收条件 | `precheck_delivery_sign` | 只读 | — | — |
| 核对回单要求 | `precheck_receipt` | 只读 | — | — |
| 查询物流轨迹 | `query_tracking` | 只读 | — | — |
| 批量查询物流轨迹 | `batch_query_tracking` | 只读 | — | `query_tracking` |
| 查询回单 | `query_receipts` | 只读 | — | — |
| 查询签收与回单图片数量 | `query_delivery_photos` | 只读 | — | — |
| 检查原站面单能否生成 | `inspect_print_label` | 只读 | — | — |
| 查询客户联首打状态 | `query_waybill_print_status` | 只读 | — | — |
| 批量查询客户联首打状态 | `batch_query_waybill_print_status` | 只读 | — | `query_waybill_print_status` |
| 检查交付凭证 | `inspect_delivery_proof` | 只读 | — | — |
| 批量检查交付凭证 | `batch_inspect_delivery_proof` | 只读 | — | `inspect_delivery_proof` |
| 首次打印融辉客户联 | `print_waybill_once` | 执行 | — | `query_waybill_print_status` |
| 批量首打融辉客户联 | `batch_print_waybill_once` | 执行 | — | `print_waybill_once`、`query_waybill_print_status` |
| 按凭证签收并按需上传回单 | `process_delivery_proof` | 执行 | — | `inspect_delivery_proof` |
| 批量按凭证签收并按需上传回单 | `batch_process_delivery_proof` | 执行 | — | `inspect_delivery_proof`、`process_delivery_proof` |
| 复核融辉应签任务 | `inspect_delivery_case` | 只读 | `transport_desk_v2` | `inspect_delivery_scans`、`review_delivery_day`、`verify_delivery_evidence` |
| 核对到货与放货状态 | `inspect_delivery_scans` | 只读 | — | — |
| 查询发件扫描回执 | `inspect_dispatch_scan` | 只读 | `sync_scan_codes_v2` | — |
| 查询签收联打印状态 | `inspect_driver_print_job` | 只读 | — | — |
| 查询取件接单回执 | `inspect_pickup_acceptance` | 只读 | `transport_desk_v2` | `query_service_exceptions` |
| 核对回单归档状态 | `inspect_receipt_archive` | 只读 | — | — |
| 查询催派响应回执 | `inspect_service_acknowledgement` | 只读 | `transport_desk_v2` | `query_service_work_orders` |
| 核对单条问题件详情 | `inspect_service_problem` | 只读 | — | `query_service_problems` |
| 核对本人草稿交接 | `inspect_order_draft` | 只读 | — | — |
| 查看本人登记的订单进度 | `inspect_transport_order` | 只读 | `transport_desk_v2` | — |
| 查看本人登记的订单清单 | `list_transport_orders` | 只读 | `transport_desk_v2` | `inspect_transport_order` |
| 预览融辉发件扫描 | `preview_dispatch_scan` | 只读 | `sync_scan_codes_v2` | — |
| 查询承运商网点 | `query_carrier_sites` | 只读 | — | — |
| 查看账号原站报表清单 | `list_platform_reports` | 只读 | — | — |
| 查询指定账号原站报表 | `query_platform_report` | 只读 | — | `list_platform_reports` |
| 查询原站预付款账单与余额 | `query_prepayment_bills` | 只读 | — | — |
| 查询投诉、申诉与仲裁 | `query_service_cases` | 只读 | — | — |
| 查询异常与待接单 | `query_service_exceptions` | 只读 | — | — |
| 查询问题件 | `query_service_problems` | 只读 | — | — |
| 查询待处理工单 | `query_service_work_orders` | 只读 | — | — |
| 读取历史试算结果 | `read_quote_estimate` | 只读 | — | — |
| 查询三平台实时报价 | `request_route_quotes` | 只读 | `quote_prices_v2` | — |
| 查看融辉今日应签清单 | `review_delivery_day` | 只读 | `transport_desk_v2` | `inspect_delivery_proof` |
| 交叉核对回单记录与图片数量 | `review_receipt_evidence` | 只读 | — | `precheck_receipt`、`query_delivery_photos`、`query_receipts` |
| 检查当天客服待办与资金提示 | `review_service_day` | 只读 | `transport_desk_v2` | `query_service_cases`、`query_service_exceptions`、`query_service_work_orders` |
| 核对当天原站寄件清单 | `review_shipping_day` | 只读 | `transport_desk_v2` | — |
| 跨平台核对运输状态 | `run_transport_checks` | 只读 | — | `query_tracking` |
| 按正式主单号核对百世订单 | `verify_best_issued_order` | 只读 | — | `query_tracking` |
| 核对交付原图与条码 | `verify_delivery_evidence` | 只读 | — | — |
| 接受融辉订单或韵达调拨件 | `accept_pickup_order` | 执行 | `transport_desk_v2` | `inspect_pickup_acceptance`、`review_service_day` |
| 响应融辉普通催派工单 | `acknowledge_service_work_order` | 执行 | `transport_desk_v2` | `inspect_service_acknowledgement`、`review_service_day` |
| 归档已核实的回单 | `archive_verified_receipt` | 执行 | — | `inspect_receipt_archive` |
| 停止跟进登记订单 | `cancel_order_watch` | 执行 | `transport_desk_v2` | `inspect_transport_order` |
| 关联人工开单后的正式运单 | `follow_transport_order` | 执行 | `transport_desk_v2` | `inspect_transport_order`、`query_tracking`、`register_transport_order` |
| 处理应签任务及回单 | `process_delivery_case` | 执行 | `transport_desk_v2` | `inspect_delivery_case`、`process_delivery_proof` |
| 按凭证签收并归档 | `process_delivery_with_archive` | 执行 | — | `archive_verified_receipt`、`inspect_delivery_proof`、`inspect_receipt_archive`、`process_delivery_proof` |
| 提交融辉发件扫描 | `process_dispatch_scan` | 执行 | `sync_scan_codes_v2` | `inspect_dispatch_scan`、`preview_dispatch_scan` |
| 首打融辉签收联 | `process_driver_print_job` | 执行 | — | `inspect_driver_print_job` |
| 向本人开单记录传入草稿 | `stage_order_draft` | 执行 | — | `inspect_order_draft` |
| 登记待人工开单的订单 | `register_transport_order` | 执行 | `transport_desk_v2` | `inspect_transport_order` |
| 按已关联订单首打融辉客户联 | `resume_order_print` | 执行 | `transport_desk_v2` | `follow_transport_order`、`inspect_transport_order`、`print_waybill_once`、`query_waybill_print_status` |
