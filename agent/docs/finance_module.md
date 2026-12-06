---
module: 财务模块
type: 模块文档
tags: [总账, 复式记账, 小企业会计准则, 权责发生制, 连接器, 凭证, 科目余额表, 明细账, Decimal, 重建]
related: [project_overview.md, common/finance_data_baseline.md, database_migrations.md, ../../docs/finance_connector_contract.md]
status: active
updated: 2026-12-05
---

# 财务模块（复式记账总账）

## 当前状态

2026-11-06 起，财务模块按复式记账的总账体系重建。原“融辉账户收支账本”从未在生产业务中使用，经用户确认后整体退役，不做数据转换：

- 迁移 `067_retire_finance_statement_ledger.sql` 删除 062/063 及更早的全部 23 张 `finance_*` 表与运行库视图，以及 `module_data_sources` 中 `module='finance'` 的来源和账号绑定；删除前逐行导出为回滚材料（`agent/scripts/migration_row_export.py`）。
- 删除的代码：融辉统计查询抓取插件 `sync_ronghui_finance_statement_v2`、其 Host 适配器和 Connector、`shared/finance/` 下的账本/绑定/封账/校验实现、财务 AI 费用分析（`finance_brain.py`、`analyze_finance_reviews`）、旧来源导入脚本和 Console 财务工作台。
- 保留：`shared/finance/money.py` 的 Decimal 金额规则；财务模块菜单与权限（2026-11 起为身份“后台页面”中的“财务”模块：可见=查看，可操作=制单与采集；飞书/微信/AI 助手的财务查询与采集另按身份“机器人”组的“财务数据”“财务采集”，见 `../../docs/identity_and_unified_chat.md`）；财务数据源页 `/modules/finance/data-sources`（新连接器将在此管理）。

现状（2026-11-07 P1–P5 全部完成，同日随 0186a523 发布到 ECS）：

- `/modules/finance` 的页签依次为：开单确认、凭证、科目余额表、明细账、序时账、期初余额、往来核销、账龄与对账单、日记账、银行对账、资金报表、报表、期末结转、结账、科目、设置（2026-12-05 起“月度封账”改名“结账”并新增“期末结转”，见“第②期”；同日第③期出纳用“日记账 / 银行对账 / 资金报表”取代“来源与流水 / 规则与待审”，连接器来源移到“设置”，见“第③期”）。旧 `/finance/*` 接口已删除，新的 `/finance/*` 只属于总账。
- AI 与飞书的财务查询 `query_business_finance` 读取总账，见下文“P5”。旧融辉财务插件实例已由用户卸载。

## 平台预付款对账单（融辉 / 韵达，2026-11-18）

侧栏“财务模块”展开为子菜单（2026-11-24 起还有“派件账单”，见下节）：财务账簿（`/modules/finance`，上述总账页签）、融辉对账单（`/modules/finance/ronghui-bills`）、韵达对账单（`/modules/finance/yunda-bills`）。两张对账单只做平台账单的原样读取，供对账结账核对，不入库、不记账、不展示旧数据：

- 取数链路：页面“查询” → Console `GET /finance/platform-bills/{ronghui|yunda}`（`console/services/finance_platform_bills.py`，需 `finance:view`）→ Agent 只读业务接口 `platform-prepay-bills`（`agent/agent/tms_runtime/platform_prepay_bills.py`，`business_permission` 为 `finance:view`）→ 用业务账号已保存的登录态直连平台。失败按平台原因显示（未登录、平台拒绝、接口不可达、页面或格式已变化），不回退旧数据。
- 取数账号与边界只在 `shared/finance/platform_bills.py`：融辉固定三个网点账号（大祥站、大祥S站、自提部），每个账号一份独立账单；韵达用一级网点账号，分部（二级网点）在同一账号下查询。一次最多 31 天，分页 100/200/500。
- 融辉：预付款管理 → 结算明细查询。统计查询（汇总数据）→ 点结算类型看该类型明细（明细数据）；明细查询（全部流水）；预付款余额。列标题和顺序取自当次打开的原页表格声明；页面结构变化时明确失败。
- 韵达：快运预付款系统 → 交易明细及汇总查询（交易汇总查询 → 按天 → 交易明细，下钻参数按平台列的跳转定义取自所点行）；分部预付款 → 账户余额(二级网点)，点账号进入该分部的交易汇总，再可下钻。下钻参数名只接受已核实的条件字段，未知参数明确停止。
- 金额与字段原样返回（小数保留平台原文），平台合计行（融辉 totalInfo、韵达收入/支出/收支差）原样显示；页面可导出当前表格 CSV。对账、结账规则后续再做。
- 接口核实记录见 `../tms_docs/prepayment_bills_capture.md`；回归见 `../tests/test_platform_prepay_bills.py` 与 `../../console/tests/test_finance_platform_bills.py`。

## 派件账单（邵阳大祥S站，2026-11-24）

侧栏“财务模块”第四个子菜单“派件账单”（`/modules/finance/delivery-bills`，在韵达对账单下面）。列出大祥S站派件单、每单融辉结算给网点的钱，并按规则算每单应付（给司机）的派送费与增值费、人工确认；2026-12-01 起可把单分给司机并按司机生成结算单（见下文“分给司机与司机结算”）；**不记总账**。用户 2026-11-24 定的口径：

