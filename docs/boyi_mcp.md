---
module: 博益物流 MCP
type: 接入与验收
status: active
updated: 2026-12-31
---

# 博益物流 MCP

运输业务分成本机原页辅助和私网业务服务两种连接。本机启动时不登录平台，不读取业务数据库，不启动飞书、定时任务或生产 Agent。私网连接由受信任的客户端按授权使用，必须先完成服务发布、私网代理和身份配置。开发测试通过不表示已经部署。

后台和插件共用的[主程序 MCP 工具](mcp-execution.md)有独立的执行与权限边界。私网客户端不能调用内部业务路径、后台页面或任意插件。需要联动时，使用[运输工作台](transport_automation.md)，通过[独立的客户端工具授权](mcp-client-tools.md)调用已审核并绑定包摘要的操作。

[统一开单](unified_waybill_order.md)的本人操作工具只在签名后台和绑定的飞书机器人私聊使用。私网 Agent 仍无法接受价格、正式开单、管理识别引擎或调用相机。

## 一台电脑，一个物流入口

[统一工作站客户端](../agent/scripts/boyi_mcp_unified.py)把本机工具和已授权私网只读工具放在同一个 `boyi-logistics` 连接内。客户端名称不等于开通状态。先用 `inspect_logistics_connection` 核对当次授权。未配置、掉线、过期、工具定义变化或权限缩小时，客户端只列本机工具和连接检查。此时本机菜单仍是历史快照，不能据此回答今天的业务情况。每次远端查询重新核对服务身份、完整只读清单、工具参数和授权。客户端拒收额外工具以及可执行操作。普通登录、旧版本机菜单和私网授权互相独立。

| 本人请求 | Codex 调用 | 后台入口及范围 |
|---|---|---|
| 查询今天的预付款账单 | `query_prepayment_bills` 传空对象，默认北京当天，全平台授权才可省略平台 | 后台 AI 助手私聊，或财务模块的各平台对账单。融辉按结算日期分网点，韵达一级与各分部分列，百世按入账时间。不得把一级和分部相加 |
| 导出昨天融辉大祥站的预付款明细 | `export_prepayment_bills` 传 `ronghui`、`price_default` 和一对日期 | Codex 本机全量核对后导出。原后台对账单的导出按当前视图执行 |
| 查询韵达原站报表清单 | `list_platform_reports` 指明平台和业务账号 | 超级管理员登录后台助手的 [原站报表](../console/templates/platform_reports.html)，选择网点后读取本次登录的菜单 |
| 查昨天融辉大祥站的收到问题件 | `query_platform_report` 指明 `ronghui`、`price_default`、`收到问题件查询` 及起止日期 | 后台助手私聊可在末尾加“第2页”。私聊显示部分列和前五行，完整表格可在报表页翻页、导出本页及全部可见列 |
| 查融辉大祥站的快件跟踪单号〈完整单号〉 | `query_platform_report` 指明 `ronghui`、`price_default`、`快件跟踪` 和 `waybill_no` | 指定业务账号时使用原站报表。融辉新旧页单独核对，韵达按 INMS 菜单查询，百世使用“快件跟踪查询” |
| 带一张原图核对某网点的单票问题件 | `prepare_problem_registration` 核对缺项，`open_problem_review` 打开本机窗口 | 后台助手的“问题件核对”或本人在本机页面选图、拖入、粘贴。核对页只预览，不能提交。聊天附件不会自动交给原站 |

原站报表用 [统一参数](../shared/platform_reports.py) 和签名业务操作 `platform-original-reports`。后台助手和报表页以本人会话调用同一组读取逻辑，Codex 只通过受限私网服务访问。两个入口均核对人员、业务账号和菜单。不得把后台会话、内部地址或页面登录资料交给 Codex。报表参数只接受清单返回的完整名称和对应筛选项。默认有日期的报表查北京当日，最多连续 7 天，跨日班次看结果的起止时刻，月表、年表按标题给出的统计周期。预付款对账单另按 31 天上限。完整单号、起止日期和账号不能猜。只把成功且经核对的空集标为“无数据”。原站拒绝、缺页、金额无法对平或账号变化均需报告。

融辉分拨货量只查登记网点唯一对应的当前中心，按单日核对。“分拨货量统计”一次查询原站全天。“分拨货量统计（分时）”另按北京时间 0 点、6 点、12 点、14 点、16 点、18 点至次日 0 点分段读取，每一段含起始秒，截止于下一段开始前一秒。仅列出原站有记录的时段，保留零值和缺值。任一段失败则整次失败。两种查询不自动互换，不把分时数据合计成全天数。

融辉回单查询分别指定本站为寄出站和派送站，各站点必须同时匹配网点编码和名称。同一条原站记录命中两种条件时，核对两端网点、登记日期和可见列一致后只列一次。打印日志只查本站创建，收件客户按所属站点核对。回单和打印日志在分页前核对本站全部记录，单次上限 500 条，超出须缩小日期或指定单号。原页默认的未限站数字不得用于本站统计。

韵达[签收扫描表](../agent/agent/tms_runtime/yunda_signed_scans.py)按登录的一级网点、下属扫描站点及扫描时间查询。默认含正常和异常，也可单选“签收扫描表（正常）”或“签收扫描表（异常）”。原页默认异常且未限定网点，不采用该默认范围。原站偏移分页会重排记录，因此按原页上限 200 条读取。超过时在同一查询内按秒划分互不重叠的时间段，核对前后总数、扫描标识、网点、类型与原先返回的字段。最多 500 条，超过或不一致时停止。导出逐页比对可见数据校验值。

融辉派件清单保留逐条原站记录，按当前网点、日期及原站内部行标识校验，再将可见列稳定排序。相同主单可重复出现，不能把逐行展示的主单金额相加。最前的“本次结果行号”仅表示本次查询的可见顺序。该页一次最多核实 500 行，超过时按原站支持的条件缩小范围。

