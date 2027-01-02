---
module: 寄件查询
type: 业务说明
status: active
updated: 2027-01-02
---

# 寄件数据查询与覆盖范围

融辉和韵达的寄件查询由 Console 通过 `POST /internal/v1/mcp/business/send-waybills-query` 请求 Agent 核对范围。夜间同步插件独立采集并写入同一数据库，页面查询不启动夜间任务。

百世 V5 的[开单日寄件核对](transport_automation.md#按开单日核对百世寄件)通过 `review_shipping_day` 按授权站点只读查询。原站按子单分页，核对完整后归集为主单。下文的融辉、韵达夜间同步和录单成本规则不适用于该入口。

## 寄件字段与金额（2026-10-14）

从 2.1.0 起，[融辉寄件](../agent/service_v2_plugins/sync_daily_send_orders_v2/manifest.json)和[韵达寄件](../agent/service_v2_plugins/sync_yunda_send_waybills_v2/manifest.json)的飞书总成本字段统一为 **录单运费**，Console 统一读取 `recorded_cost`，只显示一项 **录单成本**。它不是客户运费，也不再写入 `transfer_fee`。融辉从原页 `GUEST_FREIGHT`（原页标签“录单金额”）读取；韵达普通寄件逐票读取原页编辑器 `renderer.price.Total`，填仓寄件读取本次列表 `Total_Cost_Money`。普通列表成本可能被掩码，不能拿掩码替代编辑器金额，也不能使用旧成本填补新查询失败。

| 字段 | 融辉原页 | 韵达原页 |
| --- | --- | --- |
| 实际重量 | `BILL_WEIGHT` | `Gross_Weight` |
| 目的网点 | `DISPATCH_UNDERLING_SITE`；`DESTINATION` 是目的地 | `Buyer_Destination_Dot_Name` |
| 计费重量 | `FEE_WEIGHT`，独立保留 | 不用其他重量猜测 |
| 运费 | `FREIGHT` | `Freight` |
| 到付款 | `TOPAYMENT` | `COD` |
| 代收货款 | `GOODS_PAYMENT` | `Collection_Money` |
| 保价金额 | `INSURANCE` | `Insured_Amount` |
| 寄件地址 | `SEND_MAN_ADDRESS` | `Sender_Address` |
| 需要回单 | `BL_INDENTURE` | 编辑器 `Delivers_Return`；`Return_Type` 是退回件 |

金额用 Decimal 校验，保留真实零值；缺失、非数值、非有限数字或身份不唯一必须明确失败/无数据，不能替换为零。迁移 `060_platform_waybill_fields.sql` 新增平台费用、地址与回单字段，刷新跨库视图并撤销旧覆盖证明。旧成本不自动拷入新字段，旧融辉重量在重新读取前显示“历史重量（待核验）”。Console 缺失/非法成本显示无数据并停止对应汇总。

韵达详情按原页“全部历史数据”选项显式请求 `history=extra`；`history=now` 在原页标为“近10月”，不能用它的空结果判定历史运单不存在。普通寄件只按列表 `Sign_State` 原文“已签收”/“未签收”映射 `signed`/`in_transit`，未知值阻断同步。填仓单按精确运单根的 `smi.info.scanFlag` 键集合判断：存在 `signed` 为已签收，否则存在 `send`、`transfer` 或 `deliver` 为运输中；缺失、空集合或仅有问题标记均失败。两种来源不互相回退，历史回填不默认运输中。编辑器返回的 `Logistics_Id` 必须与请求精确一致，再使用 `price.Total`。

飞书历史字段按已有字段 ID 原位改名、按唯一运单编号更新托管字段，保留记录 ID、附件、关联和人工列。普通日期、编号、体积重量同义字段统一；旧名称与新名称同时存在等歧义不能任选其一。源列表未返回的既有飞书记录保留并报告，不能据此删除；缺单号的业务行也不能猜测匹配。韵达普通 Sheet 保持现有当日快照语义，历史全集位于对应 Bitable 和运单数据库。

## 融辉在途轨迹（2026-10-15）

融辉寄件列表（`FIND_BILL_SEND`）只返回签收状态，不含扫描或轨迹字段，因此同步写入的 `scan_status` 为空，状态列只显示“运输中”；韵达同步逐单读取原站扫描描述，所以有到站信息。

独立 V2 插件 `sync_ronghui_route_status_v2` 在后台补齐融辉进度：读取后台所有未签收、未作废的融辉单（`waybill_db.ronghui_waybills`，每轮最多 2000 单），按 5 单一批、逗号分隔单号调用融辉快件跟踪接口 `FIND_SACN_TRACK_BY_CODE_MAIN`（2026-10-15 在生产账号只读核实：2 单一次返回 190 行，含子单），取主单及其子单中最新一条扫描，写成“快件已到达长沙分拨”“快件在长沙分拨已发出，发往天津分拨”等短文本；主单出现签收扫描时同时改为 `signed`，之后不再刷新。单批响应超过传输上限时改为逐单查询。只写有变化的行，宿主更新后立即回读核对。定时在项目设置中配置（建议每小时一次），查询页只读数据库，不增加打开页面时的原站请求。

宿主接口 `connector.boyi.ronghui_route_projection@1`（`list_pending`/`update_routes`）只做列表和写回，实现见 `agent/agent/automation_plugins/route_status_handlers.py` 与 `agent/plugin_core_adapters/route_status.py`；措辞、子单和签收判断在插件 `payload/action.py`。寄件同步与页面补查发布的 `scan_status` 为空时保留已有值（`shared/runtime_repositories.py` 的 `PRESERVED_WHEN_EMPTY_FIELDS`），非空时仍以来源为准；发布回读核验对空值同样不要求覆盖。回归见 `tests/test_ronghui_route_status_v2.py` 与 `tests/test_waybill_source_coverage_mysql.py`。

## 已实现的路径

- 发货计费吨位复用 `waybill_query.collect_ronghui_day` 完整分页，在 `shipment_source.py` 中按宿主唯一用途账号、真实站点与开单日期构建本次快照，不新增账本或复用旧展示重量。每次按需刷新，因此能排除已从原查询消失的作废单；详细来源合同与验收边界见 [发货吨位与飞书知识](shipment_knowledge_queries.md)。

- [Agent 寄件查询](../agent/agent/send_waybills_business.py)按来源和日期检查覆盖记录。精确单号查询未要求强制刷新且仅命中一条库内记录时，返回 `cached_exact`。单号补查只新增或更新匹配记录。来源补查不完整时返回 `partial`，即使响应中附有本地记录，也不能据此判定查询范围已完整。
- `agent/plugin_core_adapters/waybill_query.py`：组合真实原生分页/详情接口、现有字段转换及数据库；不在 Agent 内层依赖 tools。宿主提供已核实的来源与当前权限观察器，浏览器和插件不能自报“已验证”。
- `shared/waybill_pagination.py`：校验总数、分页停止条件、重复实体和页间总量变化。上游目前使用按日分页，没有伪造增量游标。
- `shared/waybill_source_coverage.py`：实体键为平台 + 稳定业务来源 + 上游实体；账号只表示调用绑定，换账号不会另造实体。覆盖记录另包含权限范围、日期、观察时间和版本。
- `agent/migrations/045_waybill_source_coverage.sql`：新增来源身份和覆盖表。旧行起初保持 NULL；仅在原平台本次精确返回能核实旧原生采集身份时原位补全，规则见下文，不按账号或插件名猜归属。
- 两个同步工具与两个实际生产 projection 均接入来源范围写入器。已证明完整分页的夜间快照才可替换对应平台/来源/权限/日期范围；精确补查不删除其他行；缺 scope 证明不执行 SQL 写入并明确 partial/失败。
- `console/database.py`：同一响应的列表、总数和汇总在同一 MySQL 一致性快照中读取。
- `agent/plugin_core_adapters/arrival_report.py`：提供历史发布与写入证据读取。当前 V2 允许后续成功的到货清单用本次有效结果覆盖原到货表；查询失败或写结果未知必须明确报告，不能作为成功发布或自动重放的依据；不改统计算法。

## Console 查询与后台补查

列表调用 `search_waybills(..., include_amounts=False)`，只返回明细页、分页信息及全筛选范围的总行数和金额异常字段数。数据库在同一只读快照按缺失字段数量分组，非标准金额文本单独取回并复用 Python 金额校验。普通数字、缺失平台费用与异常文本须与完整汇总一致。需要全部金额、来源和日期汇总的调用保留默认 `include_amounts=True`。两种模式共用筛选、排序和分页逻辑。

**按日期查询。** 打开含融辉或韵达的查询页面，或点击“查询”时，浏览器先隐藏旧列表，经同源 `POST /waybills/source-refresh` 提交来源和日期。未指定日期也未填关键词时默认今天，单次最多 31 天。博益自有单与 OCR 数据直接读本地库。

Console 使用真实 MySQL 管理员会话和查询权限签名调用 Agent。应急 Basic Auth 不能查询原平台或查看旧平台记录。Agent 按[日期及身份规则](#日期及身份规则)核对每个账号的覆盖范围，当天和未完整覆盖的历史日需要补查。仅在结果完整时，页面才用 `X-Requested-With: WaybillAjaxSearch` 读取相同日期范围的列表。补查不完整、失败或超时只显示原因。

**按关键词查询。** 选了日期时，先核对所选范围，再按关键词和其他条件筛选。只填运单号、电话、收货人或发货人时，先查询全部日期的已入库记录，包括博益自有单和融辉、韵达已同步的记录。

[寄件页面](../console/templates/waybills.html)从当前页找出未签收且未作废的融辉、韵达运单，按开单日期去重。若有 1 至 10 个日期，按页面所选来源逐日调用 `/waybills/source-refresh`，全部完成后重读列表。超过 10 个日期或核对失败时，保留已同步的状态并显示原因。清空关键词后恢复按日期查询。

**连续查询与并发。** 同一 Console 进程只合并来源、起止日期相同且仍在进行的请求。请求结束后，下一次查询会重新向 Agent 核对覆盖范围。已有完整日覆盖的历史日期可以跳过原站采集。翻页、排序和改变每页条数只读库。离开页面会中止浏览器等待，服务端已开始的调用继续执行。

补查与其他用户直接查询经 `call_blocking` 使用独立的 16 线程池，来源准备（插件目录与账号读取）也在该线程池执行，并在一次插件目录 `read_scope()` 快照内读取寄件同步实例（无快照时逐项目建连约 36 秒，会超过 30 秒准备上限），不再与插件 Broker/Host 调用共用事件循环默认线程池（2 核 ECS 上仅 6 个线程）；2026-10-20 实测客服采集运行期间补查因此排队约 40 秒。融辉与韵达最多使用两个线程并行补查，各平台复用一条数据库连接，并一次读取日期区间的覆盖记录。同一平台的多个网点账号（融辉大祥站、大祥S站）同时向原平台拉取，单个账号内的日期仍按顺序请求；写库仍在该平台的一条连接上按账号顺序发布，一个账号失败时其他账号已拉取的日期照常发布，本次结果仍标为不完整。按日期查询不再先读取无用缓存；发布使用显式事务、批量锁定候选与批量插入，内容未变化的行不更新。遗留实体的唯一身份判定、取消状态保留和失败回滚保持不变。韵达每票需读取详情、原始数据和（普通寄件）编辑器金额，并发度由 `yunda_send_waybills.ENRICH_MAX_WORKERS` 控制，结果保持原列表顺序，任一票失败整次读取失败；夜间同步共用同一实现。2026-11-11 实测韵达寄件/填仓列表接口拒绝每页超过 100 行（HTTP 400，`rows必须小于等于 100`），实时查询与夜间同步因此失败；`fetch_send_page`/`fetch_special_line_page` 现把超过 100 行的逻辑页拆成连续的 100 行上游页合并返回（`YUNDA_LIST_MAX_ROWS`），已安装的夜间插件无需升级。逐票并发尚未在线上验证，暂保持逐票读取（1）。同日只读核实：列表的电话和录单成本带掩码、无到付款/回单/体积重量；编辑器详情的姓名电话与原始数据一致但收件地址不同（原始数据为完整地址），因此普通寄件仍读编辑器与原始数据；快件跟踪详情 `Ids[]` 一次传 5 单与逐票结果完全一致，现按 5 单一批读取（`DETAIL_BATCH_SIZE`），批量结果缺某单时只对该单单独重读。2026-11-12 起已解密的单不再重复解密：按天读取本账号范围同日已发布行，韵达列表 `Modify_Date` 为空（未修改）、库中电话/地址/录单成本/回单完整且无掩码、列表掩码电话前后位与库中一致、运费未变时，复用库中的原始数据与编辑器字段（`yunda_send_waybills.reuse_decrypted`），只对新单和改过的单调用原始数据与编辑器接口。普通寄件的扫描与签收状态来自本次列表（`Scan_Description`、`Sign_State`），详情接口只多给到付款和体积重量，这两项只随改单变化，因此复用的普通寄件同时跳过详情接口，从库中 `to_pay_amount` 与 `weight_volume` 的“体积重”取值（`yunda_send_waybills.stored_detail`，2026-11-12 线上 31 单对照与真实详情生成的记录完全一致；同次 8 单扫描状态、5 单签收状态与库中不同，故状态不能读库）；专线签收状态依赖详情扫描标记，仍读详情。2026-11-12 实测 7 天 32 单：列表 1.7 秒，详情约 39 秒（单批 5 单约 3 秒）。库读取失败时全部重新解密。失败时页面按平台显示错误码与 `异常类型 状态码 接口文件名`，不含原文。

## 博益运单修改

作废（`POST /waybills/{id}/status`）只对博益开单和 OCR 开放；融辉、韵达寄件以原站为准，详情不显示作废按钮，服务端也拒绝其作废请求（2026-10-14）。原站已取消的平台单由同步与人工核实后剔除，不在后台作废。

查询详情可修改未作废的博益开单（`source=manual`），OCR 和平台同步单只读。`GET /waybills/{id}/edit-data?source=manual` 返回当前字段与原值指纹；`POST /waybills/{id}/manual-update` 提交稳定请求 UUID、指纹与 `field_*` 字段，使用与新建相同的规范化和当前生效的扩展校验。修改不能改变运单号。

仓储在同一事务中锁定精确博益记录，核对原值指纹、保存字段差异并写 `boyi_waybill_edit_logs`。旧版本、已作废或来源错误明确拒绝，重复请求幂等返回原结果。`GET /waybills/{id}/edit-history?source=manual` 在用户展开记录时读取修改人、时间和前后值；保存后刷新列表和详情，打印继续读取最新数据。迁移 057 的实体库及权限要求见 [分库说明](database_domains.md)。

## 日期及身份规则

[日覆盖检查](../shared/waybill_source_coverage.py)要求平台、来源范围、权限范围、账号和业务日期全部匹配。只有早于上海时区当天、`final_day` 为真且 `complete_through` 有值的日期才算完整。当天 23:55 的采集也不能算日终覆盖。强制刷新会重新读取所选范围。中断、缺页、总数变化不发布覆盖。单号更新会使相应日覆盖失效，后续完整查询重新核实。

只在相同平台、已验证业务来源与实体键下更新；不同平台同号不合并，同范围重复身份明确报错。取消状态保留。完整替换不删除另一权限范围或身份不明的旧行。列表每次响应一致，不提供跨多次 HTTP 请求冻结同一分页版本的承诺。

旧原生采集器 `WaybillRepository.sync_records` 将平台写入 `source`，将平台返回的 `BILL_CODE`／`Logistics_Id` 写入 `waybill_no`，且不绑定录入文档或人工开单人。现在只有已审核的 `ronghui:native-waybill`／`yunda:native-waybill` 来源、本次返回的 `source_record_id` 与 `waybill_no` 精确相同，且数据库中存在唯一、平台和单号二进制精确匹配的上述旧采集行时，才在同一事务中原位补全来源身份。保留原主键、创建时间和已取消状态，其他业务字段采用本次真实值，不要求金额、日期或收件信息与旧值相同。这样首次查询及再次刷新都不会另插一份旧运单，也不会重复汇总金额。

多个旧候选、旧行与其他已确认身份同时存在、残缺来源字段、录入文档／人工开单人标记，以及自定义来源与旧行重叠，均在业务行更新前明确失败并回滚本次发布，不选第一条、不删除历史行或在页面隐藏重复。未在本次真实结果出现的未知旧行继续保留。夜间写后核验与提交响应丢失时的精确回读共用同一身份判定；原位补全计为更新，不能伪报新增。

## 已核验的原页范围与剩余边界

`waybill_query_scope.py` 现从原平台读取当前登录业务上下文、查询权限模式和实际查询过滤器，生成 `current_query_profile` 覆盖范围。融辉读取原页唯一 `loginSiteCode`，韵达读取 `/client/user/info` 的组织/网点类型与原页分享、用户和建单人限制模式；请求前后再次观察，不允许采集中范围漂移。韵达实际账号由后台明确的默认绑定选择，缺失或有多个默认绑定明确失败；融辉只使用已启用寄件同步实例（`sync_daily_send_orders_v2` 的 `daily_send_source`）绑定的账号，每个账号只保留本账号登录网点（`loginSiteCode`）发出的单，单号详情补查同样拒绝其他网点（2026-10-14 用户确认融辉只要邵阳大祥站、邵阳大祥S站）；账号使用同时登记到发布/凭据修改互斥范围。相同来源换账号保持实体身份，覆盖另行核验。

这证明的是当前原页查询权限与过滤器覆盖，**不声明全组织完整**，响应固定给出 `all_organization_complete=false`。上游没有返回权威全网点可见集合，不能把管理员字样或站点码单独当作全组织权限。缺上下文、登录失效或解析矛盾仍返回本地快照和明确 partial，不能伪造平台空结果。

2026-09-09 在用户新开并登录的两平台标签页完成只读验证，原工作中的融辉标签未操作。融辉原生 `FIND_BILL_SEND` 查询返回 4 行，分别精确读取 `getBillByCode`，每次唯一实体与请求单号一致；原页“寄件日期”及列表/详情实际字段均为 `REGISTER_DATE`。已同步修正夜间插件字段映射，数据库插入时间 `INSERT_DATE` 不再充当寄件日期。韵达原生寄件列表返回 1 行；其详情接口返回包含子单的 15 个节点，所有节点共享父单 `Logistics_Id`，因此必须匹配唯一的外层单号键，不能取第一个 logistics 节点。寄件列表与精确父单详情的 `Mail_Date` 实际相同。测试数据只模拟外部 HTTP 边界，未对生产业务做写入。

韵达页面同时嵌入编辑器，分享模式声明实际重复两次但内容一致；观察器允许同值重复，冲突仍报错。此前浏览器目标串页问题通过新标签精确定位解决；该次停止核验记录不再代表当前阻塞。当前证据不包括 ECS 保存账号配置的实际运行或所有组织/权限模式的遍历。

## 验证与复现

按[隔离验收环境](../tests/v32_acceptance/environment.md)准备独立的本机 MySQL 8 测试实例。以下测试会创建并删除随机命名的测试库，必须使用专用测试环境。下例通过隔离脚本运行。

```bash
bash tests/v32_acceptance/isolated_environment.sh run python -m pytest -q \
  tests/test_waybill_source_coverage.py tests/test_waybill_source_coverage_mysql.py \
  tests/test_daily_send_production_adapter.py tests/test_daily_send_core_handlers.py \
  tests/test_daily_send_plugin_router.py tests/test_yunda_source_contracts.py \
  tests/test_host_primitive_handlers.py agent/tests/test_phase7_sync_tools.py \
  tests/test_waybill_query_profiles.py
```

重点核对分页和转换、来源及权限隔离、尾段补查、取消时等待线程结束和失败时保留已有记录。隔离用例使用合成的外部响应，不能代替原站核验或[完整验收](low_maintenance_v32.md#复现与发布准备)。

## 更新与回退

本次包含共享表迁移和宿主接口更新，属于核心更新。先备份、隔离迁移和验收，再按项目发布流程更新；本文件不授权 ECS 发布。迁移只新增列/表，不删除旧业务字段。回退代码不能撤销外部业务写入；保留新增列及新来源数据，回退版本不得继续旧的按平台整日删除路径。发布前必须完成生产 scope 核验及全量适用验收，未完成不得标记为可发布。

## 签收与回单缩略图（2026-11-12）

寄件运单查询的“签收 / 回单”列为已签收的融辉/韵达行（含已绑定平台单的博益单）显示签收照片与回单照片，点开“签收凭证”弹窗分页查看大图（页面规格见 `console/CLAUDE.md`）。行进入可视区后才读取，不影响列表本身的查询速度。Agent 只读接口 `waybill-photos`（`agent/agent/tms_runtime/waybill_photos.py`）只接受平台和运单号，来源均于当日在生产账号只读核实：

| 图片 | 融辉 | 韵达 |
| --- | --- | --- |
| 签收图片 | 快件跟踪页“查看图片”的 `FIND_PIC_SCAN_BY_BILL_CODE`（`BILL_CODE`、`PIC_TYPE=1`），`SAVE_POS` 为 TMS 主机 `/unauth/download/` 免登录地址 | 快件跟踪 `list.html` 结果的 `monitoring.signedPic`，`https://kyscan.yunda56.com:28087/ws/` 免登录图片（图片在 28087 端口，443 拒绝连接；2026-11-16 前白名单只放行默认端口，韵达签收图一直加载失败） |
| 回单图片 | `receipts_sync` 按 `BILL_CODE` 读取回单处理记录附件 | `receipts_sync` 按 `LogisticsId` 读取寄件回单附件（INMS 图片需韵达登录态） |

回单读取失败时签收图片照常返回，并写明回单读取失败的原因，不当作“无回单”。Console 经 `/waybills/photos` 取列表（成功结果复用 10 分钟），图片经 `/waybills/photo-image` 只从上述来源读取，其他地址既不下载也不转给 Agent，下载后按地址缓存在运行目录 `waybill_photos/`。

韵达快件跟踪的 `COD` 是到付款，`Collection_Money` 才是代收货款（与上表“到付款/代收货款”一致）；轨迹结果此前把 `COD` 标成“代收货款”，已改正，并新增 `waybill_stub.to_pay_amount`。融辉轨迹详情同样新增 `TOPAYMENT` 到付款。

## 电子标签打印（2027-01-02）

在“运单业务 → 专线运单管理”下方打开“电子标签打印”（`/electronic-labels`），扫码或输入一个平台主单号、已绑定的博益单号，回车查单。查单需要业务查询权限，操作打印还需要运单录入的操作权限。核对平台主单、件数、目的站和回单标记。已作废、同号多条、数据库异常或绑定不符时先核查，不能用近似记录打印。平台主单尚未同步时先反查博益单绑定。没有任何匹配时由本人选择对应平台查询，已知绑定只允许打开该平台。交给原页助手前重新核对操作权限、单号、当前绑定和标签类型，已变更时停止并提示重新查询。不会自动向其他平台发送单号。

- 融辉和韵达的主面单通过后台已有原站接口读取，在本机打开 C-Lodop 预览。关闭或打印结果未知时不写打印次数。实际打印后按本次预览的 `print_ref` 重新核对来源、绑定、日期和账号，在同一请求 UUID 下记录一次。无法确认的打印记录先在原站核实，不能再次出纸来补记录。
- 逐件子单、回单和百世补打使用[原页助手](../console/static/browser_extensions/ronghui/README.md) 0.4.14。使用当前浏览器的原站登录账号，与服务器账号可能不同。新标签页沿用各站原生界面、模板、扫描限制、选件规则和打印组件，必须核对后由本人最终确认。登录过期或需要切换账号时，登录完成后重新从博益打开，不恢复上次指令。
- 融辉进入“运单管理 → 电子标签打印”或“回单打印”，按唯一主单查询。电子标签使用“打印面单-预览”。韵达打开子单范围选择或回单标签窗口。百世打开“运单补打”，由本人选择主单、子单、主子单或标签。
- 本地查单不打印。原站读取失败不换成博益标签。需要打印博益单时仍可从原有“打印博益面单”或录单预览入口操作。

## 原站面单打印（2026-11-18）

寄件运单查询详情的“打印”：融辉寄件、韵达寄件打印平台原站面单；绑定了融辉/韵达平台单号的博益开单同时提供“打印博益面单”和“打印融辉/韵达面单”两个按钮，后者打绑定单的原站面单（绑定单须在平台运单表中唯一且未作废）；其他博益开单/OCR 与绑定百世的博益单仍打博益面单（百世原站补打使用上方的电子标签打印入口）。平台账号只用该运单行的 `source_account_id`，缺失时明确拒绝。实现见 `agent/agent/tms_runtime/platform_waybill_print.py`，2026-11-18 用 ECS 会话只读核实：

- 融辉：“运单管理 / 主面单打印”页（补打）。菜单入口的 `authenticationKey/pageId` 作请求头，`FIDN_FACE_SINGLE_PRINT_ONE4`（`BILL_CODE`）返回该单打印数据，不带页面头会被拒为“非法的请求”。页面 `printBillNew` 整理数据、`printKH` 画默认“客户联”（页面默认：不打印运费、手机号不加密、不显示 LOGO、收件人不加密），`PRINT_INITA(0mm,0mm,80mm,100mm)` + `SET_PRINT_PAGESIZE(0,75mm,90mm)`。Agent 逐行移植并对两函数源码（去空白、内嵌图片掩码）做 SHA-256 指纹，融辉改动页面代码即停止打印并提示到原站打印；“扫码下单”图片每次从页面读取。实际打印后按页面 `updateBillPrintTime` 以 `TAB_PRINT_COUNT_ADD` 经 `saveTables` 记录，写前后各读一次 `PRINT_NUM`，加 1 才算核实。寄件账号（大祥站）有该菜单；操作场账号查不到寄件单。
- 韵达：INMS 主单打印弹窗 `printer/main/index.html`。先按开单日期在寄件列表找到该单的 `Id`（填仓列表中的单明确拒绝，原站打印未核实），`printer/main/info.html`（`ids`、`getTemplateType=new`）返回面单数据，`printer/getTemplate/.html`（`method=Print_Template`）返回 C-Lodop 模板；按页面做法对每个数据键做一次 `String.replace`，再解析为只含字面量参数的 `LODOP.X(...)` 语句。原弹窗预览隐藏了打印按钮（打印走弹窗“打印”），这里去掉该设置以便在预览中打印。打印记录为 `printer/insertPrintLog/.html`（`method=main`、`print_data[0][Logistics_Id]`），原站没有可回读的打印次数，结果标为“已提交、无法核实”。
- 浏览器：Agent 只返回白名单内的 C-Lodop 调用（`PRINT_INITA`、`ADD_PRINT_TEXT/HTM/LINE/IMAGE/BARCODE/RECT`、`SET_PRINT_STYLEA` 等），`console/static/js/platform_label_print.js` 再校验一次后执行，平台脚本不在 Console 同源运行；不使用平台的 C-Lodop 授权，预览底部不会显示平台授权方。预览关闭时 C-Lodop 返回打印份数，大于 0 才回写原站一次（同一请求 UUID 幂等）。

## 每日寄件 Excel 存 NAS（2026-11-24）

“获取当日寄件数据”（融辉，大祥站与大祥S站两个实例）与“韵达寄件运单同步”2.2.0 起，在原有飞书与数据库同步之后，把同一份当天数据写成 Excel 放到 NAS（办公室电脑映射为 `Z:\寄件数据`）：

- 融辉：`融辉寄件/<发件日期>.xlsx`，两个融辉账号合在一张表。第一列“来源网点”由宿主按所绑账号登录信息里的网点名（`userInfo` Cookie 的 `loginSiteName`）填写，插件不能自报；每个账号只替换自己网点的行，另一个网点的行原样保留（按表头名对齐）。其余列与飞书寄件表相同。
- 韵达：`韵达寄件/<寄件日期>.xlsx`，整表替换为本次结果，列与韵达寄件表相同。
- 同一天再拉取就覆盖成最新全天数据，作废单随之消失；按日期范围拉取时每天各写一个文件。当天没有寄件（融辉为两个网点合起来都没有）就不放文件（2026-11-27 用户要求，不放空表）；那天 NAS 上已有旧文件（之前的空表，或后来全部作废）时删除并读回确认已删除，删不掉记为写入结果未知。由宿主判断，插件无需升级。实例设置 `sync_nas=false` 可关闭这一步，预览（`dry_run`）不写。
- 宿主原语 `network.request` / `nas.send_data.ronghui.replace_site`（挂在 `connector.boyi.daily_send_source@1` 的 `export_workbook`）与 `nas.send_data.yunda.replace_date`（挂在 `connector.boyi.yunda_send_projection@1`），实现见 `agent/agent/automation_plugins/send_data_export_handlers.py`，表格读写合并在 `shared/send_data_workbook.py`，WebDAV 在 `shared/send_data_nas_store.py`。同一文件的写入在进程内串行：读旧表、合并、写入，再读回逐格核对；读回不一致或写后读不回记为写入结果未知。文本单元格一律按文本写入，以“=”开头的内容不会变成公式。
- NAS 经 Tailscale 用 WebDAV 访问，账号放在服务器 NAS 配置文件（默认 `~/.boyi-receipt-share/nas.env`，与回单共享同一文件）的独立键：`SEND_DATA_NAS_USER`、`SEND_DATA_NAS_PASS`，可选 `SEND_DATA_NAS_URL`（缺省用 `RECEIPT_NAS_URL`）与 `SEND_DATA_NAS_FOLDER`（缺省 `/NAS资料/寄件数据`）。每次写入时读取，缺配置、账号被拒、文件被占用（有人用 Excel 打开着，WebDAV 返回 423）都会让本次同步失败并写明原因；飞书与数据库此前已完成的写入不回退。
- 回归：`tests/test_send_data_export.py`、`tests/test_sync_daily_send_orders_plugin_action.py`、`tests/test_yunda_action_payloads.py`、`tests/test_daily_send_plugin_router.py`（真实 ZIP 沙箱）。