- 账单行＝每日到货表（到货统计生效运行 `arrival_stat_runs/items`，目的站文字为“邵阳大祥S站”，不是派件预报）里第一次出现在所选日期范围的单，且融辉结算明细（大祥S站账号 `ronghui_daxiang_s`）里已有“付派送费”记录（只算融辉已结算的单）。派送、自提、预约自提全部都算。到货表日期＝该单第一次出现在每日到货表的日期。一次最多 31 天。
- 融辉结算金额＝该单以“付”开头的结算类型合计（派送费、折让、回单服务费、到付/代收手续费、上楼/卸货/清点等增值收入），不计派到付款与罚款；设置里可加例外（超级管理员）。融辉结算日期查询范围＝到货表起始日到“结束日＋N 天”（默认 10，实测结算比到货晚 0–6 天），按 31 天分段读全。
- 派送费按融辉“付派送费”那行的结算重量分公斤段计算（2026-11-25 用户定）：每段有起点重量（第 1 段从 0 起）、首重（含 X 公斤）、首重价与续重单价，派送费＝所在段首重价＋超过该段首重的重量 × 该段续重单价（可选不足 1 公斤按 1 公斤）；重量正好等于下一段起点时按下一段算，最后一段不设上限。规则由超级管理员在页面用公斤段表设置，按到货表日期取“执行日期不晚于该日”的最新在用版本，同一执行日期只能有一版在用（库里唯一约束），已被确认单用过的版本不能作废。段表生成 `shared/fee_engine` 的“分档”规则内容（起点含、终点不含），与业务手册同一引擎计算。页面（2026-11-26 改版）用语为起步价／起步价含／超出单价（存储字段仍是 first_price/first_weight/extra_price）：每段只填“到多少公斤”，起点自动接上一段，最后一段为“以上”，不会漏重量或重叠；“起步价含”空着按该段起点；每段旁边的“算出来”（段起点、到下一段前 1 公斤的金额）与规则列表里每版的金额都由 Agent 用同一引擎算（`segment_examples`，试算接口不带重量时只返回这些示例）；新增一版默认按现在用的规则填好。
- 增值费与其他收入（2026-11-26 用户改口径，迁移 095）：增值费以融辉结算明细为准，＝该单计入的结算类型里属于设置“增值费结算类型”的合计（默认“付上楼费收入”“付卸货费”，2026-11-26 迁移 096 加“付清点费收入”），算给司机；不再人工按业务手册选（原 `/fees/*` 接口与“编辑增值费”已删除，迁移 093 的人工选择列与 `finance_delivery_bill_fee_lines` 保留旧数据、不再写入或计入）。融辉结算金额里其余计入的类型（以“付派送费”开头的除外——付派送费折让是融辉对派送费本身的调整，如自提件原派费 39、折让 −19.5，已含在融辉结算金额里，归派送费不算其他收入；如代收货款手续费、到付款手续费、等通知放货费、围板箱服务费、回单服务费）是“其他收入”，单独一列，不给司机。确认后增值费按确认时记下的金额固定；融辉之后再变，行上提示“融辉结算金额与确认时不同”。
- 到付（2026-12-02 用户要求）：账单行加“到付”列、顶部加到付合计与单数。到付金额＝该单融辉结算明细里“派到付款”（负数，网点代收的到付款转给融辉）的相反数，只显示，不进融辉结算金额、应付和差额；没有派到付款的单留空。
- 每版派送费规则勾选算给司机的增值费（2026-12-04 用户定，迁移 100）：派送费规则弹窗里，每版规则（默认规则和每位司机单独的规则各自）从业务手册“计算规则”已生效的费用里勾选哪些算给司机，每项对应一个融辉结算类型（按名字自动对上：类型名里含费用名，如上楼费→付上楼费收入，可改；几项费用可以对同一个类型、钱只算一次（2026-12-06 用户定，如开箱清点、码放都对“付清点费收入”），以“付派送费”开头的不行），存 `finance_delivery_fee_rules.value_added_json`；金额仍取融辉结算明细。每单按到货表日期和所分司机选出的同一版规则决定增值费类型（自提单不算派送费，但增值费照样按这版分），没勾的计入类型算其他收入；规则没勾过（迁移前的规则，`NULL`）沿用设置里的“增值费结算类型”，勾选为空表示这一版不算增值费。在用的版本可就地改勾选（超级管理员，`POST /rules/{id}/value-added`，版本号加 1），只影响没确认的单；确认时在库里按同一口径重选规则并核对规则编号与版本号，变了要重新查询（`DELIVERY_RULE_CHANGED`）。已确认的单要按新勾选算，用“刷新金额”。账单详情写明本单增值费按哪版规则的哪些勾选算。
- 结算类型下拉读原站（2026-12-06 用户定）：规则弹窗每次打开经 Console `GET /finance/delivery-bills/ronghui-types` → Agent `GET .../ronghui-types` → 只读业务接口 `delivery-bill-balance-types`（`platform_prepay_bills.ronghui_balance_types`），从原站“结算明细查询”页“结算类型”下拉的数据源（`findAllByCallId?id=FIND_BALANCE_ADD_BAC_TYPE_WST`，线上核实 419 个、与结算明细同名）读完整列表，再用“结算统计”（`FIND_BALANCE_QRY_TJ_WST`，按结算日期近 92 天）给本网点各类型合计；只给“付”开头、不以“付派送费”开头的，近期结过钱的按金额排前面并标合计，没结过的标“近三个月没有结算记录”（如“付木架服务费”：拆托实际登记在“付其他费用”，码放在“付清点费收入”）。读不到写明原因、照样可手输，不给旧列表。账单详情在每个结算类型下面显示融辉备注（`REMARK`，如“拆托费”），只给人看，不参与计算、不进确认记录（`ronghui_types` 存库内容不变，避免刷新金额误判）。
- 不算派送费的配送方式（2026-11-26）：到货表“配送方式”原文在设置“不算派送费的配送方式”里的单（默认“自提”＝开单自提）派送费留空，不需要派送费规则和结算重量，仍可确认，应付只含增值费；确认记录的派送费与规则同时为空（迁移 095 放宽确认约束）。“预约自提”是否也不算由设置决定，默认照常算。
- 查询：Console `GET /finance/delivery-bills` → Agent `GET /internal/v1/admin/finance/delivery-bills`（`agent/agent/delivery_bills_api.py`）：读设置 → 经普通业务接口 `delivery-bill-settlements`（登记账号使用）实时读融辉结算明细 → 读每日到货表（`tools/daily_sign_store.list_station_arrivals`，组合根注入）→ `shared/finance/delivery_bills.build_bill` 组账单，结果在 Agent 进程内保留 30 分钟快照。确认、撤销都引用快照里服务端组成的行与指纹（不信任浏览器传来的金额），写入后用同一份融辉数据和最新库内状态重组。失败按原因显示，不给旧数据。账单另报三类核对：融辉未结算（不进账单）、融辉已结算但每日到货表没有、到货表缺统计的日期。
- 批量单号查询（2026-11-29 用户要求）：筛选栏“批量单号”可粘贴或上传 xlsx/csv/txt 单号，走只读 `POST /finance/delivery-bills/query`（Agent 同名 `POST /query`），只列清单里的单并按上传顺序排列，汇总与确认也只算这些单；清单里不在账单的单号逐个写明原因。这时不看页面上的到货表日期：每单按它第一次出现在每日到货表的日期计，融辉结算按这些日期的最早～最晚再加往后多查天数读取（合计不超过 93 天）；到货表里一单都没有时不读融辉并说明。
- 存储（迁移 093，`finance_db`；迁移 094 把派送费规则改为公斤段表 `segments_json`；迁移 095 给设置加增值费结算类型与不算派送费的配送方式、放宽确认约束）：`finance_delivery_fee_rules`（派送费规则版本）、`finance_delivery_bill_items`（每单确认；确认时记下融辉金额与分项、结算重量、派送费与规则版本（自提为空）、计算过程、增值费、应付合计）、`finance_delivery_bill_fee_lines`（2026-11-26 前人工增值费明细，只读保留）、`finance_delivery_bill_settings`（单行设置）。读写只在 `shared/finance/delivery_bill_repository.py`（`FinanceRepository` 的 mixin，`_write` 幂等、确认时 `FOR UPDATE` 锁单并在库里重选派送费规则）。
- 权限：财务可见即可查看；可操作才能确认、撤销；派送费规则与设置只允许超级管理员（Console 与 Agent 各查一次）。
- 页面：表格列为融辉结算金额（表头眼睛按钮可隐藏，汇总卡片“融辉结算金额”“差额”与详情里的融辉分项一起遮住，选择记在浏览器本地）、派送费（自提显示“—”）、增值费（下方列出类型）、其他收入（悬停看分项）、应付合计；汇总条多一张“其他收入”；导出 CSV 含其他收入。
- 分给司机与司机结算（2026-12-01 用户定，迁移 097）：司机只登记名字（`finance_delivery_drivers`，可改名、停用，不删除；停用后不能再分新单）。账单里勾选的单（批量单号查出来后全选也行）点“分给司机”分给一个司机，可选已有司机、直接写新名字新建，或取消分配；没确认的单也能分，分配记在 `finance_delivery_bill_items.driver_id`（没有记录的单插一行 status=open）。每个司机可以单独设一套派送费规则（`finance_delivery_fee_rules.driver_id`，空＝默认规则；唯一约束改为“司机（默认为 0）＋执行日期”各一版在用）：没确认的单按所分司机执行日期不晚于到货表日期的最新一版算，司机没有就用默认规则；确认时在库里按同一口径重选。已确认的单换司机后适用规则与确认时不同就拒绝（先撤销确认），相同（或不算派送费的自提单）才能改。“司机结算”只读库、不读融辉：列出司机名下已确认、没结算的单（金额是确认时记下的派送费、增值费、应付合计，可按到货表日期筛选、勾选），没确认的单单独列出提醒、不结算；“生成结算单”（`finance_delivery_driver_settlements` 与每单快照 `finance_delivery_driver_settlement_lines`）在一个事务里锁定所选单、核对仍是该司机、已确认、未结算且版本没变，再把单的 `settlement_id` 指向结算单；结算后的单不能改分配、不能撤销确认。结算单可“标记已付款”（财务可操作），“作废”只允许超级管理员，作废后单解锁、结算单与明细快照保留。不进总账。接口：Agent `POST /assign`（快照行＋指纹，每单各自给结果）、`GET/POST /drivers`、`POST /drivers/{id}`、`GET /driver-settlements[/candidates|/{id}]`、`POST /driver-settlements`、`POST /driver-settlements/{id}/paid|void`；Console 同名路径转发。
- 其他增值费（2026-12-03 用户定，迁移 098）：每单可人工录入一笔“其他增值费”，金额 0 或正数（最多 4 位小数），大于 0 时必须写原因，默认 0；算进应付司机（应付＝派送费＋增值费＋其他增值费）。电脑账单页在单的详情里录、手机扫码页每单点“其他增值费”录，两处改同一份数据（Agent `POST /extra-fee`：本次快照行＋指纹，Console 同名路径转发，财务可操作即可）。只能在确认前改：确认时把它算进记下的应付并锁定，要改先撤销确认（撤销不清掉它），已进结算单的先作废结算单。结算单与明细另记其他增值费合计和每单金额、原因，导出 CSV 带这两列。
- 结算单列到付与 PDF（2026-12-03 用户定，迁移 099）：生成结算单时把每单确认时存下的融辉结算分项（`ronghui_detail_json`）里“派到付款”取反作为到付（司机代收的到付款，没有为 0）存进明细快照 `to_pay_amount`，合计存 `to_pay_total`；只列出、不进应付，是否从应付抵扣由人工核对决定。此前生成的结算单为空，页面显示“未记录”。结算单明细、CSV 与“派件运费结算单”PDF（浏览器生成，带司机签字／经办人／日期栏，任何状态都能导出并标明状态）都带到付。
- 刷新金额（2026-12-03 用户定）：已“先保存”（已分给司机并确认）、还没进结算单的单，后来补申请了增值费等，可点“刷新金额”：Agent `POST /refresh`（按单号，一次最多 200 单）重新读融辉结算明细，把这些已确认单当作没确认、按最新数据和当前派送费规则重算（`shared/finance/delivery_bills.refresh_plan`），金额有变化的在一个事务里用新金额覆盖确认记录（`confirm_delivery_bill(reconfirm=True)`，相当于撤销再确认；其他增值费照旧，版本号要一致），没变化的不写；已进结算单的不动（要改先作废结算单），不在账单、没确认、按最新数据确认不了的只写明原因。入口：电脑“司机结算”弹窗可结算列表上方（刷新所勾选的单）和手机扫码页合计栏（刷新列表里已确认没结算的单），两处共用 `console/static/delivery_refresh.js`，结果列出每单增值费、应付合计的前后变化。
- 手机扫码分单结算（2026-12-02 用户定）：派件账单筛选栏“手机扫码分单”打开 `/modules/finance/delivery-bills/scan`（手机优先页面）。用手机摄像头连续扫主单条形码（Code 128/Code 39 一维码；主单上的二维码是下单链接，不认），扫到新单“嘀”一声、画面闪绿，重复的低音两声；列表实时显示每单单号与派费（应付司机＝派送费＋增值费，扫到即按单号调 `POST /query`，查询期间扫到的单下一批一起查），扫不出来可手动输入。选司机（可新建）后“分给司机并结算”：按全部单号重新查一次 → 没分配的分给该司机 → 能确认的确认 → 用这些单生成该司机的结算单（备注“手机扫码”）。不在账单里、已分给别的司机、已在结算单里、现在确认不了的单只列出来、不处理（用户选）。2026-12-02 加“先保存”：只把这些单分给所选司机并确认、不生成结算单，之后在电脑上的“司机结算”里结算。不新增接口，权限沿用各写接口（打开页面只要财务查看）。条码识别用本地 `console/static/vendor/zxing-library-0.23.0.min.js`（Apache-2.0，`ZXING-LICENSE.txt`）。
- 回归：`../../tests/test_finance_delivery_bills.py`、`../../tests/test_finance_delivery_bills_mysql.py`、`../../tests/test_delivery_bills_api.py`、`../../console/tests/test_finance_delivery_bills.py`、`../../console/tests/test_finance_delivery_bills_browser.py`。融辉字段核实见 `../tms_docs/prepayment_bills_capture.md`。

