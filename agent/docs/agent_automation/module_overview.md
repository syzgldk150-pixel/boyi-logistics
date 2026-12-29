---
module: Agent 自动化能力
type: 模块文档
tags: [Agent自动化, 飞书触发器, 直达指令, pending状态机, 登录恢复, TMS自动化]
related: [../project_overview.md, ../code_navigation_index.md, ../ai_service/module_overview.md]
status: active
updated: 2026-12-29
---

# Agent 自动化能力模块概述

## 当前执行边界

按[业务接口与独立插件调用规则](../../../docs/architecture_direct_invocation.md)，固定飞书关键词、Console 手动操作和定时任务直接启动对应插件，记录 Invocation，完成后回复真实结果。页面工具与插件代理的传输、授权和结果核验见 [MCP 执行入口](../../../docs/mcp-execution.md)。
单号查询等已注册 reader 直接返回数据；不创建 Command/Run，也不等待 Runner 领取。
报价使用 `quote_prices_v2` 独立 ZIP 的 Direct Invocation 入口；三家平台协议与金额已对照原页验证。核心发布、ZIP 安装与实际实例验收是独立步骤，见[三平台报价](../three_platform_quote.md)。
失败、取消和未知写均结束本次；登录成功只恢复账号可用性，用户新触发才会产生新调用。
不同插件可以并行，只有实际仍在运行的同实例/资源约束本次调用。

## 扫描和候选预览的规则归属

扫描批次由已安装 ZIP 生成，Host 原样绑定本次 `batch_count/batch_plan_sha256`，不按宿主默认值重新分批。自提和分批的选择上限来自已持久化预览的 `selection_limit`，飞书与 Console 消费同一值；当前包分别为 250、90。超过上限时保留候选并要求重新选择，缺少上限则拒绝确认，不能套用其他插件的默认值。

扫描 2.0.5 起，确认后仍保存完整的到货快照。融辉下一站查询成功且已取全时，若同名站点没有匹配或对应多个不同编号，只跳过这些子单的发件扫描，继续处理其他站点和批次。同名同编号的重复行仍算一个站点。飞书按实际核实件数、已签收或今日已扫件数、异常件数分别汇总，并逐条列出异常子单号、目的网点和原因，提醒核实是否错到。未排入本次计划的子单另列数量。系统不自动改派，也不永久排除任何站点。

接口异常、数据不完整、登录失效、上传失败或账本回读不一致仍会停止本次执行。写入未核实时，先核对后台自动化的本次执行记录和融辉发件扫描记录，避免重复提交。

问题件类型、责任方、说明和顺延判断由包内计划明确提交，Host 验证计划绑定并执行实际写入与独立回读。结果不可读取时保留原 Invocation 的真实状态，不能自动重跑历史任务或伪报成功。维护规则见[当前插件入口](../../service_v2_plugins/README.md)。

## 模块定位

飞书接入负责固定指令、登录和预览确认及结果回复。插件通过注入的 `AutomationProjectEntrypoints` 绑定当前 committed generation 并直接执行，**不经过 LLM**；单号查询调用已注册 direct reader。报价源码通过 V2 项目接入，交付状态见下方“报价”。自然对话进入 Agent 的既有接口和数据分析能力，不能自动变成后台执行队列。

> 飞书机器人的内部自动化能力归属本模块。[AI 客服](../ai_service/module_overview.md) 独立处理电话会话，复用飞书通知发送脱敏接管提醒。

## 核心子能力

### 1. 飞书文本直达指令

宿主先解析固定指令并核对当前启用实例及其命令声明，直接发起插件 Invocation。动态命令只在固定路由和在途交互均未命中时按精确文本分发。非插件只读指令调用已注册的 direct reader。

未命中直达指令时可以返回澄清或能力说明。`feishu/message_handler.py` 先处理插件请求和登录恢复，再回复 Agent 返回的内容。回复为空才使用 `没有匹配到可执行脚本，我不知道该执行哪个任务。`。没有真实调用证据不得声称任务已执行，也不能猜测结果。

执行标准：`扫描`、`统计`、`arrivelist` 等固定关键字先走直达路由，不交给 LLM；“帮我执行某某脚本/处理某某同步”这类非固定表达可交给 LLM 选择工具，但只有真实产生 tool call 才能执行。单号查询先做本地格式预检，错误格式直接本地回复，不启动工具脚本。直达工具和 LLM 选中的工具共用同一套登录过期处理：工具结果出现 `AUTH_REQUIRED` / `AUTH_PENDING_CODE` 后，进入发送验证码、提交验证码、登录成功只更新账号状态、由用户重新触发新调用的流程。

TMS 工具必须把登录态错误作为结构化结果返回：顶层包含 `error_code=AUTH_REQUIRED` 或 `error_code=AUTH_PENDING_CODE`，不得包装成“返回格式异常”。共享解析入口在 `tools/phase7_sync_common.py`。飞书消息处理会记录入站消息类别、pending 类型、路由结果、工具名和 auth 状态；验证码只记录长度，不记录内容。

每个生产命令以飞书事件头 `event_id` 生成 `feishu:{event_id}` 幂等键，Webhook 与 WebSocket 对同一真实 `event_id` 使用同一幂等身份；缺少稳定事件 ID 的写命令显式拒绝。

**已注册指令：**

