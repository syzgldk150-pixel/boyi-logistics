# feishu

自提和分批都使用 Agent 公共预览的 `selection_limit`，不得按插件名称猜测默认上限。分批 pending 保留该上限；确认全部或部分选择超量时提示上限并保留当前候选，未超量才能创建正式调用。缺少上限的旧候选需要重新读取。

## 当前身份与统一对话边界

飞书身份与对话：所有绑定由后台统一展示和管理；每个绑定属于一个人员，使用该人员身份的“机器人”权限组（迁移 082/083）。“需确认”的插件写入由 `_dispatch_service_v2_feishu_command` 记住指令并等待同一发送者回复“确认”（`_handle_write_confirmation`）；`chat_type` 决定私聊/群聊，财务数据“仅私聊”时群聊不回答。自然语言交给共用 Harness 会话服务，固定指令仍直接执行原插件接口；模型不能提供账号或资源身份。解绑与身份停用后的新查询/调用立即拒绝。 细节见[维护说明](../../docs/identity_and_unified_chat.md)。

[统一开单](../../docs/unified_waybill_order.md)使用 `order_channel.py` 和 `order_card.py`。飞书开单文字、录入及转换仅限绑定人员的原生机器人私聊。「开单」加一票微信文字和后台共用解析，地址、重量、实际体积明确才询价。「开单记录」可继续本人 Codex 草稿。先核验原卡、会话、操作者及版本。单图先询价，转为开单才做整票 OCR。卡片回调走 `order_events.py`，独立接收器持久接收 `order_card` 后应答。群聊和其他渠道不出开单卡。

其余普通图片询价交给 `screenshot_quote.py`（截图报价：有效身份且可执行插件才识别；识别出的地址照常走“报价 地址，重量”路由，拿不准时先回复识别结果、等同一人回复“按这个报”，缺重量时 `_process_and_reply` 开头 `await follow_up_text`：同一人的回复若只是重量由代码直接认，其他说法交 AI 任务 `quote.read_follow_up` 理解为补重量、改地址、取消或无关，再拼成标准“报价 地址，重量[，体积]”；返回 `None` 表示已在此回复、不再往下处理），细节见 `../docs/three_platform_quote.md`。知识回答引用到 PDF 表格页时，`reply_images.py` 在文字回复后发送该页截图（截图器由组合根 `bind_page_renderer` 注入；飞书直接上传发送，其他渠道经 `bind_channel_image_sender(prefix, sender)` 注册的发图器），失败时改发该页文字并说明原因。其他一对一聊天渠道（当前为微信个人号设备）经 `bind_channel_reply_sender(prefix, sender)` 注册回复发送器、经 `handle_channel_text` 进入 `_process_and_reply`；发送者编号即会话编号（如 `wechat:<device_id>`），身份仍由 `identity_access.feishu()` 实时解析，绑定码对微信发送者无效。本模块不得导入微信实现。

## 目录职责

`feishu/` 负责飞书消息入口、长连接、消息事件分发、回复格式化。

## 直接调用边界

- 自提正式结果由 `selection_preview.self_pickup_formal_replies` 核对本次选择及宿主逐票状态，按确认顺序列出已上传、已登记跳过、待核实、失败及未执行，长消息分段。旧结果没有明细时不推算。