## 目标架构

已确认的决策：全新重建；《小企业会计准则》科目体系；总账启用月为可配置项、有分录后锁定；从一开始采用权责发生制（博益开单经人工确认后确认收入与应收，资金流水核销）；本系统为内部管理账，报税由代账公司负责；微信/支付宝/银行账单文件由连接器解析后按契约提交；各平台连接器由用户自行开发。

分层：

1. 接入层：连接器按“标准流水契约 v1”提交批次，Host 按插件声明执行校验后不可变保存。
2. 规则层：博益单记账规则与来源流水记账规则（带版本、精确匹配）；未命中进入暂记科目并待审。
3. 总账层：科目、凭证、只追加的总账分录（冲销而非修改）、维度、期初与期末结转。
4. 往来层：往来单位、应收应付未清项、核销与账龄。
5. 期间层：封账前检查、余额快照、封账与反结账、漂移告警。
6. 报表层：序时账、科目余额表、明细账、利润表、资产负债表、现金流量表、单票毛利、代账导出。

分期：P0 清理（2026-11-06 完成）→ P1 总账内核（2026-11-07 完成）→ P2 往来（2026-11-07 完成）→ P3 博益单记账（2026-11-07 完成）→ P4 连接器接入（2026-11-07 完成）→ P5 封账与报表（2026-11-07 完成）。每期完成后在本文件补充对应章节、接口与表结构。连接器开发说明见 [标准流水契约 v1（草案）](../../docs/finance_connector_contract.md)。

## P1 总账内核

### 表结构（迁移 `068_finance_gl_core.sql`，`finance_db`）

| 表 | 内容 |
|---|---|
| `finance_accounts` | 科目树：代码（一级 4 位，每级加 2 位）、上级、类别（资产/负债/所有者权益/成本/损益）、属性、余额方向、是否有下级、启用、冻结、必填往来单位/运单号、现金流分类、版本。迁移预置《小企业会计准则》一级科目与建议二级科目（暂记 `224199`、资金在途 `101299`、未分配利润 `310401` 等） |
| `finance_settings` | 单行：总账启用月、暂记/资金在途/本年利润/未分配利润默认科目、版本 |
| `finance_periods` | 期间状态 `open/closed`；P1 只读取状态拒绝封账期写入，封账操作在 P5 |
| `finance_voucher_sequences` | 按“记”字和月份连续编号，提交时分配，如 `记-2026-10-0001` |
| `finance_vouchers` / `finance_voucher_lines` | 凭证头与分录行；状态 `draft/submitted/cancelled`；每行借贷有且仅有一方大于 0（CHECK 约束）；维度：网点、来源、业务线、费用层级、运单号、往来单位（P2）、来源行（P4） |
| `finance_gl_entries` | 只追加的总账分录，冲销时插入镜像行并给原分录和镜像行同时标 `is_cancelled=1` |
| `finance_events` | 每次写操作一行，按浏览器请求 UUID 唯一；保存请求摘要和结果，同一 UUID 重放返回原结果，不同内容复用返回 `REQUEST_ID_REUSED` |

八张表已登记在 `agent/scripts/migration_055_domain_databases.py` 的 `LATER_FINANCE_TABLES`，运行库 `agent_db` 有同名 INVOKER 视图。

### 代码

- `shared/finance/repository.py`：`FinanceRepository(connection_factory)` 组合各 mixin，是 `finance_*` 表的唯一写入方；`_write()` 让每个写操作在一个事务内完成并登记 `finance_events`。
- `shared/finance/gl/posting.py`：唯一的总账写入口 `submit_voucher()` / `cancel_voucher()`。
  - 提交在同一事务内依次执行：锁设置行（必须已设启用月）→ 锁凭证行（必须是草稿且版本一致）→ 检查日期不早于启用月（期初凭证只能在启用月）→ 至少两行、借贷相等且大于 0 → 锁期间行（封账拒绝 `PERIOD_CLOSED`）→ 科目必须存在、是末级、未冻结、本级和上级都已启用、必填维度齐全 → 分配凭证号 → 插入总账分录 → 回读核对行数和借贷合计。
  - 冲销只允许超级管理员操作，必须填写原因，且只能在原凭证所在期间仍开放时进行。
- `shared/finance/gl/vouchers.py`：草稿可以暂时借贷不平，提交时才校验；金额只接受数字文本，最多 4 位小数，拒绝浮点数和负数。
- `shared/finance/gl/accounts.py`：
  - 上级科目由代码推出。
  - 已有凭证或分录的末级科目不能再加下级、改属性或删除。
  - 设置中的默认科目不能停用、删除，也不能加下级。
- `shared/finance/settings.py`：已有分录后启用月锁定（`START_MONTH_LOCKED`）。
- `shared/finance/gl/balances.py` 提供三张账表，都排除已冲销的分录：
  - 科目余额表：期初、本期借贷、期末，按上级逐级汇总，并检查试算平衡；
  - 明细账：含下级科目，逐笔累计余额，一次最多查 366 天、5000 行；
  - 序时账。