| 触发文本（regex 容忍同义词组合） | 工具 | 模式 |
|---|---|---|
| `登录` / `登陆` / `发验证码` / `重新登录` / `登录态验证` 等 | 账号选择 pending | pending（动态列出 `/automation-accounts` 里的启用账号；回复序号、账号名或账号 ID 后登录） |
| `大祥登录` / `报价登录` / `价格发验证码` / `price验证码` 等 | `/admin/accounts/{account_id}/login`（默认大祥账号） | pending 或直接 authenticated（图片验证码先自动 OCR，失败 3 次后转人工输入并暂停自动重试） |
| `操作场登录` / `后台发验证码` / `后台保存账号登录` 等 | `/admin/accounts/{account_id}/login`（默认融辉操作场账号） | pending 或直接 authenticated（图片验证码先自动 OCR，失败 3 次后转人工输入并暂停自动重试） |
| `韵达登录` / `韵达发验证码` / `yunda验证码` 等 | `/admin/accounts/{account_id}/login`（默认韵达账号） | pending 或直接 authenticated（图片验证码先 OCR；转手机验证码时飞书接管短信码输入） |
| `切换到融辉自动化` / `切换到韵达自动化` / `当前自动化状态` | `automation_profile` | reply（切换或查看后台自动化 Profile；默认 `ronghui`） |
| `报价` / `价格` / `三平台报价` + `地址,重量,体积`，或完整的裸输入 | `quote_prices_v2` 项目 | 直接调用已安装且启用的 V2 实例。必须提供 address/weight；省略 volume 时由插件按 0.1 立方米计算并注明，显式无效值先澄清；体积可为数字或 `长*宽*高*件数+...` 厘米表达式 |
| `获取当日寄件数据` / `融辉寄件数据` / `TMS寄件数据` 等 | `sync_daily_send_orders` | 直接插件（已启动后异步等待结果；默认拉取当天融辉寄件数据，按唯一单号更新或新增飞书记录，保留未匹配的旧记录，并写入 `waybill_db.ronghui_waybills`） |
| `到货清单`（插件声明的唯一命令；`arrivelist`、`预到达清单` 等别名会被宿主识别，但插件不受理，回复未配置飞书入口） | `sync_arrive_list` | 直接插件（已启动后异步等待结果；拉取 TMS 派件预报基础清单并写入 MySQL + 飞书表格） |
| `韵达派件预测` / `网点派件量预测主单表` / `应派预测` 等 | `sync_yunda_dispatch_forecast` | 直接插件（已启动后异步等待结果；默认拉取次日应派数据，按应派时间覆盖飞书多维表格） |
| `韵达寄件运单` / `韵达寄件运单管理` / `yunda send waybills` 等 | `sync_yunda_send_waybills` | 直接插件（已启动后异步等待结果；默认拉取当天寄件运单，补充快件跟踪详情和小眼睛解密字段后按运单号更新飞书多维表格，并写入 `waybill_db.yunda_waybills`） |
| `扫描` / `获取并扫描数据` / `同步扫描` 等 | `sync_scan_codes` | reply（先生成预览，原发起人回复“确认”后执行；每批最多 200 单录入并上传，逐批回读核验） |
| `统计` / `到货统计` / `统计到货数据` / `刷新统计` 等 | `sync_arrival_stats` | 直接插件（已启动后异步等待结果） |
| `分批`（仅精确文本） | `split_pending_problem_upload` | reply（dry-run 完整编号列表 → 未超过本次上限时“确认”执行全部；超量保留候选，输入序号后回显并二次确认部分执行） |
| `自提到货问题件` / `自提部到货问题件` / `自提部到货问题件上传` / `大祥S站自提问题件上传` / `开单为自提件问题件` 等 | `self_pickup_problem_upload` | reply（先 dry_run 预览，再确认执行；默认不上传截图） |

R7 旧到达/发车打卡工具已于 2026-10 删除，日志表仅为追溯保留。这两个旧项目及其定时行已由迁移 064 删除；R7 车线每日打卡由 `r7_vehicle_checkin_v2` 承担。

`self_pickup_problem_upload` 的当前执行链路是：飞书文本 `自提到货问题件` / `自提部到货问题件上传` / `大祥S站自提问题件上传` → 经已提交的项目路由执行 `dry_run` → 已验证并持久化的 `selection_preview` → 飞书保存 `preview_invocation_id` 并默认选择全部候选 → 确认时服务端从同一候选 Invocation 恢复指纹和正式参数 → `automation.self_pickup_problem_upload.run`。旧直达工具 `tools/self_pickup_problem_upload_tool.py` 已于 2026-10 删除，`/tms/self_pickup_problem_upload` 也不参与飞书预览或正式写入。自提任务读取大祥到货数据表中已审阅的 `UeBd3I` 工作表，与分批/未到任务的来源定位相互独立；启动同步会把自提资源的精确文档、工作表和范围定位恢复到该工作表，避免历史发布继续引用分批来源。自提插件读取项目绑定的来源表，按两条来源规则筛单：`目的站点=邵阳自提部` 进入自提部来源；`目的站点=邵阳大祥S站` 且 `派送方式=自提` 进入大祥S站来源；两类来源都必须满足 `累计到货件数 = 件数/货物件数`，未到齐或缺少件数列时不进入上传候选。候选运单号统一只裁剪前后空白；裁剪后仍含空白时显式报告来源行，预览与正式执行都不会删除内部空白或猜测单号。候选指纹按规范内容排序计算，来源行顺序变化不会造成假过期；内容变化则返回 `SELECTION_PREVIEW_EXPIRED` 且在任何 TMS 写入前终止。真实执行时每个来源分别通过受管 Broker 定位 TMS `问题件录入`，问题件类型固定为 `开单为自提件`，问题件科目为 `特殊时效`；保存前核对登记问题件列表，同网点、运单、问题类型、责任方和说明摘要唯一匹配才跳过。自提部与大祥S站来源分别使用项目设置显式绑定的 `self_pickup_primary` 与 `self_pickup_daxiang_s` 角色账号；后台改绑后下一次运行使用新账号，脚本不内置默认站点、账号或 session profile。

自提正式执行在预检、提交前和独立回读时都用运单号、登录站点和 `REGISTER_DATE` 查融辉。按北京时间从当天回查到该票的开单日，每段最多 30 天，包含两端且互不重叠。开单信息缺失或运单匹配不唯一时停止，不把错误当作未登记。本地写入记录仍用于防重。预检见过的记录若消失或编号变化，禁止补写。已有记录不重复保存、不更新顺延，复核原编号后继续下一票。遇到多条匹配、回读失败或未决写入，不猜测成功、不自动重试。

正式结果的 `data.item_results` 由宿主按本次确认顺序生成。飞书按票显示新上传、已登记跳过、待核实、失败或未执行。已上传和跳过均须通过同账号、同登记编号的独立回读。未完成时保留此前逐票核验结论。旧任务缺少逐票记录时沿用任务提示，不推算单票结果。

**新增指令的步骤：**

1. 插件在 `manifest.json` 的 `contributes.feishu` 声明命令。固定命令由 `agent/automation_plugins/fixed_entrypoints.py` 绑定唯一插件，`feishu/fixed_entrypoint_router.py` 按当前有效声明解析实例。其他动态命令由 `ServiceV2FeishuDispatcher` 在固定流程未命中后按精确文本分发。账号只取已选实例当前绑定。
2. 新增宿主保留的固定短语时同步 `agent/direct_tool_router.py` 的 `FEISHU_COMMAND_REGISTRATIONS` 和固定入口归属。动态命令不得与固定命令或其他项目冲突。
3. 自定义回复放在 `feishu/message_handler.py` 的项目结果 formatter；不得把账号、站点或预览指纹放入消息参数。
4. 新工具仍须在 `tools/registry.yaml` 完成治理注册；插件能力按 `service_v2_plugins/README.md` 新建 V2 包，需要新 Connector 原语时还须登记在 `automation_plugins/reviewed_primitives.py`。

