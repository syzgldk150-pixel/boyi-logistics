---
module: 首页消息监控
type: 业务说明
status: active
updated: 2027-01-02
---

# 首页消息与收到工单

首页直接展示融辉、韵达消息正文、来源、时间和状态，支持分类分页及打开原系统。工单与问题件是独立来源，不能相互替代。本文只记录已核验的接口形状，不保存真实账号、运单、正文或业务数量。

## 来源与口径

| 来源 | 已核验读取边界 | 首页展示 |
| --- | --- | --- |
| 融辉公告 | 公告查询上下文；`FIND_TAB_NOTICE_NOT_SEE` | 未读公告的 `GUID/TITLE/CONTENT/CONTENT1/CONTENT2/NOTICE_DATETIME` |
| 融辉收到工单 | “工单接收方查询-工单裁定申诉”；`FIND_TAB_WORK_ORDER`，`ZRF=1`、`IS_DEL1=1`，分别查询 `WORK_STATE=2/3`，每页 50 条读完全部页 | 四个账号各自读取后按工单编号去重；操作场账号只保留责任方 `RESPONSIBLE_PARTY` 或发起方 `REGISTER_SITE` 为邵阳操作场的，其他三个账号按原页本网点结果（用户 2026-11-27 确认，取代 2026-11-18 的“操作场一个账号按四个责任方筛选”）；“已完结”不显示 |
| 融辉处理记录 | 按工单编号读取 `FIND_TAB_WORK_ORDER_DETAILS`，按 `HANDLE_DATE` 倒序分页 | `HANDLE_CONTENT/HANDLE_STATE/HANDLE_DATE`，最多最新 20 条；原系统未提供回复未读标识，不能称为“新回复数” |
| 融辉收到问题件 | 复用客服问题件查询“收到问题件查询”（`_ronghui_query`，`direction=received`，带本账号 `LOGIN_SITE_CODE`），按登记时间查最近 30 天，每页 200 条 | 我方未回复且发布网点 `REGISTER_SITE` 不为邵阳操作场。其他网点通知邵阳操作场的仍可显示 |
| 融辉被投诉方 | 只用邵阳操作场 `default` 查询“被投诉方查询” `FIND_TAB_EXCEPTION_SIDE`，携带 `CURRENT_LOGIN_SITE` 和非总部 `LOGIN_SITE_CODE`。首页按投诉时间 `EXCEPTION_DATE` 读取最近 31 天的全部分页 | 按 `EXCEPTIONSITE_SIDE` 精确匹配邵阳大祥站、邵阳大祥S站、邵阳自提部、邵阳操作场。投诉状态 `STATUS` 为待审核或仲裁状态 `ARBITRATE_STATUS` 为待审核、待复审，且最近 3 天有动态。编号为 `EXCEPTION_ID` |
| 融辉投诉方登记 | 独立投诉页按所选日期读取 `FIND_TAB_EXCEPTION_REGISTER_CS`。操作场只保留被投诉网点、投诉网点或登记网点为本场的记录，其他账号保留本网点结果 | 不在消息中心读取、计数或展示我方发起的投诉，保留“新增投诉”入口 |
| 融辉申诉 | 独立投诉页读取 `FIND_TAB_EXCEPTION_APPEAL`，按 `EXCEPTION_ID` 和 `CREATE_DATE` 标识，待审核或待处理为未完结。操作场只保留 `APPEAL_SITE` 或 `CREATE_SITE` 为本场的记录 | 不在消息中心读取、计数或展示申诉列表，保留“新增申诉”入口 |
| 融辉待接单订单 | “运单管理 / 订单管理” `FIND_TAB_UNITE_ORDERS`（只有大祥、大祥S账号有此页，其他账号跳过不算失败），按创建时间查最近 31 天、`STATUS=4`，非总部账号带 `LOGIN_SITE_CODE`（原页 `getQueryParam`） | 订单状态 4 待接单且接单网点 `PREPARE_SITE` 是本账号登录网点的单（要我方接的单；返回其他状态明确失败）；编号 `TX_LOGISTIC_ID`；订单来源 `ORDER_TYPE` |
| 融辉代取件 | “网点代取件业务” `FIND_TAB_UNITE_ORDERS_DQJ`（只有大祥、大祥S账号有此页，其他账号跳过不算失败），按下单时间 `CREATE_DATE` 查最近 31 天 | 订单状态 `STATUS` 0 待分配 / 4 待接单 / 1 待揽收（2 已揽收、3 已取消不显示，未知状态明确失败）；编号 `TX_LOGISTIC_ID` |
| 韵达问题件 | 问题件查询 `kyproblem.yunda56.com/ky_problem/public/index.php/query/list.html`，`issuer_site=1`（发布给我的），合并 `time=1`（近 30 天发布）与 `time=2`（近 3 天处理）的结果，`prob_status` 分别为 0 未处理、1 处理中（3 超时未完结不计入，用户确认 2026-11-27） | `prob_main_id/ship_no/prob_type_nm/prob_text/prob_status/site_id/created_time/reply_text/reply_time/over_time`；返回已完结记录明确失败 |
| 韵达仲裁 | 快运仲裁系统 `kyzc.yunda56.com:8090`，先打开 `/kyzc/arbitrament/arbitramentSearch` 经统一登录换取本系统会话，再 `GET .../arbitramentSearch/list`，`searchDate` 分别为 `k.declare_date`（申报时间）与 `g.assignment_update_time`（最新处理时间）后合并，`belongCate=arbitrament`，`disposeState` 传除“结算审核通过、结算审核不通过、中心不受理”外的全部状态代码，`limit/offset` 分页 | `declId/waybillCode/declType/declCategory/disposeState/declareDept/costTypeName/money/createDate/appealDate/assignmentUpdateTime`；返回终态记录明确失败；按原页图例给出 `status_tone`（退单/中心不受理红、结算审核通过绿）与 `large_amount`（金额>5000 橙色标签） |
| 韵达调拨件 | 网点运营系统“调拨件确认” `kyinms.yunda56.com/.../replaceLogistics/ReplaceLogisticsConfirm/list.html`，`Replace_Status=0`（待接单，用户确认只显示该状态），`page/rows` 分页 | `Replace_Id/Logistics_Id/Replace_Status/Replace_Status_Code/Apply_Site_Name/Replace_Site_Name/Sender_Address/Create_Time`；`Replace_Status_Code` 非 0 明确失败 |
| 韵达收到工单 | 快运工单系统 `/cssp/vue/index.html#/work-order/deal`；`GET /cssp/comp/sysComplaintSearch/compDealPageQuery` | 处理列表中的 `complaintId/compTypeName/compStatusName/compTime/listId/dealOverTime`，正文从 `GET /cssp/comp/sysCompMain/compInfo/{complaintId}` 的 `compContent` 读取 |
| 韵达催单待回复 | `GET /cssp/collaboration/sysCollaborationManage/cuiPageQuery`；`userId` 只取当前会话 `GET /cssp/sys/user/getUser` 的 `User.userId` | `complaintId/remark/colTime/listId`；保持原系统当前接收范围 |