- 自然语言插件请求由 `AgentCore` 按当前插件目录选择并经动作网关核对，`message_handler.py` 把可信请求对象（`ConversationPluginRequest`：目标、已核对的本次输入、是否先确认）交给 `conversation_plugins.py`，经原 Feishu 入口执行并跟随本次结果；需先确认的请求只记入 `_WRITE_CONFIRMATIONS` 并提问，不提交；需他人复核的请求与固定指令的 `AGENT_REVIEW_REQUIRED` 交给 `review_requests.py` 生成复核请求，超级管理员可回复“同意复核/拒绝复核 编号”；固定关键词仍直接路由。扫描确认仅消费明确扫描确认文本，未确认的预览不截获其他自然对话。
- 固定“统计”及同一宿主解析器接受的无参数统计简称，在分发前规范为插件声明的命令“统计到货数据”；其他固定命令按原文分发。固定命令由 `fixed_entrypoint_router.py` 发往 `../agent/automation_plugins/fixed_entrypoints.py` 指定插件唯一启用的实例，零个或多个都明确拒绝，不能回退或重复执行。
- 非插件只读文本通过注入的 `AgentCore` 直接 reader 调用；插件文本、菜单和 pending 确认都经注入的 `ServiceV2FeishuDispatcher` 提交服务端 Invocation，`AutomationProjectEntrypoints` 只用于按原事件读取已接受调用的结果。两者都禁止直接调用 `ToolExecutor`、业务脚本或第三方写函数。
- Service v2 动态文本通过同一 `ServiceV2FeishuDispatcher` 解析当前 committed/READY contribution；pending、登录、确认和宿主固定命令优先，动态未知才继续既有 Agent/LLM 路径。Dispatcher 接收 `_COMMAND_CONTEXT` 中已验证的 event/sender/chat、精确声明命令，以及当前 contribution `input_schema` 声明的本次业务输入；不得接收项目/服务/操作/账号/资源身份或覆盖保存配置。报价解析器只提交地址、重量、体积与静态命令“三平台报价”。命中但身份缺失必须拒绝并停止，回复不暴露内部执行身份。
- 插件实例只能由当前 active contribution 精确声明的命令解析；重复命令、多候选、缺绑定或非稳定事件 ID 必须显式拒绝，不得按工具、插件或列表首项猜测。消息和旧 pending 中的账号覆盖字段一律拒绝，账号只取该实例的 Business Account bindings；预览指纹只由服务端从持久化预览恢复。
- 每个生产命令使用飞书事件头 `event_id` 生成 `feishu:{event_id}` 幂等键；缺少稳定事件 ID 的写命令必须显式拒绝，不能用消息内容、时间戳或随机值代替。
- 正式扫描结果按本次返回的实扫、已签收或今日已扫、选站异常分别计数。逐行列出异常子单号、目的网点和原因，提示核实错到，按安全字节数分段。写入未核实时引导核对自动化页面及融辉发件扫描记录，不展示未核实的成功件数。
- `builtin.scan_codes` 只接受“扫描/菜单生成预览 → 原发起人精确回复“确认”或“取消””的两步流程。预览成功只回复扫描日期、扫描件数及确认/取消提示，不发送生成中的常规通知；扫描件数取真实 selection_count，其他预览字段仍保留在服务端用于核验；pending 只在进程内保存公共 `preview_invocation_id` 和事件身份，最长十五分钟且服务重启不恢复。正式确认不得发送 `dry_run`、哈希、Evidence 或运单集合；结果未知时锁定原事件 ID，仅允许该事件精确重放，已消费预览不能再次确认；新的明确触发可以生成新预览，禁止旧链路回退。
- `agent/orchestration/feishu_binding_service.py` 的 `FeishuBindingService.resolve_actor()` 只按真实事件发送人和当前有效人员身份构造 `FEISHU_USER`。普通人员获得 `admin` 角色，超级管理员获得 `admin` 和 `super_admin`，未匹配有效身份时角色为空。业务访问还须逐次校验机器人权限。消息、动态 contribution 或调用方不得自行提交角色。旧审批决定协议仅作历史核验，不得据此创建新的插件审批或执行队列。
- 登录和验证码流程仍由账号管理接口处理。百世微信扫码引导到后台业务账号页，不建立短信验证码 pending，也不参与纯数字验证码的待选账号匹配。登录成功只更新账号状态；不恢复旧调用、不重新提交原工具。

[常驻飞书接收器](../../docs/v4_channels.md) 仅在明确启用时独占 SDK。收件落盘后才允许成功应答。独立模式禁止同启原接收器。租约、连接和未结交付无法核实则不切换。

## 修改入口

- 机器人连不上、长连接状态异常：
  - `bot.py`
- 收到消息但不回复、事件解析错误：
  - `message_handler.py`
  - `text_delivery.py`（回复组件预热、查单提示与结果发送计时）
  - `../agent/core.py`
- 回复文案结构、卡片/文本格式：
  - `reply_formatter.py`
  - `automation_messages.py`（受管自动化的已开始、终态与等待结果文案）
  - `invocation_results.py`（已接受调用的精确结果等待；不重新提交业务）