### Console 接口（`console/services/finance_ledger.py`、`console/routes/finance.py`）

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/finance/settings`、`/finance/accounts`、`/finance/vouchers?month=&status=`、`/finance/vouchers/{id}`、`/finance/reports/trial-balance?month=`、`/finance/reports/ledger?account=&start=&end=`、`/finance/reports/journal?month=` | 财务可见（`finance:view`） |
| POST | `/finance/vouchers`（新建草稿）、`/finance/vouchers/{id}`（改草稿）、`/finance/vouchers/{id}/delete`、`/finance/vouchers/{id}/submit` | 财务可操作（`finance:operate`） |
| POST | `/finance/vouchers/{id}/cancel`、`/finance/settings`、`/finance/accounts`、`/finance/accounts/{code}`、`/finance/accounts/{code}/delete` | 超级管理员 |

写请求还必须满足三项：真实 MySQL 后台账号、同源请求、`X-Browser-Request-UUID` 与请求体中的 `request_id` 一致。修改类请求要带 `expected_revision`。错误统一返回 `{ok:false,error_code,message}`。

### 回归

- `tests/test_finance_gl.py`：纯规则。
- `tests/test_finance_gl_mysql.py`：本地 MySQL 33330。覆盖迁移种子、启用月锁定、借贷不平/非末级/少于两行拒绝且不留分录、封账期拒绝提交和冲销、冲销后余额归零、请求重放与复用拒绝、四线程并发提交只入账一次、期初凭证限启用月、科目树规则、运单维度、明细账累计余额。
- `console/tests/test_finance_ledger_routes.py`：路由、权限投影、写请求门禁。

## P2 往来

### 表结构（迁移 `069_finance_party.sql`，`finance_db`）

| 表 | 内容 |
|---|---|
| `finance_parties` | 往来单位：类型（客户/平台/寄件人/供应商/员工/其他）、名称（同类型唯一）、电话、关联的博益寄件人姓名与电话（两项同时填或同时空，全局唯一）、备注、启用、版本 |
| `finance_party_ledger` | 往来台账，记录 ERPNext 式的未清项。每条往来科目的总账分录生成一行未清项（`against_item_id` 为空，金额按科目余额方向带符号：应收增加或应付增加为正）；每对核销追加两行，分别指向被核销的两笔款项，金额合计为 0。只插入，凭证冲销或核销撤销时把对应行标为 `is_cancelled=1` |
| `finance_allocations` | 核销记录：往来单位、科目、日期、方式（手工 / 按运单号 / 按日汇总，后者为 P3 预留）、金额、备注、状态（有效 / 已撤销）、请求 UUID |

迁移还会做两件事：
- 把应收应付类末级科目设为“必填往来单位”：`112201–112203`、`112301`、`122101–122102`、`220201–220202`、`220301`、`224101`。已有无往来单位分录的科目跳过。
- 给凭证分录和总账分录的 `party_id` 加外键。

暂记 `224199`、应付职工薪酬和应交税费不要求往来单位。

### 规则

- **提交凭证：**
  - 往来科目的分录必须选启用中的往来单位。
  - 在同一事务内，按总账分录生成未清项，并回读核对条数。
- **核销：**
  - 只配对同一往来单位、同一科目、方向相反的未清项，两边金额必须相等，每笔不超过未清余额。
  - 核销日期不能早于被核销款项的日期，且所在期间必须开放。
  - 被核销的未清项行加排他锁，并发核销不会超额。
  - 核销不改总账，所以“科目余额 = 未清项合计”恒成立，可用 `party_balance_check()` 核对，结果应为空。
- **按运单号自动核销：** 同一往来单位、同一科目下，同一运单号的正负未清项按先后配对，每个运单号单独生成一条核销记录，可以单独撤销。
- **冲销凭证：** 凭证的未清项若已核销，返回 `VOUCHER_HAS_ALLOCATIONS`，需先撤销核销；未核销的未清项随凭证一起作废。
- **账龄：** 截至某日的未清项按记账日期分 0–30、31–60、61–90、90 天以上；方向相反的余额单列为“未核销款”。
- **对账单：** 列出某往来单位在期间内的往来分录（不含核销行），给出期初、逐笔余额和期末；页面可导出 CSV。
- **月结客户建档：** 页面列出博益开单中“月结”、尚未关联的寄件人（按姓名 + 电话），一键带入建档；P3 记账时按这两项精确匹配客户，不做模糊匹配。
- 代码：`shared/finance/party/parties.py`、`shared/finance/party/ledger.py`；`gl/posting.py` 在提交和冲销时调用台账钩子。

### Console 接口（追加）

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/finance/parties`、`/finance/parties/sender-candidates`、`/finance/open-items?party_id=&account=&as_of=`、`/finance/allocations?party_id=&month=`、`/finance/reports/aging?as_of=&kind=`、`/finance/reports/statement?party_id=&start=&end=` | 财务可见（`finance:view`） |
| POST | `/finance/parties`、`/finance/parties/{id}`、`/finance/allocations`、`/finance/allocations/auto-waybill`、`/finance/allocations/{id}/reverse` | 财务可操作（`finance:operate`） |

页面新增“往来核销”和“账龄与对账单”两个页签；凭证分录行增加“往来单位”列。

### 回归

`tests/test_finance_party_mysql.py` 覆盖：
- 迁移标记与建档唯一性；
- 往来科目必选往来单位；
- 未清项生成；
- 手工核销与撤销后恢复；
- 已核销凭证拒绝冲销；
- 未核销凭证冲销后未清项消失；
- 按运单号自动核销；
- 封账期拒绝核销；
- 两个线程同时核销同一笔应收不超额；
- 账龄分段与对账单逐笔余额。

每个场景都核对科目余额等于未清项合计。

## 金额规则

金额全链路使用 `Decimal(str(value))`，存储 `DECIMAL(20,4)`，展示时按 `ROUND_HALF_UP` 保留两位；缺失金额不得静默补零。实现见 `shared/finance/money.py`，规范见 [财务数据基线](common/finance_data_baseline.md)。


## P3 博益开单记账

用户决定（2026-11-07）：
- 博益开单不一定在开单时写金额，因此**所有博益开单都要人工确认后才记账**。开单时已填的金额作为确认时的预填值。
- 人工补录或修改的金额**写回运单**：财务页的“改金额”直接调用现有的博益开单修改接口，带指纹校验、录单扩展校验和修改记录，需要 `waybill.write` 权限。财务这边不另存一份金额。
- 其余沿用方案默认值：
  - 记账日期为开单日（开单月已封账则记入确认当天，并在摘要注明）；
  - 保价金额按声明价值处理，不入账；
  - 代收货款开单时不入账；
  - 寄付现收按日汇总核销；
  - 只确认博益开单，融辉、韵达原页开的单不确认收入。

### 表结构（迁移 `070_finance_doc_posting.sql`，`finance_db`）

迁移编号调整：原计划中 070 用于连接器接入，现顺延为 071。

| 表 | 内容 |
|---|---|
| `finance_doc_posting_rules` | 每种结算方式一行：应收科目、运费收入科目、中转费收入科目、往来单位来源（固定 / 按寄件人匹配月结客户 / 按运单绑定的平台 / 确认时手选）、固定往来单位、版本 |
| `finance_doc_postings` | 每张博益运单当前的确认结果：状态（已记账 / 零金额 / 已冲销）、确认时的财务指纹、结算方式、运费、中转费、合计、往来单位、当前凭证、规则版本、确认人和确认时间 |

迁移还会做三件事：
- 给 `finance_parties` 增加 `platform_code`，预置平台往来单位“融辉 / 韵达 / 百世”（对应运单的 `linked_platform`）和客户“寄付散客”；
- 预置三条规则：
  - 寄付：`112203` 记到“寄付散客”；
  - 到付：`112202` 记到运单绑定的平台；
  - 月结：`112201` 按寄件人匹配月结客户。
  三条的运费收入都记 `500101`，中转费收入都记 `500102`；
- 刷新运行库视图。

### 规则（`shared/finance/rules/doc_rules.py` 纯函数，`shared/finance/rules/waybill_posting.py` 仓储）

- **财务指纹：** 只覆盖影响记账的字段，即运单号、开单日期、结算方式、运费、中转费、寄件人、寄件人电话、绑定平台和状态。改收件人、备注等不会要求重新确认。
- **待确认清单：** 按开单月份列出 `boyi_waybills`，每单一个状态：待确认 / 已确认 / 运单已改待重新确认 / 运单已作废待冲销 / 已冲销 / 已作废未记账。同时列出金额问题（未填、格式错误、结算方式不在三种之内）和建议的往来单位。
- **确认（`confirm_waybill`）：** 在一个事务内完成：
  1. 锁运单行，核对页面看到的指纹（不一致返回 `WAYBILL_CHANGED`）；
  2. 锁确认记录；
  3. 解析金额：运费和中转费都未填返回 `WAYBILL_NOT_READY`；
  4. 读规则，取往来单位（页面手选优先，按规则匹配不到返回 `PARTY_REQUIRED`）；
  5. 开单日期早于启用月时拒绝，请用期初凭证；
  6. 如果之前已记账，先冲销原凭证：原期间开放就直接冲销，已封账则在当天记一张反向凭证；原凭证已核销时返回 `VOUCHER_HAS_ALLOCATIONS`，需先撤销核销；
  7. 生成“借应收（往来单位、运单号）/ 贷运费收入、中转费收入”凭证，并经 `gl/posting.py` 提交；
  8. 写确认记录。