### 2. 先预览-后确认

副作用大的批量操作先预览候选清单，回"确认"才真正执行。自提与分批统一走 dry-run 和持久化候选 Invocation，有效期 15 分钟；legacy `confirm_action` 只保留给尚未插件化的兼容流程。

**触发机制：**
- 自提/分批经已提交的项目路由（committed project route）执行 `dry_run`，完成后读取已验证、已持久化的 `selection_preview`
- 飞书只保存 `preview_invocation_id`、候选/所选运单和到期时间；候选为零时只回复零行，不开放写确认
- 下一次用户输入命中 `is_confirm_text` 时只提交运行号与选择结果，服务端从同一候选 Invocation 恢复指纹和正式参数；命中 `is_cancel_text` 时清除 pending
- 其他 legacy `confirm_action` 仍按其独立契约执行，不得复用自提/分批的账号或候选数据；dry-run 成功且回复提示“确认/取消”时，即使候选为 0 也注册 pending，保证回复“取消”能清除状态

**关键文件：**
- `agent/pending_actions.py` — 登录等兼容 pending 保留有 TTL 的存储；扫描、自提和分批预览确认使用进程内 `persist=False` 状态，重启后必须重新生成，不恢复执行。
- `agent/direct_tool_router.py` — `is_confirm_text` / `is_cancel_text` / `parse_verify_code`

### 3. 登录态恢复与调用终结

任意工具结果含 `AUTH_REQUIRED` / `当前未登录` / `登录态已过期` / `登录态已失效` 关键字时，机器人替换为友好提示并发起重新登录流程；原调用已经结束，登录成功后只更新账号状态，不自动续跑。

后台登录态监控只处理 `/automation-accounts` 中已启用且打开监控开关的账号。百世快运只校验扫码保存的会话，失效后须人工重新扫码，后台不刷新二维码。以下自动登录流程适用于密码类账号，须在页面保存完整账号密码并开启“自动登录”，开关默认关闭。

Agent `_monitor_tms_session_alerts` 是唯一周期主动检查器，统一执行“校验 → 必要时自动登录 → 返回最终状态”，再把最终结果写入 `agent/tms_runtime/routes.py` 维护的账号列表共享快照；Console 批量轮询只用 `prefer_cached=1` 被动读取该快照，不再发起第二次校验。页面未保存凭据、关闭开关、停用账号或进入失败熔断时，该账号会在校验前被跳过，不访问登录页，也不发送飞书断线提醒；部署环境变量凭据不参与账号管理的凭据判断或登录。同账号已有检查或手动登录在执行时，本轮监控收到 `BLOCKED_LOGIN` 后立即跳过，不排队、不覆盖共享快照、不增加失败计数、不发送告警。共享 session 账号为 `expired` / `logged_out` / `error` 时才尝试自动恢复；如果自动登录成功，不发送提醒。连续自动登录失败达到 3 次后持久暂停，防止账号锁定；当次可发送一次需要人工处理的提醒，后续轮询不再重试或重复推送。手动登录、验证码提交和显式单账号状态操作会更新同一共享快照；手动登录成功或用户重新开启开关会清零失败计数。通知目标优先读取 `FEISHU_TMS_ALERT_CHAT_ID` 等环境变量；如果未配置，则使用机器人最近收到消息的 chat_id。

账号管理对融辉、韵达、R7、R13 和大祥报价统一提供“保存凭据、立即登录、退出登录、自动登录、停用/恢复、状态校验”六类操作；页面不再显示 R7/R13“不支持”。协议差异只存在于后端 provider：融辉/韵达使用共享 SessionBroker，R7/R13 持久化各自 SSO Token/Cookie；每个真实账号始终按 `account_id` 隔离会话。三平台报价源码从项目 `ronghui_quote`、`yunda_quote`、`best_quote` 角色取得精确账号并复用其后台登录态，不以 `price_default` 或 `price` 身份回落；公共账号用途保持原约定。凭据状态接口不返回已保存密码，只报告 `has_saved_credentials`、`credential_source` 等非敏感字段，Console 密码输入只写不读。账号备注使用账号 `name`，经 `/admin/accounts/{account_id}/name` 单独保存，不改凭据、登录态、启停或自动登录设置。

运行异常恢复由 `tms_runtime/errors.py` 统一分类，依据异常类型、错误码及显式原因链，不输出浏览器异常中的输入值或会话 URL。`LOGIN_TIMEOUT`、`LOGIN_PAGE_UNAVAILABLE`、`LOGIN_WORKER_UNAVAILABLE`、网络连接/请求超时和上游 HTTP 429/5xx 不计入账号失败次数，也不清除先前真实认证失败的计数；缺少依赖的 `AUTH_UNAVAILABLE` 同样不应锁定账号，页面明确提示检查运行环境。失败登录进程及其残留子进程、临时目录和锁在本轮退出时清理，运行异常及无效 worker 回包不提交部分登录状态。每轮最多一次登录调用，仍受默认 120 秒总期限约束；下一轮监控才重试，监控默认在整轮结束后等待 60 秒，不添加请求内无限重试或立即重试循环。持续原站故障、缺失依赖及页面协议变化仍需修复相应原因，不能把再次尝试报告为已登录。

校验已保存登录态时平台返回 HTTP 5xx/429（如 R13 `aurora/auth` 的 `500 Server Error`）只说明平台接口异常，不代表登录态失效：监控按账号累计连续轮次，未满 5 轮只记日志，第 5 轮发送一次“登录态校验连续 N 次失败、登录态可能仍有效”的提醒，同一次故障不再重复；任一轮结果不再是服务端错误即清零。R7/R13 的“最近校验时间”取自登录态文件 `sso_session.json` 的本次在线校验时间，凭据文件中保存密码时的旧时间不得覆盖它。