消息中心通常显示最近 3 天（今天、昨天、前天）内有动态的未完成记录，日期规则见 `agent/agent/tms_runtime/monitoring_window.py`。动态时间取原系统时间中最新的一个：融辉工单为登记时间与处理记录（含催工单）中最新的时间，融辉公告为发布时间，韵达问题件为发布或处理时间，仲裁为申报或最新处理时间，调拨件为发布时间，快运工单为登记时间，催单待回复为催单时间。记录没有任何可读时间、或融辉处理记录读取失败时保留显示（无法证明已过期），并标明部分读取失败。韵达问题件、仲裁和调拨件原页一次最多查询 31 天（超过即 HTTP 400）。原平台的查询结果读完全部分页后按编号去重计数，超出上限时提示打开原系统。

**问题件**保留近 3 天的融辉未回复件和韵达未完结件，并补入近 30 天收到且仍待我方回复的记录。补入时按 `shared/customer_service_ai.py` 的 `problem_needs_reply` 判断，已解决或已有实质回复的记录不补入。两个时间范围有重叠，同一平台的同一问题件编号只显示、计数一次。同一运单上的不同问题件各自保留。融辉按登记时间、韵达按发布时间查询近 30 天，每次查询上限为 3000 条。韵达按处理时间查询近 3 天，仍限 500 条。