- **其他状态：** 合计为 0 的单记为“零金额”，不生成凭证。已记账后被作废的运单，确认时只做冲销。
- **批量确认（`confirm_waybills`）：** 每张单单独一个事务，请求 UUID 按运单派生，逐张返回成功或失败原因。
- **按日汇总核销（`allocate_daily`）：** 同一往来单位、同一科目、同一天的应收和收款按先后配对，较小的一边全部核销，差额留在未清项并在页面提示。方式记为 `daily_aggregate`。

### Console 接口（追加）

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/finance/waybills?month=&status=`、`/finance/doc-rules` | 财务可见（`finance:view`） |
| POST | `/finance/waybills/{id}/confirm`、`/finance/waybills/confirm-batch`、`/finance/allocations/daily` | 财务可操作（`finance:operate`） |
| POST | `/finance/doc-rules/{prepaid|collect|monthly}` | 超级管理员 |

页面新增首个页签“开单确认”，可勾选批量确认，也可逐单确认或冲销、选择往来单位、点“改金额”补录（写回运单）。规则在“设置”页维护；“往来核销”页增加“按日汇总核销”。

### 回归

`tests/test_finance_waybill_posting_mysql.py` 覆盖：
- 预置规则与平台；
- 所有单待确认、金额未填不能确认、补录后确认；
- 指纹过期拒绝，改无关字段不影响指纹；
- 到付按平台、月结按寄件人匹配往来单位，以及匹配不到时手选；
- 改单后重记、作废后冲销；
- 已核销须先撤销；
- 按日汇总核销保留差额；
- 零金额与批量逐张结果；
- 规则科目校验。

## P4 连接器接入

连接器开发说明见 [财务连接器契约](../../docs/finance_connector_contract.md)。

### 与原方案的两处差异（受插件平台约束）

1. **财务来源单独建表。** 来源存放在 `finance_sources`，不复用 `module_data_sources`（该表已随迁移 102 于 2026-12-04 删除）。后者只支持融辉和韵达账号来源，并要求通过账号观测到组织身份，装不下微信、支付宝、银行这类文件来源。每个财务来源记录负责的连接器实例编号，宿主只接受该实例对该来源的提交。
2. **文件授权方式不同。** 宿主调用上下文里没有调用编号，没法按“某一次调用”授权读文件。改为：只有负责该来源的连接器实例能读该来源下“待解析”的文件，每次不超过 4 MiB；被批次使用后文件状态变为“已使用”，不能再读。不开放目录访问或网络访问。

### 表结构（迁移 `071_finance_intake.sql`，`finance_db`）

| 表 | 内容 |
|---|---|
| `finance_sources` | 来源代码、名称、接入方式（在线 / 文件）、提供方代码、负责的连接器实例编号、资金科目、启用 |
| `finance_source_files` / `finance_source_file_chunks` | 上传的账单（≤20MB，按 1MB 分块存库，Console 与 Agent 不共用文件系统）：哈希、大小、状态（待解析 / 已使用 / 已作废）、所属批次 |
| `finance_source_batches` | 批次：期间、状态（已接受 / 已拒绝 / 已被替换）、声明、各项校验是否执行及结果、笔数、流入流出、期初期末、内容哈希、证据、连接器实例与版本、拒绝原因 |
| `finance_source_lines` | 流水，只追加：原始字段、`raw`、行哈希、是否有效（被重提替换后置为无效）、入账状态（已入账 / 暂记待审 / 无资金科目 / 封账期未改账）、凭证、规则 |
| `finance_line_rules` | 流水记账规则：提供方 + 一级项目 + 二级项目 + 方向 → 对方科目、往来动作（无 / 固定往来单位 / 按运单号核销 / 内部转账）、往来单位、是否必须带运单号 |
| `finance_reviews` | 待审：按来源和规则键汇总暂记流水的笔数与金额 |
| `finance_anomalies` | 异常，例如 `CLOSED_PERIOD_DRIFT`（已封账期间的流水发生变化）；需人工填写原因确认知悉 |

迁移另给 `finance_allocations` 增加 `origin_voucher_id`，记录由流水凭证自动生成的核销。重记当天前，系统先撤销这些自动核销；人工核销仍会阻止重记。

### 代码

- **`shared/finance/intake/contract.py`：** 契约 v1 的纯函数校验，按批次声明执行，并记录每项检查是否执行。
- **`shared/finance/intake/sources.py`：**
  - 来源维护，只允许超级管理员；
  - 账单上传和作废；
  - 供连接器调用的列来源、分块读文件。
- **`shared/finance/intake/batches.py`：** 在一个事务内依次执行：
  1. 生产者校验；
  2. 证据校验：在线来源只认本次调用中只读 HTTP 的宿主观测，文件来源只认本来源的待解析文件；
  3. 期间重叠和同键冲突检查；
  4. 写入不可变的批次和流水；
  5. 替换同期间的旧批次；
  6. 按天比对，变化的天重记或记异常。

  契约不通过的批次单独记为“已拒绝”，并返回失败码。
- **`shared/finance/rules/line_rules.py`：**
  - 按天生成凭证，规则精确匹配，未命中的进暂记科目并汇总为待审；
  - 处理待审时保存规则，并重记开放期间受影响的天；
  - 规则为“按运单号核销”的流水，入账后与同一往来单位、同一运单号的未清项自动核销。
- **Agent 侧：**
  - `agent/agent/automation_plugins/finance_source_handlers.py`：宿主处理函数，只做上下文和参数校验、筛选证据、签发证据引用；
  - `finance_source_connectors_v2.py`：Connector 定义；
  - `agent/plugin_core_adapters/finance_source.py`：生产端口，经 `waybill_connection` 连接数据库；
  - 已登记到 `reviewed_primitives.py`、`production_connectors.py` 和 `host_primitives.py`。
- AI 科目建议暂未实现（`finance_brain` 已在 P0 删除），待审由人工处理。
- 2026-12-05 第③期起本节的流水记账规则、暂记与待审全部退役（`line_rules.py`、`review_ai.py`、`finance_review_advisor.py` 删除，两张表留在库里不再使用）：连接器流水只存不记账，到“银行对账”里核对或生成日记账，见“第③期”。

### Console 接口（追加）

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/finance/sources`、`/finance/sources/{id}/files`、`/finance/sources/{id}/batches`、`/finance/source-batches/{id}/lines?page=`、`/finance/anomalies`（第③期前另有 `/finance/line-rules`、`/finance/reviews`，已删除） | 财务可见（`finance:view`） |
| POST | `/finance/sources/{id}/files`（请求体是原始文件，`X-File-Name` 为 URL 编码后的文件名）、`/finance/source-files/{id}/discard`、`/finance/anomalies/{id}/acknowledge`（第③期前另有规则保存与待审处理，已删除） | 财务可操作（`finance:operate`） |
| POST | `/finance/sources`、`/finance/sources/{id}` | 超级管理员 |

页面新增“来源与流水”页签（来源、账单上传、批次及其校验、流水及凭证）和“规则与待审”页签（待审处理、规则、异常）。

### 回归

- `tests/test_finance_intake_contract.py`：各项校验和声明。
- `tests/test_finance_intake_mysql.py`：
  - 暂记与待审重记；
  - 生产者和证据校验；
  - 重复提交直接返回原批次，按天重记；
  - 冲突和期间重叠；
  - 封账期变化只记异常；
  - 按运单号核销及重记后重新核销；
  - 内部转账、无资金科目；
  - 文件上传、读取、使用后失效。
- `tests/test_finance_source_handlers.py`：宿主处理函数、证据筛选，以及 3000 行批次的格式校验。
- `console/tests/test_finance_ledger_routes.py`：路由、权限和账单上传。

## P5 封账与报表

### 表结构（迁移 `072_finance_period_close.sql`，`finance_db`）

| 表 | 内容 |
|---|---|
| `finance_period_closes` | 每次封账一行：月份、版本、状态（已封账 / 已反结账）、期末结转凭证、年末结转凭证、当时的检查结果、科目余额表和利润表的哈希、本月净利润、封账人；反结账时补记反结账人和原因 |
| `finance_account_balances` | 每次封账的科目余额快照：期初、本期借方、本期贷方、期末（含结转凭证）。反结账后保留，再次封账生成新版本 |
| `finance_report_lines` | 一级科目到报表项目的对应关系（小企业会计准则）。没有对应关系的科目归入同类的“其他”项，保证报表平衡 |

### 封账（`shared/finance/periods.py`，只允许超级管理员）

