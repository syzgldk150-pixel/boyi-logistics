---
module: 财务模块
type: external_page_snapshot
status: snapshot
captured_at: 2026-11-18
verified_at: 2026-12-29
verification_scope: yunda_trade_bill_es_chrome_and_ecs_read_only
uncertainty: low
updated: 2026-12-29
---

# 融辉 / 韵达预付款对账单接口核实（2026-11-18）

> 外部页面快照：2026-11-18 在 ECS 用业务账号已保存的登录态只读核实（只发查询请求，未做任何写入）。平台改版后以真实页面为准；代码实现见 `../agent/tms_runtime/platform_prepay_bills.py`。文中不记录真实账号、网点编码或金额。

## 融辉：预付款管理 / 结算明细查询

- 入口：`/menuTreeExtend/loadMenu` 中菜单路径 `预付款管理 / 结算明细查询` 的 `/widget/home?authenticationKey=…&pageId=…`。三个取数网点账号均有该菜单。
- 必须先 GET 该 widget 页，再以同一会话 POST `/dataQuery/findPageByCallId?id=<调用ID>`，请求头带 `authenticationKey`、`pageId`、`Referer`=widget 页；否则返回 `{"success": false, "message": "非法的请求"}`。
- 页面有三个页签：预付款余额查询、明细查询、统计查询（统计查询内再分“汇总数据”“明细数据”）。

| 用途 | 表格 id | 调用 ID | 关键参数 |
|---|---|---|---|
| 预付款余额 | `accountDatagrid` | `FIND_BALANCE_ACCOUNT_INFO` | `SITE_NAME_CODE`=登录网点 |
| 统计（汇总数据） | `datagridTJ` | `FIND_BALANCE_QRY_TJ_WST` | `DATE_TYPE`、`DATE`、同名日期口径字段、`CENTER_NAME_CODE/SITE_NAME_CODE/TURN_NAME_CODE/BALANCE_TYPE` 为空 |
| 统计行双击（明细数据） | `datagridTJDetails` | `FIND_BALANCE_QRY_TJ_DETAIL` | 同上，另带所选行的 `CENTER_NAME_CODE`、`SITE_NAME_CODE`、`BALANCE_TYPE` |
| 明细查询 | `datagrid` | `FIND_BALANCE_QRY_WST_WITH_SITE`（指定网点时；不指定为 `FIND_BALANCE_QRY_WST`） | `DATE_TYPE`、`DATE`、日期口径字段、`CODE/SOURCE_TYPE/CONFIRM_STATUS/CONFIRM_STATUSNEW` 为空、`SITE_NAME_CODE`=登录网点 |

- 日期口径 `DATE_TYPE`：`BALANCE_DATE`（结算日期）或 `FINANCE_DATE`（账单日期）；区间为 JSON `{"start": "YYYY-MM-DD 00:00:00", "end": "YYYY-MM-DD 23:59:59"}`，同时放在 `DATE` 和口径同名字段；日期控件 `maxSpan=32` 天。
- 分页 `pageIndex`（从 0）、`pageSize`（页面可选 100/200/300/500）；返回 `{total, data, totalInfo, …}`，金额为 JSON 数字。
- 列标题与字段取自页面表格内 `<div header="…" field="…">` 声明（统计 7 列；明细数据 40 余列，含前余额、金额、后余额、运单编号、结算类型等）。

## 韵达：快运预付款系统（KY_YFK）

- 客户端应用 `/client/user/app` 中“快运预付款系统”指向 `ky-yfkweb.yunda56.com`；其菜单（`/ydkyyfk/menus/getResources.action`）里“账户交易 / 交易明细及汇总查询”与“分部预付款 / 账户余额(二级网点)”实际都打开 `ky-appept.yunda56.com` 的通用报表模板系统。
- 会话：用已保存登录态 GET `https://ky-appept.yunda56.com/export/logins?templateCode=<菜单>&applicationCode=PCTab@SYS:KY_YFK@PARAM:<base64 JSON>`，经 `ky-sso` OAuth 跳转后落在 `/export/public/index.html`；未登录会停在 ky-sso 登录页。无需浏览器初始化。
- 身份：`GET /export/author/financialSysAuthor/getAuth` → `dataMap.username` 作为后续 `userId`。
- 请求格式：POST multipart，表单字段 `message` 为 JSON。

| 用途 | 接口 | 要点 |
|---|---|---|
| 页签列表 | `author/dynamicPcTabBasic/selectMenuTab` | `ac_trade_sum_query` 有 `ac_trade_detail_es`（交易明细）、`ac_trade_sum_day`（交易汇总-按天）、`ac_trade_sum_query`（交易汇总查询） |
| 列 | `author/dynamicPcTabBasic/selectDynamicFileds` | `template_code`=页签；`skipFieldStatus=1` 的列带 `skipData`（参数名）与 `skipTab`（目标页签） |
| 交易数据 | `author/dynamicPcTabInterface/selectInterface` | `{menu_code, tab_code, APPVALUE:"KY_YFK", userId, interface_skip:1, message:<内层 JSON 字符串>}`；内层含 `template_code/page/rows/start_time/end_time` 与条件字段。返回三层 JSON 字符串，最内层 `{total, footer:["收入:",…,"支出:",…,"收支差(收-支):",…], rows}`；超过 31 天返回“只可查询最长31天数据”；`rows` 1000 可用 |
| 分部余额 | `author/dynamicPcTabBasic/selectFiledsData` | `menu_code=template_code=account_amount_fb`、`interface_skip:0`、`workType:"branch"`；下拉条件 `auth_type/branch_status/send_status/account_status` 空值必须传一个空格，否则报错 |