等待恢复的状态投影为“登录环境异常，等待重试”，并携带 `auto_login_retryable=true` 和非敏感 `last_error_code`，后台共享快照使用本次结果；不会把运行异常作为账号密码失败推送飞书。日志只记录账号标识与错误码。明确认证失败、人工验证码状态以及 `BLOCKED_LOGIN` 并发跳过规则保持原语义；自动或手动登录成功清零失败，R7/R13 与融辉/韵达一致。已有历史暂停缺少可靠失败原因，不自动批量解除；用户手动登录成功或重新开启自动登录后恢复。回归入口为 `tests/test_login_runtime_recovery.py`、`tests/test_session_process_isolation.py`、`tests/test_automation_account_manager.py` 和 `tests/test_feishu_handlers.py`。

**完整流程：**

```
[原任务执行] → 失败，结果含 AUTH_REQUIRED
  ↓
[Bot] "登录过期需要重新登录。是否现在发送短信验证码？回复'是'/'否'"
[注册 pending: confirm_login_for_resume {resume_tool, resume_params}]
  ↓
[用户] "是"
[Bot] 调 POST /admin/accounts/{account_id}/login
[Bot] 若 OCR 直接成功则只回复登录成功；否则提示按当前账号挑战完成验证码
[注册 pending: waiting_code_for_resume {resume_tool, resume_params}]
  ↓
[用户] "654321"
[Bot] 调 POST /admin/accounts/{account_id}/submit-code {"code":"654321"}
[Bot] "登录成功。先前调用已经结束，如需执行请重新触发。"
[用户明确重新触发] → 新 Invocation / reader 调用 → 回复新结果
```

**关键文件：**
- `feishu/message_handler.py` — `_is_auth_required` / `_request_relogin` / `_execute_and_reply`
- `feishu/notify.py` — 主动通知目标记录与 TMS 登录态断开提醒发送
- `agent/tms_runtime/session_broker.py` — 登录态、send_code / submit_code 的真正实现
- `agent/tms_runtime/routes.py` — `/admin/accounts/{account_id}/*` 现行端点；`/admin/tms/*-session` 仅兼容

### 4. 主动登录/发验证码

用户不需要先触发失败任务，也可以直接让机器人发送登录验证码：

主动登录/发码命令优先级高于所有 pending。即使当前群聊里还残留 `confirm_login_for_resume` 或 `waiting_code_for_resume`，用户发送 `登录` / `登陆` / `发验证码` / `重新登录` 时也会先清除旧 pending，进入账号选择或独立发码流程，不会把这类文本当成“确认继续执行上一次任务”。

```
[用户] "登录" / "登陆" / "发验证码" / "重新登录"
[Bot] 动态列出账号管理里的可登录账号
[用户] 回复序号、账号名或账号 ID
[Bot] 调 POST /admin/accounts/{account_id}/login
[Bot] 若 OCR 直接成功则回复登录成功；若需要短信码或人工图片码，提示直接回复验证码
[用户] "654321"
[Bot] 调 POST /admin/accounts/{account_id}/submit-code {"code":"654321"}
[Bot] "登录成功"
```

如果文本中包含 `大祥`、`报价`、`价格` 或 `price`，例如 `大祥登录`、`价格发验证码`，则按账号管理中的精确用途选择大祥账号。`操作场` / `后台` 选择融辉操作场账号，`韵达` / `yunda` 选择韵达账号；多候选或账号管理不可用时显式失败，不得自动回退旧 `/admin/tms/*-session` 路径。

如果短信验证码已经由后台按钮或接口发出，但飞书内存 pending 丢失，用户直接回复 4-8 位验证码时，机器人会先检查账号管理里是否只有一个账号处于 `pending_code`。只有一个时直接提交；多个账号同时待验证时，先要求用户选择账号，避免把验证码提交到错误账号。


百世快运在业务账号页选择“百世快运”新增账号，点击“微信扫码登录”，使用已绑定百世账号的微信扫码并确认。页面自动检查扫码结果；绑定多个启用账号时必须明确选择。无需保存动态密码或跳转官网操作滑块。此流程只恢复账号，不触发业务任务。

- 协议依据：百世 V5 官方原页的 `wxLogin/getQrCode`、`wxLogin/getQrStatus`、`user/cacheLogin`，实际路径前缀为 `/ltlv5-war/web/`。扫码凭证约 180 秒有效，图片通过受保护的账号接口以内嵌图片返回，不对外公开票据。
- `session_best_adapter.py` 复用账号隔离的 staged 登录流程；只保存百世 Cookie、USER_INFO 和非敏感状态。登录返回身份必须匹配所选账号，站点须唯一，且 `menu/getUserMenuVos` 在线校验通过，才提交 authenticated。缺字段、停用账号、多站点或验证失败均不保存新会话。
- 待扫码仅在当前可见账号页每 3 秒检查；多账号选择、错误、离开页面或二维码过期时停止自动检查。普通账号状态列表仍只读取共享快照。百世的监控开关只校验已保存会话，过期需人工重新扫码，不请求密码、不后台刷新二维码。
- 验证入口：`agent/tests/test_best_session.py`（从仓库根定位）、账号管理测试及 Console 账号页测试。`best_home` 是百世只读菜单验证能力，不作为其他平台的能力使用。

登录协议要点：

- 融辉与大祥报价登录按图片验证码处理，不要求手机号：直接点击真实登录页 `newLogin()`，沿用原页密码加密、AJAX 成功判定和 `userInfo` Cookie 写入回调。共享会话保留 Cookie 的 `HttpOnly`、`Secure`、`SameSite` 与过期属性，并把历史上误标为 `HttpOnly` 的融辉 `userInfo` 恢复为 JavaScript 可读；缺少或无法唯一解析 `loginUserName/loginUserAccount/loginSiteName/loginSiteCode` 时，即使主页、菜单可访问也不得显示 authenticated。
- R7/R13 登录态校验以保存的令牌调用 `/gateway/public/aurora/auth`，`code=-2` 判为过期；首页可打开不代表令牌有效。出错的 5xx/429 按服务不可用处理，不计认证失败。详见 [R7 车线每日打卡](../r7_vehicle_checkin.md)。
- 每次登录先用本地 OCR 识别图片验证码，最多 3 次（`session_support.MAX_AUTO_CAPTCHA_ATTEMPTS`）；仍失败时返回 `pending_code + challenge_type=image`，Console 透传 `captcha_image/captcha_image_mime/captcha_captured_at` 供人工输入，飞书支持回复 4-8 位字母数字验证码。账号级连续自动登录失败 3 次后持久暂停（`AUTO_LOGIN_FAILURE_LIMIT`）。
- 融辉登录页为短信形态、或韵达密码登录被 SSO 重定向到 `/public/sms/sms_valid` 时，记为 `challenge_type=sms`，Console 与飞书改为输入短信验证码。韵达登录后在同一上下文初始化寄件、报表和问题件子系统，见仓库根 `docs/identity_and_unified_chat.md`。