2026-11-18 起首页不再读取韵达客户端“待办事项”消息中心（未读公告、消息中心提醒及 `getTypes` 分类）：用户确认该来源更新不及时，且含大量重复推送和已处理消息。

融辉查询通过 `POST /dataQuery/findAllByCallId` 或 `findPageByCallId` 执行只读查询，工单分页使用 `pageIndex/pageSize`。CSSP 分页使用 `offset/limit`。


各来源计数范围不同，不重复相加。只有明确标记为可合计的独立来源参与总量；无法确认的总量和失败来源数量为 JSON `null`，页面显示“—”，真实成功空列表才显示零。融辉两个待办状态分开读取；已完结历史不计待办。各分类都读全量、按上述规则过滤后，按最新动态时间倒序分页；快运工单只为当前页读取正文详情。

## 首页展示

- 顶部五张卡片分别为工单（融辉待响应、待处理和韵达收到工单，韵达催单待回复单列）、问题件（融辉和韵达）、投诉·仲裁（融辉四站被投诉和韵达仲裁）、调拨件（融辉待接单订单、代取件和韵达调拨件待接单）、公告（融辉未读公告）。只合计互斥分类，参与合计的任一数量未知时显示“—”。点卡片只看该类记录，再点一次恢复全部。
- 融辉收到的问题件可以查看原有附件，回复时不能附图。需要带图发布时，从“问题件处理”页进入“发布问题件”。详见[客服系统模块说明](../agent/docs/customer_service/module_overview.md)。
- 页头“处理待办”沿用客服权限，打开问题件处理页。数字与“问题件”卡片共用两平台合计，未知时显示“—”。
- 消息中心可按“全部 / 韵达 / 融辉”切换来源，列表按时间倒序合并各分类的待办，每行标明来源与分类。每类先读第一页，“加载更多”只读取还有下一页的分类。点顶部卡片后，列表上方显示可清除的筛选标签。
- 卡片（frontend-spec 70，2026-12-01）：每条为白底卡片，优先级只由状态标签、未读红点和排序表达，不再左侧标色或整卡标色；按钮顺序固定为 稍后 → 更多 → 深色主操作 → 原页，“更多”列出当前状态允许的其他动作，“稍后”只在本页把条目排到末尾。下段的主次口径仍适用。
- 主次（用户 2026-11-28）：列表不分组、不折叠，仍按时间倒序、每条完整显示。每条先是标题、状态与时间，其下是正文（主要内容），再下一行小字是来源·类别与运单号（次要）。待我处理（收到的工单/催单、问题件、被投诉、待接单调拨件与融辉待接单订单，或记录上有可用的主动作，如仲裁“退单,可继续申报”）左侧标色、标题加粗、状态为橙色标签。每条只有一个主按钮（当前状态下轮到我做的那个，排第一），原页会拦下的按钮不显示（原页是点了才提示，结果相同）；去原页只留每条右下角“原页”。分类工具栏（融辉“新增投诉”“新增申诉”、韵达“接单”）2026-12-01 起收进消息中心标题栏的“新建”菜单，表单在消息流顶部展开。主动作清单与标色口径在 `console/static/monitoring.js`（只用于展示，不改变任何检查）。

- 在博益直接处理各类待办（不进原页）的原页功能清点与差异见 [原页处理功能清点](original_page_processing_inventory.md)（2026-11-27 阶段 0）。

## 接口与账号边界