百世质量控制台、质量汇总和投诉查询由服务器上的[受限浏览器](../agent/agent/tms_runtime/best_embedded.py)读取。只放行指定菜单的原站登录流程和查询，不提供任意网址、脚本、会话切换、附件、写入或重放入口。质量控制台按[已核对的表头](../agent/agent/tms_runtime/best_analysis.py)区分汇总和明细，只接受原站内置的日期范围，返回值 `period` 给出页面实际日期。日期、表头或表格数量变化时中止。空的合计占位行不当成交易记录，原站的零与缺值分别保留。投诉查询按北京时间取创建日期，最多 7 天，只读列表。故障时不打开投诉详情或修改状态。

[百世网点列表](../agent/agent/tms_runtime/best_list_pages.py)包括网点派车、网点请车、问题件申诉、申报、网点异议反馈和网点罚款预警。按原站的派车、问题件生成、申报或考核日期核对。只读指定可见列，不返回司机、车牌、电话、说明或附件。派车限登录站点，交接站可以是原站明确关联的上级。申报页只允许点一次“查询”。不点申报、接单或反馈按钮。罚款预警仅接受与该页默认“查询”完全相符的分页筛选，不允许指定工单、受理或移交。“投诉处理”有接单风险，保持拦截。

[百世本站查询](../agent/agent/tms_runtime/best_site_views.py)的网络表只返回经网点身份核对的本站八列。司机管理只看登记数。派件任务单和旧版派件排车分别按原页请求至当日 23:59:59、次日 00:00:00，只报接口返回条数，不能当作平台总量，不加载班车选择列表。[今日实时到货](../agent/agent/tms_runtime/best_arrivals.py)以当前站点唯一启用的接件分拨为准。要求当日响应和页面表头、行数、单号对应，空结果还须核对原页“暂无数据”，不展示地址和货物名称。

统一工作站必须由本机已有的凭据加载器启动，工作目录指向同一份已验收的代码，使用工作站虚拟环境运行 `python -sB -m scripts.boyi_mcp_unified`。在未注入私网授权的隔离环境可验证本机部分。禁止把令牌放进命令、仓库、截图和工单。正式授权限本机、指定人员和已核准的只读工具，期限从正式开通算起。上线前逐账号核验全部约定的只读范围，按双槽流程部署并验证私网连通性和公网隔离。未通过时保留原配置的关闭状态。

Windows 桌面用[本机启动脚本](../agent/scripts/start_boyi_logistics.ps1)连接 Ubuntu。安装时把脚本复制到本机仅本人、系统和管理员可写的目录，使用 `Get-FileHash -Algorithm SHA256` 对照已验收版本。将下面的路径替换为实际安装位置，Codex 以独立参数调用系统 Windows PowerShell。脚本使用标准输入输出直接传递 UTF-8 报文，仓库和解释器要位于同一 Ubuntu 用户目录。以下命令仅用于本机协议验收。

迁移已有本机菜单时，先用 `scripts.tms_page_inventory.load_evidence` 对旧版已脱敏的 `pages.json` 校验采集时间、菜单和按钮，在本机专用的 `outputs/boyi_mcp/desktop/pages.json` 保存同一份证据并核对内容一致。只允许本人读写，禁止软链接，原资料和后续清点分别保留。在下面命令末尾加 `-UseInstalledMenu`（对应 Ubuntu 的 `--installed-menu`），原有工具固定使用这份快照。缺失或校验失败直接报错，不混入其他时间的记录。未指定时沿用 `outputs/boyi_mcp/pages.json`。历史菜单只用于定位，不能证明原站当前可用或已授权。该开关不启用私网。

```powershell
powershell.exe -NoLogo -NoProfile -NonInteractive -File "<本机启动脚本绝对路径>" -Repository /home/<用户>/projects/boyi-mcp -Interpreter /home/<用户>/.venvs/boyi-mcp/bin/python
```

不带 `-EnablePrivateReads` 时清除继承的私网授权，只提供本机核对、历史菜单和连接检查。全部只读能力验收、双槽发布和本机 90 天人员授权完成后，才给同一启动命令追加 `-EnablePrivateReads`。此开关从 Windows 凭据保管库取得本人绑定，仅注入本次 WSL 子进程。禁止用配置明文或命令行参数代替。切换时只保留一个 `boyi-logistics` 注册，重新启动该连接，核对 `inspect_logistics_connection`、工具清单、三平台账号和当天账单。任一不符即停止私网查询并检查绑定，无须重新提交业务操作。

[指定账号查轨迹](../agent/agent/tms_runtime/tracking_reports.py)要求完整单号，不接受日期、会话或原站地址。融辉“快件跟踪”和“快件跟踪新”分别核对当前页面的原站接口，只保留指定单号的扫描。韵达两个同名菜单中，一个是 INMS 跟踪页，另一个从结算系统跳转至跟踪页。仅取唯一的 INMS 查询入口。“涉及网点”只展示原站名录确认的网点，可能同时提到上一站和下一站。百世只按指定主单或子单返回扫描。与订单和扫描行两边回单号均匹配的回单运输扫描另行排除，其他未知条码拒绝返回。扫描不代替交付凭证。

融辉按单号查询时，原站列表使用 `BILL_CODE`。本站扫描记录和有到未发列表须先核对完整的本站日期范围，在服务端按主单过滤。韵达的原页单号模式不能同时保证日期筛选，须先读取[精确单号列表](../agent/agent/tms_runtime/yunda_number_filter.py)，再对照发布时间、寄件或签收日期。问题件收件方向再与当前账号的收件列表取交集。韵达“查看留言”只查询收件列表的类型、时间、状态和网点，不打开正文或标记已读。“网点申诉”按差错和仲裁两条菜单路径区分。问题件的已发布、已收到和综合列表共用原站完整时段和状态条件。三个方向可能包含同一张问题件，不能把总数相加。

[消息中心和代收货款](../agent/agent/tms_runtime/yunda_service_reports.py)使用各自的原站页面。“待办事项（消息中心显示数）”只读取原站消息分类，数量可能延迟。需要办理时请查询相应的实时列表。代收货款只查签收管理、应收实收、应付实付、到件提醒和延迟扣款的列表，分别按开单、支付、实际返款、扫描和申请时间核对。遇到金额缺失或分页不完整时停止。排除银行卡、开户人及流水标识，不能用此查询执行收付、扣款或签收。

