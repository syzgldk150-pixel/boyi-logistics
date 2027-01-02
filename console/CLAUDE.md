# console

[统一开单](../docs/unified_waybill_order.md)支持粘贴客户文字和读取本人 Codex 草稿，右栏显示三家系统价、网点与不同范围的加收原文。独立扩展 `/ocr/order-prefill.zip` 仅由本人在两个指定顶层页签操作，按最新选择预填九项并回读，不在嵌入原页注入、不领号、不提交。`POST /waybills/order` 经页面 MCP 调用签名业务工具。原单号、平台账号和插件实例由服务端核对，页面只提交本人输入及本轮返回的选项。报价不覆盖手工财务字段。三家报价按到达顺序显示，可立即选择。韵达按件复核只读，不授予提交权。已核验的开单入口先按实际资料核价，本人确认后保存或复用博益单，再提交所选平台。

候选列表使用 Agent 公共预览的 `selection_limit` 显示本次上限，超量选择时禁用确认；服务端仍从同一持久化预览校验。页面不得内置自提/分批业务限额。

迁移 055 后运单与回单按平台存于 `waybill_db`，财务实体存于 `finance_db`；`agent_db` 保留无副本的查询/写入视图。平台写入名称复用 `shared/logistics_tables.py`；运单详情、打印和作废必须传来源及 ID，回单使用全局 ID 保留附件与审核关联。详见 [分库说明](../docs/database_domains.md)。