- Console 保留 `/monitoring/summary`、`/monitoring/stream`、`/monitoring/detail-link`，新增 `GET /monitoring/items?system=&category_id=&page=&force=`，经签名内部接口 `/internal/v1/admin/monitoring/*` 调用 Agent。汇总对应内部 `snapshot`，正文对应内部 `items`。
- 首页和所有消息接口沿用真实 MySQL 超级管理员权限，不新增普通客服身份权限。Agent 继续实时核验内部服务身份、请求签名及管理员权限。
- 账号范围由服务器固定：融辉四个博益账号——操作场 `default`、大祥 `price_default`、大祥S `daxiang_s`、自提部 `self_pickup_problem_upload`（`monitoring_ronghui.ACCOUNTS`，用户 2026-11-27 确认），韵达 `yunda`。融辉四个账号并行读取、各用自己的会话，网点名称取自账号登录信息 `userInfo` 的 `loginSiteName`，多账号分类按原有责任方或发起方规则过滤操作场记录；同一记录被几个账号读到只算一次。多账号分类中某个账号登录失效或读取失败时，该类只计其他账号，分类状态为 `partial`“部分账号读取失败”并写明哪个账号未计入，平台提示条同步显示；所有参与账号都失败时数量为 `null`。客户端仅提交来源、分类、页码和刷新意图；账号、profile、目标地址由服务器确定。正文固定每页 20 条，页码范围 1–10000。
- 被投诉方（2026-12-23）只查操作场账号，校验登录网点。查询失败、账号不符或被投诉网点缺失时明确报错，数量未知，不再向分站重查。操作场是发起方或登记方也不能让其他被投诉网点进入列表。首页汇总、首屏正文、翻页与独立投诉页使用同一范围。回复与申诉由被投诉网点对应账号提交，写前核对实时登录网点与原站被投诉网点。新建入口仍可选择业务账号。
- 正文响应包含 `system/category_id/title/items/total/page/page_size/has_more/status/status_label/message/updated_at` 及缓存元数据；每条包含标识、正文、时间、来源、状态和安全原系统链接。详情链接只接受 `system/category_id`，忽略浏览器提供的 URL、菜单资源或账号。
- 采集器只调用已核验的只读 HTTP 接口；加载首页、刷新和查看正文不标记已读、不接单、不回复、不处理工单。
- 投诉/仲裁页与问题件口径（用户 2026-12-02）：后台“运单业务 → 投诉/仲裁”（`/modules/customer-service/complaints`）是融辉被投诉方、投诉方登记、申诉与韵达仲裁的完整列表，用与本页同一读取和条目（`monitoring_ronghui.search_cases`、`monitoring_yunda.search_cases`，经 Agent 只读 `/internal/v1/admin/monitoring/cases`，权限为 `customer_service:view`），可选日期（最多 31 天）、未完结/全部状态、类别与单号；首页“投诉·仲裁”只合计最近 3 天有动态的融辉被投诉与韵达仲裁。融辉被投诉按最近 31 天登记时间获取后检查修改、审核、仲裁等时间，避免遗漏早期登记、近日有进展的投诉。韵达仲裁“全部状态”不传 `disposeState`（原页只读核对：状态下拉 14 个代码，不传返回全部）。融辉问题件的操作场口径已移到 `_ronghui_query`（`shared/customer_problem_policy.py` 的 `operation_center_problem_included`），首页另用 `overview_problem_included` 在所有账号排除邵阳操作场发布的问题件。只看发布网点，不按通知网点或当前账号排除。发布网点缺失时提示读取异常。问题件处理页和自动回复沿用原范围。
- 原页处理按钮（用户 2026-11-27）：工单、投诉、申诉、代取件、调拨件、仲裁条目带 `actions`（原页按钮、置灰原因与对话框字段，规则在 `shared/original_page_actions.py`），点按钮在该消息卡内原位展开原页同款表单（2026-12-01 起，frontend-spec 70；同一时间只展开一条，Esc 或“收起”收起，草稿保留），经 `/customer-service/process` 由业务账号提交，Agent 重新读取记录、按原页检查与写入后读回；清单与原页依据见 [原页处理功能清点](original_page_processing_inventory.md)。只有用户点按钮保存才写入，刷新与查看仍不写。融辉问题件回复框打开即按原页标“已查看”。问题件展开时另按客服页同一只读详情接口读取附件，图片在卡片内查看（2026-12-01）。正文按文本渲染，原始 HTML 不执行。点击“打开原系统”后，原系统自身操作行为由其页面决定。
- 问题件（融辉、韵达）可在消息中心点“回复”就地回复（用户 2026-11-27）：条目带的 `reply` 标识（平台、业务账号、编号、方向、单号、状态）原样交给客服页同一个 `/customer-service/problems/reply`，由业务账号提交并核对原平台，权限与客服页一致。韵达需选处理状态（处理中/已处理/已完结，默认已处理），融辉回复即为已回复。输入回复时列表暂停重绘。同步超时或部分来源读取失败时，保留正在编辑或发送的回复框和发送结果，清除其他失效记录。收起后显示本轮读取结果。后台登录失效或无权限时清空列表并停止刷新。只有明确拒绝或尚未提交才允许换新请求号。网络中断、响应无法解析或写后核验不明时保留原请求号，提示先核对原平台，页面不会自动重发。回复成功的条目立即标为已回复并收起按钮。刷新后按原平台状态重新筛选，韵达近 3 天有动态且仍在处理中的问题件仍可显示。