Feishu WebSocket 启动前申请 MySQL 租约 `logistics_agent_feishu_ws_consumer`。其他实例已持有租约时跳过启动。获取租约异常时，双槽模式（已设置 `BOYI_RELEASE_SLOT`）拒绝启动消费者，仅单服务模式可退回本机文件锁 `agent/tms_runtime/state/feishu_ws.lock`。

## 报价

- **实现与核验**：`service_v2_plugins/quote_prices_v2/` 是三平台报价的唯一业务实现；飞书与 Console 调用同一 V2 项目。2026-10-11/12 已与融辉、韵达、百世原页逐项核对当前普通货物报价。使用条件、金额口径、局限与安装步骤见[三平台报价](../three_platform_quote.md)；实际可用状态以实例记录为准。
- 旧报价工具与脚本已删除；系统工具目录和 TMS target 不提供报价入口，禁止以其他结果掩盖插件失败。
- 查询必须提供 `address` 和 `weight`（kg）。`volume`（m³）选填，省略时只由插件按 0.1 立方米计价并在结果注明。重量和显式提供的体积须为有限正数，不能用默认值替换无效输入。飞书支持裸 `地址,重量`、`地址,重量,体积` 及报价前缀，体积可用厘米尺寸表达式。Console 保留输入精度。
- 项目按 `ronghui_quote`、`yunda_quote`、`best_quote` 三个角色绑定精确账号，复用各自已保存登录态。不固定 `price_default`，不任选候选或回落到其他账号。每次重新读取平台地址解析、产品与费用，缺字段或匹配不唯一明确失败，不填入猜测金额或旧值。
- 源码的飞书入口提交 typed project invocation，完成后分别显示融辉、韵达、百世结果；Console 手工录单报价只选择唯一且生效的项目与 Console contribution，以同一请求 UUID 读取本次 Invocation。返回的自提与派送报价分开处理，Console 只比较用户选定送货方式，保留勇胜待维护项。
- 平台失败显示本次明确原因或“无数据”，不使用默认金额、上次成功值或其他平台结果。整个 Invocation 失败时 Console 只展示其平台错误，不展示其夹带的报价金额；登录成功仅恢复账号可用性，用户重新触发后才开始新查询。

## 关键文件触点

| 关注点 | 文件 |
|---|---|
| 文本路由 | `agent/direct_tool_router.py` |
| 插件项目飞书入口与精确路由 | `agent/orchestration/automation_project_entrypoints.py` + `feishu/message_handler.py` |
| 三平台报价独立包 | `service_v2_plugins/quote_prices_v2/` + `../console/services/documents.py` |
| 自动化 Profile 状态 | `agent/automation_profile.py` |
| pending 存储 | `agent/pending_actions.py` |
| 消息状态机（三态 pending） | `feishu/message_handler.py` 的 `_process_and_reply` |
| 工具调用统一入口 | `feishu/message_handler.py` 的 `_execute_and_reply` |
| Admin 端点（发码/校码） | `agent/tms_runtime/routes.py` + `session_broker.py` |
| 分批及有发未到问题件编排 | `service_v2_plugins/split_pending_problem_upload_v2/payload/action.py` + `agent/orchestration/selection_preview_binding.py` + `agent/orchestration/automation_project_entrypoints.py` + `agent/orchestration/automation_project_policy_service.py` + `feishu/message_handler.py`；旧 tool/runtime 仅兼容隔离 |
| 自提到货问题件编排 | `service_v2_plugins/self_pickup_problem_upload_v2/payload/action.py` + `agent/orchestration/selection_preview_binding.py` + `agent/orchestration/automation_project_entrypoints.py` + `agent/orchestration/automation_project_policy_service.py` + `feishu/message_handler.py`；旧 tool/runtime 仅兼容隔离 |
| 扫描同步算法 | `service_v2_plugins/sync_scan_codes_v2/payload/action.py` + `plugin_core_adapters/` |
| 到货清单同步算法 | `service_v2_plugins/sync_arrive_list_v2/payload/action.py` + `plugin_core_adapters/arrival_report.py` |
| 到货统计算法 | `service_v2_plugins/sync_arrival_stats_v2/payload/action.py` + 包内共享 `split_pending_problem_upload_v2/payload/split_rules.py`；`plugin_core_adapters/` 只保存和核验显式结果 |
| 工具对外注册 | `tools/registry.yaml` |

`sync_arrive_list` 的当前执行链路是：飞书文本 `到货清单` → `agent/direct_tool_router.py` 精确解析 committed 项目 → `AutomationProjectEntrypoints` → Direct Invocation → V2 插件 `service_v2_plugins/sync_arrive_list_v2/payload/action.py` → 闭合 Broker / `plugin_core_adapters/` → TMS、MySQL 与飞书。`tools/arrive_list_sync_tool.py` 保留公共表头等兼容辅助函数，不是插件的 whole-tool 回退入口。当前 V2 执行允许后续成功任务覆盖同一目标到货表：重新执行到货清单会以本次有效结果替换旧清单或旧统计内容，权威查询的合法空结果也会清除旧行；来源查询失败不能当作空结果覆盖。到货统计可以在之后重新执行，生成新的统计结果。`arrival.report.publication.read` 的历史发布识别不作为当前 V2 表格的防覆盖保证；精确资源读取在 `plugin_core_adapters/arrival_report.py`。派件预报返回的 18 列字段会直接规范化为 `waybill_data` 基础清单；`H...` / `HR...` 回单号只允许作为回单字段保留，不能作为主单号进入表格首列。后台卡片的 `target_date` 留空时使用执行当天，选择日期时拉取指定单日。`sync_arrival_stats` 每次也会重新拉取目标日 `/fetch_dispatch` 与目标日 `/get_scan`，以“目标日 arrive-list 主单 ∪ 目标日实际到件扫描主单”生成当天统计范围：arrive-list 有但未扫描且历史未到齐（包括历史到货为 0）的单号继续以到货 0 展示；每票目标日前最近一份有效成功快照已经到齐、且目标日未再次扫描的 arrive-list 重复主单会被过滤；目标日实际重扫主单始终保留；扫描存在但 arrive-list 缺失的主单通过 `/query_waybill_detail` 补齐详情。仅存在于累计扫描索引的旧主单不得进入当天表。累计扫描索引仍用于计算当天范围内每票的累计到货件数，支持跨日分批到货，但输出以开单件数封顶，并通过 `historical_filter_result` 与 `count_result.quantity_adjustments` 返回过滤、保留和超量封顶计数。

