---
module: 后台页面与 MCP 工具对照
type: 维护清单
status: active
authority: canonical
owner: repository
updated: 2027-01-02
---

# 后台页面与 MCP 工具对照

这里的路径是可用于离线路由测试的示例。数字、日期、对象标识、插件实例和句柄均为测试值。相同规则接受的其他参数由宿主校验。命中路由只说明选中了工具，示例本身不具备执行权限，也不能证明第三方业务返回成功。

“入口权限”按 `shared.identity_routes.console_permission` 和专用设备通道列出。实际调用还要检查登录人、账套、项目、账号、表单及目标版本。只读提示按工具整体声明。标记“受控”的工具可涉及写入、同步、发起任务或包含多个动作，不能据此重试。动作留空的行由路径和宿主表单决定具体参数。工具只向当前请求返回网页、数据、文件或执行回执，不接收客户端指定的任意工具名。

`console/tests/test_mcp_page_inventory.py` 逐行通过真实路由、MCP 参数检查与调用栈核对映射。测试在业务执行处截断，不发送请求。登录校验、原站隔离代理转发、静态文件、重定向和纯媒体传输见[执行与升级说明](mcp-execution.md)。

## 概览与监控

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/` | `page.get.render_portal` | - | super_admin | 读 |
| GET | `/monitoring/daily-sign` | `page.get.monitoring_daily_sign` | - | super_admin | 读 |
| GET | `/monitoring/detail-link` | `page.get.monitoring_detail_link` | - | super_admin | 读 |
| GET | `/monitoring/items` | `page.get.monitoring_items` | - | super_admin | 读 |
| GET | `/monitoring/stream` | `page.get.monitoring_stream` | - | super_admin | 读 |
| GET | `/monitoring/summary` | `page.get.monitoring_summary` | - | super_admin | 读 |
| GET | `/portal` | `page.get.render_portal` | - | super_admin | 读 |

## 录单与文档

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/documents/123` | `page.get.render_document` | - | waybill.write:view | 读 |
| POST | `/documents/123/delete` | `page.post.delete` | - | waybill.write:operate | 受控 |
| GET | `/documents/123/export.json` | `page.get.export_document_json` | - | waybill.write:view | 读 |
| POST | `/documents/123/reprocess` | `page.post.reprocess` | - | waybill.write:operate | 受控 |
| POST | `/documents/123/review` | `page.post.review` | - | waybill.write:operate | 受控 |
| GET | `/modules/ocr` | `page.get.render_module` | - | super_admin | 读 |
| GET | `/ocr` | `page.get.render_ocr_workspace` | - | waybill.write:view | 读 |
| GET | `/ocr/boyi/frame` | `page.get.render_ocr_workspace` | - | waybill.write:view | 读 |
| GET | `/ocr/browser-extension.zip` | `page.get.extension_download` | - | waybill.write:view | 读 |
| GET | `/ocr/order-prefill.zip` | `page.get.order_prefill_download` | - | waybill.write:view | 读 |
| POST | `/ocr/upload` | `page.post.upload` | - | waybill.write:operate | 受控 |
| GET | `/templates/demo/edit` | `page.get.render_template_editor` | - | waybill.write:view | 读 |
| GET | `/templates/new` | `page.get.render_template_editor` | - | waybill.write:view | 读 |
| POST | `/templates/save` | `page.post.template_save` | - | waybill.write:operate | 受控 |
| POST | `/templates/select` | `page.post.template_select` | - | waybill.write:operate | 受控 |
| POST | `/upload` | `page.post.upload` | - | waybill.write:operate | 受控 |
| POST | `/waybill-entry/extensions/waybill_entry.actions/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/invoke` | `page.post.waybill_entry_extension_invoke` | - | waybill.write:operate | 受控 |
| GET | `/workspaces/ocr` | `page.get.render_ocr_workspace` | - | waybill.write:view | 读 |

## 原站工作区

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/original-pages/ronghui/launch` | `page.get.mint_isolated_original_page_ticket` | - | waybill.write:view | 受控 |

## 寄件运单

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/waybills` | `page.get.render_waybills` | - | business.query:view | 读 |
| GET | `/waybills/123/edit-data` | `page.get.manual_waybill_edit_data` | - | business.query:view | 读 |
| GET | `/waybills/123/edit-history` | `page.get.manual_waybill_edit_history` | - | business.query:view | 读 |
| POST | `/waybills/123/manual-update` | `page.post.manual_waybill_update` | - | waybill.write:operate | 受控 |
| POST | `/waybills/123/platform-link` | `page.post.manual_waybill_link` | - | waybill.write:operate | 受控 |
| POST | `/waybills/123/platform-print-log` | `page.post.waybill_platform_print_log` | - | waybill.write:operate | 受控 |
| GET | `/waybills/123/print-data` | `page.get.waybill_print_data` | - | business.query:view | 读 |
| POST | `/waybills/123/status` | `page.post.waybill_status_update` | - | waybill.write:operate | 受控 |
| GET | `/waybills/export.xlsx` | `page.get.waybill_export` | - | business.query:view | 读 |
| POST | `/waybills/manual` | `page.post.manual_waybill` | - | waybill.write:operate | 受控 |
| GET | `/waybills/photo-image` | `page.get.waybill_photo_image` | - | business.query:view | 读 |
| GET | `/waybills/photos` | `page.get.waybill_photos` | - | business.query:view | 读 |
| POST | `/waybills/order` | `page.post.waybill_order` | - | waybill.write:operate | 受控 |
| POST | `/waybills/order-camera` | `page.post.waybill_order_camera` | - | waybill.write:operate | 受控 |
| POST | `/waybills/quote-options` | `page.post.quote_options` | - | waybill.write:view | 读 |
| POST | `/waybills/source-refresh` | `page.post.waybill_source_refresh` | - | business.query:view | 受控 |

## 专线运单

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| POST | `/line-camera/signal` | `page.post.line_camera_signal` | - | 相机配对 | 受控 |
| GET | `/electronic-labels` | `page.get.electronic_labels` | - | business.query:view | 读 |
| GET | `/electronic-labels/lookup` | `page.get.electronic_labels` | - | business.query:view | 读 |
| GET | `/line-waybills` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| POST | `/line-waybills/archive` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| POST | `/line-waybills/camera` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| GET | `/line-waybills/contacts` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| GET | `/line-waybills/daily` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| GET | `/line-waybills/daily.xlsx` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| GET | `/line-waybills/electronic` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| GET | `/line-waybills/history` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| GET | `/line-waybills/image` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| POST | `/line-waybills/import` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| GET | `/line-waybills/list` | `page.get.line_waybills` | - | line_waybills:view | 读 |
| POST | `/line-waybills/preview` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| POST | `/line-waybills/process` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| POST | `/line-waybills/recognize` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| POST | `/line-waybills/retry` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |
| POST | `/line-waybills/save` | `page.post.line_waybills_write` | - | line_waybills:operate | 受控 |