[流程审批（本人计数）](../agent/agent/tms_runtime/yunda_workflow.py)仅显示当前韵达登录人的五个原站计数。已处理和本人发起分别包含各自的今天数量。查询核对主站账号、机构、网点和审批页本人，使用与百世看板共享的[独占浏览器会话](../agent/agent/tms_runtime/report_browser.py)。仅访问固定页面、登录流程和所需只读数据，不打开审批单或操作审批。

部分韵达单号交易明细、单号汇总、二级对账单和派件量预测的原站跨页顺序会变化。此类报表每次先核对完整集合，当前单次上限为 500 行，再对可见列稳定排序并分页。导出各页须有相同的整表核对标识，变化时整次停止。账单工作站端会复核日期、账号、分部数量、可见列、金额和汇总明细入口，原站失败不计零。

融辉的原站明细在浏览器内排序，直接跨页会漏行或重行。[后台和 MCP](../agent/agent/tms_runtime/platform_prepay_bills.py)先读取原站单次最多 2,000 条记录，超量时按完整日期切分并核对总数。逐行检查网点、日期、流水唯一性和前后余额，按所选日期字段和流水号稳定排序后分页。单日超过上限时整次停止。韵达的汇总按原站项目抵扣后统计，不能把汇总收支直接当作逐笔交易收支。

本人要求导出预付款明细时，[工作站](../agent/scripts/boyi_bill_export.py)仅使用已有的 `query_prepayment_bills` 私网授权。传入一个平台和账单账号，日期省略时取北京当天。韵达不传 `branch` 只导出一级，传入明确的分部名称或编码只导出该分部。工具不接受文件路径或页码。[全量核对](../agent/agent/boyi_mcp/bill_reconciliation.py)逐页核对明细、期初期末余额与分类净额。融辉原站汇总中没有对应明细的零金额分类单独列出。多页查询最后重查第一页，完成前再查汇总。无明细、授权变化、流水重复或金额不符不生成文件。成功后仅在本机私有目录保存可见列的 CSV，返回条数、逐笔和分类汇总金额以及文件位置，不执行平台导出或记账。

本人要求导出时，工作站通过 [本机导出](../agent/scripts/boyi_report_export.py) 的 `export_platform_report` 重新读取授权表格。参数与 `query_platform_report` 一致，指定页码只保存该页，省略页码则从第一页开始，核对分页总数、重复页、表头、期间和首页变化。导出内容限可见字段。文件位于工作站仓库 `outputs/boyi_mcp/exports/` 私有目录，不接受自定义路径，不创建原站文件任务。空结果不写文件。CSV 是当前查询的副本，须由本人保管，不能充当下一次实时查询。

[本机核对窗口](../agent/scripts/boyi_problem_review.py)只在本人请求时使用一次性的本地地址接收草稿。Windows 系统自带的 curl 先绕过代理，向本次创建的 127.0.0.1 端口发起不带草稿和一次性地址的 HEAD 检查。验证该端口已由 WSL 转发到本次核对页后，才在默认浏览器打开一次。检查失败不自动重开。浏览器在本机检查图片类型、可解码性、大小和重复文件，换账号、单号或关闭核对页时清除所选图片。图片不经模型或 MCP 传输。正式发布另需写入授权、对应平台的真实回执校验和本人逐票确认。现有人工工作台仍按其原有权限和回读规则使用，不能将模型提供的字段当作本人确认。

## 分阶段验收

本版本不依赖决策模型。私网工具按客户端清单、平台、当前人员权限和服务依赖取交集。先在测试环境核对工具清单和拒绝路径。每个表格中的“待验”都需要原站、实际账号或设备证据，不能据此启用真实写入。

| 阶段 | 可用范围 | 待验或未开放 |
|---|---|---|
| 1 基础接入和清点 | 本机 stdio、私网 HTTPS 接口、按客户端停用和恢复、逐请求身份核验、分阶段菜单清单与控件比对 | 私网实际发布、客户端接入和未观察到的菜单状态 |
| 2 录单和修改 | 整理客户文字及 OCR 结果，三平台联查试算、预填和显示价比对。融辉及韵达在登记后关联人工开出的新单，百世按给定单号核对。改单可预览及核对当前值 | 原页控件与报价来源需逐站验收。改单保存未开放。系统价格判断和最终开单永远由人操作 |
| 3 打印、扫描、跟踪 | 三平台轨迹，融辉和韵达面单生成检查，融辉限门店首打、到货件数复核和本日发件扫描，百世单票扫描查询 | 韵达、百世真实出纸，其他扫描登记、补打和设备实测 |
| 4 签收和回单 | 融辉大祥 S 站当日应签复核，按司机原件正常签收、随单上送、回读与私有归档。融辉及韵达指定方向的回单记录和图片数量复核 | 独立上传、审核提交、韵达与百世签收提交、真实原件及 NAS 验收 |
| 5 售后 | 融辉和韵达按类别查询，融辉指定普通催派首次响应，两平台受限接单。百世可在本公司问题件处理页查单 | 其他回复、申诉、裁责、赔付及复杂结案，百世跨域投诉页 |
| 6 其他页面与跨平台执行 | 本机按日期巡检，按指定范围执行，列出资金项、执行结果待核项和来源覆盖情况。保留按单核对和本机证据定位 | 未验证标签不生成可执行动作。尚未覆盖其他全部授权页面或三平台无人值守全流程 |