## 会话、刷新与失败

韵达登录继续先建立寄件会话，再独立初始化报表、问题件、待办消息与 CSSP。消息页以实际 iframe 中隐藏的 `input#notice_readStatus` 已附加到 DOM 确认页面加载，消息认证仍由实际接口响应判断。CSSP 在同一浏览器 context 的客户端首页等待精确“快运工单系统”应用链接可见，再向该链接派发 `click` 事件打开临时页面；不点击或确认遮挡鼠标的公告、资料填写等业务提醒。只有 `getUser` 明确返回成功及 `User.userId` 才记为就绪；临时页面关闭后，既有保存步骤统一保存会话。四个可选来源各最多 10 秒、共享 40 秒预算，并受现有 staged 登录总期限约束；单个子系统失败不清除已建立的寄件登录态。快运仲裁系统不在登录初始化中：每次读取先打开仲裁查询页，跟随韵达统一登录的授权跳转换取本系统会话；最终页面不是仲裁查询页即按登录失效处理，不提交任何表单。

`query_session_initialization` 只持久化上述四个子系统的固定 `status/code`，正常账号状态刷新保留，退出登录时清除；不保存任意原页响应或认证数据。

升级后应在后台韵达账号管理中重新登录一次，以初始化新增子系统会话。已有会话缺少消息/CSSP Cookie 时明确显示该来源不可用，不用其他账号或旧成功值掩盖失败。凭据和 Cookie 只由现有 SessionBroker 管理，消息模块不保存凭据，不将正文写入数据库或运行文件。

首页首次打开、重新可见和手动刷新只发实时 GET，汇总与正文传 `force=1`，不再同时打开 SSE。每次汇总完成 60 秒后再刷新。服务端仍为其他调用方保留 55 秒进程内缓存和 SSE 接口。手动刷新不调用全能力健康矩阵、不触发业务写操作。

首页汇总在同一请求里并发读取韵达和融辉，双平台合并查询最多等待 40 秒，给接口鉴权与返回预留 5 秒。某个平台超时时，仍返回本轮已完成平台的数字和正文，超时平台标明原因，相关合计未知。未结束的平台读取自行关闭会话，迟到结果不写入汇总缓存或首屏。上次读取结束前，新的双平台汇总不再发起同一平台的读取。首屏可带 `first_pages=1`，只有实时强制读取且未选择缓存时生效。Agent 在本轮账号会话内复用融辉菜单。数量与正文来自同一批数据，跨账号按原标识去重。近 30 天待回复记录与其他问题件共用同一分类、网点筛选和分页，首页无需单独请求客服待办。

汇总缓存只保存原来的统计信息。可复用的首屏正文随当前响应返回，每类最多 20 条，所有类别合计限制在 512 KiB 的紧凑 UTF-8 JSON 内。需要额外请求才能生成正文的韵达工单、未完整读取的分类和超限类别走原明细接口。浏览器逐类核对来源、时间、总数、条数、页大小及下一页标记。切换筛选、翻页和明细重试都用原有实时读取。旧客户端可省略参数，旧服务端未附带正文时请求原明细接口。验收见[双平台读取测试](../agent/tests/test_monitoring_round.py)和[浏览器测试](../console/tests/test_monitoring_all_tab_browser.py)。