## 物流跟踪

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/tracking` | `page.get.render_tracking` | - | business.query:view | 读 |
| POST | `/tracking/query` | `page.post.tracking_query` | - | business.query:view | 读 |

## 回单与客户共享

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/receipts` | `page.get.render_receipts` | - | business.query:view | 读 |
| GET | `/receipts/123` | `page.get.receipt_detail` | - | business.query:view | 读 |
| POST | `/receipts/123/audit` | `page.post.receipt_audit` | - | customer_service:operate | 受控 |
| GET | `/receipts/attachments/demo` | `page.get.receipt_attachment` | - | business.query:view | 读 |
| GET | `/receipts/data` | `page.get.receipts_data` | - | business.query:view | 读 |
| GET | `/receipts/download-images` | `page.get.receipts_image_archive` | - | business.query:view | 读 |
| GET | `/receipts/shares` | `page.get.render_receipt_shares` | - | receipt.share:view | 读 |
| POST | `/receipts/shares` | `page.post.receipt_share_create` | - | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/hide` | `page.post.receipt_share_action` | hide | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/restore` | `page.post.receipt_share_action` | restore | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/upload` | `page.post.receipt_share_action` | upload | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/recheck` | `page.post.receipt_share_action` | recheck | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/disable` | `page.post.receipt_share_action` | disable | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/enable` | `page.post.receipt_share_action` | enable | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/refresh` | `page.post.receipt_share_action` | refresh | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/renew` | `page.post.receipt_share_action` | renew | receipt.share:operate | 受控 |
| POST | `/receipts/shares/123/reset` | `page.post.receipt_share_action` | reset | receipt.share:operate | 受控 |
| GET | `/receipts/shares/access-code` | `page.get.receipt_share_access_code` | - | receipt.share:operate | 读 |
| POST | `/receipts/shares/customers` | `page.post.receipt_share_customer` | - | receipt.share:operate | 受控 |
| GET | `/receipts/shares/data` | `page.get.receipt_shares_data` | - | receipt.share:view | 读 |
| GET | `/receipts/shares/naming-example` | `page.get.receipt_share_naming_example` | - | receipt.share:view | 读 |
| POST | `/receipts/shares/preview` | `page.post.receipt_share_preview` | - | receipt.share:view | 读 |
| GET | `/receipts/shares/image` | `page.get.receipt_share_image` | - | receipt.share:view | 读 |
| GET | `/receipts/shares/space` | `page.get.receipt_share_space` | - | receipt.share:view | 读 |
| GET | `/receipts/shares/senders` | `page.get.receipt_share_senders` | - | receipt.share:view | 读 |
| POST | `/receipts/sync` | `page.post.receipts_sync` | - | business.query:view | 受控 |

## 调度与司机派送

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/dispatch` | `page.get.render_dispatch` | - | dispatch:view | 读 |
| GET | `/dispatch/drivers` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| POST | `/dispatch/drivers/account` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/activate` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/assign` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/checked` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/closeProblem` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| GET | `/dispatch/drivers/contact-image/123` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| GET | `/dispatch/drivers/data` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| POST | `/dispatch/drivers/handover` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| GET | `/dispatch/drivers/history` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| POST | `/dispatch/drivers/location` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/match` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/printer-detect` | `page.post.driver_delivery` | - | super_admin | 受控 |
| POST | `/dispatch/drivers/printer-read` | `page.post.driver_delivery` | - | super_admin | 受控 |
| POST | `/dispatch/drivers/printer-save` | `page.post.driver_delivery` | - | super_admin | 受控 |
| POST | `/dispatch/drivers/printer-test` | `page.post.driver_delivery` | - | super_admin | 受控 |
| POST | `/dispatch/drivers/publishProblem` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| GET | `/dispatch/drivers/receipt-photo/123` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| GET | `/dispatch/drivers/receipt-thumb/123` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| POST | `/dispatch/drivers/resolve` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/retake` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/revoke` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/settings` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| GET | `/dispatch/drivers/sign-photo/123` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| GET | `/dispatch/drivers/sign-thumb/123` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| GET | `/dispatch/drivers/statement/123` | `page.get.driver_delivery` | - | driver.delivery:view | 读 |
| POST | `/dispatch/drivers/verify` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |
| POST | `/dispatch/drivers/verifyProblem` | `page.post.driver_delivery` | - | driver.delivery:operate | 受控 |

## 司机端

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| POST | `/api/driver/v1/account` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/app-download` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/app-update` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/apply-fee` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/claim` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/contact` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/history` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/issue` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/list` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/login` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/logout` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/monthly` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/pair` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/print` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/print-status` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/proof` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/recognize` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/reconcile` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/release` | `page.post.driver_api` | - | 司机端身份 | 受控 |
| POST | `/api/driver/v1/route` | `page.post.driver_api` | - | 司机端身份 | 受控 |