当前 ECS 数据库连接身份为 Agent `agent@%`、Console `console@%`，两者分别核验三个库的实际权限；旧 `n8n` 不再是 Console 连接配置。Console 独立凭据及 systemd 继承处理见 [分库说明](../docs/database_domains.md#当前数据库连接身份)，不得在发布时覆盖为 Agent 或旧账号。

AI 精确运行查询读取 Invocation 与历史 Run；寄件回读按业务日期隔离；V2 实例按声明平台展示。实现与回归边界见 [维护说明](../docs/identity_and_unified_chat.md)。

扫描、自提及分批预览支持实际 Service V2 实例 UUID；卡片按插件身份提供预览/确认，输出按 Agent 返回的 Invocation 插件身份区分预览类型，正式确认仍由 Agent 核验同实例、当前代次、发起人及有效期。详见 `../docs/plugin-platform-v2.md`。

安装检查必须覆盖真实 V2 ZIP 的多账号角色、逐动作调用上限和无标题的飞书/Webhook/Event 贡献，未知字段仍拒绝。

## 当前身份与统一对话边界

后台身份管理：`services/identities.py`、`templates/identity_management.html` 与 `static/identity-settings.css` 管理身份、人员（身份设在人员上，后台账号/飞书/微信都挂到人员）、账号、所有飞书绑定及微信设备（扫码绑定经签名 Agent `/internal/v1/admin/wechat-bot/*`，改备注/人员/功能限制直接写 `wechat_bot_devices`，解绑经 Agent 以便立即停止轮询并删除令牌）。身份定义只由 `shared/identity_permissions.py` 管理（后台模块与机器人能力两组），菜单和路由根据实时会话身份的后台组检查，路由映射在 `shared/identity_routes.py`（`模块:view`/`模块:operate`）；`permission_registry.py` 只保留菜单注册元数据，不是用户权限的权威。超级管理员账号不可改为自定义身份。 细节见[维护说明](../docs/identity_and_unified_chat.md)。

V3.2 维护边界以 [../docs/low_maintenance_v32.md](../docs/low_maintenance_v32.md) 为权威索引：所有插件都是功能插件，统一在自动化页（2026-12-04 迁移 102 退役最后一个“采集器”类插件，主程序不再接受采集器包）；AI contribution 可选；账号引用及平铺常用参数使用宿主简单设置；历史包回退须有本实例已提交版本证据。局部入口见 `agent/scripts/plugin_maintenance.py`（仓库根相对路径），整轮入口为 `agent/scripts/accept_low_maintenance_v32.py`。

专属设置资源由 `services/plugin_settings_assets.py` 在认证 HTML 响应内组装：仅支持包内同目录 classic JS/CSS 文件及内联 script/style，以每响应 nonce 执行；拒绝外链、路径穿越和不支持的脚本加载形式。图片仅允许 data URI，字体与连接被 CSP 禁止；新增资源形式须明确调整协议，不能宣称支持任意网页。iframe 保持 `sandbox="allow-scripts"`，不授予同源 Cookie，配置与统一账号仍只经现有会话绑定 Host 桥保存。真实入口验收见 `tests/v32_acceptance/custom_settings.py`（仓库根相对路径）。

- 自动化预览消费版本 3 的明确状态：已使用清单显示“已使用”并关闭选择／确认，只有时间到期显示“已过期”；正式业务结果以对应 Invocation 为准。`FAILED` 显示明确执行失败，不能提示等待刷新；未知写继续提示核对目标数据。

## ECS 发布入口

- 统一使用 PowerShell 7 的 `agent/deploy/publish_to_ecs.ps1`。依次运行 `-CheckConnection`、`-CheckOnly -Target auto`、`-Target auto`。预检和发布按同一范围比较，纯说明文档不触发自动切换。紧急授权仅缩短计划窗口。禁止为满足内存门槛重启或停服。资源不足时保留旧服务并中止，任何另行重启或停服必须事先取得用户明确确认。
- 普通和紧急双槽发布默认经马来西亚 B 增量传输，北京 A 运行两个槽。用户明确要求紧急发布时，预检和发布都加 `-EmergencyUserAuthorizedScheduledWindowOverride`，仅将计划窗口缩到前后各一分钟。不能跳过健康、共享依赖、锁和在途业务检查。详见 [ECS 发布手册](../agent/deploy/publish_to_ecs.md)。
- 两服务共用按两份 `requirements.lock` 联合哈希复用的 Python 3.10 环境，Console 使用 `opencv-python-headless`。验收后保留当前组合、最近一次完整回滚和仍被引用的版本，旧页面静态资源至少保留 7 天。

## 本地启动与数据后端

- 用 `git worktree list` 定位 `main` 工作树。Console、Agent 和共享模块分别位于同一根目录下的 `console/`、`agent/`、`shared/`。
- WSL / Linux 默认从仓库根目录运行 `./console/start_backend.sh`。脚本默认先启动同仓 `agent/start_agent.sh`，再用 `tmux` 启动 Console；`--foreground` 以前台方式运行，`--no-agent` 只跳过 Agent 启动。停止使用 `./console/stop_backend.sh`，该脚本同时停止本地 Console 和同仓 Agent。
- 在 Windows PowerShell 中按 [Console 本地启动说明](README.md#本地启动)调用同一套 WSL 脚本。
- Console 运行时唯一业务数据库是与 Agent 共用的 MySQL，不存在 SQLite 运行时回退。数据库结构只由 `../agent/migrations/` 和部署迁移器维护；Console 启动、仓储和请求路径只能校验结构及读写数据。

## 目录职责

`console/` 是单仓内与 `agent/` 并列的控制台工作区，负责控制台页面、OCR 工作区、货拉拉地图调度与比价页面、自动化与插件一体化管理、财务工作台、客服系统工作台，以及控制台对 MySQL 的读写。

Console 调用 Agent 的所有请求统一经 `_agent_request()`、只使用 `/internal/v1/*` 并发送 `X-Agent-Internal-Token`；该 Token 只证明服务连接。涉及管理员操作或账号管理时，服务端还必须用独立 `CONSOLE_AGENT_SIGNING_SECRET` 对 method、精确 path/query、原始 body 哈希、时间戳、一次性 nonce 和真实 MySQL 管理员会话快照签名；浏览器不能提交 `_console_principal`，签名密钥缺失时显式返回 503。响应在该边界统一解包 `ok/data/error`，异常与审计内容使用 `shared/redaction.py` 脱敏。

## 直接业务入口

- `/harness` 是不可停用的业务查询与插件执行模块，对用户统一显示为“AI 助手”。页面、代理和浏览器脚本分别位于 `templates/harness.html`、`services/harness.py`、`routes/harness.py` 和 `static/harness.js`；浏览器提交规范请求 UUID、Agent Session UUID 和有界自然中文消息；`/harness/plugin-actions` 仅额外接受会话已签发的 Invocation UUID、status/confirm/cancel 与候选下标，动态文字用 `textContent` 渲染，知识页图片遵守下述格式约束。Session/Message POST 只接受真实 MySQL `admin/super_admin` 会话与同源请求，再通过既有签名 principal 调用 Agent `/internal/v1/harness/*`；Basic/emergency 明确拒绝。知识回答引用到表格页时，响应的 `images` 只放行 `data:image/png;base64,` 严格格式（不脱敏、不改写），说明文字照常脱敏，页面在回复后显示截图或失败原因与该页文字。Console 不托管模型、不选择 service/operation/账号/资源、不读取数据库业务数据，也不回退旧工具。页面显示欢迎提示、自然中文建议、对话、插件本次执行状态及候选确认、输入框；连接状态只作为读屏实时文本，内部过程、证据、工具摘要和常驻状态条不得显示。Session 仅当前服务进程保存，模型未配置、超时或供应商异常必须给出明确中文建议。消息与插件操作代理至少等待 60 秒，让 Agent 自身 30 秒模型上限的中文超时先返回；Agent 的 AI 工具目录在一次插件目录 `read_scope()` 快照和 `reuse_transaction_connections()` 内构建，不得逐个工具新建 RDS 连接（逐条读取曾使建会话超过 30 秒）。
- 「后台账号管理 → MCP 客户端」只允许超级管理员按客户端及版本停用或恢复新请求。通过签名管理接口核实，页面不得签发或显示凭据。维护[工具授权表](../docs/mcp-client-tools.md)与页面映射时同步核验实际权限。
- 普通页面读写使用 `services/business_calls.py` 调用 `/internal/v1/mcp/business/{operation}`，返回真实业务结果；普通插件执行使用 `/internal/v1/automation-projects/{automation_id}/invoke`。扫描预览读取和候选预览的创建、查询、确认按 [automation.py](services/automation.py) 中的 `scan-previews` 或 `selection-previews` 签名接口处理。动作、账号和资源来自服务器已验证绑定，不由浏览器注入。插件已真实启动才显示执行中。已受理调用遇到同实例互斥或资源暂忙时，按返回的 `waiting_for_resource` 展示等待，允许取消。每次等待默认最多 30 秒，执行与等待名额均满或等待超时应显示实际失败原因，不自动重试。
- 需签名的管理写请求只接受真实 MySQL 管理员会话和同源 Origin/Referer。Basic Auth 明确拒绝；服务端从会话生成私有 principal 并签名，浏览器 actor、roles、source、authenticated_by 和同名私有标记均不能覆盖。`control_plane_role` 只有 `admin`/`super_admin`，超级管理员专属操作只允许后者。
- 同一次浏览器动作重试时须沿用原请求 UUID。自动化执行等接口从请求头 `X-Browser-Request-UUID` 读取，AI 助手从 JSON 请求体的 `request_uuid` 字段读取。缺失或格式错误时明确报错。
- 插件接受响应保留 invocation_id、automation_id、status 与本次结果；轮询/取消必须核对调用和项目身份，隐藏页暂停轮询，终态停止。普通页面直接显示同步结果或明确失败，不创建空任务卡；Evidence 仅作安全文本渲染。
- 执行记录由 `services/automation_invocation_history.py` 经签名项目 `/invocations` 读取，仅打开输出或恢复曾打开的输出时请求；按真实来源、状态和 `invocation_phase` 恢复预览/正式阶段，不重放历史。输出使用完整快照替换，历史选择与当前活跃调用控制分离，取消始终绑定当前调用 ID；查看记录不回写调度运行事实。
- 精确 `scan_codes` 项目的 Console 手工入口固定为两步：首次点击只生成服务端 `dry_run` 预览，预览 Invocation 完成后只展示 Agent 公共投影中的日期、页数、记录数、待扫描数、批次数和失效时间；“确认执行”必须生成新的浏览器 UUID，并只向专用 Console 路由提交 `task_id=scan_codes` 与该公共 `preview_invocation_id`。确认响应不确定时保留同一 UUID 取回原调用结果，不能重复确认已消费预览；本次未知写事实保留，新的明确触发可创建新预览。浏览器不得提交 `dry_run`、Evidence、摘要哈希或运单集合；正式 Invocation 不再投影为新预览，任一过期、漂移、重复消费或治理关闭错误均显式阻断且不回退旧扫描链路。
- 自动化页按 `automation_id` 每个项目只有一个运行方式事实：Service V2 固定完全自动，页面只用普通用户可理解的文案只读显示“完全自动”，不提供运行方式切换，不展示运行模型、版本、Host API、服务 ID 或逐次审批，即使 Agent 中存在遗留漂移策略行也只接受固定全自动安全投影。权限意图与 `runnable/runtime_status` 分开投影；配置同步中禁止运行旧配置。

## 自动化项目与插件边界

- Webhook/Event 状态中的所有 `READY` 简称都必须解释为“持久注册与当前进程可信 `ServiceV2ManagedIngress` 绑定同时有效”的离线 backend；未绑定调用返回 `PROJECT_RUNTIME_PROJECTION_STALE`。该状态不代表公网入口、外部事件源或可靠投递。
- Agent 的 `/internal/v1/automation/plugins/catalog` 是动作包与项目实例的运行权威。自动化列表成员只来自 Agent Catalog 实例与持久化定时行，静态工作流元数据只提供文案/排序，禁止在 Catalog 不可用时补出虚拟项目卡。目录返回的 `hidden_automation_ids` 只包含真实持久化、当前发行明确排除的身份，Console 不维护第二套隐藏名单；同 ID 合法碰撞仍保留为阻断卡。任一原始实例被规范化丢弃时整个 Catalog 投影失败关闭，不得静默显示部分列表。任何持久化定时行若无法关联到已安装实例，Console 只能显示普通用户可理解的“扩展信息缺失”阻断提示，禁止运行和配置。迁移 064 已删除旧 V1 工具定时行（如旧 R7 到达/发车打卡），定时表只剩 `automation.*` 插件行。
- `/automations` 是插件和自动化的唯一日常入口，统一承载 Catalog 列表、安装、升级、启停、手动执行、取消、定时、运行输出、插件专属设置和按 `automation_id` 卸载。侧栏不得出现“扩展中心”；`/extensions` 与旧详情 GET 只重定向到自动化及对应插件筛选，旧生命周期 POST 返回 410。两者继续复用同一个 Agent Catalog、实例仓储、包目录和生命周期状态机，不新增第二套管理面。自动化页只列功能插件，不再显示“功能插件 / 财务 / 客服”分类标签。财务/客服“数据源”页与采集器类插件已随迁移 102（2026-12-04）删除。查看仅对真实非 legacy MySQL `admin/super_admin` 开放，写操作只允许 `super_admin`；浏览器不得获得包路径、原始 Manifest、凭据或内部资源标识。

- 自动化侧边栏点击后必须立即更新选中态并显示可访问骨架，不等待 Agent、账号、权限或飞书请求完成。侧栏及整页打开都先返回 `automation_loading.html`，由 `static/automation_loading.js` 请求同地址的实时列表（整页首读内联同一份发布资产，局部导航加载外部脚本），按管理员身份、角色及查询条件合并并发读取，禁用历史目录回填。目录或任务数据库失败时隐藏数量与空状态，阻断操作并按只读重试规则恢复。账号和权限外部读取限时 3 秒；真实页面完成后替换骨架。折叠卡片使用延迟渲染，页面隐藏时运行轮询至少退避到 5 秒。安装、升级、启停、卸载和显式资源刷新仍必须立即清缓存。卡片只按当前 Invocation 的真实启动、执行、核验和终态显示；区分等待资源、正在执行、已取消和失败，按原 Invocation 跟踪，不创建持久队列。插件卡片不得恢复“任务怎么运行”“允许从哪里启动”“数据从哪里读取、保存到哪里”等统一业务表单；插件业务字段只在该实例设置页出现；账号引用和平铺常用参数可使用宿主简单设置，Console 卡片只保留执行、取消、启停、定时、权限、状态、输出、升级和卸载。
- 业务账号和问题件页首次 GET 先返回加载界面，随后同地址携带 `X-Boyi-Account-Page: 1` 读取完整页面。该标记只选择响应内容，鉴权仍逐次执行。目录失效或读取失败时不得显示旧账号、伪造空列表或开放写操作。
- 自动化首屏把账号快照放入工作线程时，必须先从当前 HTTP handler 捕获真实 MySQL 管理员 principal 并显式传入 Agent 请求；不得依赖工作线程继承请求上下文，也不得在 principal 丢失时把正常账号误报为不存在。
- 安装与升级只允许同源、真实 MySQL `super_admin` 会话。卡片上“升级”打开升级弹窗，拖入或选择 ZIP 后点“确认升级”直接提交（同一文件重试沿用同一请求 UUID），不再单独提供“选择更新包”按钮。自动化页右上角“安装扩展”支持点击或拖入 ZIP，先以 `package/request_id` 无副作用检查，再以同一 ZIP、稳定请求 UUID 和闭合 intent 安装；Service v2 intent 精确只含 `instance_name/permissions_confirmed`，不得提交通用配置、账号、资源、入口、定时、项目 ID、设备、Manifest、摘要、路径、服务或操作。安装后创建默认停用且未配置的独立实例；重复安装同一版本生成互不影响的实例。升级、启停和卸载只作用于路径中的精确 `automation_id` 并使用 CAS；最后一个引用卸载后才清理共享包和隔离环境。
- Service v2 业务设置不再由自动化卡片统一渲染账号、入口、数据来源或保存位置。Manifest 可选声明固定 `settings_ui.entry=settings/index.html` 和 `bridge_api=1.0.0`；账号引用和平铺常用参数可使用宿主简单设置页；复杂必填配置或资源角色仍需专属设置页。点击“设置”进入 `/automations/{automation_id}/settings`，包内页面运行在无 `allow-same-origin` 的 sandbox iframe，CSP 禁止外网、顶层跳转、弹窗、下载和非包内资源，只能经会话绑定、来源校验的 `postMessage` 桥读取自身配置、脱敏账号状态、脱敏飞书目录并保存不透明引用。插件设置 CAS 只更新配置/绑定且保留定时；Console 调度 CAS 只更新时间计划且保留插件设置。目录投影提供当前定时的 `schedule_sha256`；卡片以 `data-project-schedule-sha256` 携带摘要，保存时作为 `expected_schedule_sha256` 回传，并与配置版本一起校验 CAS。只改“每天指定时间”的时间点由 Agent 直接保存、不切换插件代次，成功后以服务端返回的最新摘要作为下一次比较基准。卡片标题行的定时开关拨动后立即走同一保存接口（连同设置面板中尚未保存的时间），结果显示在卡片摘要；明确拒绝时开关拨回原位，结果未确认时保留开关并要求用同一请求点“保存定时计划”重试；不可保存的卡片开关为禁用态。
- Catalog 的 v2 字段只通过 Console 白名单投影：`runtime_model/plugin_api/active_version/target_version/dependency_state/provided_services/blocking_reasons/entrypoint_kinds`。只接受明确的 `SERVICE_V2`；缺失或其他运行模型一律标记为 `UNSUPPORTED` 并阻断运行、启用和生命周期操作。必须分别显示依赖阻断、需要配置、账号未登录和写入结果未知，不能把 `BLOCKED_UNKNOWN_WRITE` 折叠为普通异常；不投影快照、Provider 内部标识或其他原始字段。入口按规范 contribution ID 与 Agent 提供的 `entrypoint_kinds` 映射展示和保存，浏览器只回传选中的 ID 列表，最终子集仍由 Agent 项目合同校验。手工执行只向 Agent 提交所选 console `contribution_id`，不得让浏览器指定服务名、操作、账号或运行参数；治理区只读显示完全自动和“审计不是审批”。
- Service v2 的运行入口归一化额外只消费 Agent 白名单 `active_contributions` 与 `contribution_projection_state`；状态只接受 `ACTIVE/STALE/INACTIVE`，每条 active 记录只接受 `contribution_id/contribution_kind/generation/phase/backend_status`。Manifest 声明的 `entrypoints/entrypoint_kinds/enabled_entrypoints` 继续用于设置展示；实际 `console_entrypoints` 与 `enabled_console_entrypoints` 只从当前 committed generation 的 exact `COMMITTED/READY` Console 记录派生，已启用入口种类可同时安全展示 Console/Scheduler/Feishu/Webhook/Event 状态。Feishu、Webhook 与 Event contribution 绝不进入浏览器手工调用清单；Webhook 的 `managed_webhook_router READY` 只表示无网络宿主 Dispatcher backend，Event 的 `managed_event_dispatcher READY` 只表示 `durable=false`、接受前可能丢失的离线 best-effort backend，`durable=true` 仍为 `CAPABILITY_UNAVAILABLE` 且不得降级。二者都不表示公网或生产入口所有权。缺字段、重复或跨代的记录只关闭对应入口，未知状态或 stale/inactive 则关闭整组运行入口。真实 event source、payload/version、Outbox fan-out、ACK/retry/dead-letter/replay、跨进程仲裁、数据库迁移、部署和生产故障注入仍为 `PRODUCTION_GATED`。此规则不改变 runtime events、Outbox、Host `event.publish`、Webhook 或 Feishu，也不允许插件提供或注入自定义 HTML/CSS/JavaScript 前端。
- TASK-EXT-010 的 `waybill_entry.actions/validators` 只挂载本地博益手工录单 frame `/ocr/boyi/frame`，不进入韵达/融辉跨域原页。`_render_document` 只消费 Agent 的 `{slot,handle,title}` 安全投影；模板只使用固定 Host HTML/JS/CSS，title 经 Jinja autoescape，动态反馈只经 `textContent` 写入，绝不解释插件前端。动作按钮的浏览器 POST `/waybill-entry/extensions/{slot}/{handle}/invoke` 必须同源、具有真实 MySQL 管理员 Session，header `X-Browser-Request-UUID` 与 body UUID 一致，body 精确为 `{request_id,waybill}`；19 个字段从 `shared.waybill_entry_extensions` 导入传入 Jinja，JavaScript 不复制业务字段表，也不提交项目、service、operation、effect、账号、资源、Actor、角色或任意 args。validator 不在客户端作为保存门禁：`_handle_manual_waybill` 在实际 `apply_manual_waybill` 前从同一 POST 的 19 个 `field_*` 构造闭合 draft，以服务端 UUID 和签名 principal 调 Agent `/validators/invoke-active`；invalid、不可达、超时、畸形响应或 active 集合漂移都显式阻止本次，稳定空集合才恢复核心原生保存。GET 投影失败只影响展示，不会被旧 DOM 当作 validator 集合。只允许 `read/compute`，无数据库迁移；真实外部写、生产数据库、真实 TMS/飞书和部署继续 `PRODUCTION_GATED`。
- 插件主状态与代际协调状态合并显示：`INSTALLED/ENABLED/DISABLED + STABLE` 可启用、升级或配置；准备、等待依赖、切换、排空、未知写隔离和错误状态禁用运行。停用保留精确 CAS 入口；已停用的失败实例可经服务端核验无活跃调用、未知写及依赖占用后卸载，不能用卸载绕过未核验写入；卸载撤销完成且协调状态 STABLE 后可重试卸载，仍走原 CAS、受保护写检查及精确清理入口，排空中与未知写状态不开放重试。
- `BLOCKED_UNKNOWN_WRITE` 项目只显示写入结果未知并保持隔离，Console 不提供核验或恢复操作，也不把 `UNKNOWN` 显示成成功。
- 项目设置统一通过 `PUT /internal/v1/automation/instances/{automation_id}/configuration` 原子保存 `config/account_bindings/resource_bindings/enabled_entrypoints/schedule/request_id/expected_project_configuration_version`。`enabled_entrypoints` 允许签名清单任意子集和空集；高级设置以标准 switch 独立控制系统定时、后台手动、飞书消息和外部验签请求。关闭定时保留时间配置但不注册 Job，关闭后台时执行按钮必须明确显示入口已关闭。Console 可转发最多 96 个规范时间点；保存后必须区分 `ACTIVE/DISABLED/ENTRYPOINT_DISABLED/BLOCKED_GENERATION/REFRESH_FAILED`，后两种保留原请求 UUID 供精确重试，不得把“配置已落库”误报成“运行中定时已生效”。
- 后台账号页允许当前 Console 超级管理员创建/撤销飞书身份绑定码，生成时选择所属人员；页面不得展示 `open_id/chat_id`。绑定后飞书按所属人员的身份（机器人组）实时生效；人员有后台账号时随该账号启停，账号为超级管理员时飞书也是超级管理员。
- 插件只安装动作并声明可用的调度类型，实际定时属于系统项目配置，不属于 ZIP 或 manifest。安装完成后才在自动化卡片设置 `none/daily_times/startup`；同一插件的多个 `automation_id` 实例可各自选择账号、资源、定时和权限。
- 自动化页不再渲染顶部账号登录绿点、登录态 popover、凭据表单或账号管理快捷入口，也不再探测旧 TMS session 接口；旧 `/automations/*-session/*` 和 `/automations/session-context` 不得路由。凭据和登录态只在侧栏“业务账号”模块管理；项目卡仅从 Agent catalog 的 `account_bindings` 显示业务账号池下拉，不回显凭据、不选默认/首项。未选、停用或 session 失效必须阻断运行、启用和完全自动。
- 每日应签 V2 的账号角色为 `daily_sign_r13`（必填，读取该 R13 账号所属站点范围和应签清单）与 `daily_sign_tms`（可选的历史融辉配置，当前运行不调用）。账号都只取项目当前绑定，后台改绑后下一次运行生效，不固定账号或站点。
- 资源池投影只允许 `resource_id/name/kind/status` 四个字段，Token、表格 ID、读写范围、文件路径、配置哈希/版本及原始配置不得进入 Console 或浏览器。飞书资源只显示 Agent 按当前文档名与工作表名解析的实时名称，不使用 Console 静态业务别名或内部资源 ID；改名随服务端短时缓存刷新。项目卡按签名 manifest 的 resource role 与 kind 精确生成候选，已有选择也必须重新核验可用性；不默认选择第一项。资源池不可用、descriptor 多/缺字段、必填资源未选、已停用或 kind 不匹配时，原卡显示阻断原因并 fail closed。
- Console 自动化服务按职责拆分：`services/automation.py` 保留任务投影、运行控制和页面组合，纯 preview 合同、字段校验和调度分组 helper 位于 `services/automation_preview_support.py`；`services/automation_projects.py` 维护项目权限只读投影、插件目录和项目配置；`services/automation_plugin_management.py` 维护 ZIP 上传、实例生命周期和设置桥，并由 `AutomationServiceMixin` 组合复用；`routes/automation.py` 是当前插件生命周期入口，`routes/extensions.py` 只保留 GET 重定向与 POST 410。原 `services.automation` 的公共导入保持兼容。

`scheduled_tasks`、`workflow_resources`、`waybills` 和 `boyi_waybills` 的结构由 Agent 发布迁移统一管理；Console 只做业务读写，不在启动或请求路径中建表、改表或忽略迁移错误。前两张表必须通过 `shared/runtime_repositories.py` 访问。

迁移 `014` 等历史迁移只作建库记录，不能作为免审授权；外部写的未知结果不能显示为成功。

Console 保留 `ThreadingHTTPServer`；`app.py` 只保留服务组合、HTTP 生命周期、认证门禁和请求分发。认证、自动化、监控/财务、客服、回单/运单、TMS 代理、OCR 文档业务分别维护在 `services/` 的领域 mixin 中，路由识别维护在 `routes/`。所有 Console 运行时表均由 `../agent/migrations/` 统一创建，`database.py` 只验证和读写。

`config.py` 是无副作用配置解析模块；只允许 `runtime_config.py` 被 `app.py` 服务入口调用一次来加载本地开发环境。测试或库模块导入时不得读取 `.env`、建运行目录或连接数据库。

## 修改入口

- “智能模型”里的[快速处理统计](../docs/identity_and_unified_chat.md#运输快捷查询与耗时)仅限超级管理员。只读 `GET /settings/llm/performance` 经 `services/turn_performance.py` 按渠道和时段聚合已有对话记录。严禁返回原话或个人信息，未记录的模型费用不可推算。

- “智能模型”打开页面只读状态。超级管理员点“刷新状态”通过同源 `POST /settings/llm/balance/refresh` 查询当前 DeepSeek 余额，显示结果、暂停或恢复原因。候选版本的模型列表刷新与兼容性测试独立。
- HTTP 表单、JSON、重定向和响应压缩统一在 `services/http_io.py`，同源写校验只在 `services/auth.py` 定义。全局模型设置使用显式注入的 `LLMSettingsService`。运单列表只读分页和全筛选金额异常数，完整金额汇总仍由 `DocumentRepository.search_waybills` 提供。

- 改首页、模块页、公共导航、页面文案：
  - `app.py`
  - `navigation.py`
  - `templates/base.html`
  - `templates/portal.html`
  - `static/style.css`
- 改实时消息监控大盘：
  - 页面和正文列表交互在 `templates/portal.html`、`static/monitoring.js`，代理与路由在 `services/monitoring_finance.py`、`routes/monitoring.py`
  - Agent 聚合入口在 `../agent/agent/tms_runtime/monitoring.py`，平台协议分别在同目录 `monitoring_ronghui.py`、`monitoring_yunda.py`
  - Console 只代理分类汇总、SSE、每页 20 条正文和服务端详情链接，沿用超级管理员权限；只提交来源、分类与页码，不保存第三方凭据或正文到数据库。未知数量显示“—”，不同分类口径不重复相加，概览用 `static/live_read.js` 调度实时 GET，SSE 仅保留给已有调用方。失败清空对应数据，2、5、15 秒重试后每 60 秒检测，401/403 停止，禁止重放写操作；刷新和查看正文不标已读、不处理工单。账号范围与登录初始化见 [消息监控说明](../docs/monitoring_messages.md)
  - 问题件（融辉、韵达）可在消息中心点“回复”就地回复（用户 2026-11-27）：条目带的 `reply` 标识（平台、业务账号、编号、方向、单号、状态）原样交给客服页同一个 `/customer-service/problems/reply`，由业务账号提交并核对原平台，权限与客服页一致；回复框在 `static/monitoring.js`（`renderDetail`/`sendReply`），样式在 `templates/portal.html`。
  - 工单、投诉、申诉、代取件、调拨件、仲裁条目的原页按钮（用户 2026-11-27）：条目 `actions` 由 Agent 按 `shared/original_page_actions.py` 生成，`static/original_page_actions.js` 渲染原页同款表单（含联动下拉、图片格；客服页为对话框，消息中心经 `openInline` 挂到卡片内），提交 `/customer-service/process`、读取 `/customer-service/lookup`（`services/customer_service.py` `_handle_original_page_action` 只转发平台、业务账号、按钮与对话框内容）；附件选择在 `static/original_page_attachments.js`。清单见 `../docs/original_page_processing_inventory.md`。
  - 消息卡与卡片内原位展开（frontend-spec 70，2026-12-01）：消息流浅底、白底卡片（不再整卡标色），每张卡为 状态/平台（韵达 `#B7862B`、融辉 `#3C6597` 色点）/ 未读红点 / 时间 / 展开箭头 + 标题 + 正文 + 运单上下文 + `稍后 → 更多 → 深色主操作 → 原页`。点主操作或卡片空白处，处理区在该卡 `[data-inline-detail]` 内展开；同一时间只展开一条，Esc/“收起”收起并把焦点还给触发按钮，不锁页面滚动、不弹窗、不开抽屉或新页。问题件复用 `ProblemReplyForm`，其余复用 `OriginalPageActions.openInline`（投诉 `ComplaintForm`、仲裁 `ArbitrationForm` 同一 `frame` 挂载入口），字段、校验与请求不变；直接确认的动作（撤销、接单等）在卡内确认区显示原页确认语。收起时销毁表单、草稿保留（含网络中断时的同一请求 UUID）；展开期间列表不重绘。“稍后”只在本页把条目排到末尾、刷新后恢复，不改原系统。韵达仲裁状态按原页图例上色（2026-12-01）：Agent `monitoring_yunda._arbitration_item` 给出 `status_tone`（退单/中心不受理 `danger` 红、结算审核通过 `success` 绿）与 `large_amount`（金额>5000，卡片另加橙色“罚款金额>5000”标签），页面不自行判断状态。问题件展开时经客服页同一 `/customer-service/problems/detail` 只读读取一次附件（2026-12-01），缩略图经 `/customer-service/problems/attachments/preview` 显示，点缩略图直接弹窗看大图（2026-12-04 用户定，不再在卡片里往下展开；弹窗可上一张/下一张/方向键、原图，Esc 或点遮罩只关图片、卡片仍展开），失败写明原因可重试且不影响回复；附件解析规则在客服页与消息中心共用的 `static/problem_attachments.js`。分类工具栏（新增投诉/新增申诉/韵达接单）收成标题栏“新建”菜单，表单在消息流顶部 `[data-monitoring-create-panel]` 展开。浏览器回归见 `tests/test_monitoring_all_tab_browser.py`。
  - 首页不再展示应签统计，也不请求或定时刷新 `/monitoring/daily-sign`；应签明细直接在现有飞书表查看。首页仅保留消息与工单统计、来源分类和正文刷新，后端原有应签接口与每日应签插件不受此页面调整影响。
- 改后台登录、管理员账号、会话 Cookie：
  - `app.py`
  - `database.py`
  - `config.py`
  - `templates/login.html`
  - `templates/admin_accounts.html`
  - `templates/base.html`
  - `static/style.css`
- 改自动化页 UI、表单结构、保存交互：
  - `templates/automation.html`
  - `services/automation.py`
  - `services/automation_projects.py`
  - `services/automation_project_contributions.py`（只负责 Service v2 exact active contribution 白名单归一化）
  - `services/auth.py`
  - `routes/automation.py`
  - `static/style.css`
- 改自动化页的插件安装、专属设置和生命周期入口：
  - `templates/_automation_extension_install_dialog.html`
  - `templates/automation_plugin_settings.html`
  - `static/extensions.js`
  - `routes/extensions.py`（仅兼容重定向/410）
  - `routes/automation.py`
  - `services/automation_plugin_management.py`
  - `static/style.css`
- 改业务手册模块（机器人 Agent 层，一级菜单 `/handbook`）：`templates/handbook.html`、`static/handbook_common.js`、`static/handbook.js`、`static/handbook.css`、`services/handbook.py`、`routes/handbook.py`。界面按 `frontend-spec` 52–58（2026-11-19 起全部功能接通后端）做成工作台：说明条目为列表（全部/待处理/草稿筛选、查看已作废）＋编辑（写作提示、版本历史）＋AI 编译结果三列（五步状态条、歧义按候选答案确认并记录确认人、试跑、开发需求不阻塞、阻塞项常驻）；确认歧义并试跑后由编辑“提交审核”，超级管理员在单独的审核页（53：复述、歧义答案、将生效内容、试跑表、与线上版本对比、审核决定、版本历史、操作记录）通过并生效、退回修改（可写原因）或作废此版本，结果通知维护人；计算规则（2026-11-23 按 `frontend-spec` 59–69 改为六步分步式）：左栏“费用”列表 240（每个版本一行：费用名、版本、状态与一行进度；“＋ 新建费用”“从手册起草”、搜索，「⋯」批量设执行日期；作废的版本不列出（2026-11-23）），右侧工作区为页头（费用名、版本、状态、历史、「⋯」菜单）、步骤条、步骤内容和底栏；一条规则按 ① 起草 → ② 核对原文 → ③ 拍板 → ④ 试算 → ⑤ 日期与提交 → ⑥ 审核 一次只显示一步，打开草稿停在第一个没完成的步骤，后面没轮到的步骤只提示先完成哪一步；步骤状态全部由 Agent 返回的已保存版本推出（收费表行全部打勾、问题全部回答、规则内容改动后至少试算一次、执行日期、审核状态），不再有 4 个子标签、右侧“生效检查”栏和“作废 / 保存草稿 / 提交审核”三件套。① 起草：空草稿二选一“从手册起草”（`static/handbook_fee_draft.js`：选知识来源里的 PDF 和章节或页码，一次最多 8 页，Agent 只起草这一项费用并写回这份草稿；四段进度来自任务轮询，可取消；失败写明原因并可重新起草、换个范围或改手动填写；离开页面回来按 `/handbook/fee-drafts/jobs?rule_id=` 恢复）或“手动填写”，费用名称、“查看 / 修改规则结构”（参数表、积木树、互斥组与提醒、“高级：结构 JSON”）在这一步；② 核对原文：左边手册原页（`GET /handbook/fee-rules/source-page`，翻页、缩放、放大），右边按页分组的收费表（条件 / 金额两列，有变化、缺出处标记，“✓ 对”打勾、“改”就地展开该行的数字与出处），缺出处的行补页码后才能打勾，打勾后列表保持原滚动位置并选中下方下一条未核对行（2026-11-23），从现行版本复制来的草稿不变的行默认收起并沿用核对；③ 拍板：一问一卡单选，选“其他”须写做法，弱化的“添加问题 / 编辑问题”；④ 试算：参数表单按规则生成（`static/handbook_fee_form.js`，报价页共用），结果卡（金额、计算过程、“未生效 · 只供核对”）、分界试算表、试算过的场景可回填；⑤ 日期与提交：执行日期为唯一必填，生效范围说明与只读汇总，“提交审核”只在底栏并二次确认；⑥ 审核：超级管理员看提交内容与收费表后“退回草稿 / 通过并生效”（均二次确认），普通用户看到等待块与“撤回为草稿”，审核中前五步加锁只读；已生效版本不显示步骤条，只读概览（执行日期、适用范围、收费表、拍板结果）与“复制为新草稿以修改”（新草稿直接进第 ② 步）。所有修改停止输入约 1 秒后自动保存（底栏三态：已自动保存 / 保存中… / 保存失败可重试，没有“保存草稿”按钮），打勾和回答经 `/checks`，其余经 `/save`；两人同时改同一草稿时显示“这份草稿已被某人修改”与“载入最新”，不覆盖对方。「⋯」只列当前能做的：复制为新草稿、重命名、批量设执行日期、删除草稿（从未提交过的草稿，经 `POST /handbook/fee-rules/{id}/delete` 真删除，有操作权限即可）或作废此版本（仅超级管理员）。≤1280 宽时左栏收成抽屉（「☰ 费用」打开，点遮罩或选中后收起），步骤条横向滚动。Console `/handbook/fee-drafts/*` 只转发到 Agent `/internal/v1/admin/fee-drafts/*`（开始起草可带 `rule_id`，另有按草稿读最近任务与取消）；列表“批量设执行日期”经 `POST /handbook/fee-rules/effective-dates` 一次给多个草稿设同一执行日期（全部成功或全部不改，不影响核对和试算）；知识来源可逐条或全部标记已检查；试问有示例、最近试问（只在本浏览器记问题）、复制回答、用时与六步执行轨迹（由 Agent 按本轮实际动作给出）；权限标签、状态徽标、处理中/成功/失败反馈条与二次确认弹窗统一在 `static/handbook_common.js`，只读身份直接隐藏动作。浏览器回归见 `tests/test_handbook_browser.py`。入口 `/handbook`，页面按页签组织（计算规则 / 报价 / 知识来源 / 试问，“说明条目”收进“更多”（2026-11-22）；“计算规则”由 `static/handbook_fee_rules.js` 承载，Console `/handbook/fee-rules*` 只转发白名单字段到 Agent `/internal/v1/admin/fee-rules/*`；“报价”由 `static/handbook_quote.js` 承载，`/handbook/quote*` 只转发开单日期、费用、参数和运单号到 Agent `/internal/v1/admin/fee-quotes/*`（只需“业务手册”可见，按已生效版本计算并记录每次报价，内部使用）；“试问”由 `static/handbook_try.js` 承载，`/handbook/try` 只转发问题到 Agent `/internal/v1/admin/handbook-try`（`agent/agent/handbook_try_api.py`：按本人机器人权限、同一模型与知识库、只读动作、不执行插件不写入、状态与真实对话分开；只需“业务手册”可见）；“知识来源”由 `static/handbook_sources.js` 承载，`/handbook/sources*` 转发 Agent `/internal/v1/admin/knowledge-sources*`，列出文档、被引用情况与提醒，可立即检查、标记已检查）；旧 `/settings/llm/handbook` 只重定向。权限由 `shared/identity_routes.handbook_permission` 决定：身份“后台页面”的“业务手册”可见即可查看，可操作即可编写、编译、试跑、确认歧义、提交/撤回审核和暂停；审核生效、退回修改、作废版本、恢复生效和作废只允许超级管理员（Console 与 Agent 各自检查），页面只按身份隐藏按钮。Console 不判断编译结果是否合规，编译、试跑、确认歧义、审核、暂停/恢复/作废都转发 Agent `/internal/v1/admin/handbook/*`。回归见 `tests/test_handbook_console.py`。复核请求页（P4）仍在“智能模型”下 `/settings/llm/reviews`，仅超级管理员（`services/reviews.py` 自带检查）：`templates/reviews.html`、`static/reviews.js`、`services/reviews.py`，只转发同意/拒绝到 Agent `/internal/v1/admin/reviews/*`；身份管理的机器人写类能力新增“需他人复核”选项（`templates/identity_management.html`）。
- 改插件处理流程页（阶段 5，声明了 `flow` 的插件在卡片上显示“处理流程”）：
  - `templates/automation_plugin_flow.html`、`static/plugin_flow.js`、`services/automation_plugin_flow.py`、`routes/automation.py`
  - 仅超级管理员；Console 不判断流程是否合规，查看、AI 调整、试运行都转发 Agent `/internal/v1/automation/instances/{id}/flow*`，保存读取设置上下文后只替换 `config.flow`，经 `plugin-settings` 带配置版本保存。宿主简单设置的表单跳过 `flow` 字段（`automation_catalog_projection.plugin_flow_declared`）。回归见 `tests/test_automation_plugin_flow.py`。
- 改博益手工录单固定扩展槽、保存前校验或 Host 动作：
  - `templates/document.html`
  - `services/documents.py`
  - `services/waybill_entry_extensions.py`
  - `routes/waybill_entry_extensions.py`
  - `services/automation_project_contributions.py`
  - `services/automation_projects.py`
  - `static/extensions.js`
- 改业务自动化账号管理页、多账号登录态代理、任务账号绑定：
  - `templates/automation_accounts.html`
  - `templates/base.html`
  - `services/auth.py`
  - `static/style.css`
  - 账号管理页是凭据与登录态的唯一入口；自动化项目卡只选择并保存 Agent catalog 返回的账号绑定，不提供登录或凭据快捷入口。
  - 账号页周期轮询只用 `prefer_cached=1` 被动读取 Agent 登录态共享快照，不得携带强制刷新语义或触发外部校验；周期主动检查仅由 Agent 监控执行，飞书告警与后台展示必须消费同一结果。
- 改 OCR 工作区、上传、复核、模板：
  - `templates/document.html`
  - `services/waybill_printing.py`
  - `static/js/waybill_print_preview.js`
  - `ocr_providers.py`
  - `task_queue.py`
  - `template_store.py`
- 改货拉拉调度地图页：
  - `templates/dispatch.html`
  - `static/js/amap_route_utils.js`
  - `app.py`
  - `static/style.css`
  - 当前页面是 map-only 的路线、距离与可用运输方案比价工作台，不包含车辆档案、车队管理或真实派单流程。
- 改单号查询页：
  - `templates/tracking.html`
  - `routes/waybills.py`
  - `services/waybills_receipts.py`
  - 统一经 `call_business` 请求 Agent `/internal/v1/mcp/business/tracking_query`，按融辉 TMS、韵达、百世快运、专线分发展示。百世号段由 `shared/tracking_numbers.py` 统一维护，页面展示扫描网点、时间、类型和跟踪记录，签收与回单图片只对融辉和韵达开放；融辉 TMS 展示“扫描轨迹 / 运单详情 / 子单详情”三个页签，韵达在原页接口返回明确子单数据时展示子单详情；韵达的 `data_source`、`device_no` 只保留在接口数据中不展示
  - 融辉轨迹先以 `decrypt_masked: false` 查询并立即展示（主单轨迹只保留主单号自身扫描，子单扫描归入子单详情）；Agent 返回 `detail_masked=true` 时页面在后台再查一次解密收发货人（Agent 按原页“解密客户信息”的接口顺序：以快件跟踪页内运单轨迹子页面的 `authenticationKey/pageId` 调 `FIND_SITE_IS_SCAN` 校验当前登录网点 `IS_FLAG=1`（外层页 pageId 会被拒为“非法的请求”）后以 `isView=true` 重读 `getBillByCode`，不再启动浏览器），期间运单详情显示脱敏值与加载提示，失败显示原因与重试，不影响已显示的轨迹。浏览器本地只记最近 6 个查询单号，查询成功后同步地址栏单号
- 改监控查询（按单号看卸车录像；按日期看全天录像经 `GET /warehouse-monitor/video-link` 只签发入口，页面追加 `date/time`）：
  - `services/warehouse_monitor.py`、`routes/warehouse_monitor.py`、`templates/warehouse_monitor.html`、`static/warehouse_monitor.js`、`static/warehouse_monitor.css`
  - AI 查找货物由查询结果逐条签发绑定条码和真实扫描时间的 15 分钟入口，局域网独立服务校验后按需分析。普通回放签名不可启动分析。
  - 扫描时间只经 Agent `warehouse-scan-times` 读取；服务器不转发视频，只以 `WAREHOUSE_VIDEO_TOKEN` 为查询结果签发 15 分钟有效的 `WAREHOUSE_VIDEO_LAN_URL/open` 链接，录像由仓库笔记本在局域网内直连录像机播放，令牌不进入浏览器，未配置明确提示。权限 `warehouse.monitor`，详见 [监控查询](../docs/warehouse_monitor.md)
- 专线运单管理（迁移 115）见 [专线运单说明](../docs/line_waybills.md)。`/line-waybills` 由 `routes/waybills.py` 和 `services/line_waybills.py` 处理，单独校验 `line_waybills` 权限，财务写入还需财务操作权限。`/line-camera` 仅供一次配对取景。模板 `line_waybills.html` 与 `line_camera.html`，脚本 `line_waybills.js`、`line_camera.js`、`line_scan.js`。扫描不记账，NAS 两张图均回读校验后才算存档。
- 改专线分流公司维护页：
  - `templates/line_haul_contacts.html`
  - `line_haul_contacts.py`
  - `app.py`
  - `database.py`
  - `templates/base.html`
  - `static/style.css`
  - 页面入口为 `/line-haul-contacts`，数据写入 MySQL `line_haul_contacts` 表；支持搜索筛选、弹窗新增/编辑和从 Excel 三列粘贴导入；列表按公司分组（公司行显示站点数、最近更新时间、编辑公司名与复制），站点行可编辑、删除。公司改名走 `POST /line-haul-contacts/company/rename`（同名公司全部站点一起改），删除走 `POST /line-haul-contacts/{id}/delete`，都在弹窗中确认；不提供启用/停用
- 改已开单寄件运单查询页：
  - `templates/waybills.html`
  - `templates/base.html`
  - `app.py`
  - `database.py`
  - 按来源查询已开单运单。数据按平台分表，运行库 `waybills` 是联合视图，见[分库说明](../docs/database_domains.md)。页面支持关键词、日期、状态、来源、结算方式、派送方式、排序筛选、列设置、详情、打印、作废和轨迹；作废只对博益开单/OCR 开放，融辉、韵达寄件以原站为准，详情不显示作废按钮，服务端也拒绝其作废请求。空筛选默认不加载全表；状态优先显示 `scan_status`，缺失时显示粗状态。
  - 查询融辉、韵达寄件时，打开页面或页签先渲染等待状态（`data-waybill-live-pending`）。按日期查询先隐藏旧列表，经同源 `POST /waybills/source-refresh` 以真实管理员签名调用 `send-waybills-query`。无日期且无关键词时默认今天，最多查 31 天。Agent 逐账号核对覆盖范围，补查当日及未完整覆盖的历史日。完整返回后才用 `X-Requested-With: WaybillAjaxSearch` 读同一范围的列表。无权、失败、超时或不完整时说明原因，不显示平台旧行。博益开单和 OCR 直接读库。
  - 同时有日期和关键词时，在所选日期内筛选。只有关键词时先跨日期查库，再按当前页未签收且未作废的融辉、韵达运单逐日核对，沿用所选来源。超过 10 个开单日或核对失败时保留已同步状态并说明原因，禁止把分散日期合成整段补查。
  - 仅合并来源和日期相同的并发请求，完成后不复用该响应。翻页、排序和改变每页条数只读库。地址栏同步查询条件，页签自动查询用 `replaceState`，修改或绑定平台单后按原条件重读。顶栏不再提供“刷新当前页面”按钮。详见[寄件查询](../docs/direct_waybill_query.md#console-查询与后台补查)。
  - 仅未作废的 `source=manual` 博益开单可修改，运单号不可变。编辑数据和历史按来源及 ID 读取；保存必须同源、真实 MySQL 管理员、具备 `waybill.write` 权限，且浏览器 UUID 与请求一致。新建与修改共用字段规范化和生效录单扩展校验；数据库事务核对原值指纹，更新实际差异并写入迁移 057 的修改记录。重复请求返回原结果，冲突明确拒绝；保存后刷新列表并重新打开详情，提示已打印面单需要重新打印。
  - 查询页使用紧凑标准表格、可键盘操作的运单号和手机摘要卡片；详情以发收货方、货物、真实费用、备注和按需加载的修改记录分区，不显示无来源的付款状态、内部备注或重复费用合计。博益开单的费用区只列录单字段（运费、中转费、保价金额、代收金额、结算方式），空值显示“-”；融辉/韵达只以本次来源 `recorded_cost` 显示“录单成本”，不复写中转费或用运费补成本；到付款与代收货款独立。映射与历史修正见 `../docs/direct_waybill_query.md`。
  - 未作废的博益开单可在详情“平台运单”处绑定一张融辉、韵达或百世运单（迁移 059 的 `linked_platform/linked_waybill_no`）。`POST /waybills/{id}/platform-link` 与修改共用同源管理员、`waybill.write`、浏览器 UUID 一致和请求幂等规则，并以操作人看到的原绑定做 CAS；绑定变化写入同一修改记录。已绑定的运单在列表和详情的“轨迹”使用平台单号并传 `provider`；“轨迹”以控制台内部页签打开物流跟踪（保留查询页签），跟踪页签已打开时按新单号重新查询；百世绑定单同样实时查询，已知寄件来源或绑定平台优先于单号格式。寄件运单查询（全部来源与“博益开单”来源筛选共用同一子查询）中，已绑定融辉/韵达的未作废博益单，状态与路由扫描文字取自该平台运单表中唯一且未作废的同号记录（`database.py` 的 `_boyi_linked_route_columns`），状态筛选同样按此口径；平台单未入库、同号多条、平台单已作废或绑定百世时保留博益自身状态，并分别显示“未入库/单号重复/单已作废/百世状态未接入”提示，不任取一条。
- 改统一回单管理页：
  - `templates/receipts.html`
  - `templates/base.html`
  - `app.py`
  - `database.py`
  - 页面入口 `/receipts` 使用本地 `receipt_records/receipt_attachments/receipt_audit_logs`。不选日期时默认过去 7 天（含今天，2026-12-03 用户定，原为只查今天）。查询走普通 receipts-query，审核走 receipts-audit 直接业务动作；独立读回核验成功后才更新本地审核状态，未知结果不得伪造成功。不创建旧 Command/Run 或隐式写 iframe。
- 改回单客户共享（规格 ⑩a/⑩b，对外页面 ⑩c 由独立共享服务承载）：
  - `templates/receipt_shares.html`、`static/receipt_shares.js`、`static/receipt_shares.css`、`services/receipt_shares.py`、`routes/receipts.py`
  - 入口 `/receipts/shares`，回单页卡头“客户共享”按钮只对持有 `receipt.share` 权限（`shared/identity_permissions.py`，可在身份管理中分配；超级管理员自带）的账号显示；应急 Basic Auth 明确拒绝。
  - 规则在 `../shared/receipt_share.py`，共享空间归属、审核与可见清单统一在 `../shared/receipt_share_space.py`，SQL 只在 `../shared/receipt_share_repository.py`；页面不自行拼文件名，命名示例经 `GET /receipts/shares/naming-example` 由与真实下载相同的函数生成。客户规则按六组运单业务字段或整单任一字段匹配，每条都可选等于、包含或正则匹配。按来源校验可用字段，品名、包装和件数的“等于”逐行比较。试算和保存共用匹配查询并验证正则语法。“客户与规则”弹窗可查找发货人并试算匹配运单数。
  - 链接码由部署期共享配置文件中的密钥推导（`RECEIPT_SHARE_TOKEN_SECRET`，文件路径见 `../shared/receipt_share_settings.py`），库里只存链接码与访问码的摘要；未配置密钥时不能生成或复制链接。访问码另以链接密钥派生的密钥加密保存（迁移 079），“复制”连同访问码一起复制；对外服务只比对访问码摘要。有效期 1–3650 天或长期有效，续期同样可选。新访问码至少 8 位并混合三类字符（`shared/receipt_share.py` 统一校验与随机生成）。全站 `appearance: none` 自 2026-12-03 起不再作用于复选框、单选框（此前会让它们不可见，本页曾单独恢复 `appearance: auto`）。
  - 写请求要求真实 MySQL 后台账号、同源、`X-Browser-Request-UUID` 与请求体一致；生成按请求 UUID 幂等，停用／启用／续期／重置按 `record_version` 做 CAS 并写 `receipt_share_events`。生成、启用、续期后经签名请求让 Agent 立即刷新该链接，失败不影响保存（每日定时仍会刷新）。
  - 后台共享空间 `services/receipt_space.py` 使用内部链接编号，按当前客户规则核对运单。人工上传和移出只影响本链接，禁止删除原档或跨链接展示。迁移 143 与[共享说明](../docs/receipt_share.md)配套。
  - 回归：`../tests/test_receipt_share_console_mysql.py`（真实 MySQL）、`tests/test_receipt_shares_browser.py`。
  - 对外客户页（⑩c）是独立进程 `receipt_share_server.py`（`receipt-share.service`，`127.0.0.1:8766`，模板 `templates/share_public.html`）：不导入 Console 代码、不加载 Console/Agent 环境，只读自己的 `public.env`；只有 `/r/{链接码}` 路径，其余 404。边界、部署期配置与上线顺序见 [客户共享说明](../docs/receipt_share.md)。发布脚本不会重启它，改动后需手动重启。
- 修改财务模块时先核对[公司账套与业务导入](../docs/finance_books.md)，页面权限和账套岗位权限须同时满足。
  - 「韵达对账单 → 分部对账」用 `services/finance_yunda_branches.py` 和 `static/finance_yunda_branches.js`。读账和分部导出须核验账套，读取原站与登记须有分配权。导出仅含所选分部已核数据，见[操作手册](../docs/finance_books.md#韵达分部对账)。
  - `templates/finance.html`、`static/finance.js`、`static/finance.css`
  - `routes/finance.py`、`services/finance_ledger.py`（总账接口）、`services/monitoring_finance.py`（`_render_finance`）
  - 规则全部在 `../shared/finance/`：Console 只经 `FinanceRepository(self.repository.connect)` 读写，不在页面或服务里写总账 SQL。
  - 侧栏入口由 `navigation.py` 按岗位分组。财务账簿的凭证、业务数据导入、查账、报表、期末处理和账套设置见 `static/finance_books.js`。开单确认、出纳日记账、资金对账、固定资产和工资管理分别进入对应页面。
  - 凭证日常（财务第①期，2026-12-05，迁移 103）：凭证列表、仿纸凭证录入（键盘）、审核/取消审核、整理断号、模板、A4 一页两张打印与期初余额页签在 `static/finance_vouchers.js`（`finance.js` 经 `root.financeApi` 提供共用工具）；打印用 `static/table_pdf.js` 的 `BoyiTablePdf.fromImages`。规则（保存即记账、审核与自审、修改删除、断号、期初）全在 `../shared/finance/gl/`，页面不判断；细则见 `../agent/docs/finance_module.md` “第①期：凭证日常”，界面规范见 DESIGN.md §7.1。浏览器回归 `tests/test_finance_vouchers_browser.py`。
  - 期末结转与结账（财务第②期，2026-12-05，迁移 104，照好会计）：脚本 `static/finance_close.js`。“期末结转”有系统模板／自定义结转模版两个页签，勾选或全选后点“测算金额”（`GET /finance/transfers?month=&ids=`），有金额的卡片“生成凭证”打开凭证弹窗（`finance_vouchers.js` 的 `openTransferVoucher`，日期固定月末、可改分录，“保存”才经 `POST /finance/transfers/generate` 入账，关掉不保存）；模版“规则设置／编辑／删除”与“新建模版”只给超级管理员（`/finance/transfer-templates`）。“结账”页先“马上检查”，按 `period_status.groups` 分五组显示“共有 N 项类目，其中 M 项有风险”（红色拦、黄色提醒，期末结转组可“去期末结转”），再出现“结账／不结账”；“检查设置”（超级管理员）改提醒项（`/finance/close-rules`）。凭证弹窗“冲销”改称“作废”，另有“标错／取消标错”（`POST /finance/vouchers/{id}/flag`），凭证列表可筛“标错”。金额、检查与能否结账全在 `../shared/finance/`，页面只显示。浏览器回归 `tests/test_finance_close_browser.py`。
  - 结账和反结账只允许超级管理员，检查全部在服务端完成，页面只显示检查结果；第②期起结账不再自动生成结转凭证。
  - 代账导出两种方式：
    - “导出 CSV”由浏览器导出当前表格；
    - “导出 Excel”调用 `GET /finance/exports/{kind}.xlsx`，由 `shared/finance/exports.py` 和 `xlsx.py` 只用标准库生成，不新增依赖。
  - 利润表可按网点、业务线拆分。
  - 出纳页面用 `static/finance_cash.js`，接口位于 `/finance/cash/*`。“出纳日记账”的“记一笔”生成待复核的出纳登记，由会计在“业务数据导入”中复核制证。“资金对账”中的“银行对账”分核对（两边勾选：自动核对、手工核对、取消核对、未核对流水逐行选择收支类型后生成待复核登记）、对账单（导入银行 Excel/CSV：请求体为原始文件，文件名在 `X-File-Name`、列对应 JSON 在 `X-Import-Mapping`，都 URL 编码，先 `file/preview` 看识别结果再 `file/import`；融辉预付款账户另有“读取融辉明细”，Console 经 Agent 只读 `platform-prepay-bills` 的 `detail` 读全后按同一套列对应导入；可删未核对的导入行）、余额调节表三块，底部列异常。“资金报表”有现金银行统计、流水查询、资金分析（页面自绘 SVG）。“设置”里新增资金账户、收支类型、核对设置（三者只给超级管理员，`shared/identity_routes`）和连接器来源。规则见 `../shared/finance/cash/` 和 `../shared/finance/imports.py`，浏览器回归见 `tests/test_finance_cash_browser.py`。
  - 固定资产（财务第④期，2026-12-10，迁移 106，照好会计）：脚本 `static/finance_assets.js`，接口都在 `/finance/assets*`。“固定资产”页签分资产卡片（按月看原值、本月折旧（未生成凭证的标出）、累计折旧、净值；新增、编辑（计提过或生成过凭证后只能改名称/规格/数量/备注）、变动（原值、部门人员地点类别、折旧参数）、清理（当即生成清理凭证）、撤销清理、删除）、变动·生成凭证（购入与原值调整选对方科目生成凭证、删除凭证、撤销最近一次变动）、折旧统计表（按类别或卡片）、明细账，另有“对账”（卡片 vs `1601`/`1602`）。计提折旧与结转固定资产清理是“期末结转”的系统模板（`finance_close.js` 的 `depreciation`、`asset_clearing`）。“设置”里的资产类别只给超级管理员（`shared/identity_routes`）。金额、能否修改/撤销全在 `../shared/finance/assets/`，页面只显示。浏览器回归 `tests/test_finance_assets_browser.py`。
  - 工资（财务第⑤期，2026-12-10，迁移 107，照好会计）：脚本 `static/finance_payroll.js`，接口都在 `/finance/payroll/*`。“工资”页签分工资表（选月份；没有就“新建本月工资表”，可复制上期；逐格录各工资项目、专项附加扣除和个税（空着用参考值，填了按申报数），“保存工资表”由服务端重算；“查看”看社保分项与累计预扣过程；“加入工资表”添加员工、“移出”去掉；已计提或已发放的锁定；已计提后“发放工资”选资金账户和日期生成发放凭证，“删除发放凭证”撤回）、员工（新增、修改、删除未进过工资表的，含本年启用前累计）、工资统计（按年、月份×部门）。计提工资是“期末结转”的系统模板（`finance_close.js` 的 `payroll_accrual`）。“设置”里的工资科目、部门、工资项目、社保公积金只给超级管理员（`shared/identity_routes`）。金额、个税、能否修改全在 `../shared/finance/payroll/`，页面只显示。浏览器回归 `tests/test_finance_payroll_browser.py`。
  - 辅助核算（财务第⑥期，2026-12-11，迁移 108，照好会计“辅助账簿”“多栏账”）：脚本 `static/finance_aux.js`。“辅助核算”页签有辅助余额表（选往来单位/网点/业务线/项目；对象×科目，可按科目筛选、显示本年累计；点对象保留筛选范围、点科目只查对应科目，“未指定”按科目查看）、辅助明细账、多辅助余额表（两类交叉，任一维度适用就列出）、多栏账（选上级科目，下级或末级科目各一栏），都可导出 Excel（`/finance/exports/{aux-balance,aux-ledger,multi-column}.xlsx`）；默认不含结转损益凭证，可勾“包含结转损益”；网点、业务线按凭证里写的值分组，没填归“未指定”。“设置”里的项目档案（编码空着自动编号，记过账的只能停用）有“财务”可操作即可维护（`/finance/projects`）。科目弹窗的“录凭证必填”网点/业务线/项目只给超级管理员，下级跟着上级，凭证页把必填项标“（必填）”并在保存前提示，服务端只检查人工录的记账凭证。金额与能否删除全在 `../shared/finance/auxiliary/`，页面只显示。浏览器回归 `tests/test_finance_aux_browser.py`。
  - 第⑦期（迁移 109–114）双辅助明细与 Excel 共用筛选条件，个人方案按登录身份隔离。存量卡片先试导再整批确认。现金流复核和每日提醒设置由后端核验超级管理员身份，见 `../agent/docs/finance_module.md`。
  - 第⑥期收尾（2026-12-12）：查询和 Excel 共用 `query_aux_report`。财务写入成功由 `financeApi.invalidateReports` 统一失效，辅助页只接受最新查询结果。损益按当月科目、网点、业务线、项目、往来单位组合结转，逐张确认并重新测算，凭证回填保留四位金额精度。任一组合未平拦结账，历史已结账差额只提醒。停用对象仅可由服务端核对整批一致后在系统损益结转中冲平。
  - 账单上传 `POST /finance/sources/{id}/files`：请求体是原始文件，不超过 20MB，文件名放在 URL 编码后的 `X-File-Name` 头里，同样要求同源请求和 `X-Browser-Request-UUID`。财务来源的新建和修改只允许超级管理员。连接器写的是插件，经 Agent `connector.boyi.finance_sources@1` 提交，Console 不运行连接器。
  - 开单确认、客户结算、批量制证及手机扫描按[账套手册](../docs/finance_books.md)执行。原站寄件只作走货依据，客户收入由人工确认。手机仅对已配对电脑传输，暂存、归档和交接须经后台复核身份。旧直记入口返回 `USE_DAILY_ORDERS`。运单业务原字段仍从 `/waybills/{id}/edit-data` 与 `/waybills/{id}/manual-update` 修改，财务调价按业务来源留痕并按差额制证。开单记账规则只允许超级管理员修改。
  - 权限由 `shared/identity_routes.py` 投影：
    - 查看需身份“后台页面”中“财务”为可见（`finance:view`）；
    - 制单和提交需“财务”为可操作（`finance:operate`）；
    - 作废凭证、改科目结构、改启用月和默认科目、改结转模版与结账检查设置只允许超级管理员。
  - 写请求必须满足：真实 MySQL 后台账号、同源请求、`X-Browser-Request-UUID` 与请求体 `request_id` 一致；修改类请求带 `expected_revision`。
  - 金额在浏览器中只按字符串和整数（万分之一单位）计算，不用浮点数。
  - 旧融辉账户收支工作台已随迁移 067 删除；财务/客服“数据源”页（`/modules/*/data-sources`）及 `module_data_sources.js` 随迁移 102 删除。
  - 后续分期见 `../agent/docs/finance_module.md`。
  - 表格栅格（frontend-spec 2026-11-20）：财务账簿各页签表格列距 24（文字距线 12）、每个列边界 1px `#e7e9ed` 竖线、文字左对齐，金额及其表头右对齐、空值显示「—」（同一凭证续行的日期/凭证号/状态用 `finance-cont` 留白）；科目余额表只在 3 个分组边界画竖线。列宽按实际字段内容分配，不照搬规格的演示列。
  - 派件账单的手工结算行由电脑、扫码共用 `static/delivery_manual.js` 和 `.css`，须人工核对后存入。可结算行允许双击改日期、重量、费用和到付，界面预览合计，正式金额由 Agent 复算。执行日期修改限超级管理员先查看影响。同日替换价格须另行确认。超级管理员可预览全部或指定司机的未付款派费，核对差额后确认重算，手填派费、手工补录、已付款和入账单据保留。
  - 财务「新湘对账」在 `/modules/finance/xinxiang`。页面、查询、进度和 Excel、PDF 下载统一要求 `finance:view`。入口由 `routes/finance.py`、`services/finance_xinxiang.py` 和 `templates/finance_xinxiang.html` 维护。预览、导出和系统直导复用同一结账单。直导和 Excel 补录另验账套分配权，导入后自动按单号拉取韵达扣退。账簿 `static/finance_xinxiang_import.js` 只读轮询进度，重新拉取用 `POST /finance/imports/xinxiang/refresh`。`shared/finance/xinxiang_sync.py` 校验逐票流水，人工复核后按通用流程制证。见[财务模块](../agent/docs/finance_module.md#新湘对账)。
  - 派件账单（`/modules/finance/delivery-bills`，2026-11-24，在韵达对账单下面）：`templates/finance_delivery_bills.html`、`static/finance_delivery_bills.js`/`.css`（复用对账单外壳与 `handbook_fee_form.js` 的参数表单）、`services/finance_delivery_bills.py`。Console 不计算、不写库：查询经签名 `GET /internal/v1/admin/finance/delivery-bills`，确认/撤销/派送费规则/设置先过 `_finance_write_body`（真实后台账号、同源、`X-Browser-Request-UUID`）再只转发白名单字段与同一请求标识；派送费规则与设置只允许超级管理员。口径与存储见 `../agent/docs/finance_module.md#派件账单邵阳大祥s站2026-11-24`。派送费规则弹窗（2026-11-26 改版）：顶部一行公式，每个在用版本一张卡片列出各段与“算出来”的金额，作废的版本收起；编辑表每段只填“到多少公斤”（起点接上一段、最后一段“以上”），用语为起步价／起步价含／超出单价，“算出来”经 `rules/trial`（不带重量）由 Agent 计算，页面不算钱；只有能操作财务的人看到编辑表。2026-11-26 起增值费与“其他收入”列取融辉结算明细（不再有“编辑增值费”），经融辉运单复核仍属自提等免派费方式的单派送费显示“—”，自提改派送按首次到货日选规则；“融辉结算金额”列表头的眼睛按钮可隐藏该列、汇总卡片里的融辉结算金额与差额及详情里的融辉分项，选择存浏览器 `localStorage`。2026-12-01 起可分给司机与生成司机结算单：表格加“司机”列和按司机筛选，勾选（已进结算单的单不能勾）后“分给司机”（选已有司机、写新名字新建或取消分配，`/finance/delivery-bills/assign`、`/drivers`），“确认所选”只确认其中能确认的；筛选栏“司机结算”弹窗左边司机列表（新增、改名、停用、看单独规则），右边该司机已确认未结算的单（勾选后“生成结算单”）、没确认的提醒和历史结算单（明细、导出 CSV、标记已付款；作废只允许超级管理员，Console `shared/identity_routes` 与 Agent 各查一次）；派送费规则弹窗顶部选“适用：默认 / 某司机”。2026-12-04 起每版派送费规则另有“算给司机的增值费”：从业务手册“计算规则”已生效的费用勾选，每项对应一个融辉结算类型（按名字自动填上、可改，候选来自 Agent 给的 `ronghui_types`），新增一版时一起提交 `value_added`，在用的版本卡片上“修改”（超级管理员）经 `POST /finance/delivery-bills/rules/{id}/value-added` 带版本号保存；没勾过的旧规则显示“沿用设置里的增值费结算类型”。司机结算只读库里确认时记下的金额，页面只按万分之一整数累加显示所选合计；可结算的单另列到付（2026-12-08，与结算单同一取法：确认时存下的融辉“派到付款”取反，只列出、不进应付），所选合计旁同时显示到付合计。结算单（2026-12-03）另列到付（生成时取每单确认时存下的融辉“派到付款”取反存入快照，迁移 099；只列出、不进应付，是否抵扣由人工决定；此前的结算单显示“未记录”），明细里“导出 PDF 结算单”生成“派件运费结算单”（`static/delivery_settlement_pdf.js` 拼内容、`static/table_pdf.js` 在浏览器排版成 A4 横向 PDF，带状态、合计、说明与司机签字／经办人／日期栏，任何状态都能导出），手机扫码页生成结算单后也可直接导出同一份；回归 `tests/test_delivery_settlement_pdf_browser.py`。浏览器回归见 `tests/test_finance_delivery_bills_browser.py`。2026-12-02 起有手机扫码分单结算页 `/modules/finance/delivery-bills/scan`（`templates/finance_delivery_scan.html`、`static/finance_delivery_scan.js`/`.css`，`services/finance_delivery_bills.py` 的 `_render_delivery_scan`）：摄像头连续扫主单条形码（本地 `static/vendor/zxing-library-0.23.0.min.js`，只认 Code 128/39），扫到有声音与闪绿提示，列表实时显示单号与派费，每单另分开显示到付（融辉“派到付款”取反，没有为 0）、派送费（自提单“自提不算”）、增值费（设置里的增值费结算类型，没有为 0），画面上的最新一单同样显示这几项（2026-12-03）；每单还有人工录入的“其他增值费”（金额＋原因，默认 0，算进应付，确认前可在手机扫码页或电脑账单页单的详情里改，转发 `POST /finance/delivery-bills/extra-fee`，迁移 098），选司机后依次调用现有 `query`→`assign`→`confirm`→`driver-settlements/candidates`→`driver-settlements` 生成结算单；不在账单、已分给别人、已结算、确认不了的单只列出来；“先保存”（2026-12-02）只分给司机并确认、不生成结算单。“刷新金额”（2026-12-03）：电脑“司机结算”弹窗与手机扫码页对已确认、没结算的单经 `POST /finance/delivery-bills/refresh` 让 Agent 按融辉最新数据重新确认（后来补申请的增值费等补上，其他增值费照旧），共用 `static/delivery_refresh.js` 列出前后变化。账单页筛选栏“批量单号”（2026-11-29）粘贴或上传单号后走只读 `POST /finance/delivery-bills/query`，只列这些单并按上传顺序，按运单号查融辉全部结算明细。以首次到货日选规则，缺到货记录时按有效“付派送费”的首次结算日计费。同票派费合计网点实收，司机只计费一次。页面日期只筛选到货运单，扫码、批量单号与刷新金额不限结算日期（口径见 `agent/docs/finance_module.md`）。浏览器回归（画布模拟摄像头、真 Code 128 像素解码）见 `tests/test_finance_delivery_scan_browser.py`。
  - 扫码分单页的「融辉派送费」只取 `ronghui_delivery_fee`，两种录入方式一致。其他平台费用在「明细」中按 `ronghui_types` 分列。重开草稿读取保存时的分项，缺失时不得用整票收入或司机应付代替。
  - 手机扫码和保存前查询均传所选司机 `preview_driver_id`。切换司机重新查询待分配单，忽略旧结果。显示计费日期、来源和适用规则日期，结算明细、CSV 和 PDF 同步标明来源。逐单核对预览与保存金额，变化时暂停。选司机不改派，确认仍须匹配真实归属。
  - 司机结算草稿由 `static/finance_delivery_bills.js` 管理，`static/finance_delivery_scan.js` 支持在同一司机下新建、续扫和切换草稿。两个入口共用 `static/delivery_draft_search.js` 和同名样式表，仅按单号筛选当前草稿的显示行，保留原勾选、合计和整份结算范围。手机操作区随汇总滚动。付款前修改通过退回草稿并重新生成完成，详见[财务模块](../agent/docs/finance_module.md)。
  - 司机结算可在确认前导出核对草稿。随当前司机、草稿或未分组的日期范围导出全部待填行和已确认行，搜索和勾选不缩小范围。Excel 由 `services/delivery_draft_export.py` 排版，含网点实结和「融辉费用明细」分表。按保存时的结算类型、金额、笔数、最近结算日和计入标记列示，未分组 Excel 查询按需加 `include_ronghui=1`。司机核对用 PDF 复用 `static/delivery_settlement_pdf.js`，不列网点收入。两者只读已保存的候选行，未填与零分开，司机应付只计已确认行，不生成结算单。
  - 侧栏“财务模块”是分组：财务账簿（`/modules/finance`）、融辉对账单、韵达对账单（`/modules/finance/{ronghui,yunda}-bills`，2026-11-18）、新湘对账、派件账单。对账单页 `templates/finance_platform_bills.html`、`static/finance_platform_bills.js`、`services/finance_platform_bills.py`：点“查询”经 `GET /finance/platform-bills/{platform}` 以真实管理员签名调 Agent 只读 `platform-prepay-bills`，按规格 ㉓a/㉓b/㉓c 与 rules 16 整理显示（值不改）：每行都相同的列提到账户栏，一级/二级合成双行单元格，金额统一千分位与两位小数，负数为扣减；表格按 2026-11-20 栅格整表左对齐、列距 32、列边界 1px 竖线、空值「—」；融辉统计按结算类型显示笔数（下钻明细总条数）、结算金额、占比、最近结算日期（下钻明细“结算日期”列最大值，与所选日期口径无关）与合计行，列名取平台原字段，预付款余额一条记录用 KPI＋字段网格；摘要条取平台合计或本次行求和，明细不做合计行；日期区间控件直接限制 31 天并提供近 7 天/近 31 天/本月；长列表不用页码（rules 7.7）：每批取 200 条，卡内滚动、表头固定，滚动到底自动续接下一批并追加，页脚写“已加载 N / 共 M 条”，续接失败保留已加载行并写原因；融辉统计结算类型一次全部显示（“已全部显示”）。金额占比按各类型金额的绝对值计算，页面与 CSV 共用一次四舍五入到一位小数的结果。空表不显示零合计，金额全为零时占比留空。缺失金额、类型或行数不符时停止汇总。多网点同类结算须先选择明细所属中心和网点；加载骨架、空、失败重试与无权限各有状态；可下钻与导出 CSV，不存库、不显示旧数据，失败显示平台原因。浏览器回归见 `tests/test_finance_platform_bills_browser.py`。取数账号只在 `../shared/finance/platform_bills.py`，浏览器只能选其中的账号；韵达下钻参数名只接受该文件的已核实字段。
- 改投诉/仲裁页（用户 2026-12-02，问题件处理的子菜单，入口 `/modules/customer-service/complaints`）：
  - `templates/complaint_cases.html`、`static/complaint_cases.js`/`.css`、`services/complaint_cases.py`、`routes/customer_service.py`。
  - 外观与问题件处理一致（用户 2026-12-03）：直接复用 `customer-service-*` 样式（筛选卡、“投诉/仲裁工作台”标题与总数、平台标签、表格与行按钮），“查询”“新增投诉/申诉”在页头 `page_actions`（查询按钮用 `form="cc-filters"` 提交）；`cc-*` 只作脚本与测试钩子，`complaint_cases.css` 只放本页列宽、状态徽标与展开行。手机上表格与问题件一样横向滑动。
  - 消息中心“投诉·仲裁”只计融辉四站被投诉和韵达仲裁，保留新建入口。独立投诉页另可查我方发起的投诉、申诉。`GET /customer-service/complaints/cases` 只转发日期（最多 31 天）、类别、状态（未完结/全部）与单号到 Agent `/internal/v1/admin/monitoring/cases`（`customer_service:view`），Agent 复用平台读取和条目（`monitoring_ronghui.search_cases`、`monitoring_yunda.search_cases`，条件为 `monitoring_window.CaseQuery`）；每次实时读原平台，读不到的来源写明原因、不显示旧数据。处理按钮用 `OriginalPageActions.renderButtons`（投诉 `ComplaintForm`、仲裁 `ArbitrationForm`），新增投诉/申诉用 Agent 给的 `create_actions`，提交仍走 `/customer-service/process`。韵达仲裁“全部状态”不传 `disposeState`（2026-12-02 原页只读核对）。打开页面不自动查询（2026-12-03 用户定），选好条件后点“查询”才读原平台。浏览器回归见 `tests/test_complaint_cases_browser.py`。
- 改问题件处理工作台（原“客户服务”，2026-12-02 改名并归入“运单业务”）：
  - `templates/base.html`
  - `static/console_ui.js`
  - `app.py`
  - `templates/customer_service.html`
  - `static/customer_service.js`
  - 页面入口为 `/modules/customer-service`；当前为客服系统专用工作台，第一版只接“问题件”闭环，差错、调拨件后续再接入。
  - 问题件工作台的主动发布在本人确认后上传图片，融辉最多 4 张，韵达最多 6 张且每张不超过 5 MB。Console 核对操作人、平台、业务账号、运单及图片回执，缺图不得只发正文，上传或登记结果不明时保留草稿、禁止重放。融辉收到的问题件仍只支持文字回复和原有业务选项。
  - 问题件的并发账号核对只合并相同签名身份及等待预算的在途只读请求，不共用强制刷新、回复和其他写入。核对失败时明确告知本次回复未提交。
  - 客服建议在重新打开时交由 Agent 核验复用。只有明确点“重新生成”才传布尔值 `force_regenerate=true`，保留手写草稿及结果未知的提交编号。
  - 客服 AI（阶段 1）：打开待处理问题件时 `/customer-service/problems/ai-suggest` 代理 Agent `/internal/v1/admin/customer-service/ai/suggest` 生成场景与回复草稿，处理框显示“AI 查到的情况”，草稿只在回复框为空时填入；回复仍由人经原有 `customer-service-reply` 直接业务接口发出，成功后 `_record_customer_service_ai_case` 调 `/internal/v1/admin/customer-service/ai/cases` 存为案例，失败只提示、不撤销回复。列表“AI 处理”列经 `/customer-service/problems/ai-status` 读取，失败显示“—”。Console 只转发问题件标识，不运行模型、不直接读写 `cs_*` 表。详见 `../agent/docs/customer_service/module_overview.md`。
  - 概览由 `static/monitoring.js` 渲染工单、问题件、投诉·仲裁、调拨件、公告五张卡片。点卡片按分类筛选，支持按全部、韵达或融辉切换来源。消息按时间倒序展示，“加载更多”读取未完分类的下一页。近 30 天仍待我方回复的问题件随问题件分类返回，同一平台的同一问题件只显示一次。页头“处理待办”沿用客服权限和问题件处理入口，复用两平台问题件合计，数量未知显示“—”。`shared.customer_service_ai.problem_needs_reply` 与客服页 `problemNeedsAttention` 的判断须保持一致。
  - 处理模板（阶段 3）：客服页“处理模板”弹窗经 `/customer-service/ai-templates`（GET）与 `/customer-service/ai-templates/{id}/review`（POST，approve/reject/retire/confirm）代理 Agent；只有“审核通过”可带修改后的回复模板与适用条件。处理框按模板生成时显示模板名称、版本与适用条件。页面不直接读写 `cs_templates`。
  - 授权自动处理（阶段 4）：模板卡片的“授权自动处理/取消自动处理”经同一 review 接口（`authorize`/`revoke`）代理，条件不满足时按钮禁用并显示原因；弹窗列出最近自动回复供抽查，“这条处理得不对”经 `/customer-service/ai-auto-replies/flag` 代理，Agent 立即取消该模板的自动授权。列表与处理框显示自动回复状态。
  - 页面默认保持紧凑查询条，外层展示关键词、平台、方向、更新时间日期范围、账号摘要、发布和查询；账号列表和轮询收在账号设置面板中，默认折叠；问题件页不提供声音提醒。
  - 问题件方向下拉只保留“发布给我的”和“我发布的”；前端统一传 `published_to_me` / `my_published`，由 Agent 按融辉/韵达各自原页入口映射，不再展示“收到/待处理、我登记的、韵达查询、韵达发布”等平台拆分选项。
  - 问题件处理弹窗只保留处理状态、回复内容和回复处理按钮；回复成功后必须立即在当前弹窗展示“已有回复”，不在弹窗内提供标记已读按钮。
  - 设置接口为 `/customer-service/problem-settings`，只保存融辉/韵达业务账号 `account_id` 和轮询间隔，不保存密码、Cookie、Token、SSO 参数或声音开关。
  - 客服问题件列表只有一个“查询”：用设置面板选定的账号经 `/customer-service/problems/live-query` 实时查询融辉/韵达原平台接口（Agent `customer-service-query`），不展示本地已保存快照，也不再提供“来源”筛选；实时行自带业务账号与原平台编号，AI 状态、建议与存案例都按（业务账号, 原平台编号, 方向）由 Agent 实时读原平台（2026-12-04 问题件只认原平台一个来源，不再补采集来源 `source_id`），新登记的件也有 AI 建议。“登录账号”列显示业务账号名称（`problem-settings` 返回的 `name`）。详情与明确的标记已读/回复/发布/附件操作经签名 `/internal/v1/mcp/business/customer-service-*` 直接返回结果，不提交 Command/Run。每次业务写有稳定浏览器 UUID、精确账号与写后核验；不透传客户端 actor/roles/raw。附件图片同源预览；插件采集结果由 Host 验证后事务发布，消失记录仅有精确详情关闭证明才更新，人工备注独立保留。
  - 问题件共用原页查询与处理：融辉登录网点为 `邵阳操作场` 的账号只计发布网点或通知网点为 `邵阳操作场` 的问题件，下属网点的不计入；规则在 `shared/customer_problem_policy.py` 的 `operation_center_problem_included`，由 Agent `_ronghui_query` 统一过滤（平台总数 `stats.total` 照旧用于翻页，去掉的行数在 `stats.site_hidden`）。首页问题件另按发布网点排除邵阳操作场发布的融辉问题件，不影响问题件处理页和机器人。同步插件仍用该文件里的旧口径 `legacy_customer_problem_included`。AI 建议回复只有一个组件 `static/problem_ai.js`（样式 `static/problem_ai.css`），客服处理框与消息中心卡片共用。
  - 交互反馈共用组件（用户 2026-12-02：后台交互生硬，先在消息中心试改）：`static/boyi_feedback.js` / `boyi_feedback.css` 由 `base.html` 全站加载，提供 `BoyiFeedback.confirm`（后台样式确认框，代替 `window.confirm`；删除、撤销等危险操作默认停在“取消”）、`BoyiFeedback.prompt`（2026-12-03 代替浏览器 `prompt()`：带输入框的确认框，返回填写的文字（去首尾空格），取消为 `null`；`required` 时空着点确定在输入框下提示、不关闭；`multiline` 时 Ctrl+回车确定；有输入框时点遮罩不关）、`BoyiFeedback.toast`（右上角操作结果提示，可带 `action` 文字按钮）、`BoyiFeedback.undo`（“直接做加撤销”，提示里带“撤销”、留 1 分钟；12-02 用户定能完全恢复的小操作不再先弹确认框：扫码分单结算“清空”用它，AI 起草“用这段回复”替换已有内容与投诉/仲裁表单删除已有附件在原处给“撤销”，因为弹窗外的提示点不到；动钱、提交到平台的仍用确认框）以及占位条 `.bf-skeleton`、细进度条 `.bf-progress`。原页动作、投诉/仲裁表单与 AI 建议的确认都改用它。消息中心：首次读取显示占位卡片，刷新时旧卡片原样保留（不变浅）、顶部一条 2px 灰色细进度条，内容未变的卡片沿用原节点（`data-signature` 比对），新卡片淡入，展开/收起有高度过渡，处理或回复成功闪绿并弹提示；系统“减少动态效果”时不做动画。2026-12-02 推广到全站：页面脚本不再用浏览器自带 `confirm()`/`alert()`/`prompt()`（12-03 清零：财务冲销/撤销核销/确认异常/反结账、复核拒绝、客服模板不采用/标记不正确、司机改名改用 `BoyiFeedback.prompt`；运单作废先拦下提交、确认后 `requestSubmit()` 再交），统一用 `boyiAsk(text)`（删除、作废、停用、清空、撤销、封账类自动按危险操作处理）与 `boyiNotify(text)`（失败提示不自动消失）；实时读平台的慢查询用 `BoyiFeedback.loading(容器, {title, detail})`（占位行＋“已等 N 秒”）和 `BoyiFeedback.busy(容器, true/false)`（已有结果时旧内容原样保留、只暂时不能点，读完再换；不变灰、不加红色进度线，用户嫌灰蒙蒙、难看），查询按钮用 `BoyiFeedback.buttonBusy(按钮, true/false)` 显示小转圈和“查询中…”（保持原按钮颜色，不显示成禁用灰），已用于派件账单、投诉/仲裁、问题件处理、寄件运单查询；派件账单的确认、分配、结算、保存规则结果同时弹提示。按钮按下 `scale(0.97)`；提示条用可打断的过渡（400ms ease，`@starting-style`），状态用文字前的小圆形图标，不用左侧彩色竖线。全站模态框（`dialog:modal`）打开时 0.18 秒轻微浮出，关闭立即收起；浏览器测试量模态框位置前先等 `getAnimations()` 为空。浏览器测试里确认框需点 `.bf-confirm [data-bf-ok]`（或用测试中的自动点“确定”脚本）。其他页面改造时复用这一套，不另写。
  - 全站界面检查（2026-12-02，用户要求以 Ant Design / antd-mobile 为参照，把 axe-core 和反模式检查接进测试）：`tests/ui_audit/` 下 `antipatterns.js`（按计算后样式找彩色侧边竖条、内容变淡、渐变文字、`transition: all`、页面横向溢出、浏览器自带弹窗，以及小于 12px 字号、手机点按区小于 44px、文字被截、卡片套卡片等建议项）、`vendor/axe-4.14.1.min.js`（axe-core，MPL-2.0，附中文说明 `axe-4.14.1-zh_CN.json`）、`plugin.py`（pytest 插件，仅在设置 `CONSOLE_UI_AUDIT_DIR` 时生效：浏览器测试的每个页面关闭前跑 axe＋反模式检查，并把测试渲染过的整页模板在 1440/390/320 三种宽度下再查一遍（12-03 加 320 窄屏）；每个 `<dialog>` 也打开、把里面 `hidden` 的步骤展开后单独再查，`accept.py --pages` 同时给每个对话框截图（12-03：安装扩展的勾选框看不见，对话框默认关着所以漏检，同时新增“看不见的勾选框/单选框”必须为 0））、`report.py`（汇总成中文 `report.md`）。用法：`CONSOLE_UI_AUDIT_DIR=<目录> PYTHONPATH=.:console/tests python -m pytest -q -p console.tests.ui_audit.plugin console/tests`，再 `python -m console.tests.ui_audit.report <目录>`。卡片里不再套带边框的卡片（12-02 用户定：分组块浅灰底无边框，KPI/摘要用分隔线，见 DESIGN.md §5）。`tests/test_ui_audit_static.py` 常驻静态检查 DESIGN.md 禁止的写法（含小于 12px 的字号，12-02 用户定全站最小 12px；不得新增；`KNOWN` 登记暂时改不了的旧写法，12-03 已清零，改掉一处要同步减数）；`tests/test_ui_audit_browser.py` 验证检查脚本本身；`tests/test_console_pages_render.py` 渲染其他测试没覆盖的整页（AI 助手、智能模型、财务账簿、监控查询、系统管理、登录、复核请求），新增页面时把没有浏览器测试的整页加进去。12-03 起：说明灰 `--text-tertiary #5F6570`、`--text-muted #656B75`、成功绿 `--status-success #2B7453` 加深到灰底和浅绿底上也满足 4.5:1；窄屏横向滚动的表格区由 `static/scroll_regions.js`（`base.html` 加载）自动加可聚焦与读屏名称；手机（≤767px）点按区不小于 44px（`style.css` 末尾一组只管尺寸的规则盖过桌面 `!important` 高度）；顶部“已打开模块”与录单页签（`document.html`）改为列表＋并排“切换”“关闭”两个按钮（当前项 `aria-current`，选中样式用 `.is-active`；关闭按钮桌面 24×28）。
  - 前端固定工作流与验收（2026-12-03 用户定：所有前端的东西放在一个工作流里，规范变更同步所有文件并保持一致，按固定验收标准验收）：整套流程写在技能 `.claude/skills/boyi-frontend/SKILL.md`（查规范→用统一组件实现→规范同步→固定验收→提交）；规范见 `DESIGN.md` §7.1 统一组件、§13 验收标准、§14 规范同步。`tests/ui_audit/accept.py` 一条命令带插件全量跑测试、汇总并按 `acceptance.json` 判定（必须为 0／不许新增（按“页面状态｜位置”比基线）／测试（已知失败除外）／规范一致），`--pages` 给改到的整页模板截电脑、手机与窄屏图（移动端在内），结果写到项目内 `design/验收结果/<日期时间>/`（不提交）；修好旧问题用 `--update-baseline` 移出基线。`tests/ui_audit/consistency.py` 以 `static/style.css` 的 `:root` 为准比对 `DESIGN.md` 开头令牌、`.impeccable/design.json` 中的颜色与本机规格包 `design/frontend-spec/design-system/tokens.json`，`tests/test_design_consistency.py` 常驻检查。前端规格包、历史检查报告与验收结果都放在项目文件夹 `design/` 下（截图带业务样例数据，`.gitignore` 排除），不在桌面另放。
  - 后续涉及融辉/韵达原页结构、后台接口、iframe、MiniUI、layui/EasyUI 或问题件动作抓取，必须先调用 `ronghui-yunda-origin-capture` skill 复核真实页面和真实接口。
- 改数据库落库或控制台读取：
  - `database.py`
  - `config.py`
  - 生产库为跨地域 RDS，新建 TLS 连接约 0.27s：`DocumentRepository.connect()` 复用已提交的连接，异常、提交失败或会话状态不明的连接必须关闭而非放回；不得改回每次查询新建连接，也不得在连接上保留会话变量、命名锁或未提交事务。会话 `last_seen_at` 只作记录，每 60s 最多更新一次。

## 运单录入与打印

- 运单业务的“电子标签打印”位于专线运单管理之后。`/electronic-labels` 由 `services/electronic_labels.py` 精确核对主单或绑定，原站主面单和打印记录使用 `services/waybill_printing.py` 与 `static/js/platform_label_print.js`。原页助手 0.4.14 仅在本人触发的独立原站页按单号核对，禁止自动领号、打印或重放。见[寄件与电子标签](../docs/direct_waybill_query.md)。

- 原页助手 0.4.13 除 `https://boyi.homes` 外也接受备案期间的 Tailscale 后台地址 `https://100.107.181.3:8443`（2026-11-12 用户用该地址时融辉/百世原页一直停在“正在打开”：所有页面与原站脚本都只认 boyi.homes，扩展不启动）；各脚本共用同一地址清单，发往父页的消息改用已核对的实际父页来源，其他行为不变，回归见 `console/tests/test_original_page_helper_origins.py`。
- 原页助手 0.4.12 修复百世内嵌录单“产品类别”为空及提货/派送环节缺失：百世主包执行时即绑定 localStorage/IndexedDB，若存储句柄晚于主包返回，主包会绑定内嵌页空分区存储，产品接口缺寄件网点。`best-storage.js` 只暂缓百世同源 `*.bundle.js` 至句柄就绪、明确失败或 10 秒超时后按原顺序执行，不读取或复制存储内容；浏览器拒绝时的提示由 `yunda_entry_mode.js` 在 iframe 加载后保留。百世扩展回归须开启 Chromium 第三方存储分区（Playwright 默认关闭）。验证边界见扩展 README。
- 原页助手 0.4.11 修复融辉会话过期后在博益内嵌登录页登录导致的网点、地图与地址失效：原站 MiniUI 以不带 SameSite/Secure 的 `document.cookie` 写 `userInfo`，Chrome 在跨站 frame 中直接丢弃，后台 Cookie 变更适配无事件可处理。`cookie-writes.js` 只在顶层为博益的融辉 frame 中、原站脚本运行前给其自身写入改用 `SameSite=None; Secure`，保留名称、值、路径、有效期和域；单独原站标签不注入，不读取或补造资料、不重放初始化。验证边界见扩展 README。
- 原页助手 0.4.10 默认收起百世新版录单页顶部蓝色导航，保留原生页签、工具栏、表单与地图；与融辉共用外层“原站菜单”切换入口，切换只改变布局，不重载或替换原表单。百世上传、保存工具栏在内嵌录单页随表单滚动，展开菜单时也不吸顶。独立原站页面保持原样。
- 原页助手 0.4.9 持续适配已登记融辉内嵌标签期间的原站 JavaScript Cookie 更新，复用现有 SameSite/Secure 适配，不扩主机权限、不恢复删除值、不重放初始化。真实故障已确认 `userInfo` 被写为非 Secure Lax，内嵌读取为空会使 `crud.init` 中断并影响网点、地图与地址；隔离 MV3 回归使用纯合成资料，用户更新助手并刷新整页后已确认原故障 Chrome 中全部恢复，详见扩展 README。

- 原页助手 0.4.8 补齐百世非 Secure 登录标记的精确 HTTP 主机权限，并在本机监听原站 JavaScript Cookie 更新；原页仍只用 HTTPS。百世录单内嵌页通过浏览器 Storage Access API 使用原站 localStorage / IndexedDB 句柄，扩展不得读取或复制存储内容；只增加该 frame 的存储访问沙箱权限。登录后激活发起内部页签，再进入百世小“运单录入”；SPA URL 变化也触发就绪核验。真实验证与用户原有故障页的未验边界见扩展 README。

- 百世原页助手 0.4.6 不得以缓存的“运单录入”标签判断登录成功；自动返回前须核验原站菜单接口的业务状态与菜单结构，失效、失败或迟到结果保留原站窗口。观察登录与录入的 SPA 路由切换，不读取或回传凭据，不按 DOM 变动循环验证。验证范围见扩展 README。

- 原页助手 0.4.5 区分扩展重新加载导致的旧网页连接失效与其他准备失败；前者要求先保存草稿再刷新整个博益网页，内部“重新加载”不能恢复主网页扩展上下文。不得自动刷新整页、丢弃草稿或把所有准备失败都解释为版本过旧。融辉地图与地址继续使用原站实现，真实验证范围见扩展 README。

- 录单工具栏“百世原页”创建内部页签并计入 6 页签上限，统一使用用户确认的新录单入口 `https://v5.800best.com/baseService/transOrder/networkProductOrder`；初次加载、独立登录和返回路径必须一致。旧 `createOrder` 不再安装表单切换和存储适配。原页助手只在博益内嵌时首次点击唯一的原站“运单录入”页签，后续手动切换与未保存内容保持；新版 DOM 必须单独核验，不能沿用旧录单页验证结论。百世与融辉在首次加载/重载前完成浏览器本机 SameSite/Secure 适配；未登录时从独立窗口扫码，成功后只恢复发起页签。扩展缺失/旧版/准备失败时不直接导航。独立原站标签保留原站默认行为，不经 Console/Agent 代理，不注入账号、预填、上传、保存或打印逻辑。实测与安装说明见 `static/browser_extensions/ronghui/README.md`。

- 韵达/融辉/百世原页 iframe 以 `allow="local-network-access; local-network; loopback-network"` 委托本机网络访问，原站保存后才能调用本机 C-Lodop 打印（Chrome 不给未委托的跨站 frame 访问本机服务）；沙箱权限不变。韵达/融辉 iframe 禁止顶层跳转，扫码登录使用扩展登记的新窗口入口，成功后只恢复发起登录的录单页签；初始页和动态页签都先绑定加载监听再设置地址，重新加载重置提示，15 秒未完成提供登录/扩展检查指引。融辉初始/动态 frame 在准备导航前统一设置 `referrerPolicy=no-referrer`，避免原站拒绝博益跨站来源；首次加载和手动重载均须等扩展完成登录适配后才请求原站；扩展缺失、旧版或准备失败不自动导航/重试。扩展从主站任意入口加载，只适配精确的融辉 iframe，兼容首页到录单页的局部导航；后台消息仅接受主站顶层 frame。
- 原页读取及受审手工领号由 `../shared/manual_entry_contracts.py` 统一判定，Console 与 Agent 不得各自维护白名单；真实接口清单、已有操作冲突后的精确调用追踪及验证边界见 `../docs/original_page_read_requests.md`。
- `/ocr` 默认进入多页签录单壳，最多 6 个页签；完整 OCR 上传/队列从 `/ocr?mode=ocr` 打开，单据详情仍走 `/documents/{id}`，博益手工录单由内部 `/ocr/boyi/frame` 承载。`/ocr?mode=yunda` 与 `/ocr?mode=ronghui` 都在内部页签直接嵌入真实原站，使用当前浏览器登录态，不经 Console/Agent 代理，不注入预填、保存或打印桥接。韵达直达录入页；融辉加载真实系统入口，由原页助手登录后通过原站菜单进入“运单录入”，已有录单页只激活，不得固化含临时鉴权参数的业务页地址。两者均提供原站新窗口链接和重新加载按钮；融辉跨站登录限制仍可能使内嵌空白或无法登录，页面必须明确提示，不能把 iframe load 当作业务可用。原站保存结果仍由现有寄件同步入库。 内嵌适配扩展源码位于 `static/browser_extensions/ronghui/`，由已认证的 `GET /ocr/browser-extension.zip` 按固定文件列表即时打包下载；不归入 Service V2 插件。原页助手 0.4.3 在浏览器本机适配融辉登录、自动进入录单并收起导航；同一系统页面只自动进入一次，布局切换不搬移或重载已有录单 iframe。韵达内嵌登录页只显示独立窗口登录入口，主站核对精确来源与对应 frame 后隐藏内嵌二维码；回跳仅重载发起登录的页签，不能放开顶层导航。韵达飞书二维码在精确登录页固定外层窗口高度，并在包装页注入标题间距 CSS，登录首页在博益内嵌时回到录单。扩展会话存储只登记辅助窗口与来源页签，不保存凭据；未登记的原站标签不自动返回。ECS 发布不替用户安装扩展。
- 原页助手 0.4.3 只在博益 → 融辉系统 → 录单的嵌套页，为收件详细地址的 MiniUI 回车/失焦事件补齐当前字段值，再执行原站匹配处理；不替换网点规则、保存、主单/子单/回单打印或补打流程。实测范围见 `static/browser_extensions/ronghui/README.md`。
- 为避免第三方活动 HTML/JavaScript 继承 Console 管理员同源权限，旧 `/ocr/yunda/*`、`/ocr/ronghui/live/*`、`/receipts/yunda/live/*` 与 `/receipts/ronghui/live/*` 对 GET/POST/PUT/PATCH/DELETE 固定返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`，且必须在 Console 本地结束、不得调用 Agent。保留的旧代理入口只能经 `/original-pages/{provider}/launch` 生成一次性 ticket，跳转到 `https://www.boyi.homes/original/{provider}/` 在独立 origin 兑换路径限定 capability；ticket 单次、30 秒失效，capability 不携带或复用主站会话 Cookie，写请求必须验证独立 origin。
- 手工录单提交到 `/waybills/manual`，成功后只写服务器 MySQL 独立表 `boyi_waybills`；勾选“保存后打印”时返回博益录单 frame，以本次保存 ID 和 `source=manual` 回读运单后直接打开 C-Lodop 原生预览，不附加页面提示；表单回填为该单并锁定，只显示“修改”和“新增”。“修改”解锁后“保存修改”复用 `/waybills/{id}/manual-update`（指纹 CAS、浏览器 UUID、`waybill.write`、录单扩展校验与修改记录），成功后重新锁定，勾选“保存后打印”时按回读内容再次预览；“取消修改”恢复已保存内容，“新增”才打开新单号的空白录单。一次性预览参数在浏览器清除，打印失败明确提示已保存，重试只预览已保存单、不再次落库；未勾选打印与保存失败继续通过 `return_to=/ocr/boyi/frame` 留在本 frame。旧独立打印页及 `/waybills/{id}/print` 路由已删除；寄件查询的打印按钮通过 `/waybills/{id}/print-data?source=...` 按来源和 ID 回读运单，在当前查询页直接打开 C-Lodop 原生预览；融辉/韵达寄件及绑定了融辉/韵达单号的博益开单改为打印原站面单（2026-11-18）：Console 用该行同步账号 `source_account_id` 经 Agent 只读 `platform-waybill-print` 取得原站面单的 C-Lodop 指令，`static/js/platform_label_print.js` 只执行白名单指令并打开预览，预览中实际打印后 `POST /waybills/{id}/platform-print-log`（同源管理员、`waybill.write`、浏览器 UUID）经 Agent `platform-waybill-print-log` 写一次原站打印记录；缺同步账号、绑定单未入库/重复/作废时明确拒绝，不猜账号；绑定了融辉/韵达单号的博益开单在详情中同时提供“打印博益面单”（`label=boyi`）和“打印融辉/韵达面单”两个按钮；博益录单页保存后打印传 `label=boyi` 仍打博益面单；绑定百世的博益单仍打博益面单。协议见 `../docs/direct_waybill_query.md#原站面单打印2026-11-18`。
- `/waybills/quote-options` 兼容原只读接口。新入口用 `static/js/waybill_order.js`，不自动打开原站。`/waybills/order-camera` 按录单权限单独配对，手机只有相机信令权限。`order_scanner.js` 的放稳自动拍每票一次，送识别前再次检查草稿。只有超级管理员能切换引擎和复测。
- 已开单寄件运单查询页为 `/waybills`，日期查询与无日期关键词查询按[寄件查询规则](../docs/direct_waybill_query.md)分别处理。日期查询失败时显示失败原因，禁止把旧快照当成本次结果。`templates/waybills.html` 的 `showListState` 仍会把失败时的总数写成零，这一显示差异待修复，不能据此认定无数据。页面空筛选默认不展示全表，单票物流轨迹仍从 `/tracking` 查询。`waybills.status` 使用 `pending/in_transit/signed/cancelled`，`waybills.scan_status` 保存同步来源明确返回的当前扫描状态；页面“作废运单”只对博益开单/OCR 开放并只写 `cancelled`，融辉、韵达运单不能在后台作废；已作废状态 Agent 后续同步不得覆盖。
- 统一回单管理页 `/receipts` 读取本地记录与附件；查询和审核在当前页面展示直接结果，失败/未知状态不能称作成功。活动原页 iframe 仍禁用，旧回单原页前缀统一 410；本地照片与证据展示保留。韵达照片本地未缓存时，Console 以当前管理员签名调 Agent 只读 `receipt-attachment-image`（仅接受韵达 INMS 图片地址，用默认韵达账号登录态读取、不跟随跳转、校验图片格式）后写入本地缓存；无管理员会话或取图失败显示加载失败，不回退其他地址。融辉照片只直接下载华为云 OBS 地址与 `https://tms.ronghuiwl.com/unauth/download/` 免登录下载地址（2026-11 起融辉改为返回后者，此前未放行导致新回单照片全部显示空白；该主机只支持旧加密套件，按 Agent 融辉会话同样使用 `DEFAULT:@SECLEVEL=1` 并保留证书校验），融辉站内其他路径不取。回单详情缺收货人、地址、货物、件数、重量、体积时，先读本地运单，仍缺则查原平台运单详情：融辉经 `query_waybill_detail`，韵达经 `yunda_waybill_tracking`（默认韵达登录态，返回运单号须与回单一致，2026-11-02 起替代原“查询飞书明细”按钮）；查询失败在 `detail_summary_error` 说明原因，不填猜测值。列表按规格 ⑩ 为照片、平台、运单号、回单/审核/照片状态、签收确认、更新时间和操作列；“查看”或点行打开审核弹窗，待审核行另显示红色“审核”；“下载图片”打包当前查询全部图片（服务端仍接受 `receipt_ids` 子集参数）；底部分页可选每页条数。审核弹窗图片放大后按住旋转、翻页按钮不会开始拖动图片（2026-11-16：放大后拖动捕获指针吞掉按钮点击，导致有时无法旋转）。“审核通过”右侧下拉（只在融辉寄方回单显示）可把按钮换成“审核通过(无需返单)”，点按钮按当前显示的方式提交，每次打开弹窗默认“审核通过”（2026-12-03，回归 `tests/test_receipts_audit_browser.py`）。“审核不通过”打开规格 ㉜ 的“驳回回单”弹窗：预设原因单选加补充说明，二者以“；”拼成原因，点“确认驳回”即提交。
- 博益手工单号由 `waybill_sequences` 的独立 `boyi_manual_waybill` 序列从 `BY00001` 全局递增；保存与领号同事务，预览不占号，旧数字单号保留。预览查询失败必须显示明确错误并禁用当前页面保存，不能以空白掩盖数据库权限故障；恢复权限后重新打开页面。结算方式只接受寄付、到付、月结，页面与服务端共用 `MANUAL_PAYMENT_METHODS`。运费在博益手工录单中选填（`MANUAL_OPTIONAL_FIELD_NAMES`），OCR 复核仍按模板必填。博益开单、OCR 日期统一按 ISO 入库；迁移 `050_normalize_local_waybill_dates.sql` 修正历史手工/OCR 斜杠日期，确保寄件查询可按日期找到。
- 手工工作台右侧为高德地图定位区，收件地址失焦或回车后自动搜索定位；地图卡片下方只保留一个起始地址搜索输入框，不显示定位状态、匹配地址或起始地基础行程预估；手工录单表单分开发货信息和收货信息，不再显示外层“客户信息”标题；桌面宽度下表单按 4 列紧凑排布（发货/收货左右并排且地址框默认三行容纳长地址、货物明细一行、费用两行、备注整行），常见桌面视口无需滚动即可完成录入，侧栏堆叠到下方时表单按内容高度展开且保存栏吸底；发货信息含选填的发货地址，保存为 `boyi_waybills.sender_address`（迁移 `054_boyi_waybill_sender_address.sql`），详情、预览和保存后打印使用同一录入值，历史空地址不补造；“收货信息”标题右侧的“地址解析”弹窗只在浏览器本地解析姓名/电话/地址并填入收货人、收货电话、收件地址，不调用外部接口、不自动保存；收件地址输入、粘贴或失焦时在浏览器本地按地址中明确写出的市县自动填写到站（区归属所在市，县、旗、县级市取本级，地址未写出时留空不猜测），手工改过的到站不被覆盖；博益录单 frame 不再显示顶部工具栏（无打印机设置、图片识别队列入口，2026-11-12 按用户截图调整）：“打印预览”位于底部“保存”左侧，沿用浏览器 `localStorage` 中已保存的打印机、份数、精度和字号偏好（默认打印机、203dpi），保存后在录单页直接打开本机 C-Lodop 原生预览；字号与全站一致，只走 `style.css` 全局令牌（2026-11-12 按 `frontend-spec` 统一为正文/标签 13px），本页不再单独覆盖，不做浏览器打印兜底。手工录单页和寄件查询页通过 `static/js/waybill_print_preview.js` 共用原生预览逻辑，统一使用 `static/js/clodop_loader.js`：优先按 C-Lodop 6.644 官方方案从本机 `8000/18000` 端口通过 WebSocket 加载主脚本，仅在 WebSocket 不可用时按页面协议尝试 HTTP/HTTPS 脚本地址；禁止在两个模板中复制加载器或恢复为只依赖 `8443` SSL 证书的旧实现。
- 博益热敏主单使用 75mm × 100mm 纸型，以纸张左上角为原点。融辉、韵达面单沿用各自的原站打印指令。录单预览、保存后打印和查询补打共用此设置。C-Lodop 以空任务名初始化，避免沿用旧预览保存的纸型，打印队列名称单独设置。用 `SET_PRINT_PAGESIZE(0, "75mm", "100mm", "CreateCustomPage")` 显式指定纸型，图片铺满整页，忽略旧方向、偏移和整版缩放。底图使用用户桌面“主单模板/放大/”下的“主单模板-空白信息板.png”与“主单模板-回单勾选版.png”原始文件（2026-10-11 换成放大字号版，去掉接货费、送货费），保存为 `static/assets/waybill_label_75x100.png` 与 `static/assets/waybill_label_75x100_receipt.png`，原图 1200 × 1600 px（16 px/mm，正好是 203dpi 打印点的 2 倍）；外框 6px、分隔线 4px（部分落在奇数像素，按覆盖率打成 2–3 点），外框距左右 40px、上下 32px，给打印头有效宽度和走纸误差留边。同目录“主单模板-填写样张.png”是字号与位置参考，三张图静态部分逐像素一致。`static/js/waybill_label_html.js` 单点维护分区坐标、各字段字号、数据归一化和排版，`static/js/waybill_label_lodop.js` 复用同一张排好内容的 PNG，通过 `ADD_PRINT_IMAGE` 按原尺寸输出；该 PNG 按已保存打印偏好中的“打印精度”（默认 203dpi 即 8 点/毫米、600 × 800 点，可选 300dpi 即 886 × 1181 点）直接生成打印机点阵大小的纯黑白图，热敏打印机只打黑白点，驱动对灰度图缩放和抖动会把线条打成虚线、字边发毛（2026-10-10 排查）。底图只在内存中处理。保留底图全部 1600 行及各栏原始留白，动态文字使用填写样张的原始基线。打印外框约 70mm × 96mm，左右各留 2.5mm，上下各留 2mm。按亮度去除抗锯齿灰边，约 5mm 以上的横竖连续墨迹视为框线，缩放后覆盖约 20% 即打黑以保证至少 2 个点，其余印刷字和动态文字（独立图层按点阵绘制）覆盖约 60% 打黑，只覆盖约 40% 的点仅在上下左右都没有实心点时打黑：保留孤立细线，又不让粗笔画把“费、货、额”等密集字的 1 点空隙填死（2026-10-11 实打排查）；C-Lodop 不再二次折行主单内容。原始底图直接加载，不重绘。动态内容全部使用 Console 自带的思源黑体 Bold（700），不依赖打印电脑本机字体，字体下载失败明确报错；字号、起点和基线逐字段取自填写样张实测（2026-10-11 放大版，Chrome 实渲染与样张叠图偏差在 1px 内）：所有填写内容统一 50px，各值紧跟自己的标签，起点逐字段实测，同一行共用基线。收件地址按约 700px 宽折行，最多三行、行距 58px；发货地址与备注按模板各一行；长内容只按区域减小字号或换行，不横向压缩，超出区域明确报错，不截断。整数金额不显示“.00”，带小数的金额保留两位。校准页渲染 `WaybillLabelLodop.applyCalibration` 仍保留，但录单页已不再提供入口。录单页“需要回单”复选框保存为 `boyi_waybills.receipt_required`（迁移 `052_boyi_waybill_receipt_required.sql`）；勾选使用回单勾选版底图，未勾选和历史单使用空白框底图，预览、保存后打印及补打共用选择逻辑。此打印选项不进入插件的闭合录单草稿协议；模板不包含制单人、经办人或签收栏；博益录单页、OCR 字段模板、录单扩展草稿与主单一致，不含接货费、送货费，迁移 `056_drop_boyi_handling_fees.sql` 删除 `boyi_waybills` 这两列；融辉/韵达平台运单仍保留这两项，查询博益行时读为空。重量/体积按保存的 kg / m³ 分栏；费用和备注使用实际值，空值不补零，发件地址无来源时留空，不使用样张人物或金额。图片与脚本版本参数同步更新；禁止重绘底图、旧模板兜底、`ADD_PRINT_HTM` 或浏览器打印兜底。

## 后台账号与域名登录

- 后台主认证方式为 `/login` 登录页 + MySQL 管理员账号 + `HttpOnly` 会话 Cookie，账号管理页为 `/settings/accounts`。
- 自动化业务账号管理页为 `/automation-accounts`，只代理 Agent 侧账号元数据、凭据保存和登录态操作；账号系统只展示真实外部系统（TMS融辉、韵达、R7、R13、百世快运），不在账号页维护“大祥报价 / 自提问题件 / 大祥S站”等用途标签；这些业务使用关系在 `/automations` 每个脚本卡片的账号角色绑定里选择。系统名下方的灰色账号备注使用账号 `name`，必须可在“编辑”面板单独保存并即时刷新，保存时不得额外校验登录态。“已停用”徽标只在 `is_active=false` 时显示；同一个启停操作必须在停用后明确显示“重新启用账号”。密码类账号必须呈现同一套保存凭据、立即登录、退出登录、自动登录、停用/恢复和状态校验操作；R7/R13 不得显示“不支持”，协议差异只由 Agent 后端处理。“立即登录”点击后必须马上调用 Agent 登录接口；自动登录开关只表示定时校验和掉线恢复，关闭时仍允许手动登录。不要把业务账号密码落到 Console/MySQL，也不要在 GET 响应或页面中回显密码。自动登录开关必须在账号列表直接可见、默认关闭，密码类账号只在页面已保存完整账号密码时允许开启；百世快运直接展示官方微信二维码，不收集动态密码，扫码结果仅在当前二维码有效期间主动检查，多账号必须选择后保存；其开关只监控登录态，失效后需重新扫码；不得显示“环境变量凭据”。
- `/automation-accounts` 的周期轮询只用 `prefer_cached=1` 被动读取 Agent 登录态共享快照，不得触发外部状态校验；唯一周期主动检查器位于 Agent，飞书告警和后台状态必须来自其同一次检查结果。手动登录、验证码提交和显式状态操作仍可更新同一快照。
- `/automations` 不得提供任何账号登录、凭据保存、账号管理快捷入口或隐式默认绑定；只能展示业务账号池的安全名称/状态投影并按项目保存绑定。
- 首个管理员通过环境变量 `DOCFLOW_ADMIN_USERNAME`、`DOCFLOW_ADMIN_PASSWORD` 引导创建；不要把真实账号密码写进代码或文档。
- `DOCFLOW_SESSION_SECRET` 用于签名会话 Cookie，生产/绑定域名时必须配置为固定随机值。
- 生产入口固定为 `https://boyi.homes`，`www.boyi.homes` 与 HTTP 请求统一跳转到根域名 HTTPS；Nginx 配置维护在 `../agent/deploy/nginx/`。
- Console 仅监听回环地址，经 Nginx 反向代理，并设置 `DOCFLOW_COOKIE_SECURE=1`。原服务端口为 `8765`，V3 槽位从 `BOYI_RELEASE_PORT` 获取端口，Agent 稳定入口为回环端口 `9000`。公网不得直接开放槽位端口。
- V3 双槽共用 `BOYI_CONSOLE_RUNTIME_DIR`、`BOYI_CONSOLE_CONFIG_DIR`、MySQL 会话及固定签名配置。`services/release.py` 只在激活后放行请求、启动 OCR 和指标写入。候选只校验已初始化的 OCR 模板，不创建账号或重放任务。原页票据只在私有控制目录保存带签名的摘要，跨槽兑换一次，每次仍核验实际会话与权限。
- 保持 `BOYI_CONSOLE_ASSET_ROOT` 指向版本根。已激活版本退役时先校验并独立归档静态资源至 `~/static-archive/<SHA>/static`，从退役起至少保留 7 天。旧页面只读取有激活标记的同一 SHA。所有请求先经过同一准入检查，最长等 5 秒，不重放写入。仅允许空闲监控流重连。排空必须覆盖在途请求、后台目录刷新、OCR 队列与未完成的数据库记录，查询失败或状态不确定时中止切换。
- 现有 `DOCFLOW_BASIC_AUTH_USER` / `DOCFLOW_BASIC_AUTH_PASS` 只作为兼容或应急入口。

## 不要先读的内容

- 只改控制台页面时，不要先扫 `tools/`
- 只改模板文案时，不要先扫 `agent/`

## 移动端导航与视觉壳层

- 寄件查询列表参照本机规格 02、02b、09。列宽以 `templates/waybills.html` 的 `data-col` 样式为准，首列勾选框 40px，状态列默认 260px。视口 640–1439px 时隐藏发货人和结算方式，状态列缩为 160px。操作列只留“轨迹”，点整行打开详情。2026-11-13 规格包新增勾选与导出：表头复选框三态，勾选在同一次查询的翻页和排序间保留、重新查询清空；列表头“已选 N 条 + 导出”，未勾选时导出置灰；导出只把勾选行的（来源, ID）交给 `GET /waybills/export.xlsx`（`business.query`，最多 500 条），服务端经 `get_waybill_rows_by_keys` 按列表同一查询表重读并用 `shared/finance/xlsx.py` 生成 Excel，有行已不存在时明确拒绝（`services/waybill_export.py`），所有单元格顶对齐；分页为页码（首页、末页、当前页前后各一页，缺口显示“…”，服务端 `waybill_page_links` 生成）加“跳至”。“签收 / 回单”列每行两个 26×26 格（签收浅绿、回单浅蓝，格内显示该类第一张照片的缩略图、只在缩略图加载失败时退回图标，多于一张右上角显示张数，缺图为虚线占位、读取失败为红色虚线并在提示中写原因）；列设置新增该列，浏览器已保存的旧列设置首次加载时自动补上该列一次。已签收的融辉/韵达行（含已绑定融辉/韵达平台单的博益单）进入可视区后才读取（同时最多 3 个）；点格子打开 880 宽“签收凭证”弹窗：签收照片/回单照片页签带张数、“第 n / m 张”、左右翻页、下载原图，← → 翻页、Esc 与点空白关闭，图片加载失败显示“图片加载失败”与“重试”。列表经 `GET /waybills/photos` 以真实管理员签名调 Agent 只读 `waybill-photos`（`agent/agent/tms_runtime/waybill_photos.py`），成功结果进程内复用 10 分钟、回单读取失败不缓存且显示“回单读取失败”；图片经 `GET /waybills/photo-image` 只从回单模块允许的来源读取（融辉 `/unauth/download/` 与 OBS、韵达签收图 `https://kyscan.yunda56.com:28087/ws/`（原平台签收图在 28087 端口，443 拒绝连接；2026-11-16 前白名单只放行默认端口，韵达签收图全部加载失败）、韵达回单图 `https://kyinms.yunda56.com` 经 Agent `receipt-attachment-image`），其他地址不读取、不转发，按地址缓存到运行目录 `waybill_photos/`。实现见 `services/waybill_photos.py`，回归见 `tests/test_waybill_photos.py` 与 `tests/test_waybill_photos_browser.py`。
- 自动化页顶部“快捷执行”条（规格 ㊲/㊲a）：每个后台账号各自固定最多 8 个插件实例，保存在 `admin_users.ui_preferences_json` 的 `automation_quick_plugins`（不需要迁移），经同源 `POST /settings/profile/automation-quick-plugins`（`plugins.execute`）保存，校验在 `navigation.py`。胶囊顺序为弹窗勾选顺序；点胶囊等同点该卡片自己的启动按钮（执行／生成预览／读取候选），但页面不跳转：胶囊图标转动表示执行中，结束后按卡片结果显示“完成／失败”约 6 秒后恢复名称；生成了预览或缺少必填参数时显示“待确认”，再点才滚到该卡片（快捷执行触发的预览面板不自动滚动）。按钮禁用或正在执行时只在条内提示原因，不另开执行通道。已不在列表中的固定项不显示。财务、客服数据源页不显示该条。
- 日期范围日历（寄件运单查询、回单管理、客服问题件）共用 `static/date_range.js`（由 `base.html` 加载）：快捷项为“今天／昨天／过去7天／过去30天／这个月／上个月”（这个月为本月 1 日至今天），鼠标停在日历上滚轮向下／向上翻到下一月／上一月，已点的起点保留，可跨月点终点；点“完成”关闭。其余页面的日期框统一由 `static/date_picker.js`/`date_picker.css`（`base.html` 加载，2026-12-03 用户要求“页面中所有的日期组件都保持一致”）换成同款日历：页面照写 `<input type="date|month">`，原框留在原处（隐藏、读写 `.value` 与 input/change 事件不变）；起止日期在开始框写 `data-date-range-end="结束框选择器"`，两框合成一个“A 至 B”并带上述快捷项，可查天数取 `data-date-max-span` 或页面根节点 `data-max-span`；单日期点选即关，月份为 12 格；写 `data-native-date` 的不替换。对外的回单共享页（`share_public.html`，独立只读服务）不加载后台静态文件，仍用原生日期框。回归见 `tests/test_date_range_and_upgrade_browser.py`。
- 物流跟踪扫描轨迹按扫描时间倒序（最新在上，无时间的平台提示行排最后）；“当前状态”为签收时显示绿色。
- 物流跟踪“运单详情”页签底部的“签收与回单”区块（规格 ⑥a/⑥b）：只在当前状态为签收（不含“未签收”“应签收”）且轨迹中有带时间的签收扫描时显示；韵达“快件最晚应签收时间”提示行不算签收（Agent `_infer_status` 同步排除）；签收时间、签收网点取该签收扫描行，回单编号（融辉 `getBillByCode` 的 `R_BILLCODE`）／回单号（韵达 INMS 的 `ReturnLogisticsId`）由 Agent 放入 `waybill_stub.receipt_number`。签收人尚无已核实的平台字段，暂不显示。缩略图用真实签收／回单照片（复用 `GET /waybills/photos`，最多 3 张），点开 900×660“签收凭证”查看层：签收单／回单页签带张数、翻页、下载原图；大图按查看区等比缩放，不超出弹窗（2026-11-16 修复溢出，寄件查询的签收凭证同样处理）。
- 切换页签时 `console_ui.js` 的 `activateTab` 关闭被隐藏页签中仍打开的模态 `dialog`，否则整页保持 inert、无法点击（2026-11-12：寄件查询详情里点“轨迹跟踪”后物流跟踪页点不动）。
- 唯一菜单注册目录：`navigation.py`。业务模块身份由 `shared/business_modules.py` 登记（17 个）。`CONSOLE_MENU_REGISTRATIONS` 登记菜单及子菜单（31 项）；`CONSOLE_NAVIGATION` 只投影可见模块。“扩展中心”不再注册菜单，插件管理归入自动化；原“系统状态”控制平面菜单已删除，不再追加任何控制平面菜单。`base.html`、移动底栏、更多面板、`AuthServiceMixin` 校验和测试都必须复用这些投影，不得维护模板内副本。菜单注册不承载权限或运行健康状态。
- 桌面侧栏分组只由 `navigation.py` 的 `NAVIGATION_GROUPS` 与注册项 `group` 字段决定。“运单业务”包含司机派送、AI 客服、问题件处理及投诉/仲裁等入口。“财务模块”按岗位分列账套、账簿、开单、出纳、对账、工资、固定资产和各平台账单，详见[账套与业务导入](../docs/finance_books.md)。模板按连续同组项渲染可折叠分组，移动底栏和更多面板仍为平铺。侧栏“搜索页面（⌘K）”只在浏览器内过滤已有导航项；收起侧栏与分组展开状态是浏览器本地便利偏好，不进入 `ui_preferences_json`。视觉令牌与组件尺寸以根目录 `DESIGN.md` 为准。
- 模块查看权限目录：`permission_registry.py`。每个已注册菜单必须恰有一个 `console.menu.<menu_id>.view` 权限，当前只登记 MySQL 管理员既有 `admin` / `super_admin` 角色事实；未知角色、未知权限、缺失或多余菜单均关闭失败。该注册表不改变路由认证、菜单显示或超级管理员写边界；应急 Basic Auth 没有可签名管理员身份，不进入模块权限注册。
- 模块代码注册状态目录：`module_status_registry.py`。它按 17 个固定模块顺序登记唯一 `code_registered`；该事实只表示当前源码构建已包含注册，不代表 healthy、ready、生产发布或可切换状态。目录只读且不提供 HTTP/启停接口；`ProjectModule` 的 ready/maintained/in-progress/planned 是独立的文档卡成熟度，禁止混用。
- 系统区可见固定模块顺序为“智能模型 → 系统管理”，不再追加“系统状态”；插件安装与管理只位于“自动化”，不得恢复“扩展中心”菜单。原事项中心 `/work-items` 已于 2026-11 删除。旧移动偏好中的 `/settings/modules` 必须被修复，不得恢复旧入口。任何模块深链接直接打开或刷新时，顶部必须先建立不可关闭的“概览”固定标签，再激活当前模块；概览首次点击可懒加载，前进/后退或关闭当前模块不能丢失概览。
- 偏好存储：`admin_users.ui_preferences_json`，由 `agent/migrations/008_admin_ui_preferences.sql` 在部署期创建；运行时只能校验和读写，不得执行 DDL。Basic Auth 没有管理员 ID，必须返回明确的不可同步错误。
- 手机排版（用户 2026-12-02：“字都是乱的”、手机先地址解析）：`static/style.css` 末尾窄屏（≤767px）兜底——页面内块用 `:where()` 零优先级设 `min-width: 0`（不覆盖各页明确写的最小宽度，如原页框架），长文本必要时换行；顶部不显示“已打开模块”页签条与副标题。表格在手机上改卡片时必须同时取消桌面表格的 `min-width`（寄件运单曾因此每格 600px）。博益录单（`templates/document.html`）窄屏在表单最前面显示“地址解析”粘贴框（与弹窗共用解析与填入），电脑上仍用“收货信息”旁的弹窗；手机输入框 16px 防 iOS 放大。派件账单手机上每单一张卡片、已选操作条固定在底部导航上方；扫码页最新一单叠在摄像头画面上。回归 `tests/test_mobile_layout_browser.py`（390px 下不超出屏幕、粘贴识别）。
- 统一 Logo：使用内容哈希命名的 `static/assets/boyi-logistics-logo-7e1f2994.webp`。字体按首屏、常用字与完整回退分层存放在 `static/assets/fonts/`，中文固定用思源黑体，英文和数字固定用 Inter；Feather 图标固定使用 `static/vendor/feather-4.29.2.min.js`。不得引入在线字体或图标服务。发布白名单只允许 `console/static/` 下的源码 WebP，不得扩大到运行时图片目录。移动公共交互位于 `templates/base.html`、`static/style.css`、`static/console_ui.js`，需保持安全区、44px 触控、键盘焦点、焦点锁定与 `prefers-reduced-motion` 支持。
- 视觉约束请先看根目录 `PRODUCT.md`、`DESIGN.md` 与 `.impeccable/design.json`。

## 相关文档

- 本地项目级索引：`../agent/docs/code_navigation_index.md`
- 发布与槽位依据见[发布手册](../agent/deploy/publish_to_ecs.md)和[双槽说明](../agent/deploy/slots/README.md)。排查时先核实实际激活的版本。
- `../agent/docs/project_overview.md`
- 本目录的 `AGENTS.md` 与 `CLAUDE.md`


- 自动化目录“分批/未到问题件上传”和“自提到货问题件”只允许 Console 从已验签、已持久化的候选 Invocation 勾选并确认：后台先由 Agent 以独立只读 Invocation 生成候选，预览指纹始终只保留在 Agent 持久化 Invocation 中，浏览器不得提交账号、运单集合或预览指纹。两项任务不开放定时或 LLM 正式写入直达；LLM 可通过当前插件目录生成预览，正式执行仍要求用户确认；飞书固定命令继续使用各自的预览确认流程。

## 固定业务模块

- AI 客服独立入口为 `/modules/ai-service`。页面、路由和静态文件统一使用 `ai_service`，录音、发布、设备和业务操作分别鉴权。工作站配对与撤销归设备权限，测试来电单独标记。知识库页的本地 MaxKB 试问（`/ai-service/labtry`）只需查看权限，仅允许已发布版本与独立试问连接。草稿试问与本地试问分开，本地检索暂停时禁止切换到草稿或模拟回答。
- 17 个固定模块不再由旧数据库生命周期状态、版本或 Agent 可达性控制；导航、页面、API 与新调用 只依赖代码注册、既有登录/角色权限和各业务自身前置条件。不得重新引入生命周期状态门禁，也不得改变现有模块权限。
- 插件管理不是固定业务模块，只在“自动化”页投影 Agent 真实 Catalog 中的 `SERVICE_V2` 包；不得把固定模块包装成插件，也不得虚构尚未实现的 Connector 类型。
- `/settings/modules` 只重定向到 `/settings/accounts`；旧 `/settings/modules/data`、详情和 audit 路径仅为真实 MySQL `super_admin` 保留签名只读兼容，生命周期 POST 不再路由。原 `/settings/system-status` 页面、菜单与 `console.menu.system_status.view` 权限已删除（返回 404）。

- “每隔几分钟”定时可选运行时段（2026-12-03 用户：每天 8 点-20 点每隔 5 分钟）：卡片“运行时段”选“全天”或“每天指定时段”（整点，从/到，两端都运行），`times` 为 `[分钟数]` 或 `[分钟数, "HH:00", "HH:00"]`，落成两行 cron（如 `*/5 8-19 * * *` 与 `0 20 * * *`），规则只在 `shared/automation_schedule_interval.py`。定时保存事件只绑定当前列表，页签重新加载后重新绑定。设置页保存或恢复设置后，自动化页签标为过时（`ConsoleUI.markTabStale`），切回时重新读取；自动化页不分融辉/韵达，所有插件在同一个列表（2026-12-04 用户定），顶部只显示总任务数与已启用数；启用、停用后只就地重读该卡片的执行按钮与项目权限，不整页刷新；启停前实时检查实例、可操作状态和最新版本号。目录读取失败时不发送操作，版本冲突时提示重新确认，不自动重放写请求。新插件上手全流程（安装→设置→返回→定时→启用→升级→暂停→卸载）的固定验收见 [../docs/plugin_onboarding_acceptance.md](../docs/plugin_onboarding_acceptance.md)。
- 宿主简单设置页（`static/plugin_default_settings.js`，2026-12-03 用户截图“账号选择怎么是这样的”）：可选多个账号的角色（`binding_cardinality: many` 或 `collection`）用勾选列表显示账号名与登录状态，不用原生多选框（要按住 Ctrl、看不出选了哪些）；单账号角色仍为下拉；必填角色一个没勾时不保存并提示。参数名取 config_schema 的 `title`，插件清单须为每个参数写中文 `title`，否则显示英文键名。卡片上插件只因账号卡在等待依赖时，没选账号显示“需要选择账号”、选了未登录显示“账号未登录”，不显示笼统的“依赖阻断”；声明了后台手动入口但未就绪时提示“完成设置后可手动执行”，不说“未声明后台手动入口”。回归见 `tests/test_plugin_default_settings_browser.py`。
- 专属设置页桥接 `context` 只读 Agent `/internal/v1/automation/instances/{id}/settings-resources` 取资源池（2026-11-13 起），不再请求整个插件目录；后者要编译全部实例并解析飞书名称，曾使每次打开设置等待数秒。设置包文件（html/css/js）按（实例, 路径）在 Console 进程内缓存 10 分钟，安装、升级、启停、卸载等清目录缓存时一并清除；命中缓存时 Console 自行要求超级管理员。页面渲染取到的 settings-context 供同一桥接会话首次 `context` 复用一次（120 秒内），iframe 重载仍重读。2026-11-13 线上实测改前一次打开约 16 秒（整个目录 9.5 秒、其余 5 次 Agent 调用各 1.2–1.8 秒）。设置框加载期间显示“正在打开插件设置…”。桌面 `.main-content > * + *` 的间距重置不作用于 `dialog`，否则模态框贴顶（回归见 `tests/test_date_range_and_upgrade_browser.py`）。
- 插件专属设置页必须先安装宿主消息监听器，再给隔离 iframe 设置 `src`，防止缓存子页的首次配置请求丢失；时序回归见 `tests/test_plugin_settings_initialization.py`，真实保存／改绑／历史恢复验收见 `../tests/v32_acceptance/custom_settings.py`。
- 插件设置保存（含历史恢复与卡片 `/configuration`）等 Agent 最多 90 秒：配置约 2 秒落库后还要切换插件代次，2026-11-25 跨地域库实测共约 28 秒，原 25 秒上限使页面误报超时并留着旧版本号，下一次保存被拒。同日起设置页保存在新代次生效后即返回、旧代次由 Agent 后台收尾（本地模拟约 8 秒，页面提示“通常需要 10 秒左右”），卡片 `/configuration` 仍同步切换；插件目录缓存遇到准备、切换、排空中的实例只保留 5 秒（`AUTOMATION_CATALOG_TRANSITION_FRESH_SECONDS`），不把短暂的“同步中”在页面上留一分钟。仍超时时 `services/automation_plugin_management.py` 回读一次 settings-context，版本号已前进且配置、账号、资源与提交的一致才报“已保存（后台还在切换）”，否则返回 `PLUGIN_SETTINGS_SAVE_UNCONFIRMED`。Agent 把配置版本冲突改为 `PLUGIN_SETTINGS_VERSION_CHANGED` 的中文提示。宿主页同一时间只转发一次保存（其余回 `PLUGIN_SETTINGS_SAVE_IN_PROGRESS`），出错时把错误码交给设置页，冲突/未确认时在提示条给“载入最新设置”（重载 iframe）；未声明 `bridge_client: 2` 的旧设置页保存成功后自动重载，以免旧页 15 秒自行放弃后停在旧版本号；设置页发来的 `boyi.settings.resize` 只用于把 iframe 高度设为页面实际高度，避免页中页滚动。回归见 `tests/test_plugin_settings_initialization.py` 与 `tests/test_plugin_settings_bridge_resources.py`。

## 寄件查询与验收

- `../docs/direct_waybill_query.md`：普通寄件查询、稳定来源/权限覆盖、精确补查、夜间范围发布与已验证边界；生产 scope 未核验时明确 partial，不猜来源。
- [隔离验收环境](../tests/v32_acceptance/environment.md)列出测试库和浏览器准备步骤。完整验收、宿主冻结与插件回退见[维护手册](../docs/low_maintenance_v32.md#复现与发布准备)。

- 迁移 `051_separate_boyi_waybills.sql` 将历史 `source=manual` 行原样迁至 `boyi_waybills` 并从通用表移除；新博益单仅写独立表。寄件列表按来源和 ID 绑定详情，打印 query 与作废 form 显式传 `source=manual`，避免跨表同 ID 串单；来源筛选显示“博益开单”。

## 财务账套与业务来源

[统一物流入口](../docs/boyi_mcp.md#一台电脑一个物流入口)按实际人员、账号和可见菜单查询。预付款分账号保留来源，一级与分部不能相加。原站报表只读，禁止动态地址和代填凭据。问题件核对页不得上传或提交，正式操作按独立授权和逐票确认处理。

开单确认的韵达、融辉、百世寄件账号统一显示业务账号备注和编号。备注仅用于展示，归集与续查只传编号。

迁移 116–122、144–148 与岗位操作见[多账套手册](../docs/finance_books.md)。总账按请求绑定公司，后台任务只用已授权且明确的账套。新增账套表须同步复合键、运行库投影、`book_tables.py` 与隔离测试。开单和出纳登记经会计复核导入，禁用原直记入口。凭证补件按账套、凭证及分录快照关联，使用独立 NAS 财务目录，客户共享不得访问。
侧栏与旧链接共用 `static/finance_books.js`。接口见 `services/finance_workbench.py` 和 `services/finance_workbook.py`。账套选择按标签页保存，上传、导出与浏览查询都要带账套。

## 司机派送

签收联预览和详情固定显示关闭按钮。已启用正常单自动提交时，具备派送操作权限的办公室人员可在详情逐票复核。仅 `POST /dispatch/drivers/review-sign` 受理当前原图的明确确认，校验单号、交付条件、照片版本和条码后交已有签收任务处理。已办理或结果不明只回查。详见[办公室签收复核](../devices/driver/README.md#办公室签收复核)。

2.4.6 的仓库扫码由 `services/driver_scan.py` 逐票复核，独立于待接单清单。司机扫一张子单即可查货、拨号，人工点齐上报后可派送。办公室在「异常 → 到货件数异常」核实并在融辉手动补扫，回查一致才可结案。上报不暂停派送，不修改正式统计或应签明细。

「司机派送」在「运单业务」分组的「回单管理」之后，`/dispatch/drivers` 使用 `driver.delivery` 权限，司机账号绑定现有财务司机。仅 `/api/driver/v1/` 下的指定 POST 操作由 `services/driver_delivery.py` 单独鉴权，设备不能使用后台权限。账号、自动提交与门店打印设置限超级管理员。手机打印事务提交后才能通知 Agent 提前轮询，通知不携带运单。门店打印只列出已配置电脑上支持原生 TSPL 的 GP-1334D 队列，选择后单独设为默认，检测和测试走 Agent 签名接口，不影响寄件队列。「异常」按运单去重，包括司机上报、需重拍、待核签收照和跨天待核。已送未签、跨天无法确认送达状态的票由办公室在「异常 → 跨天待核」处理，保留原司机和操作记录，核实前不能改派。仅有操作权限的人员可确认已送达或按后台许可退回待接单。确认送达不代替融辉签收，回查只核实结果，不重新签收。单独核实回单由办公室在运单详情处理，不计入异常。「签收联」「回单」分列展示司机当前上传的两类照片，点缩略图只查看对应原图。打印状态和失败原因在运单详情查看，不单设筛选标签，也不计入「异常」。主表按本站当日飞书应签明细已发布的行序、A–L 原值和颜色展示，仅追加签收联与回单两列。单号可查接单、改派、打印等记录。自提只读，表外待核与异常签收不能分配。已到货的 `future` 派送单标「未到应签日」，可提前接单和分配，不计入今日应签或免责。旧发布的空分类仍只读。待接单只含已发布可接的派送单；今日免责仍可接单，不计今日应签，历史规划时间不另判逾期。同步中或当日发布不可用时明确提示，不能按到货清单补出可接单或把未核数字显示为零。「待收款」只统计到付运费或代收货款有正金额的未签收单，同票只计一次。列表分项显示正金额，未取得金额单独提示，不推算为零。可直接确认开启自动签收，无需试跑记录，仅对新上传的正常单生效，异常单由办公室核实。待派和后台待接单共用派送范围，已确认改派其他网点或转自提的未接单不可接单或取号，已接单保留原归属。司机清单在可接或本人已接范围同步问题件原文，含正文另留电话，供加密离线查看。待派拨号按本站未接单版本逐票取收货电话，展示该票收货人拨号摘要，其他司机新增拨号先提醒。拨号结果按原司机和事件去重，接单后联系和异常按本人接单版本核验，通话截图与签收照隔离。仅司机明确确认的两类收货人联系问题件可提交融辉，其他截图不外传。问题件处置须同时具备派送和问题件处理操作权限或为超级管理员，结果不明只能回查。拨号明细区分收货人、发货人和发货网点，记录中不保存号码，点击不表示接通。设备操作 history 和 print-status 只查本人当前接单版本。照片核对原主单与回单号，文字辅助认单进入人工复核。`services/driver_route.py` 负责分列查询、排序和本人导航前复核。`scope=pool` 仅对本站未接单按地址排序，可含未到齐货物，禁止回站和导航复核。`step=locate` 仅按单号和版本补查待派地址，写回前复核，不覆盖人工定位。高德调用须在数据库事务以外执行。仅超级管理员可设置回站入口和分段点数。

已登录司机通过 `POST /api/driver/v1/app-update` 检查版本，通过 `POST /api/driver/v1/app-download` 下载匹配当前版本号和摘要的安装包。Console 只读服务账号主目录下的 `.boyi-driver-updates/`，不接受下载路径。更新包发布见[司机端说明](../devices/driver/README.md)。

## 司机费用与财务对账

派件账单和手机扫码支持人工填费、待填草稿与批量原位修改。费用申请使用 driver_claims.js。财务账簿的接货及发货费用使用 finance_pickups.js，司机付款、派件毛利及制证从 finance_books.js 进入，沿用账套权限。详见[财务账簿](../docs/finance_books.md)。

## 后台数据表与插件入口

- 2026-12-26 采用用户指定的 Accordee 风格数据表。沿用原生表格语义和现有操作，`templates/base.html` 统一加载 `static/data_tables.css`、`static/data_tables.js`。列宽与工作台遵循根目录 `DESIGN.md` §7。状态计数须与结果使用同一查询快照，失败和未查询不能显示零条。
- 页面动作只通过 `services/page_tools.py` 中固定的 MCP 工具进入业务。跨服务调用使用签名的 `services/business_calls.py`。已有页面的插件按钮和标签页由 `routes/page_extensions.py`、`services/page_extensions.py` 与 `static/page_extensions.js` 管理，不执行插件 HTML 或脚本。无效入口须撤销，原有基础查询仍可用。