[三平台原站核对记录](tms_page_inventory.md#2026-12-29-原站只读核对)列出重点入口、采集时禁用的按钮和代码对应关系。逐账号菜单仅保存在本机 `outputs/boyi_mcp/pages.json`。同名入口分别保留，菜单可见不表示当前账号获准执行。MCP 没有本机快照时不会使用文档中的历史记录。

[菜单入口实现复核](tms_page_inventory.md#菜单入口实现复核)区分已实现但漏列的入口、尚未接入的业务和需要补证的功能。[原站与代码逐项对照](tms_page_inventory.md#原站与代码逐项对照)列出上轮 22 个待核实入口的复查结果。韵达首页只用于初始化快运工单会话，另外 21 个入口未找到独立实现。离线清点按平台和完整路径匹配[复核表](../agent/scripts/tms_menu_review.json)。复核表中的路径标识不含账号，不能当作 MCP 的 `entry_id` 或操作授权。若某个入口没有匹配结论，脚本会保留该入口，避免把新菜单直接判成尚未实现。

[融辉账号的菜单与按钮差异](tms_page_inventory.md#融辉账号的菜单与按钮差异)列出四个业务账号的只读复查结果。本机报告按完整菜单路径并排展示各账号，单列未显示的菜单、禁用或隐藏的按钮、被遮挡的控件和检查受限的原因。仅比较双方均能正常查看的页面。核对时未选择业务记录，也未点击写入按钮，无法据此确认服务端执行权限。

### 生成本机清单

在仓库根目录运行以下命令，生成 `outputs/boyi_mcp/三平台页面与操作清单.md`。先在“融辉账号的菜单与按钮差异”对照四个账号，再到“菜单入口实现复核”查看判断依据。“全部实采入口”保留首批采集记录。JSON 中的 `implementation.origin` 记录复查时看到的页面特征，只供对照，不会改变本批采集的控件、禁用状态或权限。可选的 `control_notes.json` 记录同批次的禁用标签和模板线索，仅用于离线对照。

`--ronghui-controls` 指向独立的融辉复查文件，按首批时间、账号代号和路径标识匹配，逐项结论写入 JSON 的 `observed[].control_check`。缺少哪份补充文件就省略对应参数及路径。使用本轮完整快照时可加 `--verify-review`，核对已复核路径的出现次数、融辉逐页记录的摘要和账号对照汇总。只有与本轮记录吻合时才展示对应的业务角色名，其他批次沿用输入的账号代号。

```bash
python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --control-notes outputs/boyi_mcp/control_notes.json --ronghui-controls outputs/boyi_mcp/ronghui_controls.json --local-report
```

## 在本机使用

在 Codex 里用 `/mcp` 核对 `boyi-logistics`。新注册后如旧会话未刷新，在 MCP 设置里重启连接或打开新会话。可直接说“查一下百世运单修改页面有哪些按钮”，或“按韵达整理这份录单资料，指出缺项，留给我核价”。

| 工具 | 数据来源和结果 |
|---|---|
| `parse_customer_order` | 逐票整理带字段名的文字、两行收件与货物信息或 OCR 文本。可省略平台，仅核对通用字段。原始录单资料仅供同一受信本机会话传递，未执行报价、开单或提交 |
| `lookup_platform_actions` | 用平台及关键词搜索本机脱敏菜单，返回采集日期、匿名账号范围、页面路径和当时看到的控件。每页 10 条。融辉可按 `scope1` 操作场或 `scope2` 网点筛选，不推断权限 |
| `list_platform_capabilities`、`inspect_platform_action` | 按 `platform`、`scope` 分页，`stage=1` 查全部，2 至 6 按主业务分组。用返回的 `entry_id` 查控件分级和限制，可带 `action_id`。同名入口分别核实 |
| `prepare_page_inspection` | 按平台、快照范围和 `entry_id` 比对已打开页面。只检查已知控件，拒绝敏感页、同名歧义和空清单。结果 `present`、`disabled`、`ambiguous`、`missing` 仅说明当时能否定位，不证明完整性或实际权限 |
| `prepare_waybill_draft` | 检查非金额录单资料、货物行和件数，仅返回脱敏摘要、缺项和人工入口 |
| `prepare_form_transfer` | 三平台已打开的录单表单。生成检查、预填或修订操作，经受信任客户端交给 Chrome DevTools，不保存或正式开单 |
| `prepare_waybill_lookup` | 按平台、用途和主单号定位已开单记录。可查单、填查询框或比对隔离的改单预览，不启动平台编辑 |
| `create_local_handoff` | 显式要求本地交接时，用原始非金额资料生成离线 HTML。逐项复制，人工核价、领号、提交。不会写入平台 |
| `precheck_waybill_update` | 比对相同字段的前后值，可能影响计费时阻止继续，不能替代平台重算 |
| `precheck_waybill_print` | 检查融辉、韵达主单及首打、补打条件。缺可靠打印记录时拦截，不产生打印任务 |
| `precheck_delivery_sign` | 仅检查融辉正常交付的票、件数和凭证条码。未交付、未到齐、有收款或金额未知时停止。不能替代原图核验 |
| `precheck_receipt` | 用同一票、同一范围的完整回单结果检查身份与照片数量。不上传、不审核 |

预检的 `executed=false` 表示未执行原平台操作。`blocked` 查看阻止原因，`human_required` 交给本人，`prechecked` 只表示输入资料通过检查。照片、交付、费用和打印状态不得推测。资金收付、运费变更、费用确认、索赔承诺、是否接受系统价格和正式开单都留给人。客户端提供“已确认”不能改变权限。

本地交接文件保存在仓库的 `.task_tmp/boyi_mcp/handoffs/`，仅当前 WSL 用户可读写。文件内含原始客户资料，不会自动失效，用后删除并清理剪贴板。脚本不收任意输出路径。也可以用受信任程序将一份与 `prepare_waybill_draft` 同结构的 JSON 通过 stdin 输入 `python -m scripts.boyi_mcp_handoff`。禁止把真实资料写入命令行或提交到 Git。

### 在原页操作

本机工具生成的 `prepared` 仅表示已生成本次操作。需要调用端同时持有本机博益和 Chrome DevTools 两个已初始化的 MCP 连接，并保留工具响应的私有元数据。原页仅在本人已确认平台账号和业务范围的指定页签内操作，不获取登录凭据。客户端核对地址、活动页签和控件，无法独立核实当前账号。切换账号后必须重新选择并核实页签。匿名 scope 只是快照范围。客户端不支持元数据转交时，不能宣称已填入。使用[客户端适配器](../agent/scripts/boyi_mcp_client.py)可检查脚本模板、输入与五分钟有效期，仅将核对过的内容转发给原页，返回状态及字段名。

```python
from scripts.boyi_mcp_client import run_page_step

result = await run_page_step(
    boyi, chrome_devtools, page_id=selected_tab_id, tool="prepare_form_transfer",
    arguments={"platform": "best", "mode": "inspect"},
)
```

客户端应禁用请求正文、工具参数与元数据日志。原始资料只用于录单，不能发给其他网页或写入审计。该适配器不接受自定义浏览器动作、目标网址或选择器。浏览器会话本身仍具有登录人的权限，应只给受信任的调用方使用。不要向无权操作原站的 Agent 配置通用浏览器权限。

| 平台 | 录入位置 | 单票定位 `purpose` |
|---|---|---|
| 融辉 | 网点现有运单录入页签。不得自动打开、重新加载、重置、切换电子主单或领号 | `amend` 运单基础资料修改、`print` 主面单打印、`receipt` 回单查询 |
| 韵达 | 单独打开的原站运单录入页，跨域外壳不可用 | 独立原页的 `amend` 寄件运单管理、`receipt` 寄件回单管理、`incoming_receipt` 派件回单管理 |
| 百世 | V5 运单录入的同名子页签，避开草稿箱 | `amend` 运单修改只填单号，不回车。另有 `print` 运单补打、`sign` 签收查询、`receipt` 回单管理、`scan` 扫描综合查询的扫描查询子页、`problem_received` 和 `problem_reported` 本公司问题件处理的接收方和登记方子页 |

先以 `mode=inspect` 确认页面。预填使用 `mode=fill` 和 `waybill`。必填收件人和大陆手机号，另支持寄件人、寄件手机、收件地址、单行货名、件数、重量和体积，最多九项。禁止推测包装和地址匹配。已有内容冲突时不覆盖。百世和韵达有单号时停止。融辉有号仅在当前录入页有一次成功的自动领号记录、主单只读、原站查重严格返回成功的空列表时才可继续。这不能证明库存没有变动。修订用 `mode=revise`，同时给出 `before` 和 `waybill`，要求同一页签、同批字段、同收件身份和原值一致。部分写入时交人工检查。即使所有字段都回读成功，仍要本人核对原站地址、包装、总件数、配送方式、费用与系统报价，决定是否正式开单。

原单定位用 `mode=locate`、`purpose` 与 `waybill_no`。使用无历史结果的原站查询页，最多触发一次查询。仅 `row_matched` 表示当前可见结果中有唯一相符主单。百世改单 `number_staged` 表示单号已填。未匹配、登录失效、读回异常都不能推断为无业务记录。不会提交已开单修改、打印或审核。

百世签收和回单定位到单票后，`visible_facts` 只返回能识别的可见状态和件数或张数。未知值保留空值，数字零保留为 0，不推断实物交付或图片有效性。百世扫描和问题件可同一主单多行。只有本页全部可见行都匹配，才会返回 `scans_matched` 或 `problems_matched`。查看 `visible_count` 和问题件状态列表，未知状态返回空值，`complete=false`。不会点击回复、导出或写入扫描。

录单时 `mode=review` 至少给出草稿中的收件人姓名、手机、地址，可加目的网点、包装、配送方式、路线和百世的行政区、乡镇、仓线计划。只比较可见原值，核对 `checks` 的各项状态。所给字段全部匹配且识别出明确系统报价时才返回 `displayed_quote`。不触发计价，客户运费、历史试算和未读到的报价不得用作系统报价。

已开单后用 `purpose=amend` 指定主单号，`before` 和 `after` 均提供 `receiver_name`、`receiver_phone`，仅允许一项不同。原单和原值严格相符时，`mode=stage_amendment` 在当前页生成独立临时预览，不写平台输入框。`check_amendment` 只返回当前值匹配哪一版，不证明已持久保存。换单、隐藏、到期或资料不符时停止。不要向通用 Agent 授予任意浏览器控制权。

### 新设备安装

在 WSL Ubuntu 的仓库根目录建立独立环境。只安装本地工具的依赖，遵守项目锁文件。

```bash
python3.10 -m venv "$HOME/.venvs/boyi-mcp"
"$HOME/.venvs/boyi-mcp/bin/python" -m pip install -c agent/requirements.lock mcp jsonschema PyYAML
PYTHONPATH="$PWD/agent:$PWD" "$HOME/.venvs/boyi-mcp/bin/python" -m scripts.boyi_mcp_local
```

最后一行是标准输入输出服务的启动命令，交由 MCP 客户端运行。Windows 客户端以 `wsl.exe` 为命令，参数为 `-d Ubuntu --cd <仓库绝对路径> -- /usr/bin/env PYTHONPATH=<仓库>/agent:<仓库> <环境>/bin/python -m scripts.boyi_mcp_local`。所有占位符均填 WSL 的绝对路径。只要五项纯预检时可换成模块 `agent.boyi_mcp.server`。用 `codex mcp remove boyi-logistics` 可移除本机注册。

本地菜单只读固定的 `outputs/boyi_mcp/pages.json`。该脱敏副本和复查明细仅保存在本机，不随代码分发。资料结构、同名入口、空结果和复核边界见[三平台清点](tms_page_inventory.md)。核验后按[生成本机清单](#生成本机清单)刷新报告。

## 私网查询与门店执行

现有 Agent 的 `POST /mcp` 使用 MCP Python SDK 的无状态 Streamable HTTP，按请求重新验证人员。保留双槽准入与 Direct 读取生命周期。未配置返回 404，绝不将本接口加入内部 API 的免鉴权白名单。仅 HTTPS 私网入口可接入，不向公网主站和分享站点添加转发。

| 工具 | 可用范围 |
|---|---|
| `query_tracking` | 三平台按明确平台和单号查扫描轨迹，关闭额外解密。区分无记录、无扫描、查询失败 |
| `query_delivery_photos` | 融辉、韵达签收图及回单图的可见数量，各至多 12 条。部分读取失败会显式标记，不输出图片、链接或客户资料 |
| `query_receipts` | 融辉寄件或派件、韵达寄件，指定主单号、方向和起止日期，最多 7 天。原平台范围完整后按单号精确筛选，每页 20 条。先核对总数再合并分页 |
| `inspect_print_label` | 融辉、韵达已入库且未作废的唯一主单，按同步账号检查能否生成面单。不输出面单，不发起打印或登记次数 |

另可授权五项预检。私网接口不会读取本机清单或创建文件。查单沿用后台平台默认用途账号，照片和回单沿用融辉报价、韵达通用账号，面单用该票唯一同步来源。以上四项使用其业务指定账号。预付款和报表只可选择对应平台的固定授权账号。四个普通查询按平台、工具和人员限制，未提供网点行级隔离，只向获准使用相应平台完整查询范围的本人开放。

### 融辉门店工具

这四项与四个普通查询分别授权。部署前不对外提供。除客户端及机器人业务查询权限外，每次请求还按同一人员的后台模块权限检查。写工具必须同时授权相应的状态查询。Agent 不得声明人员、设备、网点、已交付事实或资金状态。

| 状态查询与操作 | 授权及限制 |
|---|---|
| `query_waybill_print_status` 和 `print_waybill_once` | 需运单录入查看或操作权限。限定 `BOYI_MCP_LABEL_SOURCE_ACCOUNT` 指定的一个同步账号，出纸还须 `BOYI_MCP_LABEL_PRINTER_REVISION` 与已保存且适用 75×90 mm 客户联的门店打印机版本一致。设备更换后重新核实 |
| `inspect_delivery_proof` 和 `process_delivery_proof` | 需司机派送查看或操作权限。仅融辉大祥 S 站已交正常票，自动签收须已开启。司机原件、条码、到齐件数、到付与代收均须核清。只使用本次状态查询返回的 `ready` 凭证引用 |

客户联首打要求已同步唯一有效主单、到付、代收和保价明确为零、原站明确打印过零次，队列接收后再核次数才登记。多个客户端共用同票防重。原站人工出纸不在本锁内，请勿并行操作。`queued` 表示队列接收且打印次数回读为 1，实际出纸仍须核实。未知或待定只查状态，不重发。

签收按单号及凭证版本精确领取，和原有司机任务互斥。司机签收联首打与手机共用[门店原生打印程序](../devices/driver/README.md#选择签收联打印机)和任务编号，客户联保留 C-Lodop。两条路径均不自动重发。MCP 的到货核验、签收联首打和签收区分放货、未放货及状态不明。首打与签收须明确放货且件数完全相符。异常签收交办公室核实，禁止自动首打、签收或归档。普通司机端沿用原有派送规则。原站提交前复核交付范围、放货状态、件数和原图，按需同时上传派方回单。只有原站回读和本地凭证记录都一致才返回 `verified`。任一状态不明、平台异常或涉及收款时交人工，不补跑。未提供独立回单审核、绕过司机凭证或代签能力。

### 私网批量工具

五个批量工具只在私网按清单单独开放。已有单票授权不会自动增加批量权限。每个批量工具同时需要下表列出的单票工具。清单缺依赖会在加载时拒绝。单票原有的账号、人员、门店、证据和资金限制全部保留。

| 工具 | 范围与上限 | 还须授权 |
|---|---|---|
| `batch_query_tracking` | 韵达、百世或融辉，同平台最多 10 票 | `query_tracking` |
| `batch_query_waybill_print_status` | 融辉 10 票 | `query_waybill_print_status` |
| `batch_inspect_delivery_proof` | 融辉 10 票 | `inspect_delivery_proof` |
| `batch_print_waybill_once` | 融辉客户联首打 5 票 | `print_waybill_once` 和 `query_waybill_print_status` |
| `batch_process_delivery_proof` | 融辉司机凭证处理 5 票 | `process_delivery_proof` 和 `inspect_delivery_proof` |

参数为一个 `platform` 和非空 `items` 列表。每项只传 `waybill_no`，处理司机凭证时还必须附该票原查验结果中处于 `ready` 状态的独立 `proof_ref`。先检查整批的格式、重复单号和重复引用，再按顺序逐票重查授权并执行。批量没有整体回滚。前一票已经执行时，不因后续失败撤销或重发。

返回的 `total` 和 `attempted` 分别是总票数和已经尝试的票数，`results` 按原顺序逐票列明情况。整批 `completed` 只表示处理结束，实际业务结果以单票状态为准。`partial` 表示存在阻止或读失败。`stopped` 时按 `stop_reason` 区分权限不可用、等待预算耗尽或结果不明，余票标记 `not_started`。单票查询上限 15 秒，写入预算 60 秒，整批预算 70 秒，剩余不足 15 秒不再启动写入。已经开始的底层操作要等待核验与释放资源，可能超过预算。超时、断线、凭证状态不明或打印待定时只按原单查询和核实，禁止重放整批。

员工微信、飞书与后台助手的[运输快捷查询](identity_and_unified_chat.md#运输快捷查询与耗时)单独按身份校验。聊天中的“打印”“签收”“上传回单”不能启动上述批量工具。

### 私网扩展工具

下列每项都需要独立授权。配置依赖缺失时拒绝加载该授权清单，人员权限或运行依赖不足时不展示相应工具。新增工具不改变既有客户端权限。受控写入只能使用上一步返回的本票引用，禁止按名称猜测按钮作用或自行构造引用。

| 工具 | 授权、输入及结果 |
|---|---|
| `read_quote_estimate` | 当前账号本人从后台发起的 `quote_prices_v2` 1.0.12、1.1.0 或 1.1.1 已完成记录。须有两通道对应插件权限。指定 `invocation_id`、单个平台、原地址、公斤数及原填体积。仅返回该平台原试算及观察时间。不会重新计价，不能当作本次开单价 |
| `inspect_delivery_scans` | 融辉大祥 S 站已派司机的单票。需司机派送查看权，比对已到件数、主单件数、放货及签收扫描，不登记扫描 |
| `inspect_driver_print_job`、`process_driver_print_job` | 对应司机派送查看、操作权限。仅执行司机已申请的单票待首打签收联，使用检查得到的 `print_ref`，绑定已保存的设备版本。写入还须授权检查。到付、代收、保价和原站打印次数均需明确为零。队列回执不证明出纸 |
| `verify_delivery_evidence` | 需要司机派送查看权。逐票核实司机原图摘要与条码、原站签收扫描、签收图和所需派方登记。平台存在图片不能证明与原件字节相同 |
| `review_receipt_evidence` | 还须授权 `query_receipts`、`query_delivery_photos`、`precheck_receipt`，并有后台业务查看权。给定平台、主单、回单号、方向、最多 7 天日期范围。融辉寄派、韵达寄件可用。`cross_checked` 仅说明记录与可见图片数量已对照。达到图片上限不能认定总量，审核结果只认明确原站状态 |
| `inspect_receipt_archive`、`archive_verified_receipt` | 融辉司机已完成的派方回单。司机派送和回单共享都须具备对应查看或操作权限，需已配置的 NAS。写入还需授权检查并提供 `archive_ref`。验证任务、条码、原图和平台凭证后仅在私有 `driver-verified/` 下新增，不覆盖，不发布共享链接。执行日志、任务事件及 NAS 字节回读均符合时才返回 `archived` |
| `process_delivery_with_archive` | 独立授权及签收、归档四个单票读写工具缺一不可。只接受融辉主单与 `inspect_delivery_proof` 的当前 `proof_ref`，仅限司机已交签收和回单两份原件的正常票。逐步刷新权限，复用单票签收、派方回单上传和归档校验。签收已核实但归档未核实返回 `partial`，分别查看 `delivery` 与 `archive`。切勿重发签收 |
| `query_service_problems`、`inspect_service_problem` | 融辉、韵达，须有机器人客服和后台对应权限。指定主单、7 天内的起止日期和 `published_to_me` 或 `my_published`。详情还须授权查询并带回同一请求的 `problem_ref`，只核实附件或回复数量。韵达缺少权威总数时，不把空响应判为无记录 |
| `query_service_cases` | 按最多 7 天的原站日期口径读未完结事项，支持精确单号过滤。融辉分类为 `complaints_against`、`complaints_filed`、`appeals`，韵达为 `arbitrations`。登记或处理时间可能分别命中，最新动态可晚于结束日 |
| `query_service_work_orders`、`query_service_exceptions` | 仅具备原消息权限的超级管理员。限定今天、昨天和前天，按原列表每页 20 条再筛选日期，检查 `has_more_source_pages`。工单分类为融辉 `work_response`、`work_processing`，韵达 `work_orders`、`work_order_replies`。异常分类均有 `problems`，融辉另有 `pickups`、`orders`，韵达另有 `transfers`。不回复、不确认已读 |

### 按日和按订单协作

[工作台指南](transport_automation.md)列出三家平台的差异、接单和首次响应条件、工作台启动方式、本人接管节点以及如何按原回执恢复。可在原有工具之外独立授权三平台试算、融辉与韵达关键词查站、人工开单后跟进、百世按开单日提取主单清单或按明确单号核对、受控发件扫描及当日待办。每项按[私网工具清单](mcp-client-tools.md)补齐依赖。

### 跨平台只读流程

在 `query_tracking` 基础上另行授权 `run_transport_checks`。每次最多 8 票、15 步，每票先核指定平台轨迹。`checks` 仅支持该平台已授权的照片、回单、面单生成、到货扫描或司机凭证检查。回单必须同时传方向和起止日期。以下仅展示结构，单号和日期应取自获准的任务。

```json
{"items":[
  {"platform":"best","waybill_no":"<百世主单>"},
  {"platform":"yunda","waybill_no":"<韵达主单>","checks":["query_delivery_photos"]},
  {"platform":"ronghui","waybill_no":"<融辉主单>","checks":["query_receipts"],
   "receipt":{"direction":"receive","date_from":"<YYYY-MM-DD>","date_to":"<YYYY-MM-DD>"}}
]}
```

所有项目先通过格式、平台范围、主子单和重复检查，才开始读取。逐步复核人员授权。单步查询预算 15 秒，整批预算 70 秒，底层资源释放可能需要更多时间。单票失败、无数据或结果不完整时停止该票，授权失效或预算耗尽时停止整批。逐项检查 `results[].steps`，不能根据 `completed` 推断货物已交付。流程不会打印、签收或自动切换平台。

### 仅转交本人草稿

独立的 `boyi-order-draft` 仅提供 `stage_order_draft` 和 `inspect_order_draft`。这两个工具须同时授予同一专用客户端，不能附加其他工具或插件。授权限定到指定设备、账号、人员和有效期，平台范围须包含三家。人员需要业务查询、后台运单录入操作和插件执行权限。停用客户端、人员停用或改绑后不再接收。客户端发现清单不符时不发送客户原文。

1. 在下方部署条件通过、本人确认收件账号后配置专用授权。固定 Tailscale 地址 `100.107.181.3:19443`，TLS 证书名为 `boyi.homes`，连接只发往该私网 IP，保留证书链、主机名和来源设备校验。私网代理同时限制来源节点、SNI、精确 Host 和 `/mcp`，使用现有证书路径。不能改到公网、配置通配监听或关闭验证。
2. Windows PowerShell 5.1 启动器 [start_boyi_mcp_draft.ps1](../agent/scripts/start_boyi_mcp_draft.ps1) 只使用本人 Windows 凭据保管库的专用条目 `Boyi.OrderDraft.v1`，用户名 `codex-draft`。仅向本次 Ubuntu 子进程注入工作站凭据。客户端在启动时取出并移除该进程环境变量。用 `-Repository` 和 `-Interpreter` 传 WSL 仓库绝对路径与项目 Python 3.10 路径。不得把授权值作为启动参数、写入仓库或发送至对话。
3. [草稿专用客户端](../agent/scripts/boyi_mcp_draft_client.py) 收到明确要求后，为每票使用独立小写 UUID v4 的 `transfer_id`，附一票非金额微信原文 `message`。收件人、完整手机和收件地址必需。不会保存整段聊天，缺项以字段名提示。交接回执只含状态、编号、本人查看入口与缺项说明。正确的登录身份是打开链接的必要条件。
4. `draft_verified` 表示创建后单独回读了首版草稿。`handed_over` 表示本人记录已有其他操作，原草稿不被覆盖，正式状态须本人查看。`no_data` 表示该交接编号无记录。失败、结果不明或无记录时只用原交接编号查询，勿换号重传。用户在[手机后台或已绑定的飞书私聊](unified_waybill_order.md#用手机粘贴客户微信消息)继续。客户端不读取其他订单、不使用后台会话、不报价、不操作浏览器、不执行正式开单。

### 部署配置

1. 按[生产发布手册](../agent/deploy/publish_to_ecs.md)验证依赖、备份和双槽。仅在 Tailscale 接口上配置专用 HTTPS 反向代理，限指定节点和精确路径。代理验证 Host，清除外来转发头并根据真实连接重设 Host、X-Forwarded-For 和 X-Forwarded-Proto。Uvicorn 仅信任回环代理。确认应用看到的都是 HTTPS、真实私网客户端地址和配置的 Host。代理不得记录请求正文、认证头或自动重试。禁止直接开放 Agent 监听端口。
2. 通过现有运行环境注入 `BOYI_MCP_HOST`（精确小写主机名，非默认端口时含端口）及 `BOYI_MCP_CLIENTS`（非空 JSON 数组）。两项均缺省时关闭。无效配置记录固定错误并关闭私网入口，其他通道不受影响，变更后按发布流程重新加载。可在「后台账号管理 → MCP 客户端」立即停用该客户端的新请求。控制页面不可用时从私网代理阻断。已受理的操作请查原执行记录。
3. 每项仅有下表字段。每个客户端单独分配至少 32 个随机字节的 URL 安全无填充字符串作为 Bearer 凭据，交给受控凭据管理工具，服务端只配置其 SHA-256 摘要。勿在文档、仓库、命令参数和日志中放真实值。配置不复用服务内部调用令牌。
4. 客户端选择 Streamable HTTP，地址为专用私网 HTTPS 主机的 `/mcp`。客户端从其私有环境读取 Bearer，不能发送浏览器 Origin。先验证未授权请求被拒、工具清单正确，再用获准单号对照原站。同一客户端修改后重新发现工具。

| 配置字段 | 约束 |
|---|---|
| client_id、peer | 独立小写客户端代号、该设备经过代理验证的 Tailscale IPv4 |
| account_id、person_id | 博益后台数字账号 ID 和对应人员 UUID，每次查询复核启用状态、绑定和机器人业务查询权限 |
| sha256、expires | 64 位小写十六进制摘要、含时区的 ISO 8601 到期时间 |
| platforms、tools | 非空明确清单，平台只用 ronghui、yunda、best。仅允许[私网工具清单](mcp-client-tools.md)中的工具，逐级补齐依赖，禁止通配符和本机原页工具 |
| projects | 选择插件类工具时必须提供匹配的 `plugin`、`instance`、`packages` 绑定。只接受授权清单所需项目，格式及约束见[工作台指南](transport_automation.md) |

## 验收与未开放范围

在根目录用 Python 3.10、项目锁依赖和 pytest 运行 `PYTHONPATH=agent:. python -m pytest -q tests/test_boyi_mcp_*.py tests/test_tms_page_inventory.py`。隔离测试覆盖真实 MCP 客户端握手、权限交集、越权拒绝、三平台查询的隔离响应、非金额草稿及本地文件保护。

三平台资金和正式开单始终交人工。已出单保存、韵达和百世自动出纸与签收提交、独立回单上传或审核提交仍未接通。页面检查、模拟平台和本地 SQL 测试不能替代获准实票、设备与凭证的验收。私网入口不存在部署即默认授权的工具。不得把内部接口或任意网页操作开放给远端 Agent。

### 本机验收记录

在仓库根目录运行 `PYTHONPATH=agent:. python -m scripts.boyi_mcp_read_acceptance <本机目录>/read-acceptance.json`。该[离线脚本](../agent/scripts/boyi_mcp_read_acceptance.py)只汇总已脱敏的证据，不读取平台会话，不执行授权或发布。输出保存在 `outputs/boyi_mcp/acceptance/` 的独立时间目录，包含可筛选的 `index.html` 和逐项 `checks.csv`。不覆盖旧记录。

输入的 `menus` 记录各账号原站完整菜单路径，`lists` 保存同账号的实时报表名，`reads` 记录首屏成功状态、时间与行列数，`exact` 和 `exports` 分别记录精确单号和整表核对结果。`finance` 单列账单汇总、明细首页及余额。`finance_full` 按账号和日期列出逐页核对结果、重复流水的修复前对照、空分类数及收支口径差异，不保存实际金额或流水号。固定期间看板另存原站显示的起止日期，多日复测分开列出每个日期的结果。记录只使用报表名、账号标识、日期、时间和计数，不输入实际业务行、凭据、URL 或单号。以带时区时间戳选最新结果，另一天的精确单号核对须注明日期。原站拒绝和故障由 `conditions` 单列。列表、详情和导出分别验收，不能仅凭菜单命中、一次无数据或生成了文件就开通。

### 私网代理模板

在独立私网 TLS 虚拟主机上部署，先将尖括号占位符替换为本机已核验的配置。前两项限制在 Nginx 的 http 上下文设置。仅适用[双槽路由](../agent/deploy/slots/route.py)保留 Host 且应用只信任本机回环转发的环境。不要覆盖现有站点或使用公网监听。请求体在边缘收齐后再发往后端，避免长时间占用身份查询和切槽资源。

```nginx
limit_req_zone $binary_remote_addr zone=boyi_mcp_rate:1m rate=5r/s;
limit_conn_zone $binary_remote_addr zone=boyi_mcp_conn:1m;
server {
    listen <Tailscale IPv4>:443 ssl;
    server_name <专用私网域名>;
    ssl_certificate <已配置的证书路径>;
    ssl_certificate_key <现有密钥路径>;
    access_log off;
    client_max_body_size 128k;
    client_body_buffer_size 128k;
    client_body_timeout 10s;
    location = /mcp {
        allow <已授权客户端的 Tailscale IPv4>;
        deny all;
        limit_req zone=boyi_mcp_rate burst=10 nodelay;
        limit_conn boyi_mcp_conn 8;
        proxy_http_version 1.1;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Forwarded "";
        proxy_set_header Connection "";
        proxy_request_buffering on;
        proxy_buffering off;
        proxy_next_upstream off;
        proxy_read_timeout 90s;
        proxy_pass http://127.0.0.1:9000;
    }
    location / { return 404; }
}
```