## 提货联系人

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/line-haul-contacts` | `page.get.render_line_haul_contacts` | - | line_haul:view | 读 |
| POST | `/line-haul-contacts/123/delete` | `page.post.line_haul_contact_delete` | - | line_haul:operate | 受控 |
| POST | `/line-haul-contacts/123/update` | `page.post.line_haul_contact_update` | - | line_haul:operate | 受控 |
| POST | `/line-haul-contacts/company/rename` | `page.post.line_haul_company_rename` | - | line_haul:operate | 受控 |
| POST | `/line-haul-contacts/create` | `page.post.line_haul_contact_create` | - | line_haul:operate | 受控 |
| POST | `/line-haul-contacts/import-paste` | `page.post.line_haul_contact_import_paste` | - | line_haul:operate | 受控 |

## 问题件与客诉

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| POST | `/customer-service/ai-auto-replies/flag` | `page.post.customer_service_ai_flag_auto_reply` | - | customer_service:operate | 受控 |
| GET | `/customer-service/ai-templates` | `page.get.customer_service_ai_templates` | - | customer_service:view | 读 |
| POST | `/customer-service/ai-templates/11111111-1111-4111-8111-111111111111/review` | `page.post.customer_service_ai_template_review` | - | customer_service:operate | 受控 |
| GET | `/customer-service/complaints/cases` | `page.get.complaint_cases` | - | customer_service:view | 读 |
| POST | `/customer-service/lookup` | `page.post.original_page_action` | lookup | customer_service:operate | 受控 |
| GET | `/customer-service/problem-settings` | `page.get.customer_service_problem_settings_get` | - | customer_service:view | 读 |
| POST | `/customer-service/problem-settings` | `page.post.customer_service_problem_settings_post` | - | customer_service:operate | 受控 |
| GET | `/customer-service/problems/ai-stats` | `page.get.customer_service_ai_stats` | - | customer_service:view | 读 |
| POST | `/customer-service/problems/ai-status` | `page.post.customer_service_ai_status` | - | customer_service:view | 读 |
| POST | `/customer-service/problems/ai-suggest` | `page.post.customer_service_ai_suggest` | - | customer_service:view | 读 |
| GET | `/customer-service/problems/attachments/preview` | `page.get.customer_service_attachment_preview` | - | customer_service:view | 读 |
| POST | `/customer-service/problems/attachments/upload` | `page.post.customer_service_attachment_upload` | - | customer_service:operate | 受控 |
| POST | `/customer-service/problems/detail` | `page.post.customer_service_problem_agent_action` | detail | customer_service:operate | 受控 |
| POST | `/customer-service/problems/live-query` | `page.post.customer_service_problem_live_query` | - | customer_service:view | 读 |
| POST | `/customer-service/problems/mark-read` | `page.post.customer_service_problem_agent_action` | mark_read | customer_service:operate | 受控 |
| POST | `/customer-service/problems/publish` | `page.post.customer_service_problem_agent_action` | publish | customer_service:operate | 受控 |
| POST | `/customer-service/problems/reply` | `page.post.customer_service_problem_agent_action` | reply | customer_service:operate | 受控 |
| POST | `/customer-service/process` | `page.post.original_page_action` | process | customer_service:operate | 受控 |
| GET | `/modules/customer-service` | `page.get.render_customer_service` | - | customer_service:view | 读 |
| GET | `/modules/customer-service/complaints` | `page.get.render_complaint_cases` | - | customer_service:view | 读 |

## AI 客服

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| POST | `/ai-service/accounts` | `page.post.ai_service` | - | voice.device:operate | 受控 |
| POST | `/ai-service/check` | `page.post.ai_service` | - | voice.device:operate | 受控 |
| POST | `/ai-service/devices` | `page.post.ai_service` | - | voice.device:operate | 受控 |
| POST | `/ai-service/hold` | `page.post.ai_service` | - | voice.media:operate | 受控 |
| POST | `/ai-service/labtry` | `page.post.ai_service` | - | ai_service:view | 受控 |
| POST | `/ai-service/pair` | `page.post.ai_service` | - | voice.device:operate | 受控 |
| POST | `/ai-service/play` | `page.post.ai_service` | - | voice.media:view | 受控 |
| POST | `/ai-service/publish` | `page.post.ai_service` | - | voice.publish:operate | 受控 |
| POST | `/ai-service/revoke` | `page.post.ai_service` | - | voice.device:operate | 受控 |
| POST | `/ai-service/settings` | `page.post.ai_service` | - | voice.device:operate | 受控 |
| POST | `/ai-service/signal` | `page.post.ai_service` | - | ai_service:view | 受控 |
| POST | `/ai-service/status` | `page.post.ai_service` | - | ai_service:view | 受控 |
| POST | `/ai-service/try` | `page.post.ai_service` | - | ai_service:view | 受控 |
| POST | `/ai-service/upload` | `page.post.ai_service` | - | voice.media:operate | 受控 |
| POST | `/ai-service/version` | `page.post.ai_service` | - | ai_service:view | 受控 |
| GET | `/modules/ai-service` | `page.get.render_ai_service` | - | ai_service:view | 读 |

## 财务

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/finance/accounts` | `page.get.finance_ledger_get` | accounts | finance:view | 读 |
| POST | `/finance/accounts` | `page.post.finance_ledger_post` | account_create | super_admin | 受控 |
| POST | `/finance/accounts/1001` | `page.post.finance_ledger_post` | account_update | super_admin | 受控 |
| POST | `/finance/accounts/1001/delete` | `page.post.finance_ledger_post` | account_delete | super_admin | 受控 |
| GET | `/finance/allocations` | `page.get.finance_ledger_get` | allocations | finance:view | 读 |
| POST | `/finance/allocations` | `page.post.finance_ledger_post` | allocation_create | finance:operate | 受控 |
| POST | `/finance/allocations/123/reverse` | `page.post.finance_ledger_post` | allocation_reverse | finance:operate | 受控 |
| POST | `/finance/allocations/auto-waybill` | `page.post.finance_ledger_post` | allocation_auto | finance:operate | 受控 |
| POST | `/finance/allocations/daily` | `page.post.finance_ledger_post` | allocation_daily | finance:operate | 受控 |
| GET | `/finance/anomalies` | `page.get.finance_ledger_get` | anomalies | finance:view | 读 |
| POST | `/finance/anomalies/123/acknowledge` | `page.post.finance_ledger_post` | anomaly_acknowledge | finance:operate | 受控 |
| GET | `/finance/aux/balance` | `page.get.finance_ledger_get` | aux_balance | finance:view | 读 |
| GET | `/finance/aux/ledger` | `page.get.finance_ledger_get` | aux_ledger | finance:view | 读 |
| GET | `/finance/aux/multi-column` | `page.get.finance_ledger_get` | multi_column | finance:view | 读 |
| GET | `/finance/close-rules` | `page.get.finance_ledger_get` | close_rules | finance:view | 读 |
| POST | `/finance/close-rules` | `page.post.finance_ledger_post` | close_rules_save | super_admin | 受控 |
| GET | `/finance/daily-checks` | `page.get.finance_ledger_get` | daily_checks | finance:view | 读 |
| POST | `/finance/daily-checks` | `page.post.finance_ledger_post` | daily_write | finance:operate | 受控 |
| GET | `/finance/delivery-profit` | `page.get.finance_workbench` | - | finance:view | 读 |
| GET | `/finance/doc-rules` | `page.get.finance_ledger_get` | doc_rules | finance:view | 读 |
| POST | `/finance/doc-rules/collect` | `page.post.finance_ledger_post` | doc_rule_update | super_admin | 受控 |
| POST | `/finance/doc-rules/monthly` | `page.post.finance_ledger_post` | doc_rule_update | super_admin | 受控 |
| POST | `/finance/doc-rules/prepaid` | `page.post.finance_ledger_post` | doc_rule_update | super_admin | 受控 |
| GET | `/finance/driver-pickups` | `page.get.finance_pickups` | - | finance:view | 读 |
| POST | `/finance/driver-pickups/allocate` | `page.post.finance_pickups_write` | - | finance:operate | 受控 |
| POST | `/finance/driver-pickups/confirm` | `page.post.finance_pickups_write` | - | finance:operate | 受控 |
| POST | `/finance/driver-pickups/create` | `page.post.finance_pickups_write` | - | finance:operate | 受控 |
| GET | `/finance/driver-pickups/export` | `page.get.finance_pickups` | - | finance:view | 读 |
| GET | `/finance/driver-pickups/orders` | `page.get.finance_pickups` | - | finance:view | 读 |
| POST | `/finance/driver-pickups/pay` | `page.post.finance_pickups_write` | - | finance:operate | 受控 |
| POST | `/finance/driver-pickups/settle` | `page.post.finance_pickups_write` | - | finance:operate | 受控 |
| POST | `/finance/driver-pickups/void` | `page.post.finance_pickups_write` | - | finance:operate | 受控 |
| GET | `/finance/exports/ledger.xlsx` | `page.get.finance_export` | ledger | finance:view | 读 |
| GET | `/finance/open-items` | `page.get.finance_ledger_get` | open_items | finance:view | 读 |
| GET | `/finance/opening-balances` | `page.get.finance_ledger_get` | opening_balances | finance:view | 读 |
| POST | `/finance/opening-balances` | `page.post.finance_ledger_post` | opening_save | finance:operate | 受控 |
| POST | `/finance/opening-balances/import` | `page.post.finance_opening_import` | - | finance:operate | 受控 |
| GET | `/finance/parties` | `page.get.finance_ledger_get` | parties | finance:view | 读 |
| POST | `/finance/parties` | `page.post.finance_ledger_post` | party_create | finance:operate | 受控 |
| POST | `/finance/parties/123` | `page.post.finance_ledger_post` | party_update | finance:operate | 受控 |
| GET | `/finance/parties/sender-candidates` | `page.get.finance_ledger_get` | sender_candidates | finance:view | 读 |
| GET | `/finance/periods/2025-01` | `page.get.finance_ledger_get` | period_status | finance:view | 读 |
| POST | `/finance/periods/2025-01/close` | `page.post.finance_ledger_post` | period_close | super_admin | 受控 |
| POST | `/finance/periods/2025-01/reopen` | `page.post.finance_ledger_post` | period_reopen | super_admin | 受控 |
| GET | `/finance/projects` | `page.get.finance_ledger_get` | projects | finance:view | 读 |
| POST | `/finance/projects` | `page.post.finance_ledger_post` | project_save | finance:operate | 受控 |
| POST | `/finance/projects/123/delete` | `page.post.finance_ledger_post` | project_delete | finance:operate | 受控 |
| GET | `/finance/query-presets` | `page.get.finance_ledger_get` | query_presets | finance:view | 读 |
| POST | `/finance/query-presets` | `page.post.finance_ledger_post` | save_preset | finance:operate | 受控 |
| GET | `/finance/reports/aging` | `page.get.finance_ledger_get` | aging | finance:view | 读 |
| GET | `/finance/reports/balance-sheet` | `page.get.finance_ledger_get` | balance_sheet | finance:view | 读 |
| GET | `/finance/reports/cash-flow` | `page.get.finance_ledger_get` | cash_flow | finance:view | 读 |
| GET | `/finance/reports/journal` | `page.get.finance_ledger_get` | journal | finance:view | 读 |
| GET | `/finance/reports/ledger` | `page.get.finance_ledger_get` | ledger | finance:view | 读 |
| GET | `/finance/reports/profit-loss` | `page.get.finance_ledger_get` | profit_loss | finance:view | 读 |
| GET | `/finance/reports/statement` | `page.get.finance_ledger_get` | statement | finance:view | 读 |
| GET | `/finance/reports/trial-balance` | `page.get.finance_ledger_get` | trial_balance | finance:view | 读 |
| GET | `/finance/reports/waybill-margin` | `page.get.finance_ledger_get` | waybill_margin | finance:view | 读 |
| GET | `/finance/settings` | `page.get.finance_ledger_get` | settings | finance:view | 读 |
| POST | `/finance/settings` | `page.post.finance_ledger_post` | settings | super_admin | 受控 |
| GET | `/finance/source-batches/123/lines` | `page.get.finance_ledger_get` | batch_lines | finance:view | 读 |
| POST | `/finance/source-files/123/discard` | `page.post.finance_ledger_post` | source_file_discard | finance:operate | 受控 |
| GET | `/finance/sources` | `page.get.finance_ledger_get` | sources | finance:view | 读 |
| POST | `/finance/sources` | `page.post.finance_ledger_post` | source_create | super_admin | 受控 |
| POST | `/finance/sources/123` | `page.post.finance_ledger_post` | source_update | super_admin | 受控 |
| GET | `/finance/sources/123/batches` | `page.get.finance_ledger_get` | source_batches | finance:view | 读 |
| GET | `/finance/sources/123/files` | `page.get.finance_ledger_get` | source_files | finance:view | 读 |
| POST | `/finance/sources/123/files` | `page.post.finance_source_upload` | - | finance:operate | 受控 |
| GET | `/finance/transfer-templates` | `page.get.finance_ledger_get` | transfer_templates | finance:view | 读 |
| POST | `/finance/transfer-templates` | `page.post.finance_ledger_post` | transfer_template_save | super_admin | 受控 |
| POST | `/finance/transfer-templates/123/delete` | `page.post.finance_ledger_post` | transfer_template_delete | super_admin | 受控 |
| GET | `/finance/transfers` | `page.get.finance_ledger_get` | transfers | finance:view | 读 |
| POST | `/finance/transfers/generate` | `page.post.finance_ledger_post` | transfer_generate | finance:operate | 受控 |
| GET | `/finance/voucher-templates` | `page.get.finance_ledger_get` | voucher_templates | finance:view | 读 |
| POST | `/finance/voucher-templates` | `page.post.finance_ledger_post` | template_save | finance:operate | 受控 |
| POST | `/finance/voucher-templates/123/delete` | `page.post.finance_ledger_post` | template_delete | finance:operate | 受控 |
| GET | `/finance/vouchers` | `page.get.finance_ledger_get` | vouchers | finance:view | 读 |
| POST | `/finance/vouchers` | `page.post.finance_ledger_post` | voucher_create | finance:operate | 受控 |
| GET | `/finance/vouchers/123` | `page.get.finance_ledger_get` | voucher | finance:view | 读 |
| POST | `/finance/vouchers/123` | `page.post.finance_ledger_post` | voucher_update | finance:operate | 受控 |
| GET | `/finance/vouchers/123/document` | `page.get.finance_ledger_get` | voucher_document | finance:view | 读 |
| GET | `/finance/vouchers/123/documents` | `page.get.finance_ledger_get` | voucher_documents | finance:view | 读 |
| POST | `/finance/vouchers/123/rebind` | `page.post.finance_ledger_post` | voucher_rebind | finance:operate | 受控 |
| POST | `/finance/vouchers/123/upload` | `page.post.finance_ledger_post` | voucher_upload | finance:operate | 受控 |
| POST | `/finance/vouchers/123/cancel` | `page.post.finance_ledger_post` | voucher_cancel | super_admin | 受控 |
| POST | `/finance/vouchers/123/delete` | `page.post.finance_ledger_post` | voucher_delete | finance:operate | 受控 |
| POST | `/finance/vouchers/123/flag` | `page.post.finance_ledger_post` | voucher_flag | finance:operate | 受控 |
| POST | `/finance/vouchers/123/submit` | `page.post.finance_ledger_post` | voucher_submit | finance:operate | 受控 |
| GET | `/finance/vouchers/gaps` | `page.get.finance_ledger_get` | voucher_gaps | finance:view | 读 |
| POST | `/finance/vouchers/renumber/2025-01` | `page.post.finance_ledger_post` | voucher_renumber | finance:operate | 受控 |
| POST | `/finance/vouchers/review` | `page.post.finance_ledger_post` | voucher_review | finance:operate | 受控 |
| GET | `/finance/waybills` | `page.get.finance_ledger_get` | waybill_postings | finance:view | 读 |
| POST | `/finance/waybills/123/confirm` | `page.post.finance_ledger_post` | waybill_confirm | finance:operate | 受控 |
| POST | `/finance/waybills/confirm-batch` | `page.post.finance_ledger_post` | waybill_confirm_batch | finance:operate | 受控 |
| GET | `/modules/finance` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/assets` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/best-bills` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/books` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/cashier` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/delivery-bills` | `page.get.render_delivery_bills` | - | finance:view | 读 |
| GET | `/modules/finance/delivery-bills/scan` | `page.get.render_delivery_scan` | - | finance:view | 读 |
| GET | `/modules/finance/funds` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/orders` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/payroll` | `page.get.render_finance` | - | finance:view | 读 |
| GET | `/modules/finance/ronghui-bills` | `page.get.render_platform_bills` | - | finance:view | 读 |
| GET | `/modules/finance/xinxiang` | `page.get.render_xinxiang` | - | finance:view | 读 |
| GET | `/modules/finance/yunda-bills` | `page.get.render_platform_bills` | - | finance:view | 读 |

## 财务资产与工资

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/finance/assets` | `page.get.finance_ledger_get` | assets | finance:view | 读 |
| POST | `/finance/assets` | `page.post.finance_ledger_post` | asset_create | finance:operate | 受控 |
| GET | `/finance/assets/123` | `page.get.finance_ledger_get` | asset | finance:view | 读 |
| POST | `/finance/assets/123` | `page.post.finance_ledger_post` | asset_update | finance:operate | 受控 |
| POST | `/finance/assets/123/change` | `page.post.finance_ledger_post` | asset_change | finance:operate | 受控 |
| POST | `/finance/assets/123/delete` | `page.post.finance_ledger_post` | asset_delete | finance:operate | 受控 |
| POST | `/finance/assets/123/dispose` | `page.post.finance_ledger_post` | asset_dispose | finance:operate | 受控 |
| GET | `/finance/assets/123/ledger` | `page.get.finance_ledger_get` | asset_ledger | finance:view | 读 |
| POST | `/finance/assets/123/undo` | `page.post.finance_ledger_post` | asset_undo | finance:operate | 受控 |
| GET | `/finance/assets/categories` | `page.get.finance_ledger_get` | asset_categories | finance:view | 读 |
| POST | `/finance/assets/categories` | `page.post.finance_ledger_post` | asset_category_save | super_admin | 受控 |
| POST | `/finance/assets/categories/123/delete` | `page.post.finance_ledger_post` | asset_category_delete | super_admin | 受控 |
| GET | `/finance/assets/changes` | `page.get.finance_ledger_get` | asset_changes | finance:view | 读 |
| POST | `/finance/assets/changes/123/voucher` | `page.post.finance_ledger_post` | asset_voucher | finance:operate | 受控 |
| POST | `/finance/assets/changes/123/voucher-delete` | `page.post.finance_ledger_post` | asset_voucher_delete | finance:operate | 受控 |
| POST | `/finance/assets/import` | `page.post.finance_opening_import` | - | finance:operate | 受控 |
| POST | `/finance/assets/import/confirm` | `page.post.finance_ledger_post` | asset_import | finance:operate | 受控 |
| GET | `/finance/assets/opening-hint` | `page.get.finance_ledger_get` | asset_opening_hint | finance:view | 读 |
| GET | `/finance/assets/reconcile` | `page.get.finance_ledger_get` | asset_reconcile | finance:view | 读 |
| GET | `/finance/assets/report` | `page.get.finance_ledger_get` | asset_report | finance:view | 读 |
| POST | `/finance/payroll/departments` | `page.post.finance_ledger_post` | department_save | super_admin | 受控 |
| POST | `/finance/payroll/departments/123/delete` | `page.post.finance_ledger_post` | department_delete | super_admin | 受控 |
| GET | `/finance/payroll/employees` | `page.get.finance_ledger_get` | payroll_employees | finance:view | 读 |
| POST | `/finance/payroll/employees` | `page.post.finance_ledger_post` | employee_create | finance:operate | 受控 |
| POST | `/finance/payroll/items` | `page.post.finance_ledger_post` | payroll_item_save | super_admin | 受控 |
| POST | `/finance/payroll/items/123/delete` | `page.post.finance_ledger_post` | payroll_item_delete | super_admin | 受控 |
| POST | `/finance/payroll/settings` | `page.post.finance_ledger_post` | payroll_settings_save | super_admin | 受控 |
| GET | `/finance/payroll/setup` | `page.get.finance_ledger_get` | payroll_setup | finance:view | 读 |
| GET | `/finance/payroll/sheet` | `page.get.finance_ledger_get` | payroll_sheet | finance:view | 读 |
| POST | `/finance/payroll/sheets` | `page.post.finance_ledger_post` | payroll_create | finance:operate | 受控 |
| POST | `/finance/payroll/sheets/2025-01/delete` | `page.post.finance_ledger_post` | payroll_delete | finance:operate | 受控 |
| POST | `/finance/payroll/sheets/2025-01/pay` | `page.post.finance_ledger_post` | payroll_pay | finance:operate | 受控 |
| POST | `/finance/payroll/sheets/2025-01/payment-delete` | `page.post.finance_ledger_post` | payroll_payment_delete | finance:operate | 受控 |
| POST | `/finance/payroll/sheets/2025-01/save` | `page.post.finance_ledger_post` | payroll_save | finance:operate | 受控 |
| POST | `/finance/payroll/social` | `page.post.finance_ledger_post` | social_items_save | super_admin | 受控 |
| GET | `/finance/payroll/summary` | `page.get.finance_ledger_get` | payroll_summary | finance:view | 读 |