- 下钻（与页面一致）：交易汇总行“操作1”→按天、“操作2”→交易明细；按天行“操作”→交易明细；分部余额“账号”→交易汇总查询（新窗口）。参数名为列 `skipData` 的键，值优先取所点行同名字段，行里没有的沿用当前查询条件（分部跳转带 `account`、`sub_data_display`、`time_selsect` 与 `workType=branch`）。

## 2026-11-24 补充：派件账单用到的融辉明细字段

- 在 ECS 用大祥S站账号已保存的登录态只读核实（10-24～11-23 结算日期，1152 行）：“明细查询”表格列含 `BILL_CODE`（运单编号）、`BALANCE_TYPE`（结算类型）、`BALANCE_CUR_MONEY_TEXT`（金额，行数据另有同值的 `BALANCE_CUR_MONEY`）、`BALANCE_DATE`（结算日期）、`FINANCE_DATE`、`SETTLEMENT_WEIGHT`（结算重量）、`PIECE_NUMBER`（件数）、`BL_DEL`（删除状态“否/是”）、`SIGN_DISPATCH_MAN`（签收派件人，大祥S站全为网点管理员，平台里没有司机信息）。
- 每单最多一笔“付派送费”；同单还可能有付回单服务费、付到付款手续费、派到付款（负数，代收到付款转给融辉）、付上楼费收入、付派送费折让等。系统费、大货服务基金、充值、财务服务费等行没有运单号。结算日期比每日到货表日期晚 0–6 天。
- 派件账单的取数实现见 `../agent/tms_runtime/platform_prepay_bills.py` 的 `ronghui_settlement_rows`；口径见 `../docs/finance_module.md`。

## 2026-12-17 缺到货记录的单号

大祥 S 站只读核验了按单号返回的结算时间和配送方式。取未删除且 `BALANCE_TYPE` 完全等于“付派送费”的唯一明细，`BALANCE_DATE` 为结算时间，按原值的日期选派费规则。`FINANCE_DATE` 是账单日期。其他明细的补结时间不改变规则日期。

通过同一网点已保存的会话向 `billEntity/getBillByCode` 提交 `billCode`。确认 `success=true`、`result.data` 只有一行且 `BILL_CODE` 完全匹配，仅投影 `DISPATCH_MODE`。无唯一匹配、配送方式空白、请求失败分别提示，不解密或保存客户信息。详见[派件账单](../docs/finance_module.md)。

## 2026-12-16 派件账单按运单查询

在大祥 S 站只读核实，原页明细查询中选择“按运单查询”时，`searchOrderType=BILL_CODE`，`CODE` 每行一个单号，`BILL_CODE` 以逗号分隔。表单一次最多 2000 单，保留登录网点 `SITE_NAME_CODE`，省略 `DATE_TYPE`、`DATE`、`BALANCE_DATE` 和 `FINANCE_DATE`。单号查询可返回跨月补结的费用。批量明细每页 500 行，多页按 `total` 核对，`BALANCE_ORDER` 是结算流水号。同一运单可以有多笔明细。

## 2026-12-29 韵达一级交易明细（运单号）

在已登录的 Chrome 中只读核对「财务管理 → 账户钱包」。主站 ky-client.yunda56.com 的报表框架为 ky-appept.yunda56.com/export/public/index.html，Vue 2 / Element UI，1 个多行框、13 个输入框、3 个表格区，无内层框架。普通交易明细 ac_trade_detail_es 的 192 笔样本里只有 84 笔带 logistics_Id，不能用整笔收支分摊到票。

- 一级交易明细（运单号）菜单、页签和模板均为 trade_bill_es。POST 列定义和交易数据的路径、外层及响应结构沿用上表，interface_skip 为 1，model_code_name 为空。内层 wayBill 由多行框按英文逗号连接，queryType 取 1 按运单号查询，timeType 取 1 交易时间。start_time 和 endTime 带时分秒，data_source 和 tradeType 的“全部”各为一个空格。super_branch、branch、project_id、projectIdText、project_er、projectErText、remark_info 为空。翻页可选 500 行。
- 列定义为 shipment_id 运单号、serial_no 交易流水、trade_time 交易时间、setlm_exp 交易金额、trade_type_name 交易类型、project_parent_name 一级费用项目、project_sub_name 二级费用项目。扣款为正，退款为负。按平台交易号与完整运单号联合去重，保留先导零。trade_amount 是同一流水的整组金额，不能重复记到同组各票。按时间读取的 200 行里，27 组流水对应多票，逐票金额合计与对应整笔金额一致。
- 只用页面当前结果中的单号复核。14 票对应 45 行、24 个流水号，切换上一日仍返回 45 行。50 票对应 279 行、240 个流水号、279 个唯一组合，覆盖 5 个交易日，其中 30 行在所选日期之外，无额外单号。按单号查询保留跨日扣退，不能据此承诺平台保留期限。仅验证已观察的结构和方向，异常、重复组合、页数或条数不符均不以录单金额或历史结果补齐。