`sync_scan_codes` 的执行链路是：后台“获取并扫描数据”、飞书扫描指令或 Webhook → 本次预览与明确确认 → Direct Invocation → `service_v2_plugins/sync_scan_codes_v2/payload/action.py` → 受审 Broker 读取、索引投影、分批扫描和独立核验。后台卡片的 `target_date` 留空时扫描执行当天（上海业务日），选择日期时扫描指定单日，Host 按融辉扫描记录查询使用的日期格式发起查询。调度器选定账号后，`scan_next` 沿用该账号的 `session_profile`，不打开浏览器，直接调用真实发件扫描页的接口：扫描员和网点严格采用原页 `$Z.user.getUserInfo()` 读取的 `userInfo` Cookie，禁止页头/默认值回退；单号规则与签收状态使用页面同一查询，已签收单及本网点今日已发件扫描到同一下一站的单跳过（中断后重扫不重复记录）；下一站使用页面同一查询，同名只接受唯一网点编号；每个下一站一次 `saveTables` 上传。首页登录提醒弹窗不再影响扫描。每批默认最多 200 单（`batch_size` 上限 200），不同主单的子单可同批录入。每批上传后按单号（`BILL_CODE`，每次 100 单、单页取全）查询融辉发件扫描账本权威回读核验，按日期翻页查询会因分页不稳定重复或遗漏记录，不得使用；任一批次提交或核验失败即终止本次调用，已提交但无法证实的批次记为未知写，不重放。显式 `child_item_limit/max_batches` 导致的未排入子单通过 `omitted_items/truncated` 返回，避免把限定执行误报为全量完成。

`sync_arrival_stats_v2` 在包内把本次统计结果交给共享 `split_rules.py`，校验表头、件数、重复运单和到货范围并生成未齐候选与表格行；当前分类规则为 `已到 < 应到`。Host 接收已分类 `records` 和已渲染 `rows`，覆盖 `split_pending_problem_items` 快照与“分批及有发未到表”，不调用旧 `tools/split_pending_snapshot.py` 重新分类。合法空结果或全部到齐时仍提交表头并清除旧行；来源读取失败、字段异常或重复单号不能解释为空结果，明确失败并保留原有事实。旧的 `phase7.pending_arrivals_sheet` 仅为可选输出：迁移生成的插件实例默认保存 `pending_sheet_disabled=true` 且不绑定 `arrival_stats_pending_sheet`，因此不会调用该资源；只有先配置并显式绑定精确资源，再把开关改为 false 才会启用。该自动阶段只刷新数据，不调用融辉问题件上报。

`sync_daily_send_orders` 由定时任务或飞书寄件指令发起 Direct Invocation。`service_v2_plugins/sync_daily_send_orders_v2/payload/action.py` 通过 Broker 调用 `/send_order` 和融辉 `FIND_BILL_SEND`。默认读取当天，可指定 `target_date` 或用 `start_date` 和 `end_date` 逐日查询。回单类编号不作为寄件单写入，数量记录在 `skipped_receipt_like`。