## 财务账套、开单与导入

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/finance/books` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/books` | `page.post.finance_workbench_write` | - | super_admin | 受控 |
| POST | `/finance/books/1/members` | `page.post.finance_workbench_write` | - | super_admin | 受控 |
| POST | `/finance/business/assignments` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/business/batch` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| GET | `/finance/business/changes` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/business/charges` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/business/collect` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/business/confirm` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| GET | `/finance/business/export` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/business/link` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| GET | `/finance/business/orders` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/business/orders` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/business/preview` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/business/refresh` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| GET | `/finance/driver-payments` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/driver-payments` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/imports/commit` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| GET | `/finance/imports/delivery` | `page.get.finance_workbench` | - | finance:view | 读 |
| GET | `/finance/imports/driver` | `page.get.finance_workbench` | - | finance:view | 读 |
| GET | `/finance/imports/history` | `page.get.finance_workbench` | - | finance:view | 读 |
| GET | `/finance/imports/platform` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/imports/preview` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |

## 财务资金与流水

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| POST | `/finance/cash-flow/allocations` | `page.post.finance_ledger_post` | flow_submit | finance:operate | 受控 |
| GET | `/finance/cash-registrations` | `page.get.finance_workbench` | - | finance:view | 读 |
| POST | `/finance/cash-registrations` | `page.post.finance_workbench_write` | - | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/reconcile/auto` | `page.post.finance_ledger_post` | cash_reconcile_auto | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/reconcile/cancel` | `page.post.finance_ledger_post` | cash_reconcile_cancel | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/reconcile/manual` | `page.post.finance_ledger_post` | cash_reconcile_manual | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/statements/delete` | `page.post.finance_ledger_post` | cash_statement_delete | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/statements/file/import` | `page.post.finance_statement_file` | import | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/statements/file/preview` | `page.post.finance_statement_file` | preview | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/statements/generate` | `page.post.finance_ledger_post` | cash_statement_generate | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/statements/platform/import` | `page.post.finance_platform_statement` | import | finance:operate | 受控 |
| POST | `/finance/cash/accounts/1001/statements/platform/preview` | `page.post.finance_platform_statement` | preview | finance:operate | 受控 |
| GET | `/finance/cash/balance-table` | `page.get.finance_ledger_get` | cash_balance_table | finance:view | 读 |
| GET | `/finance/cash/categories` | `page.get.finance_ledger_get` | cash_categories | finance:view | 读 |
| POST | `/finance/cash/categories` | `page.post.finance_ledger_post` | cash_category_save | super_admin | 受控 |
| GET | `/finance/cash/cod` | `page.get.finance_ledger_get` | cod_report | finance:view | 读 |
| GET | `/finance/cash/fund-accounts` | `page.get.finance_ledger_get` | fund_accounts | finance:view | 读 |
| POST | `/finance/cash/fund-accounts` | `page.post.finance_ledger_post` | fund_account_create | super_admin | 受控 |
| POST | `/finance/cash/fund-accounts/123` | `page.post.finance_ledger_post` | fund_account_update | super_admin | 受控 |
| GET | `/finance/cash/journal` | `page.get.finance_ledger_get` | cash_journal | finance:view | 读 |
| POST | `/finance/cash/journal` | `page.post.finance_ledger_post` | cash_journal_create | finance:operate | 受控 |
| GET | `/finance/cash/journal/123` | `page.get.finance_ledger_get` | cash_journal_entry | finance:view | 读 |
| POST | `/finance/cash/journal/123` | `page.post.finance_ledger_post` | cash_journal_update | finance:operate | 受控 |
| POST | `/finance/cash/journal/123/delete` | `page.post.finance_ledger_post` | cash_journal_delete | finance:operate | 受控 |
| GET | `/finance/cash/reconcile` | `page.get.finance_ledger_get` | cash_reconcile | finance:view | 读 |
| GET | `/finance/cash/reports/analysis` | `page.get.finance_ledger_get` | cash_analysis | finance:view | 读 |
| GET | `/finance/cash/reports/flows` | `page.get.finance_ledger_get` | cash_flows | finance:view | 读 |
| GET | `/finance/cash/reports/summary` | `page.get.finance_ledger_get` | cash_summary | finance:view | 读 |
| GET | `/finance/cash/settings` | `page.get.finance_ledger_get` | cash_settings | finance:view | 读 |
| POST | `/finance/cash/settings` | `page.post.finance_ledger_post` | cash_settings_save | super_admin | 受控 |
| GET | `/finance/cash/statements` | `page.get.finance_ledger_get` | cash_statements | finance:view | 读 |

## 财务账单与对账

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/finance/delivery-bills` | `page.get.delivery_bills_get` | bill | finance:view | 读 |
| POST | `/finance/delivery-bills/assign` | `page.post.delivery_bills_post` | assign | finance:operate | 受控 |
| POST | `/finance/delivery-bills/confirm` | `page.post.delivery_bills_post` | confirm | finance:operate | 受控 |
| POST | `/finance/delivery-bills/driver-claims` | `page.post.delivery_bills_post` | driver-claims | finance:operate | 受控 |
| POST | `/finance/delivery-bills/driver-drafts` | `page.post.delivery_bills_post` | driver-drafts | finance:operate | 受控 |
| POST | `/finance/delivery-bills/driver-edits` | `page.post.delivery_bills_post` | driver-edits | finance:operate | 受控 |
| POST | `/finance/delivery-bills/driver-manual` | `page.post.delivery_bills_post` | driver-manual | finance:operate | 受控 |
| GET | `/finance/delivery-bills/driver-settlements` | `page.get.delivery_bills_get` | settlements | finance:view | 读 |
| POST | `/finance/delivery-bills/driver-settlements` | `page.post.delivery_bills_post` | driver-settlements | finance:operate | 受控 |
| GET | `/finance/delivery-bills/driver-settlements/123` | `page.get.delivery_bills_get` | settlement | finance:view | 读 |
| POST | `/finance/delivery-bills/driver-settlements/123/edit` | `page.post.delivery_bills_post` | driver-settlements/edit | super_admin | 受控 |
| POST | `/finance/delivery-bills/driver-settlements/123/paid` | `page.post.delivery_bills_post` | driver-settlements/paid | finance:operate | 受控 |
| POST | `/finance/delivery-bills/driver-settlements/123/void` | `page.post.delivery_bills_post` | driver-settlements/void | super_admin | 受控 |
| GET | `/finance/delivery-bills/driver-settlements/candidates` | `page.get.delivery_bills_get` | candidates | finance:view | 读 |
| GET | `/finance/delivery-bills/drivers` | `page.get.delivery_bills_get` | drivers | finance:view | 读 |
| POST | `/finance/delivery-bills/drivers` | `page.post.delivery_bills_post` | drivers | finance:operate | 受控 |
| POST | `/finance/delivery-bills/drivers/123` | `page.post.delivery_bills_post` | drivers/update | finance:operate | 受控 |
| POST | `/finance/delivery-bills/extra-fee` | `page.post.delivery_bills_post` | extra-fee | finance:operate | 受控 |
| POST | `/finance/delivery-bills/income-sync` | `page.post.delivery_bills_post` | income-sync | finance:operate | 受控 |
| POST | `/finance/delivery-bills/query` | `page.post.delivery_bills_post` | query | finance:view | 受控 |
| POST | `/finance/delivery-bills/refresh` | `page.post.delivery_bills_post` | refresh | finance:operate | 受控 |
| POST | `/finance/delivery-bills/revoke` | `page.post.delivery_bills_post` | revoke | finance:operate | 受控 |
| GET | `/finance/delivery-bills/ronghui-types` | `page.get.delivery_bills_get` | ronghui_types | finance:view | 读 |
| GET | `/finance/delivery-bills/rules` | `page.get.delivery_bills_get` | rules | finance:view | 读 |
| POST | `/finance/delivery-bills/rules` | `page.post.delivery_bills_post` | rules | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/123/effective-date` | `page.post.delivery_bills_post` | rules/effective-date | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/123/effective-date/preview` | `page.post.delivery_bills_post` | rules/effective-date/preview | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/123/retire` | `page.post.delivery_bills_post` | rules/retire | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/123/value-added` | `page.post.delivery_bills_post` | rules/value-added | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/reprice` | `page.post.delivery_bills_post` | rules/reprice | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/reprice/preview` | `page.post.delivery_bills_post` | rules/reprice/preview | super_admin | 受控 |
| POST | `/finance/delivery-bills/rules/trial` | `page.post.delivery_bills_post` | rules/trial | finance:operate | 受控 |
| GET | `/finance/delivery-bills/settings` | `page.get.delivery_bills_get` | settings | finance:view | 读 |
| POST | `/finance/delivery-bills/settings` | `page.post.delivery_bills_post` | settings | super_admin | 受控 |
| GET | `/finance/platform-bills/ronghui` | `page.get.platform_bills` | - | finance:view | 读 |
| GET | `/finance/platform-bills/yunda` | `page.get.platform_bills` | - | finance:view | 读 |
| GET | `/finance/xinxiang/export` | `page.get.xinxiang` | export | finance:view | 读 |
| GET | `/finance/xinxiang/progress` | `page.get.xinxiang` | progress | finance:view | 读 |
| GET | `/finance/xinxiang/query` | `page.get.xinxiang` | query | finance:view | 读 |