- 飞书表格、消息发送、文件上传等 CLI 操作：
  - `../tools/feishu_cli_tool.py`
- 多轮对话状态（先预览后确认 / 登录态过期恢复）：
  - `message_handler.py` 中的 `_process_and_reply` 三态 pending 分支
  - `selection_preview.py`（候选选择、预览投影、TTL 与回复分段的纯逻辑）
  - `../agent/pending_actions.py`（pending 存储；历史兼容存储；插件预览仅保存在进程内，重启不恢复执行）
  - `../agent/direct_tool_router.py`（确认/取消/验证码识别）

## 关键交互流程

- 微信与飞书的[运输快捷查询](../../docs/identity_and_unified_chat.md#运输快捷查询与耗时)在身份、待确认和固定入口之后识别。明确查件、查签收状态、精确查回单和人工保留动作不交动态插件，交统一会话执行或提示。已绑定事件的旧直达查单由 AgentCore 记一次耗时，不能再算入会话轮数。

- **直达指令**：固定文本 → `direct_tool_request_from_text` → 工具执行或本地结果 → `format_tool_reply` 出回复；裸单号、`查单号 <单号>`、`查物流 <单号>`、`韵达 <单号>`、`百世 <单号>`、`百世快运 <单号>`、`百世单号 <单号>` 先走 `agent/tracking_number_validation.py` 本地格式预检，格式错误直接回复，不执行 `track_waybill`；飞书有效单号先安排发送 `正在查询单号：...`，并行执行只读查单，提示发送结束后再回复真实查询结果。分段计时只记阶段、耗时和确认状态，发送结果未知不重发。其他渠道保持原有顺序；百世快运展示原站最新及最早路由，有运单详情时附摘要，查无此单与暂无扫描记录分开提示，登录失效引导到后台扫码。融辉和韵达展示最新路由、最初开单路由及货物摘要。三家主单在货物名称下显示包装类型。件数下方以公斤显示重量，融辉和韵达用结算重量，百世只用计费重量。韵达和百世仅使用本次查询返回的同票资料。韵达最新路由若为问题扫描，会继续向前展示，直到最近一条网点发往/上一站路由。融辉收货人、电话、地址、目的站、包装类型和结算重量只取本次同单号的原站资料。缺项或脱敏时先补查 `/query_waybill_detail`，仍然脱敏或查询失败时保留轨迹并提示，禁止用历史资料补齐。融辉实时接口返回可精确聚合的子单最新分布时，到达件数以同主单四位子单、当前到达网点及明确到达类扫描的实时统计为准，数据库和飞书历史值只补缺、不得覆盖实时值；实时进度缺失时，按完整单号读取数据库缓存，再读取 `phase7.arrive_primary_sheet` / `phase7.arrive_secondary_sheet` 和路由日期对应的 `phase7.stats_archive_sheet` 归档页补充历史到货件数。融辉 TMS 可额外展示开单/到达件数；没有明确实时或历史到达值时显示“无数据”，只有来源明确的零值才显示 `0 件`；但最初开单网点为 `邵阳大祥站` 或 `邵阳大祥S站` 时不展示开单/到达行；韵达等非融辉单号不再额外展示与货物件数重复的开单件数。
- **禁止虚假 LLM 回复**。未命中 pending 或直达工具时可交给 Agent 处理。未调用工具时可返回澄清或能力说明，没有回复内容才使用 `没有匹配到可执行脚本，我不知道该执行哪个任务。`。没有实际执行证据不得声称任务已执行或成功。
- **消息可观测性**：入站消息必须记录 chat、消息类别、pending 类型和路由结果；出站消息必须记录回复类别。验证码只允许记录长度或类别，不能记录验证码内容。
- **自动化反馈文案**：飞书触发任何脚本时确认调用已受理后回复业务名称和“已受理”，说明资源忙会短暂等待且无需重复提交，终态再明确回复完成、部分完成、取消或可理解的失败原因；用户消息不得暴露内部执行 UUID、`FAILED_TERMINAL`、`BLOCKED_DATA` 等控制平面内部状态。
  - 固定命令、扫描预览和分批／自提候选预览只有 Invocation 已发起后才发送受理文案；首次等待返回活跃状态或暂时读错后，原消息协程按已接受的精确 `invocation_id` 继续只读等待终态并回复，不重复 invoke、不按项目最新记录替代。读取前复核原事件、发送者与项目；连续三次读取异常明确提示结果无法读取，通知异常不得撤销已接受 Invocation。等待可随协程关闭退出，不建设跨重启通知队列或恢复旧业务。
- **自提/分批先预览后确认**：固定命令经已提交的项目路由（committed project route）执行 `dry_run`，完成后只接受已校验并持久化的 `selection_preview`。飞书 pending 仅保存 `preview_invocation_id`、原发起人、候选/所选运单和到期时间，不保存账号或指纹；确认与取消都必须精确匹配原发起人，确认时服务端从同一候选 Invocation 恢复指纹与正式参数。自提自动选择全部候选，分批允许序号、多选和区间；候选有效期为 15 分钟，零候选不注册外部写确认。账号只来自项目当前角色绑定（自提 V2 为 `self_pickup_primary` / `self_pickup_daxiang_s`，分批 V2 为 `split_pending_ronghui`），后台改绑后下一次预览使用新账号；消息、pending 和脚本都不得固定账号、站点或回落默认 profile。
- **登录态过期恢复**：任意工具结果含 `AUTH_REQUIRED` / "当前未登录" / "登录态已过期" 关键字
  - 自动注册 `confirm_login_for_resume` pending，提示用户是否重新登录
  - 用户回"是" → 调 `POST /admin/accounts/{account_id}/login` → 注册 `waiting_code_for_resume`
  - 用户回 4-8 位字母数字验证码 → 调 `POST /admin/accounts/{account_id}/submit-code` → 成功后只更新账号状态，先前调用已结束；飞书不得再次提交原工具
- **验证码已发送/已生成恢复**：任意工具结果含 `AUTH_PENDING_CODE` / "验证码已发送" / "验证码已生成" 时
  - 直接注册 `waiting_code_for_resume` pending，不再重复询问是否发码
  - 用户回 4-8 位字母数字验证码 → 只完成登录态校验；原调用已结束，不恢复 Run、不重新提交脚本。
- **同实例互斥执行**：由 Agent 精确解析当前项目并检查真实活跃 Invocation；相同实例正在执行时，本次受理请求在当前进程内有界等待资源释放，等待可取消；独立实例可并行。不按历史输出或同名工具推断在途状态；取消只绑定本次项目/发起人的实际 Invocation，旧失败或取消记录不阻新触发。
- **主动登录/发码**：用户直接发送 `登录`、`登陆`、`发验证码`、`重新登录` 等文本
  - 主动登录/发码优先级高于所有 pending；收到后必须先清除旧 pending，不能把“登陆”当成上一次登录恢复任务的确认，也不能自动续跑旧任务
  - 泛化登录词会先提示选择：`1. 大祥账号` / `2. 操作场账号` / `3. 韵达账号`
- 报价账号由 `quote_prices_v2` 项目明确绑定融辉、韵达、百世三个账号角色；飞书消息不携带账号。账号登录仍在业务账号页统一管理，凭据只来自该页保存值，不读取部署环境变量。
  - 操作场账号同样走 `/admin/accounts/{account_id}/login`，账号密码来自后台业务账号页面保存值
  - 发送成功后注册 `waiting_code_for_resume` pending；用户回 4-8 位字母数字验证码后只完成登录态校验，不自动续跑原工具
  - 如果验证码已由后台或接口生成但飞书 pending 丢失，用户直接回 4-8 位验证码时会先检查 TMS session 是否处于 `pending_code`，命中后提交验证码完成登录
- **三平台报价**：`地址，重量，体积`（可加“报价”前缀）只调用 `quote_prices_v2` 当前 V2 入口，重量单位为公斤、体积单位为立方米；体积可输入 `长*宽*高*件数`（厘米）表达式。地址、重量缺失先提示补齐；体积省略时由插件按 0.1 立方米计算并在结果注明，显式无效体积仍报错，不调用系统 reader。飞书始终分别显示 `融辉价格`、`韵达价格`、`百世价格`，各项来自该次 Invocation 的结果，某平台失败保留其失败原因，其余成功报价正常显示；网点名称、地址、联系电话、派送/特殊区域等资料来自插件 `details`，报价失败时仍保留已匹配资料；长资料按安全字节长度分段发送，不截断。
- 融辉、韵达及其他 TMS 账号的发码、提码和状态操作统一走 `/admin/accounts/{account_id}/*`；`/admin/tms/session/*`、`/admin/tms/price-session/*`、`/admin/tms/yunda-session/*` 仅保留旧调用兼容，不得成为新入口
- **已移除自动化**：R7 到达打卡与 R7 发车打卡不再提供飞书指令；遗留待处理状态收到下一条消息时直接清理，不执行历史任务。
- **TMS 登录态主动提醒**：`main.py` 启动 `_monitor_tms_session_alerts`
  - 这是唯一周期主动检查器；最终状态回写 `/admin/accounts` 共享快照供 Console 被动读取，页面轮询不得再次触发外部校验
  - 同账号已有检查或登录在执行时，`BLOCKED_LOGIN` 只跳过本轮，不覆盖共享快照、不增加自动登录失败计数，也不发送飞书告警
  - 操作场账号登录态进入 `pending_code` / `expired` / `logged_out` / `error` 时，通过 `notify.py` 主动发飞书消息
  - `error` 中若只是韵达/融辉校验接口读超时、连接重置、DNS/网络暂时不可达等瞬时网络失败，只回写后台账号状态和日志，不发送“登录态已断开”飞书告警
  - 平台 5xx/429 与百世快运的 `error`（百世菜单接口没能确认登录态，掉线才是 `expired`）连续 `TMS_SESSION_SERVER_ERROR_ALERT_ROUNDS` 轮才提醒一次，文案写“校验连续 N 次失败、登录态可能仍有效”，不叫人扫码；推迟与发送日志带脱敏原因（2026-12-05）
  - 提醒目标优先使用配置的告警接收人，其次使用最近一次与机器人对话的群聊
- **Feishu 单实例消费**：WebSocket 启动前由 `feishu/bot.py` 获取 MySQL `GET_LOCK('logistics_agent_feishu_ws_consumer', 0)` 租约；拿不到租约的实例不得消费飞书事件。单实例模式下 MySQL 不可用时只允许本机文件锁兜底。双槽模式禁止绕过或降级消费租约。SDK 消费线程退出前不得释放租约，长连接缺少交付排空凭据时不得自动切换。Webhook 事件、真实发送线程和待确认操作在处理期间阻断交接。任务结束即回收进程计数，失败不自动重试。常驻收件箱按单条事件核实发送结果，未确认的消息、未完成的分片及消费锁异常仍阻断交接。

## 排查顺序

1. 先看 `bot.py` 是否连上
2. 再看 `message_handler.py` 是否正确接住事件
3. 最后看 `reply_formatter.py` 和 `../tools/feishu_cli_tool.py`

## 相关文档

- `../docs/code_navigation_index.md`
- `../CLAUDE.md`

- **分批问题件**：飞书文本只接受精确“分批”，首次请求经当前 committed project route 发起 dry-run，只有 Invocation 被接受后才能发送受理文案。从已校验、已持久化的 `selection_preview` 按候选顺序连续编号；pending 只保存 `preview_invocation_id`、候选和用户选择。直接回复“确认”只在当前完整列表未超过本次 `selection_limit` 时执行全部；超量时提示上限并保留候选。输入单号序号、多选、区间或中文分隔符时只选择对应运单，回显后进入 15 分钟确认状态。重复、重叠、越界或非法序号显式报错并保留当前列表。正式执行只上传 `preview_invocation_id` 与所选运单，服务端从同一候选 Invocation 恢复账号无关的指纹和正式参数，登录恢复后仍须重校验；少货/分批与有发未到都只登记问题件，不进入投诉方登记。校验不通过时提示重新发送“分批”且不得暴露内部错误。旧文本只提示发送“分批”，菜单事件不直接执行该工具。