问题件的业务账号核对最多等待 20 秒，仅在同一签名身份和相同等待预算下共用一次正在进行的只读查询。账号核对失败时明确告知本次回复未提交，写操作不合并。收起后重新打开会核对最新依据，[未变化的建议直接复用](../agent/docs/customer_service/module_overview.md#同一问题件复用建议)。AI 余额不足暂停建议，人工回复保持独立，详见[客服系统说明](../agent/docs/customer_service/module_overview.md#卡顿排查与-ai-暂停)。

概览的分类汇总和正文分别显示读取状态。未知合计为 `null`，页面显示“—”。失败时清空对应旧内容和数字，单一来源失败保留其他来源的本次成功结果。请求等待 8 秒后提示较慢，读取超时依次为 Agent 45 秒、Console 50 秒、浏览器 55 秒。临时失败按 2、5、15 秒重试，之后每 60 秒检测。后台会话失效或无权限时停止该查询。隐藏页面中止读取，过期请求不能覆盖当前结果。自动重试只用于读取。

首页不再展示“今日应签未签”统计，也不请求或轮询飞书应签明细；手动刷新、自动刷新和页面重新可见时均只更新消息与工单。应签数据直接在飞书表查看，每日应签插件及其同步定时由原自动化项目管理。

## 维护与验收

聚合、缓存和入口位于 `agent/agent/tms_runtime/monitoring.py`；平台协议分别位于 `monitoring_ronghui.py`、`monitoring_yunda.py`。Console 代理位于 `console/services/monitoring_finance.py`，页面与浏览器交互位于 `console/templates/portal.html`、`console/static/monitoring.js`。新增来源必须先核验真实原页字段、接收范围及状态，再修改适配器。

离线测试覆盖解析失败、登录失效、部分来源失败、分页、重复记录、未知数量、缓存范围、浏览器参数注入和只读请求边界。真实账号验收应在同一时间和筛选范围核对原页的正文、状态、数量与链接；不能用固定业务数量作为长期测试期望。

上线情况：本页所述功能已随 2026-11-27 至 2026-12-03 的各次发布上线 ECS（融辉四个账号的消息中心 2026-11-27 起，卡片内原位处理 2026-12-01，自动接单 2026-12-02 的 `40e9be7a`）。以后的改动仍按既有发布入口发布，并用真实账号在原页核对后，才能说线上已采用。

## 自动处理的执行限制

自 2026-12-26 起，自动回复和自动接单均需主程序复核原站证据。客服问题件和工单自动回复检查原文、金额字段、历史内容与拟发送的内容，发现费用、赔罚、调价、责任认定或信息不完整时留给人工。后台本人原页操作沿用原有权限。批量接入韵达客服工单池与接受韵达取件调拨件属于两种业务。

融辉 `FIND_TAB_WORK_ORDER` 在尚未裁定、未进入申诉时也会返回 21 个空的赔付、索赔及扣罚栏位。自动响应通常要求 `WORK_VERDICT_STATE` 为“待裁定”、`VERDICT_STATUS` 为整数 0。只有 `WORK_TYPE` 精确为“通知类-无需响应完结”时，也接受两个裁定字段都存在且均为 `null`。这类通知仍须核对全部 21 个栏位，缺栏转人工。

两种情况都要求 `APPEAL_STATUS` 和 21 个栏位全部存在且均为 `null`，其他裁定与申诉资料均未填写，才跳过这些空栏。其余金额、正文、处理记录和回复内容仍需复核。定时响应还须核对工单、运单、类型、类别及登录网点，确认仍待响应、无已有响应且历史读取完整。运输工作台保留独立的普通催派范围与授权检查。

定时插件和[运输工作台](transport_automation.md)的单票取件接单、工单响应共用 `141_automatic_service_claims.sql` 的防重记录。提交前核对身份、来源和费用，再占用当前平台、业务与原始单据的唯一记录。确认成功、回读失败或提交后失联均不得自动重试。实例内的处理记录继续服务于提醒和进度，不得用重装或切换客户端绕过核验。

工作台只允许本日符合条件的融辉待接订单、韵达待接调拨件和融辉普通催派首次响应。两类执行入口分别授权，工作台不继承定时通知能力。

## 工单自动响应（2026-12-04）

融辉和韵达分别使用 `auto_respond_ronghui_work_orders_v2` 和 `auto_respond_yunda_work_orders_v2`。后台选账号并启用定时，默认表达式为 `*/5 * * * *`。手动检查和定时执行同一流程。

- 韵达 1.1.0 先接单，再逐张提交“立即响应”，内容固定为“已联系投诉人响应工单诉求”。升级保留旧设置 `reply_text`，不再使用或要求填写。只提交立即响应，工作人员向派件员核实后自行决定预计解决时间并进行首次回复。
- 韵达每张工单确认响应成功后先保存处理记录，再分别推送飞书和微信。通知包含工单号、运单号、类型、诉求和人工跟进提示。飞书沿用登录提醒目标。微信只发给唯一有效、未限制功能的超级管理员设备，目标不唯一、已解绑或身份不符时不发送。两个渠道分别记录确认数，通知失败不重做响应。
- 融辉用实例必填的“回复内容”（最多 500 字）响应并汇总发飞书，不接单、不发微信。两个包的 `payload/respond_engine.py`、`payload/main.py` 保持一致。
- 融辉定时或手动运行插件时，主程序只提交一次。随后按原工单编号查“工单跟进”，核实本次处理记录和工单状态。首次未查全时限时只读复查，最多再查两轮。后续跟进可能改写响应时间，已完结的工单也会离开待办列表。必须在同轮核验中找到本次记录和相符的状态，详见[融辉工单核验](original_page_processing_inventory.md#收到工单工单接收方查询-工单裁定申诉)。
- 飞书中的“响应前”标识本轮取单时的信息。“自动响应未开始”表示连续多轮未能发起响应。“自动响应待核实”表示结果不确定，需在原站按工单号查看处理记录，不要重发。提醒优先展示核验结果，区分未查到记录、状态尚未核实、缺少保存回执及本地防重记录更新未确认。仅记录固定原因码，不输出原始接口异常。
- 插件每轮最多响应 50 张。原页规则拦下、写入结果不明时提醒人工，未开始的登录问题默认连续 5 轮后提醒，读取或接单失败默认连续 3 轮后提醒。每个实例用 `storage.kv` 保存处理记录。
- 主程序通过 `connector.boyi.auto_respond@1` 提供以下动作（`agent/agent/automation_plugins/auto_respond_handlers.py` 和 `agent/plugin_core_adapters/auto_respond.py`）。
  - `pending` 只返回当前可响应的工单。融辉查“收到工单 · 待响应”（WORK_STATE 2，操作场账号只留邵阳操作场）。韵达复用消息中心最近三天的工单列表，详情 `compStatus=10` 且“立即响应”可用才进入响应流程。2026-12-14 核对原页，`compDealPageQuery` 只传分页参数会成功返回空表，必须带 `startTime` 和 `endTime`，从前天 00:00:00 到今天 23:59:59。催单仍用原来的 `userId` 查询。
  - `receive`（只韵达）：`original_page_processing` 的 `cssp/receive_all`，读本站加急、普通待接单量，非零的整池接到该账号，读回待接单量减少才算成功。先按 `/cssp/sys/menu/newTree` 的按钮权限跳过账号没有权限的那一类（与消息中心按钮同口径；2026-12-06 线上 `yunda_default` 没有“加急工单接单”权限，查加急量被拒 code 805，导致普通接单从未执行），两类都没权限明确失败；权限读不到时两类都试。
  - `respond` 复用消息中心的写入动作。融辉走 `work_order/respond`。韵达走 `cssp/prompt_resp`，写前重读详情，按投诉人带出姓名和电话，原站返回成功并读回同一工单 `compStatus=2` 才算成功。接单后立即刷新，新增候选少于接单数时分别等 1 秒和 2 秒再读列表，仍不足时飞书提醒核对。只重查列表，不重复接单。
  - `notify` 发飞书，`notify_wechat` 为韵达的微信发送动作。接单异常或响应未核实只发飞书核对提醒，不发微信成功通知。

本次融辉修复需更新 Agent 并将融辉原实例升级到 1.0.2。仅更新 ZIP 只改变提醒，无法启用新版核验。韵达 1.1.1 同步共用提醒文案，不改变韵达接单与响应规则。升级前暂停并排空待升级实例，升级后核对账号、回复设置和定时，再恢复原启用状态。不要清除历史防重记录或补跑旧工单。

## 后台自动接单（2026-12-02）

用户定：融辉“订单管理”里等我方接的单与韵达“调拨件确认”待接单的调拨件，后台发现后自动接单，并用常用的飞书机器人（与登录提醒同一推送目标 `resolve_notify_target`）推送结果。

**2026-12-03 起拆成两个独立插件**（用户定，按 [插件与主程序的边界](../agent/docs/plugin_host_boundary.md)）：`auto_accept_ronghui_orders_v2`（融辉订单）、`auto_accept_yunda_transfers_v2`（韵达调拨件）。主程序原来的每 2 分钟循环 `tms_runtime/auto_accept.py` 已删除；主程序发布后到两个插件在后台安装、选账号、启用定时之前，不会自动接单。

- 插件（ZIP）决定：哪些单接、哪些只提醒、提醒怎么写、记住哪些已处理过（`storage.kv` 按 `automation_id` 隔离，同一实例重启保留记录，新建实例不会继承旧实例的去重记录）、登录失效时连续几轮后提醒（默认 5）、读取失败连续几轮后提醒（默认 3）。两包共用同一份 `payload/accept_engine.py`、`payload/main.py`（测试核对两份一致），各自的 `action.py` 只有身份和名称。
- 主程序 Connector `connector.boyi.auto_accept@1`（`agent/agent/automation_plugins/auto_accept_handlers.py`，端口 `agent/plugin_core_adapters/auto_accept.py`）：`pending` 按实例所选每个账号读待接单（融辉 `monitoring_ronghui.pending_order_items_for_account`，韵达 `monitoring_yunda.pending_transfer_items`，与消息中心同一查询），条目带“接单”按钮的原页规则结果；账号以序号 `slot` 交给插件，不交账号 ID。`accept` 走消息中心“接单”同一段代码（`customer_service_problem.run_once` → `original_page_processing`，重新读取、按原页检查、提交、读回），结果为 `accepted / manual（原页规则拦下）/ gone（已不在待接单）/ not_started（登录失效等，写入前停下）/ failed（写入结果不能确认，不重试）`。`notify` 发到登录提醒的飞书推送目标。
- 定时：插件声明 `*/5 * * * *`，后台定时里多了“每隔几分钟”（5/10/20/30，`shared/automation_schedule_interval.py`），用户定每 5 分钟；只有声明了这种定时的插件才显示该选项。
- 融辉接单（原页 `getOrderFun`，2026-12-01 只读核实）：只接状态待接单（4）且接单网点是本网点的单，提交 `TAB_UNITE_ORDERS_UPT`（`TX_LOGISTIC_ID`、`STATUS=1`、修改人/时间/网点），读回状态为待揽收（1）才算成功。规则在 `shared/original_page_actions.py` 的 `order_*`。
- 融辉普通代取件（2026-12-28 核实）在待接单时已有代取成本费 `PICKUP_FEE` 和代取重量费 `ERRAND_FEE`。原页接单不填写或确认这些价格。定时插件和运输工作台复用 `shared/automatic_service_rules.py` 的 `pickup_requires_review`，仅在来源、待接状态、网点编码、未取消、非加急及原页空栏均符合已核实的格式时，允许这两项为非负数。运费、到付款、合计费和距离费须明确为零，其他收费提示和备注仍检查。原始整行保留用于预览比对。提交前按[原页单票规则](original_page_processing_inventory.md#待接单订单运单管理--订单管理仅大祥大祥s账号)核对网点编码并查黑名单，确认可接后才登记防重。已提醒人工处理的单不会因发布而重试。
- 风火递、万邦平台订单原页接单前要先确认收费（风火递另查报价、万邦扣信息费），不自动接，只推送“需要手动接单”。韵达原页对特殊区域、镇上自提或仓库提示“可能有加收”时停止自动接单，提醒人工核对。两个自动接单包均应更新到 1.0.2，旧包即便发起接单也须通过主程序的提交前核验。
- 已接、需手动、没成功都只推送一次；写入已开始但读回没确认的不再重试，请到原系统核对，本轮插件结果记为 `WRITE_OUTCOME_UNKNOWN`。