## 监控查询与仓库追踪

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/warehouse-monitor` | `page.get.render_warehouse_monitor` | - | warehouse.monitor:view | 读 |
| POST | `/warehouse-monitor/events/sync` | `page.post.sync_events` | - | 仓库设备签名 | 受控 |
| GET | `/warehouse-monitor/lookup` | `page.get.warehouse_monitor_lookup` | - | warehouse.monitor:view | 读 |
| GET | `/warehouse-monitor/video-link` | `page.get.warehouse_monitor_video_link` | - | warehouse.monitor:view | 读 |

## AI 助手

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/harness` | `page.get.render_harness` | - | ai_assistant:view | 读 |
| GET | `/harness/platform-reports` | `page.get.render_platform_reports` | - | super_admin | 读 |
| POST | `/harness/platform-reports` | `page.post.platform_reports_query` | - | super_admin | 读 |
| POST | `/harness/messages` | `page.post.harness_message_post` | - | ai_assistant:view | 受控 |
| POST | `/harness/plugin-actions` | `page.post.harness_plugin_action` | - | ai_assistant:view | 受控 |
| POST | `/harness/sessions` | `page.post.harness_session_create` | - | ai_assistant:view | 受控 |

## 手册与报价

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/handbook` | `page.get.render_handbook` | - | handbook:view | 读 |
| GET | `/handbook/entries` | `page.get.handbook_get` | - | handbook:view | 读 |
| POST | `/handbook/entries` | `page.post.handbook_post` | - | handbook:operate | 受控 |
| GET | `/handbook/entries/demo` | `page.get.handbook_get` | - | handbook:view | 读 |
| POST | `/handbook/entries/demo/acknowledge` | `page.post.handbook_post` | acknowledge | handbook:operate | 受控 |
| POST | `/handbook/entries/demo/approve` | `page.post.handbook_post` | approve | super_admin | 受控 |
| POST | `/handbook/entries/demo/discard` | `page.post.handbook_post` | discard | super_admin | 受控 |
| POST | `/handbook/entries/demo/pause` | `page.post.handbook_post` | pause | handbook:operate | 受控 |
| POST | `/handbook/entries/demo/reject` | `page.post.handbook_post` | reject | super_admin | 受控 |
| POST | `/handbook/entries/demo/resume` | `page.post.handbook_post` | resume | super_admin | 受控 |
| POST | `/handbook/entries/demo/retire` | `page.post.handbook_post` | retire | super_admin | 受控 |
| POST | `/handbook/entries/demo/save` | `page.post.handbook_post` | save | handbook:operate | 受控 |
| POST | `/handbook/entries/demo/submit` | `page.post.handbook_post` | submit | handbook:operate | 受控 |
| POST | `/handbook/entries/demo/withdraw` | `page.post.handbook_post` | withdraw | handbook:operate | 受控 |
| GET | `/handbook/fee-drafts/documents` | `page.get.fee_drafts` | documents | handbook:view | 读 |
| GET | `/handbook/fee-drafts/jobs` | `page.get.fee_drafts` | latest | handbook:view | 读 |
| POST | `/handbook/fee-drafts/jobs` | `page.post.fee_drafts` | start | handbook:operate | 受控 |
| GET | `/handbook/fee-drafts/jobs/demo` | `page.get.fee_drafts` | job | handbook:view | 读 |
| POST | `/handbook/fee-drafts/jobs/demo/cancel` | `page.post.fee_drafts` | cancel | handbook:operate | 受控 |
| POST | `/handbook/fee-drafts/jobs/demo/save` | `page.post.fee_drafts` | save | handbook:operate | 受控 |
| GET | `/handbook/fee-drafts/outline` | `page.get.fee_drafts` | outline | handbook:view | 读 |
| GET | `/handbook/fee-rules` | `page.get.fee_rules_get` | - | handbook:view | 读 |
| POST | `/handbook/fee-rules` | `page.post.fee_rules_create` | - | handbook:operate | 受控 |
| GET | `/handbook/fee-rules/demo` | `page.get.fee_rules_get` | - | handbook:view | 读 |
| POST | `/handbook/fee-rules/demo/approve` | `page.post.fee_rules_post` | approve | super_admin | 受控 |
| POST | `/handbook/fee-rules/demo/checks` | `page.post.fee_rules_post` | checks | handbook:operate | 受控 |
| POST | `/handbook/fee-rules/demo/copy` | `page.post.fee_rules_post` | copy | handbook:operate | 受控 |
| POST | `/handbook/fee-rules/demo/delete` | `page.post.fee_rules_post` | delete | handbook:operate | 受控 |
| POST | `/handbook/fee-rules/demo/retire` | `page.post.fee_rules_post` | retire | super_admin | 受控 |
| POST | `/handbook/fee-rules/demo/save` | `page.post.fee_rules_post` | save | handbook:operate | 受控 |
| POST | `/handbook/fee-rules/demo/submit` | `page.post.fee_rules_post` | submit | handbook:operate | 受控 |
| POST | `/handbook/fee-rules/demo/trial` | `page.post.fee_rules_post` | trial | handbook:operate | 受控 |
| POST | `/handbook/fee-rules/demo/withdraw` | `page.post.fee_rules_post` | withdraw | handbook:operate | 受控 |
| GET | `/handbook/fee-rules/effective-dates` | `page.get.fee_rules_get` | - | handbook:view | 读 |
| POST | `/handbook/fee-rules/effective-dates` | `page.post.fee_rules_effective_dates` | - | handbook:operate | 受控 |
| GET | `/handbook/fee-rules/source-page` | `page.get.fee_rules_source_page` | - | handbook:view | 读 |
| POST | `/handbook/quote` | `page.post.fee_quote` | quote | handbook:view | 读 |
| GET | `/handbook/quote/catalog` | `page.get.fee_quote` | catalog | handbook:view | 读 |
| GET | `/handbook/quote/recent` | `page.get.fee_quote` | recent | handbook:view | 读 |
| POST | `/handbook/quote/waybill` | `page.post.fee_quote` | waybill | handbook:view | 读 |
| GET | `/handbook/sources` | `page.get.knowledge_sources` | view | handbook:view | 读 |
| POST | `/handbook/sources/reminders/123/check` | `page.post.knowledge_sources` | check | handbook:operate | 受控 |
| POST | `/handbook/sources/reminders/check-all` | `page.post.knowledge_sources` | check_all | handbook:operate | 受控 |
| POST | `/handbook/sources/scan` | `page.post.knowledge_sources` | scan | handbook:operate | 受控 |
| POST | `/handbook/try` | `page.post.handbook_try` | - | handbook:view | 读 |

## 业务账号

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/automation-accounts` | `page.get.render_automation_accounts` | - | accounts.manage:view | 读 |
| POST | `/automation-accounts/create` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/active` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/auto-login` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/clear-credentials` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/clear-session` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/credentials` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/default` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/login` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| POST | `/automation-accounts/demo/name` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| GET | `/automation-accounts/demo/status` | `page.get.automation_account_status_get` | - | accounts.manage:view | 读 |
| POST | `/automation-accounts/demo/submit-code` | `page.post.automation_account_post` | - | accounts.manage:operate | 受控 |
| GET | `/automation-accounts/statuses` | `page.get.automation_accounts_statuses_get` | - | accounts.manage:view | 读 |

## 自动化

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/automations` | `page.get.render_automations` | - | plugins.execute:view | 读 |
| GET | `/automations/demo/flow` | `page.get.render_automation_plugin_flow` | - | super_admin | 读 |
| POST | `/automations/demo/flow/ai-edit` | `page.post.automation_plugin_flow_action` | ai-edit | super_admin | 受控 |
| GET | `/automations/demo/flow/data` | `page.get.automation_plugin_flow_data` | - | super_admin | 读 |
| POST | `/automations/demo/flow/dry-run` | `page.post.automation_plugin_flow_action` | dry-run | super_admin | 受控 |
| POST | `/automations/demo/flow/save` | `page.post.automation_plugin_flow_action` | save | super_admin | 受控 |
| GET | `/automations/demo/settings` | `page.get.render_automation_plugin_settings` | - | super_admin | 读 |
| GET | `/automations/demo/settings/assets/index.html` | `page.get.automation_plugin_settings_asset` | - | super_admin | 读 |
| POST | `/automations/demo/settings/bridge` | `page.post.automation_plugin_settings_bridge` | - | super_admin | 受控 |
| POST | `/automations/extensions/inspect` | `page.post.automation_plugin_package_upload` | - | super_admin | 受控 |
| POST | `/automations/extensions/install` | `page.post.automation_plugin_package_upload` | - | super_admin | 受控 |
| POST | `/automations/plugins/demo/configuration` | `page.post.automation_plugin_configuration_save` | - | super_admin | 受控 |
| POST | `/automations/plugins/demo/disable` | `page.post.automation_plugin_instance_action` | disable | super_admin | 受控 |
| POST | `/automations/plugins/demo/enable` | `page.post.automation_plugin_instance_action` | enable | super_admin | 受控 |
| POST | `/automations/plugins/demo/schedule` | `page.post.automation_plugin_schedule_save` | - | super_admin | 受控 |
| POST | `/automations/plugins/demo/uninstall` | `page.post.automation_plugin_instance_action` | uninstall | super_admin | 受控 |
| POST | `/automations/plugins/demo/upgrade` | `page.post.automation_plugin_package_upload` | - | super_admin | 受控 |
| POST | `/automations/plugins/install` | `page.post.automation_plugin_package_upload` | - | super_admin | 受控 |
| GET | `/automations/projects/demo/invocations` | `page.get.automation_invocations_get` | - | plugins.execute:view | 读 |
| POST | `/automations/tasks/cancel` | `page.post.automation_task_cancel` | - | plugins.execute:operate | 受控 |
| POST | `/automations/tasks/confirm-scan-preview` | `page.post.scan_preview_confirmation` | - | plugins.execute:operate | 受控 |
| POST | `/automations/tasks/confirm-selection-preview` | `page.post.selection_preview_confirmation` | - | plugins.execute:operate | 受控 |
| GET | `/automations/tasks/output` | `page.get.automation_task_output` | - | plugins.execute:view | 读 |
| POST | `/automations/tasks/run-now` | `page.post.automation_task_run_now` | - | plugins.execute:operate | 受控 |
| POST | `/automations/tasks/selection-preview` | `page.post.selection_preview_start` | - | plugins.execute:operate | 受控 |
| GET | `/workspaces/automations` | `page.get.render_automations` | - | plugins.execute:view | 读 |