- 飞书多维表按唯一运单号匹配，已有记录用原记录 ID 更新托管字段，新单新增。来源未返回的同日旧单保留并报告。相关记录出现重号或当日业务行缺少单号时明确失败，不能选第一条或自动删除。写后逐页回读核验，原记录 ID 必须仍在。
- `sync_sql` 开启时按来源写入 `waybill_db.ronghui_waybills`，当前扫描状态写入 `scan_status`。只有来源组织、权限范围、分页与账号绑定均得到核验的完整同步才能发布整日覆盖。局部查询只更新命中记录，不能清除其他运单。
- 两个寄件插件的 `sql_only=true` 都会跳过飞书表读写。数据库同步和 NAS 导出分别由 `sync_sql` 与 `sync_nas` 控制，不能把 `sql_only` 当作关闭 NAS 写入的开关。详见[寄件字段与金额](../../../docs/direct_waybill_query.md#寄件字段与金额2026-10-14)。

`sync_delivery_status` 的执行链路是：后台定时任务 `查询并更新签收状态` → Direct Invocation → `service_v2_plugins/sync_delivery_status_v2/payload/action.py` → Broker → 飞书多维表格资源 `phase7.delivery_status_bitable` → `/delivery_status` → 写回同一多维表格。无入参时使用所绑定融辉寄件数据表的 `未签收明细` 视图，只处理 `签收状态=未签收` 且 `运单编号` 非空的记录；查询结果为 `签收` 或 `已签收` 时才写回 `已签收`。旧版 webhook 传入 `BILL_CODE/bill_codes` + `RECORD_ID/record_ids` 的模式继续保留。

`sync_yunda_dispatch_forecast` 的执行链路是：飞书文本 `韵达派件预测/网点派件量预测主单表` 或实例定时任务（时刻以已安装实例的定时设置为准）→ Direct Invocation → `service_v2_plugins/sync_yunda_dispatch_forecast_v2/payload/action.py` → Broker → `/yunda_dispatch_forecast` → 韵达报表接口 `mrt_s_brch_frgt_amt_tot/searchData` → 飞书多维表格。默认 `应派时间=明天`，只写主单号、开单件数、扫描件数、重量/kg、体积/m3、包装类型、清场时间、规划时效、开单目的地址、预计到达时间、应派时间 11 列，并按日追加到派件总表；只有显式传 `append_only=false` 时才会替换同一应派时间的旧记录。写飞书时会优先复用多维表首个主字段承接“主单号”索引列；如果表里还保留旧版单独“主单号”字段，则同步期间会兼容镜像，避免首列再次出现空白。韵达登录态的绿色状态必须同时通过主站 SSO 和报表子系统 `searchData` 只读校验；共享报表端点和查询参数定义在 `agent/tms_runtime/yunda_report.py`，避免后台显示已登录但派件预测接口不可用。

`sync_yunda_send_waybills` 的执行链路是：飞书文本 `韵达寄件运单/韵达寄件运单管理` 或后台定时任务 → Direct Invocation → `service_v2_plugins/sync_yunda_send_waybills_v2/payload/action.py` → Broker → `/yunda_send_waybills` → 韵达 `business/waybill/sendwaybill/list.html` + `business/specialLine/specialLineManage/getList.html` → `system/mail/list.html`、`system/mail/getOriginalData.html`、必要时 `business/waybill/sendwaybill/renderer.html` → 飞书多维表格。默认 `寄件日期=当天`，可传 `target_date` 拉单日，也可传 `start_date` + `end_date` 拉闭区间日期范围；范围模式按天循环调用韵达接口，避免跨天分页和去重边界不清。目标资源为 `phase7.yunda_send_waybills_bitable`，实际表标识从绑定资源读取；历史记录按天累积，同一运单号重复同步时更新原记录。字段来源中，收寄件人、电话、地址优先使用小眼睛解密接口；`体积重` 来自快件跟踪详情 `Extend_Field1`，`到付款` 来自详情 `COD`；寄件填仓管理使用 `SendType=1` 查询并与普通寄件运单按运单号去重合并，填仓单的运费桶优先取 `Special_Freight`，再回退 `Freight`。飞书字段 `录单运费` 对应每单录单成本：普通寄件单优先取编辑详情页“成本信息-总计” `renderer.html -> price.Total`，寄件填仓单取列表返回的 `Total_Cost_Money`。列表导出 Excel 中的“总金额”与该值一致；列表接口里的 `Total_Money` 是“实收总金额”，不用于 `录单运费`。飞书写入成功后，同步将本次有效记录按 `waybill_no` upsert 到平台表 `waybill_db.yunda_waybills`，来源标记为 `yunda`，明确返回的当前扫描状态写入 `scan_status`；完整覆盖必须具备真实来源范围与分页证明，普通页面补查只局部 upsert，不能按局部结果删除旧单或宣称整日完整；`sql_only=true` 时不创建字段、不读写飞书多维表或普通电子表格。NAS 导出仍取决于 `sync_nas`。
同步写入会额外维护 `日期` 字段，单日模式取本次 `target_date`，范围模式取每天循环日期；飞书表中该列为日期字段时写入毫秒时间戳，确保按日期筛选/分组可用。

从飞书寄件表全量回填 `/waybills` 的旧工具 `init_waybills_sql_from_feishu` 已于 2026-10 删除；运单表由寄件同步插件和寄件补查持续维护。运行库的 `waybills` 为只读联合视图，写入按来源路由到平台表。

## pending 状态类型

| type | 用途 | 数据 |
|---|---|---|
| `confirm_action` | 尚未插件化的通用 legacy 先预览后确认 | `{tool_name, params, description}` |
| `self_pickup_selection_confirmation` | 自提预览候选 Invocation 等待原发起人确认全部 | `{automation_route_key, preview_invocation_id, originator_actor_id, selected_bill_codes, expires_at}`；不保存账号或指纹 |
| `split_pending_selection` | 分批候选未超限时可由原发起人确认全部，也可按序号、多选或区间选择。超限时须先选择子集 | `{automation_route_key, preview_invocation_id, originator_actor_id, candidates, expires_at}`；不保存账号或指纹 |
| `split_pending_confirmation` | 分批选择回显后等待原发起人确认 | `{automation_route_key, preview_invocation_id, originator_actor_id, selected_bill_codes, expires_at}`；不保存账号或指纹 |
| `r7_departure_plate_choice` | 已退役兼容状态，下条消息清除，不执行 | 历史字段只用于拒绝旧确认 |
| `confirm_login_for_resume` | 登录态过期，等用户决定是否重登 | `auth_session` 与历史 `resume_tool/resume_params` 字段；只定位登录和提示，不恢复工具 |
| `waiting_code_for_resume` | 已发码，等用户回验证码，仅完成登录校验 | `auth_session` 与历史字段；无论是否有 resume 字段都不续跑 |

登录等兼容 pending 默认 TTL = 600 秒，保留旧存储格式但不能恢复执行；扫描、自提/分批候选 pending 按已验证预览的到期时间设置，最长 900 秒且只保存在进程内。服务重启后需要新预览，历史候选 Invocation 只作记录。

## 设计原则

- **机制 vs 业务分离**：直达路由、pending、登录恢复属于通用机制；具体工具（投诉/统计）属于业务。
- **失败原因要可见**：工具失败时 formatter 至少打印前 5 条失败原因（含异常类型），不要把 stack trace 直接糊给用户。
- **写操作须经已注册边界**：第三方写和内部投影使用当前插件或业务接口，财务数据按[现行财务模块](../finance_module.md#当前状态)的连接器契约提交，保留权限、精确绑定、受审 capability 和独立写后 Evidence。预览确认绑定本次 Invocation；不创建旧 Command/Plan/审批队列，也不把 deferred 文案当作写授权。
- **状态切换原子**：每次切 pending 都先 `clear_pending` 再 `set_pending`，避免半成品状态留存。

## 单号查询

- `track_waybill` 直达查询由 `agent/direct_readers.py` 与组合根注入 reader 执行，复用 `tools/track_waybill_tool.py` 的协议封装，不创建 Command/Run。
- 飞书、微信和后台助手可以直接发送单号，也支持 `查单号 <单号>`、`查物流 <单号>`、`百世 <单号>`、`韵达 <单号>`。`agent/direct_tool_router.py` 先用 `agent/tracking_number_validation.py` 校验格式，错误直接提示。指定平台或从后台已绑定的运单进入时，按指定平台查询。
- 裸单号按 `R/RC/200` 识别融辉，`000` 识别专线。百世快运自动识别范围由 `shared/tracking_numbers.py` 统一维护，包括 8 开头的 10 位主单、82 开头的 11 位主单和 14 位子单。其他数字默认查韵达。其他号段的 10 位、11 位或 14 位百世单可加“百世”前缀。一次只查一个平台，查不到不会转到其他平台。
- 百世快运复用业务账号页设置的百世默认账号及微信扫码登录态。`agent/tms_runtime/scripts/best_waybill_tracking.py` 向百世 V5 的 `/ltlv5-war/web/transOrder/searchTransOrderTrace` 提交只含本票单号的 `codeList`。仅接受成功响应里唯一匹配的记录。主单核对 `transOrderVo.code`，按 `scanList[].scanCode` 拆分主单轨迹和 `subCodeList` 中各件的最新扫描。直接查子单只展示该件扫描，不套用整票签收状态。收货资料仅取本次原站结果，不读其他平台的同号缓存。成功返回空列表表示未查到单号，有单无扫描则保留运单摘要。登录失效需在后台重新扫码，接口异常、字段缺失或单号不一致会明确报错。
- 机器人查百世时，在最新和最早路由（含同一时刻的并列记录）下显示“货物跟踪查询电话”。每个【网点】单独一行，包括扫描站（`scanSiteId`）和到件的上一站、发件的下一站（`siteId`）。子单只使用本条码的扫描记录。主单货物摘要另在目的站点下显示“派送网点电话”（`dispSiteId`）。
- 查单工具请求 `include_site_phones`，用同一账号按网点 ID 查询 V5 的 `/ltlv5-war/web/site/getSiteWithParentInfo`，单次查单内相同 ID 只请求一次。每处都核对 ID、编码和名称，按 `internetPhone`、`phone`、`salePhone` 顺序去重展示号码，保留分机。网点资料缺失、号码脱敏、查询失败或网点不符时逐站说明，保留已核实的轨迹，禁止借用其他网点或收寄人电话。外部 MCP 轨迹查询仍只返回原有的有限字段。
- 融辉：扫描轨迹、运单详情和子单详情均来自融辉 TMS 原页/接口适配器。扫描接口必须携带“快件跟踪”菜单页 `authenticationKey/pageId` 和真实 `Referer`；`FIND_SACN_TRACK_BY_CODE_MAIN` 为空但普通扫描接口有同一主单 `BILL_CODE` 行时，按精确主单号筛选普通扫描行。实时到货进度从 `FIND_SACN_TRACK_BY_CODE` 取每个子单最新扫描，按完整主单前缀、四位数字子单后缀、当前到达网点及明确到达类扫描（`到件`/`到达`/`卸车`）去重统计，优先于数据库和飞书历史缓存；缺少明确到达值时显示“无数据”，只有来源明确的零值才显示 `0 件`。
- 融辉货物摘要先读取当前轨迹携带的运单信息。收货人、电话、地址、目的站、包装类型或结算重量缺失或脱敏时，按同一单号补查 `/query_waybill_detail`。只采用实际运单号唯一匹配的详情，补查返回的新值覆盖首查值。目的站取快件跟踪页的 `DESTINATION`，上级网点、签收站和扫描记录中的上一站或下一站均不能替代。补查失败或原站仍脱敏时，回复保留轨迹并提示。历史记录只能补货名、件数和到货进度。
- 融辉、韵达和百世快运主单的货物摘要依次显示货物名称、包装类型、货物件数、重量（公斤）、目的站点、派送方式、付款方式、收货人和收货地址。有正数到付运费时在付款方式后显示到付金额。三家包装分别取融辉 `PACK_TYPE`、韵达 `Packing_Type` 和百世 `pack`，保留原站的组合包装和件数说明。未提供包装显示“无数据”，融辉补查失败且首查缺包装时显示“查询失败”。
- 融辉结算重量取 `SETTLEMENT_WEIGHT`，韵达取 `Settlement_Total_Number`，保留零和小数。百世快运只展示“计费重量”，取 V5 运单跟踪的 `transOrderVo.weight`，保留零和小数。该字段缺失时显示“无数据”，不使用实际重量 `actualWeight` 或体积重量 `grossWeight` 补齐。百世到付运费取 `paymentFee`，不使用代收货款 `codMoney`。
- 韵达：只调用 `ky_inms/public/index.php/system/mail/list.html`，无浏览器回退或旧端点探测；同一响应的 `logistics` 节点映射为 `waybill_stub`/`waybill_info` 供 Console 运单详情展示。`list.html` 返回脱敏收寄件人/电话时追加原页“小眼睛”接口 `system/mail/getOriginalData.html`，用明文 `Sender_*`/`Buyer_*` 字段覆盖，失败时保留 `list.html` 的轨迹和详情。同时返回主单和子单时，先按外层单号唯一选中对应轨迹和包装，再核对原始详情和解密详情中返回的单号，冲突时停止合并。韵达和百世均不读取同号历史缓存，收货资料仍脱敏时提示在原平台核实。韵达有运单详情但尚无扫描时仍显示货物摘要。目的网点字段名为 `Buyer_Destination_Dot_Code`/`Destination_Dot_Code` 但值是网点名称时按名称处理；货物信息摘要包含派送方式。查询复用项目绑定的韵达账号登录态和 `/admin/accounts/{account_id}/*` 恢复流程。
- 回复格式由 `format_track_waybill_reply` 生成：首行显示查询单号，随后展示最新路由、最初开单路由和货物摘要。百世显示最新和最早扫描，只有一条时只展示一次。飞书摘要的其他展示规则见 `agent/feishu/CLAUDE.md`。

## 分批及有发未到问题件

- 链路：飞书仅精确文本“分批” → 经已提交的项目路由执行 `dry_run`，返回并持久化 `selection_preview` → 飞书 pending 只保存 `preview_invocation_id`、候选和用户选择 → 未超过本次 `selection_limit` 时回复“确认”会上传运行号与全部 `selected_bill_codes`，超过上限时须先选择；输入序号/多选/区间时只选择对应运单，回显后再回复“确认”。服务端从同一已验证的候选 Invocation 恢复 `preview_fingerprint` 与正式参数后执行。
- 旧文本“分批问题件”“上报分批差错”“分批差错”“上传分批/未到问题件”等只提示发送“分批”，不映射工具；菜单事件也不直接运行分批工具。
- `0 < 已到 < 应到`：只在真实“问题件录入”登记“少货/分批 / 交接异常”，问题件内容严格为 `应到XX件 实际到XX件`；不再进入投诉方登记。`已到=0<应到` 继续登记“有发未到 / 通知类（不顺延时效）”问题件。
- `split_pending_problem_items` 保存问题件状态；遗留 `complaint_status` 固定为 `not_applicable`，不再代表执行步骤。同类型数量变化保留已成功结果；类型变化重置问题件状态。问题件写入完成后必须先写后回读每日应签问题事件，再把 MySQL 结果标为成功，避免事件失败时把候选错误隐藏。完整成功单从后续候选隐藏，失败和未选择单继续显示。
- 正式执行先重读来源与状态并校验指纹；变化时整批零业务写入并要求重新发送“分批”。校验通过后刷新全部当前未齐 Sheet/MySQL 快照，但融辉外部上传只处理所选运单。
- “分批及有发未到表”不再依赖人工“分批”指令保持新鲜：每次 `sync_arrival_stats` 成功后自动覆盖，全部到齐时清空旧数据；人工指令仍只负责选择与确认真实上报。