封账前检查由服务端计算，逐项显示是否通过和原因：
1. 月份不早于启用月，上月已封账；
2. 每个启用且配置了资金科目的来源，本月都有声明完整（`complete_period`）的已接受批次连续覆盖；
3. 已接受的流水都已入账；
4. 暂记科目余额为 0；
5. 资金在途余额为 0；
6. 当月没有草稿凭证；
7. 试算平衡；
8. 资金科目余额等于来源声明的期末余额。来源没有声明期末余额时只作非阻断提示；
9. 本月博益开单全部确认，没有待确认、待重新确认或待冲销的单；
10. 没有未处理的待审和异常。

封账在一个事务内完成（2026-12-05 第②期起封账不再生成结转凭证，结转改为在“期末结转”页由人生成，封账只检查已转平，见“第②期”）：
1. 锁定期间行，重算全部检查，任一阻断项不通过就拒绝（`PERIOD_CHECKS_FAILED`，附检查明细）；
2. （第②期前）生成期末结转凭证（类型 `closing`），把当月损益类科目结转到本年利润 `3103`；
3. （第②期前）12 月再生成年末结转凭证，把本年利润转入未分配利润 `310401`；
4. 写入余额快照和两个报表哈希；
5. 回读核对：快照条数正确、借贷合计为 0；
6. 把期间标记为已封账。

封账后，任何凭证、冲销、核销、开单确认和流水重记都会被 `PERIOD_CLOSED` 拒绝；已封账期间的流水变化记为异常。

反结账：只能从最近封账的月份开始（`PERIOD_REOPEN_ORDER`），必须填写原因。期间重新开放、版本加 1，冲销该月的结转凭证；原快照保留并标记为已反结账。页面查看已封账月份时，会重算并核对快照与总账是否一致。

### 报表（`shared/finance/reports.py`，只从总账读取）

- **利润表**：小企业会计准则格式，含本月和本年累计。不含结转损益、年末结转凭证（`closing`）；税金计提与自定义结转（`transfer`）照常计入。“所得税费用”取 `5801`（第②期起计提，此前为 0），净利润 = 利润总额 − 所得税费用。
- **资产负债表**：截至月末；尚未结转的本年损益计入未分配利润，因此未封账月份也平衡，并检查“资产 = 负债 + 所有者权益”。
- **现金流量表**：直接法。资金类科目（现金、银行、其他货币资金、资金在途）的每笔变动，按对方科目的现金流分类（经营 / 投资 / 筹资）归集。来源流水按每笔流水配对，资金科目之间的划转不计入。同时核对现金净增加额等于资金科目余额变动。
- **单票毛利**：按总账分录上的运单号汇总，收入类科目减成本类科目。
- **经营汇总** `ledger_summary`：营业收入、营业成本、期间费用、其他损益、利润、凭证数、已封账月份，以及提示（暂记余额、未确认的博益开单、期间未全部封账）。
- **代账导出**：科目余额表、序时账和各报表都可在页面导出 CSV（带 BOM，Excel 可直接打开）。

### AI 与飞书财务查询

- `BusinessFinanceQueryService` 由组合根注入 `FinanceRepository(runtime.memory.connection_factory)`，只读取 `ledger_summary`。
- 总账按全公司汇总：问题里提到平台时，回复“暂不按平台拆分”；可以查询利润。
- 没有凭证的期间回复“该期间总账没有凭证”，不显示 0 元。
- 读取失败统一回复“暂不可用”，不猜测金额。
- 工具注册表中 `query_business_finance` 只保留开始和结束日期两个参数。

### Console 接口（追加）

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | `/finance/periods/{YYYY-MM}`、`/finance/reports/profit-loss?month=`、`/finance/reports/balance-sheet?month=`、`/finance/reports/cash-flow?month=`、`/finance/reports/waybill-margin?start=&end=` | 财务可见（`finance:view`） |
| POST | `/finance/periods/{YYYY-MM}/close`、`/finance/periods/{YYYY-MM}/reopen` | 超级管理员 |

### 回归

- `tests/test_finance_close_mysql.py` 覆盖：
  - 利润表、资产负债表、现金流量表和单票毛利与总账反算一致；
  - 封账结转、写快照、锁定当月并拒绝记账；
  - 封账和反结账的先后顺序；
  - 反结账后再封账生成第 2 版；
  - 检查不通过时拒绝封账；
  - 来源覆盖与资金对账；
  - 12 月年末结转。
- `agent/tests/test_business_query.py`：财务查询与回复格式。

## 后续补充：AI 科目建议、利润表拆分、xlsx 导出（迁移 `073_finance_review_ai_dimensions.sql`）

> 2026-12-05 第③期起“AI 科目建议”随待审一起退役（下面“AI 科目建议”一节只作历史记录）；利润表拆分与 xlsx 导出照旧。

迁移 073 改了三张表：
- `finance_reviews` 增加 `suggestion_json`、`suggested_by_model`、`suggested_at`；
- `finance_sources`、`finance_doc_posting_rules` 各增加默认网点 `site_code` 和业务线 `business_line`。

三条都是普通 DDL，迁移器只执行一次，执行后刷新运行库视图。

### AI 科目建议（只给建议，人工确认）

- **依据：** `shared/finance/rules/review_ai.py` 的 `review_evidence` 为一个待审准备依据，包括：
  - 提供方、原始项目、方向、笔数和金额；
  - 最多 15 笔样例流水（日期、金额、对方摘要、是否带运单号）；
  - 同一提供方已有的规则；
  - 可选范围：已启用、未冻结的末级科目（排除暂记科目和本来源的资金科目），以及启用中的往来单位。

  依据中不含凭据或原始流水内容。
- **生成：** Agent 的 `agent/agent/finance_review_advisor.py` 经共用 AI 任务网关（`agent/agent/ai_tasks/gateway.py`）调用全系统当前启用的唯一模型，要求返回 JSON；返回不合格时网关带上错误原因重试一次，每次调用都记入 `ai_task_runs`（迁移 `074_ai_task_runs.sql`）。
- **校验：** 返回结果必须通过 `validate_review_suggestion`：
  - 科目必须在候选范围内；
  - 要求往来单位的科目必须用“固定往来单位”或“按运单号核销”，并给出已有的往来单位；
  - 内部转账不填对方科目；
  - 置信度在 0 到 1 之间，理由不超过 500 字。
- **保存：** 通过校验后才保存到待审。没有启用模型、调用失败或返回不合格时，明确报错，不保存。
- **页面：** “规则与待审”页每个待审都有“生成 AI 建议”按钮，并显示建议科目、往来单位、置信度和理由。点“处理”会预填建议，仍需人工确认后才保存规则并重记。AI 不会直接改账或保存规则。
- **接口：** Console `POST /finance/reviews/{id}/suggest`（财务可操作（`finance:operate`）），签名后转发到 Agent `POST /internal/v1/admin/finance/reviews/{id}/suggest`。

### 利润表按网点、业务线拆分

- **数据来源：** 总账分录本来就有 `site_code` 和 `business_line` 两列，现在由三处写入：
  - 财务来源的默认网点和业务线，写入该来源的每日流水凭证（资金和对方两行）；
  - 开单记账规则（按结算方式）的网点和业务线，写入博益开单凭证；
  - 手工凭证分录可逐行填写。
- **报表：** `profit_loss(month, split='site_code' | 'business_line', scope='month' | 'year')` 按维度的每个取值输出一列，再加“合计”列；没有填写维度的金额归入“未指定”。合计列与不拆分时的利润表一致（测试核对）。
- **页面：** 报表页的利润表可选“拆分”和“期间（本月 / 本年累计）”。

### xlsx 导出

- **生成方式：** `shared/finance/xlsx.py` 只用 Python 标准库生成 xlsx：
  - 金额写成数值，格式为 `#,##0.00`；
  - 首行加粗并冻结；
  - 不依赖 openpyxl，Console 依赖锁不变。
- **数据整理：** `shared/finance/exports.py` 按报表类型把现有报表数据整理成表格，支持科目余额表、序时账、明细账、利润表（含拆分）、资产负债表、现金流量表、单票毛利、账龄和对账单。
- **接口：** Console `GET /finance/exports/{kind}.xlsx?...`（财务可见（`finance:view`）），返回中文文件名附件。页面各报表旁都有“导出 Excel”，原有的“导出 CSV”保留。

### 回归

- `tests/test_finance_followups_mysql.py`：
  - 三种维度来源的拆分利润表及合计一致；
  - AI 建议的依据范围与保存、已处理后拒绝保存；
  - 各类 xlsx 用 openpyxl 读回，金额为数值。
- `tests/test_finance_review_advisor.py`：建议校验，以及模型未启用、返回非 JSON 或编造科目时都不保存。
- `console/tests/test_finance_ledger_routes.py`：导出与建议接口的路由、权限和签名转发。