## 系统设置

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| POST | `/logout` | `page.post.logout` | - | 当前会话 | 受控 |
| GET | `/settings/accounts` | `page.get.render_admin_accounts` | - | super_admin | 读 |
| POST | `/settings/accounts/123/reset-password` | `page.post.admin_account_reset_password` | - | super_admin | 受控 |
| POST | `/settings/accounts/123/role` | `page.post.admin_account_role` | - | super_admin | 受控 |
| POST | `/settings/accounts/123/toggle` | `page.post.admin_account_toggle` | - | super_admin | 受控 |
| POST | `/settings/accounts/create` | `page.post.admin_account_create` | - | super_admin | 受控 |
| POST | `/settings/accounts/feishu-approval/challenge` | `page.post.feishu_approval_binding` | - | super_admin | 受控 |
| POST | `/settings/accounts/feishu-approval/revoke` | `page.post.feishu_approval_binding` | - | super_admin | 受控 |
| POST | `/settings/accounts/feishu/123/revoke` | `page.post.identity_binding_update` | - | super_admin | 受控 |
| POST | `/settings/accounts/feishu/123/update` | `page.post.identity_binding_update` | - | super_admin | 受控 |
| POST | `/settings/accounts/identities/save` | `page.post.identity_save` | - | super_admin | 受控 |
| POST | `/settings/accounts/mcp-clients` | `page.post.mcp_client_control` | - | super_admin | 受控 |
| POST | `/settings/accounts/persons/save` | `page.post.person_save` | - | super_admin | 受控 |
| POST | `/settings/accounts/wechat/123/revoke` | `page.post.wechat_device_update` | - | super_admin | 受控 |
| POST | `/settings/accounts/wechat/123/update` | `page.post.wechat_device_update` | - | super_admin | 受控 |
| POST | `/settings/accounts/wechat/logins` | `page.post.wechat_login_create` | - | super_admin | 受控 |
| GET | `/settings/accounts/wechat/logins/demo` | `page.get.wechat_login_status` | - | super_admin | 读 |
| POST | `/settings/accounts/wechat/logins/demo/cancel` | `page.post.wechat_login_action` | cancel | super_admin | 受控 |
| POST | `/settings/accounts/wechat/logins/demo/verify-code` | `page.post.wechat_login_action` | verify-code | super_admin | 受控 |
| GET | `/settings/llm` | `page.get.llm_settings_render` | - | super_admin | 读 |
| POST | `/settings/llm/activate` | `page.post.llm_settings_post` | activate | super_admin | 受控 |
| GET | `/settings/llm/audit` | `page.get.llm_settings_get` | audit | super_admin | 读 |
| POST | `/settings/llm/balance/refresh` | `page.post.llm_settings_post` | balance | super_admin | 受控 |
| POST | `/settings/llm/candidates` | `page.post.llm_settings_post` | save | super_admin | 受控 |
| POST | `/settings/llm/credentials/clear` | `page.post.llm_settings_post` | clear | super_admin | 受控 |
| POST | `/settings/llm/models/refresh` | `page.post.llm_settings_post` | refresh | super_admin | 受控 |
| GET | `/settings/llm/performance` | `page.get.llm_settings_performance` | - | super_admin | 读 |
| GET | `/settings/llm/reviews` | `page.get.render_reviews` | - | super_admin | 读 |
| POST | `/settings/llm/reviews/demo/approve` | `page.post.review_action` | approve | super_admin | 受控 |
| POST | `/settings/llm/reviews/demo/reject` | `page.post.review_action` | reject | super_admin | 受控 |
| GET | `/settings/llm/reviews/items` | `page.get.reviews_list` | - | super_admin | 读 |
| POST | `/settings/llm/rollback` | `page.post.llm_settings_post` | rollback | super_admin | 受控 |
| GET | `/settings/llm/status` | `page.get.llm_settings_get` | status | super_admin | 读 |
| POST | `/settings/llm/test` | `page.post.llm_settings_post` | test | super_admin | 受控 |
| GET | `/settings/modules/data` | `page.get.legacy_business_modules_data` | - | super_admin | 读 |
| GET | `/settings/modules/demo/audit` | `page.get.legacy_business_modules_data` | - | super_admin | 读 |
| GET | `/settings/modules/demo/data` | `page.get.legacy_business_modules_data` | - | super_admin | 读 |
| POST | `/settings/profile/automation-quick-plugins` | `page.post.automation_quick_plugins_save` | - | plugins.execute:view | 受控 |
| POST | `/settings/profile/avatar` | `page.post.admin_avatar_upload` | - | 当前会话 | 受控 |
| POST | `/settings/profile/mobile-navigation` | `page.post.mobile_navigation_save` | - | 当前会话 | 受控 |

## 已有页面的插件入口

| 方法 | 示例路径 | MCP 工具 | 动作 | 入口权限 | 类型 |
| --- | --- | --- | --- | --- | --- |
| GET | `/page-extensions/ai_service` | `page.get.list_extensions` | - | ai_service:view | 读 |
| POST | `/page-extensions/ai_service/open` | `page.post.open_extension` | - | ai_service:view | 读 |
| GET | `/page-extensions/automations` | `page.get.list_extensions` | - | plugins.execute:view | 读 |
| POST | `/page-extensions/automations/open` | `page.post.open_extension` | - | plugins.execute:view | 读 |
| GET | `/page-extensions/complaints` | `page.get.list_extensions` | - | customer_service:view | 读 |
| POST | `/page-extensions/complaints/open` | `page.post.open_extension` | - | customer_service:view | 读 |
| GET | `/page-extensions/customer_service` | `page.get.list_extensions` | - | customer_service:view | 读 |
| POST | `/page-extensions/customer_service/open` | `page.post.open_extension` | - | customer_service:view | 读 |
| GET | `/page-extensions/dispatch` | `page.get.list_extensions` | - | dispatch:view | 读 |
| POST | `/page-extensions/dispatch/open` | `page.post.open_extension` | - | dispatch:view | 读 |
| GET | `/page-extensions/driver_delivery` | `page.get.list_extensions` | - | driver.delivery:view | 读 |
| POST | `/page-extensions/driver_delivery/open` | `page.post.open_extension` | - | driver.delivery:view | 读 |
| GET | `/page-extensions/finance` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_assets` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_assets/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_best_bills` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_best_bills/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_books` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_books/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_cashier` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_cashier/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_delivery_bills` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_delivery_bills/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_funds` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_funds/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_orders` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_orders/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_payroll` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_payroll/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_ronghui_bills` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_ronghui_bills/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_xinxiang` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_xinxiang/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/finance_yunda_bills` | `page.get.list_extensions` | - | finance:view | 读 |
| POST | `/page-extensions/finance_yunda_bills/open` | `page.post.open_extension` | - | finance:view | 读 |
| GET | `/page-extensions/handbook` | `page.get.list_extensions` | - | handbook:view | 读 |
| POST | `/page-extensions/handbook/open` | `page.post.open_extension` | - | handbook:view | 读 |
| GET | `/page-extensions/harness` | `page.get.list_extensions` | - | ai_assistant:view | 读 |
| POST | `/page-extensions/harness/open` | `page.post.open_extension` | - | ai_assistant:view | 读 |
| GET | `/page-extensions/line_haul` | `page.get.list_extensions` | - | line_haul:view | 读 |
| POST | `/page-extensions/line_haul/open` | `page.post.open_extension` | - | line_haul:view | 读 |
| GET | `/page-extensions/line_waybills` | `page.get.list_extensions` | - | line_waybills:view | 读 |
| POST | `/page-extensions/line_waybills/open` | `page.post.open_extension` | - | line_waybills:view | 读 |
| GET | `/page-extensions/overview` | `page.get.list_extensions` | - | super_admin | 读 |
| POST | `/page-extensions/overview/open` | `page.post.open_extension` | - | super_admin | 读 |
| GET | `/page-extensions/receipts` | `page.get.list_extensions` | - | business.query:view | 读 |
| POST | `/page-extensions/receipts/open` | `page.post.open_extension` | - | business.query:view | 读 |
| GET | `/page-extensions/tracking` | `page.get.list_extensions` | - | business.query:view | 读 |
| POST | `/page-extensions/tracking/open` | `page.post.open_extension` | - | business.query:view | 读 |
| GET | `/page-extensions/warehouse_monitor` | `page.get.list_extensions` | - | warehouse.monitor:view | 读 |
| POST | `/page-extensions/warehouse_monitor/open` | `page.post.open_extension` | - | warehouse.monitor:view | 读 |
| GET | `/page-extensions/waybill_entry` | `page.get.list_extensions` | - | waybill.write:view | 读 |
| POST | `/page-extensions/waybill_entry/open` | `page.post.open_extension` | - | waybill.write:view | 读 |
| GET | `/page-extensions/waybill_query` | `page.get.list_extensions` | - | business.query:view | 读 |
| POST | `/page-extensions/waybill_query/open` | `page.post.open_extension` | - | business.query:view | 读 |