## 第①期：凭证日常（迁移 `103_finance_voucher_review.sql`，2026-12-05）

用户 2026-12-05 定：参照用友／金蝶（好会计、精斗云）补齐成熟小微企业财务软件的功能，不做报税，工资后续由系统计算；先做凭证日常。业务规则由用户逐条确认，前后端流程对照公开资料核实，对照记录只留本机（`design/财务补齐调研/对照.md`）。

### 规则（用户定）

- **保存即记账**：凭证“保存”直接记入总账，状态为“未审核”；借贷不平的可“存草稿”，草稿不进账。
- **审核**：封账前本月凭证必须全部审核（未审核的照样计入报表）；制单人不能审核或取消审核自己的凭证，只有超级管理员可以自审；系统生成的凭证（开单确认、来源流水、核销、结转、期初）也要审核（第②期起结转凭证由人在“期末结转”页生成，和其他凭证一样审核）。
- **修改与删除**：未审核的手工凭证、期初凭证可直接修改或删除；已审核的先取消审核；已封账月份不能改。修改在总账里先写一组“修改前：”反向分录再记新分录，凭证号不变（改到别的月份才换号）；删除写“删除：”反向分录、状态改为“已删除”、空出凭证号。系统生成的凭证不能直接改或删，在原业务处理或作废（超级管理员；第②期前称“冲销”）。
- **断号**：删除会留断号，“整理断号”按现有凭证号顺序（或按日期）重新编号补齐，已封账月份不能整理；封账检查里断号只提示、不拦。
- **模板**：凭证可存为模板（同名覆盖，最多 200 个），录凭证时套用。
- **期初余额**：按启用月录入末级科目期初余额（往来科目按往来单位逐个录）；年中启用时另录本年累计借方／贷方，利润表“本年累计”列加上这部分（资产负债表、现金流量表不受影响）。保存时生成启用月的期初凭证（借贷平衡才生成，需审核），只有启用月未封账时能改；重新保存会清掉该凭证的审核。启用月封账检查要求期初试算平衡。可下载模板、导入、导出 Excel。

### 代码

- `shared/finance/gl/vouchers.py`（保存、修改、删除、列表搜索）、`gl/posting.py`（`_post_gl`／`_reverse_gl` 记账与撤回）、`gl/review.py`（审核、断号、模板）、`gl/opening.py`（期初余额、Excel 导入导出）、`xlsx.py`（`read_xlsx_rows` 标准库读取）、`periods.py`（封账检查：全部审核、期初平衡、断号提示）。
- 迁移 103：`finance_vouchers` 加 `deleted` 状态、附单据张数、制单人 ID、审核人／审核时间、删除人／删除时间；新表 `finance_voucher_templates`、`finance_opening_balances`。

### 页面

- “凭证”页签：按月、状态（未审核／已审核／草稿／已冲销／已删除）、关键字（凭证号、摘要、科目、运单号或金额）查询，每张凭证一块（分录与合计直接列出），可勾选批量审核、取消审核、打印；整理断号、导出 Excel（序时账）。
- 仿纸凭证弹窗与 A4 一页两张打印：见 DESIGN.md §7.1“记账凭证录入与打印”。脚本 `console/static/finance_vouchers.js`（`finance.js` 经 `root.financeApi` 提供共用工具），打印复用 `table_pdf.js` 的 `fromImages`。
- “期初余额”页签：按资产／负债／权益／成本／损益分类，上级科目和年初余额由页面汇总显示（灰格），底部实时试算；保存、校验与生成凭证全在服务端。

### Console 接口（追加）

- `GET /finance/vouchers?month=&status=&q=&lines=1`、`GET /finance/vouchers/gaps?month=`、`POST /finance/vouchers/review`（`{ids, action: review|unreview}`，逐张返回已处理与未处理原因）、`POST /finance/vouchers/renumber/{YYYY-MM}`（`{order: number|date}`）。
- `GET|POST /finance/voucher-templates`、`POST /finance/voucher-templates/{id}/delete`。
- `GET|POST /finance/opening-balances`、`POST /finance/opening-balances/import`（请求体为 xlsx 原始文件，不超过 20MB，只读入不保存）、`GET /finance/exports/opening-balances.xlsx[?blank=1]`。
- 权限：查看 `finance:view`，其余写入 `finance:operate`；是否超级管理员由会话判断后随 `FinanceActor.is_super_admin` 传给规则层。

### 回归

- `tests/test_finance_voucher_review_mysql.py`：保存记账、修改保号与跨月换号、删除与整理断号、审核规则、系统凭证不能改、封账要求全部审核、搜索、模板、期初（年中启用、替换、不平衡、校验、Excel 往返、1 月启用拒绝本年累计）。
- `tests/test_finance_close_mysql.py`：封账前先审核。
- `console/tests/test_finance_ledger_routes.py`：新接口的路由、权限、导入与审核人标记。
- `console/tests/test_finance_vouchers_browser.py`：凭证列表、批量审核与打印页数、键盘录入（拼音检索、回车跳格、`=` 找平、空格互换、`..`）、不平衡只能存草稿、已审核只读、期初汇总与保存。


## 第②期：期末结转与结账（迁移 `104_finance_period_transfers.sql`，2026-12-05）

用户 2026-12-05 打开好会计（畅捷通）演示账套逐页对照后定：期末结转、自定义结转模版和结账页都照好会计做。对照截图与说明只留本机（`design/财务补齐调研/好会计实拍/`）。

### 规则（用户定）

- **期末结转**：系统模板与自定义结转模版是同一页的两个页签。先勾选卡片（或全选）再点“测算金额”，没勾选时提示“请勾选要测算的模版”；有金额的卡片点“生成凭证”，凭证在弹窗里带出、可改（日期固定为月末），点“保存”才入账，关掉不保存；保存后是普通的未审核凭证，要审核。重复测算只生成差额：这次要转 = 本月应转 − 本月已转，之前的结转凭证不动；测算后别人先生成了（基准 `basis` 变了）保存被拒（`TRANSFER_BASIS_CHANGED`），要重新测算。未审核的结转凭证只能删除重做，不能改。
- **模版**：每个模版有“模版编码”和名称，都必填、不能重复（`TRANSFER_CODE_TAKEN`／`TRANSFER_NAME_TAKEN`）。自定义模版（对应结转、公式结转）由超级管理员自己建，不内置摊销等业务。系统模板（编码 S01–S10）不能删除，只能在“规则设置”里改选项或停用。
- **税金计提**（报税由外账会计做，这里只把税金算进成本）：
  - 计提增值税 S01：小规模纳税人，征收率默认 1%，不管季度免征额；从本月含税收入里拆出：每个收入末级科目（按网点、业务线分开）借 净收入 × 征收率 ÷ (1 + 征收率)，贷 应交增值税 `222101`。
  - 计提附加税 S02：按月（可改按季，季末月做），计税基数为基数科目（默认 `222101`）本期贷方发生额；城建税 0.5%、教育费附加 1.5%、地方教育附加 1%（其他地区 1% 及六税两费减半后的比率）；借 税金及附加 `5403`，贷 `222102`／`222103`／`222104`。
  - 计提所得税 S03：按季（季末月做），按本年累计利润总额算本年应计，减去本年已计提（所得税费用本年借方净额，含期初录入的本年累计），借 所得税费用 `5801`、贷 应交所得税 `222105`。小微企业标准默认一档：年应纳税所得额 300 万以内按 25% 计入、税率 20%；超过最后一档上限即不是小微，全部利润按 100% × 25%。也可改为固定税率。
- **结转损益 S09**：损益末级科目月末余额转入本年利润 `3103`，可选收入、支出分开两张；**年末结转 S10**：12 月把本年利润转入未分配利润 `310401`。这两种是 `closing` 凭证，不计入利润表；其余（税金计提、自定义）是 `transfer` 凭证，照常计入利润表。
- **结账页**：先点“马上检查”，结果分五组，每组写“共有 N 项类目，其中 M 项有风险”，每项打勾或标出问题，然后才出现“结账 / 不结账”。红色项拦结账，黄色只提醒：
  - 资产类科目余额：所设资产科目（默认现金、银行、其他货币资金、预付账款）月末是赤字（贷方余额）时提醒；
  - 期末结转：损益没转平拦结账，提示去“期末结转”页生成（好会计在这种情况下点结账会报资产负债表不平衡）；12 月本年利润没转入未分配利润拦结账；税金计提和自定义模版还有没生成的金额时提醒；
  - 往来挂账超过一年：要求往来单位的科目，按单位余额不为 0 且最近一次发生超过所设天数（默认 365）时提醒；
  - 费用控制及纳税调整（本年累计，给外账做纳税调整参考）：业务招待费按发生额 60% 且不超过收入 5‰、广告费不超过收入 15%、职工福利费不超过工资 14%、职工教育经费不超过工资 8%，超出部分提醒“需纳税调增”；
  - 其他异常：原有检查（来源完整、流水入账、暂记、在途、草稿、全部审核、期初平衡、资产负债表平衡（试算平衡）、资金对账、开单确认、待审与异常）、断号（提醒）、作废凭证（提醒），以及**标错凭证没处理拦结账**。
- **作废与标错**：原“冲销”改称“作废”（同好会计）：凭证号保留，总账写反向分录，状态“已作废”，只允许超级管理员。“标错”：有财务操作权限的人可把已保存的凭证标为有错并写原因，改好后取消标错；本月有未处理的标错凭证不能结账。
- **能调整的和写死的**：超级管理员在“规则设置”里改征收率与收入科目、附加税基数／比率／按月按季、所得税分档或固定税率、结转损益合并或分开、各模版科目与摘要，以及在结账页“检查设置”里改提醒项的科目、往来天数和费用比例（`finance_close_rules`）。拦结账的条件（全部审核、试算平衡、损益已转、12 月本年利润已转、标错已处理等）写在代码里，不能关。
- **反结账**：只冲销第②期前封账自动生成的结转凭证（`ref_type='period_close'`）；人工生成的结转凭证保留，需要时删除重做。

### 科目（迁移补齐）

新增 `5403` 税金及附加、`5801` 所得税费用（利润表“所得税费用”行）、`560206` 业务招待费、`560207` 职工福利费、`560208` 职工教育经费。`2221` 应交税费、`5601` 销售费用原为末级：迁移只在它们没用过（没有总账分录、凭证行和期初）时改为上级并补 `222101`–`222105`、`560101` 广告费；用过的保持原样，模版会提示“科目不存在或不是末级科目，请在规则设置里重新选择”。

### 代码

- `shared/finance/gl/transfers.py`：模版增改删（超级管理员）、测算（`measure_transfers(month, template_ids)`，只测勾选的）、生成（`generate_transfer`）、期末结转组检查。
- `shared/finance/gl/tax_transfers.py`：三种税金模版的选项校验与金额计算（`income_tax_for` 为所得税分档算法）。
- `shared/finance/gl/transfer_formula.py`：公式结转的安全解析与计算（只认取数函数、数字、四则运算和“借贷差额”）。
- `shared/finance/close_checks.py`：结账检查分组、资产／往来／费用提醒项与作废、标错检查，以及检查设置的读写。
- `shared/finance/gl/review.py` 的 `flag_voucher_error`：标错与取消标错。
- `shared/finance/periods.py`：`period_status` 增加 `groups`（每组 total／risks／blocking／items）；每项检查带 `group`。

### Console 接口（追加）

- `GET /finance/transfers?month=&ids=1,2`（不带 `ids` 全部测算，`ids=` 为空则只列模版）、`GET|POST /finance/transfer-templates`、`POST /finance/transfer-templates/{id}/delete`、`POST /finance/transfers/generate`（`{template_id, month, basis, voucher}`）。
- `POST /finance/vouchers/{id}/flag`（`{action: flag|clear, reason, expected_revision}`）。
- `GET|POST /finance/close-rules`。
- 权限：模版和检查设置的写入只允许超级管理员；生成凭证、标错需 `finance:operate`。

### 页面

- “期末结转”页签与“结账”页签的脚本为 `console/static/finance_close.js`；生成凭证复用凭证弹窗（`finance_vouchers.js` 的 `openTransferVoucher`）。

### 回归

- `tests/test_finance_transfers_mysql.py`：结转损益人工生成并审核、差额重转、测算基准变化被拒、收入支出分开、对应结转分摊到网点、公式摊销、12 月年末结转、编码必填唯一、只测勾选、增值税／附加税／所得税计提与利润表、所得税分档、标错拦结账与分组、资产赤字与费用限额提醒及检查设置。
- `tests/test_finance_close_mysql.py`、`tests/test_finance_voucher_review_mysql.py`：结账前先在期末结转生成结转损益。
- `console/tests/test_finance_close_browser.py`：勾选测算、生成凭证（可改、保存才入账）、自定义模版页签；结账页马上检查、分组计数、去期末结转、结账。

## 第③期：出纳（迁移 `105_finance_cashier.sql`，2026-12-05）

用户 2026-12-05 定（对照好会计“出纳”）：

- **日记账 = 资金科目的明细**：录一笔即生成一张“日记账”凭证（类型 `journal`，和其他凭证一样要审核）；凭证页手工录的资金分录也列在日记账里，只能到凭证页改。已审核或已核对的日记账不能改、不能删；改日记账在同一张凭证上冲销重写，凭证号不变。
- **资金账户**（`finance_fund_accounts`）：库存现金 `1001`、银行按开户行各一个明细（`1002` 只在没用过时改为上级，新增银行自动取下一个 `1002NN`）、微信 `101201`、支付宝 `101202`、融辉三个预付款 `101203`–`101205`。融辉账户对应哪个融辉账号由超级管理员在“设置 → 资金账户”选，不猜。每个账户自带一个导入来源（`finance_sources.kind='import'`）。
- **收支类型**（`finance_cash_categories`）：预置 21 个物流常用类型，超级管理员可改；每个类型定方向和对方科目，“内部转账”的对方是另一个资金账户；关键字用于对账单生成日记账时建议类型。对方科目要往来单位的，日记账要选往来单位。
- **银行对账**：对账单来自三处——导入银行下载的 Excel/CSV（每个账户记住列对应，`import_mapping_json`；按行内容去重）、融辉预付款原页“明细查询”实时读取后导入（同一套列对应）、连接器插件提交的批次（不再记账，只存）。核对存在 `finance_reconciliations`／`finance_reconciliation_items`（生成列保证一行只在一组有效核对里）：自动核对只认金额方向相同、日期相差不超过设置天数（默认 3）的一对一；手工核对可多对多，两边合计相等；未核对的对账单行由人勾选、逐行选收支类型后“生成日记账”，生成后当即核对，一批全成或全不做。已核对的总账分录不能冲销（`VOUCHER_RECONCILED`）；连接器重提时，未变化的行带着核对转到新行，已核对的行变了或没了就拒绝整批（`INTAKE_RECONCILED`），已结账月份的变化记为异常 `CLOSED_PERIOD_DRIFT`。
- **余额调节表**：银行余额 = 对账单期初余额（设置里填）+ 之后的对账单；没填期初时取最后一行对账单余额。两边分别加减“企业已收/已付、银行未收/未付”和“银行已收/已付、企业未收/未付”，相等即平衡。
- **资金报表**：现金银行统计（每个账户上期余额、本期收支与笔数，按类型小计）、现金银行流水查询（可按账户、方向、收支类型、关键字）、资金分析（期末余额、按日或按月的收支波动、按收支类型的构成；不含内部转账）。
- **结账**：原“流水已入账”检查改为提醒“对账单未核对 N 笔”，不拦结账；资金余额与平台余额对不上只提醒。

### 代码

- 规则：`shared/finance/cash/`——`setup.py`（资金账户、收支类型、核对设置）、`journal.py`（日记账）、`statements.py`（读 Excel/CSV、列对应、导入、删除）、`reconcile.py`（核对、生成日记账、余额调节表）、`reports.py`（资金报表）；连接器批次只存不记账在 `shared/finance/intake/batches.py`，异常在 `intake/anomalies.py`。
- Console：`console/services/finance_ledger.py`（`/finance/cash/*`；对账单文件请求体是原始文件，文件名在 `X-File-Name`、列对应在 `X-Import-Mapping`，都 URL 编码；融辉明细经 Agent 只读 `platform-prepay-bills` 的 `detail` 分页读全，最多 5000 行、31 天），路由 `console/routes/finance.py`，权限 `shared/identity_routes.py`（资金账户、收支类型、核对设置只给超级管理员）；页面 `console/static/finance_cash.js`。

### 回归

- `tests/test_finance_cashier_mysql.py`：预置数据、超级管理员与银行明细、日记账余额、修改删除与内部转账、列对应与去重、导入→核对→生成日记账→余额调节表、资金报表。
- `tests/test_finance_intake_mysql.py`：连接器流水只存不记账、重提带走核对与 `INTAKE_RECONCILED`、已结账月份变化记异常。
- `console/tests/test_finance_cash_browser.py`：日记账列表与内部转账、手工核对、生成日记账、导入对账单列对应、余额调节表、资金报表、资金账户与核对设置。
