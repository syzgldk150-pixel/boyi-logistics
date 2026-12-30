---
module: 自动化插件平台 v2
type: 开发手册
tags: [ZIP 插件, service_v2, Host API, 独立插件]
related: [identity_and_unified_chat.md, architecture_direct_invocation.md, ../agent/service_v2_plugins/README.md, ../agent/docs/service_v2_developer_tooling.md]
status: active
updated: 2026-12-30
---

# 独立插件与宿主接口

## 当前实现与线上状态

启动恢复入口时先读取当前实例启停状态。停用的实例保留已验证的持久代次记录，但不恢复命令、路由或服务的活跃入口，避免与现用实例冲突。

Service V2 插件是包含实际业务代码的独立 ZIP。宿主负责账号、权限、接口、隔离进程、执行记录和安装升级；插件负责字段适配、筛选、计算和业务步骤。短插件触发后直接启动，结束后返回结果，失败和取消不会留下待领取任务。

现有正式业务均已提供 V2 包和生产接口适配，安装、打包、隔离进程执行及写后核验均有实际测试；隔离测试仍不代替线上业务验收，线上版本以发布报告和后台实例记录为准。

系统只运行 Service V2。2026-10 删除了 V1 运行时、V1→V2 迁移配对、签名发行、Windows Worker 与旧逐日财务采集：Agent 只投影和执行 `runtime_model=SERVICE_V2` 的实例；Connector 可调用的 Host 原语只来自 `agent/agent/automation_plugins/reviewed_primitives.py` 的静态清单；固定飞书命令与既有 Webhook 的插件归属写死在 `agent/agent/automation_plugins/fixed_entrypoints.py`。迁移 064 删除了数据库中的旧插件行（含旧控制平面历史与未知写记录）和迁移配对、018 引导、Windows Worker 等旧表，财务账本保留；被删行在迁移时先导出为 JSON 存入迁移备份目录。核心发布只复制 `agent/scripts/release_scope.py` 列出的当前包。

插件清单、业务文件归属、局部测试和打包命令见[当前插件维护入口](../agent/service_v2_plugins/README.md)。

R7 车线每日打卡包 `r7_vehicle_checkin_v2` 1.1.0 使用通用账号 `http.request`，查询、提交和核验规则均在 ZIP 内，支持宿主账号选择及默认关闭的项目定时。通用能力首次需要核心更新；后续同系统业务只升级 ZIP。详见[通用账号请求](../agent/docs/plugin_account_http.md)。接口证据、构建方式与本次验收范围见 [R7车线每日打卡](../agent/docs/r7_vehicle_checkin.md)。

自提和分批的选择上限、问题件计划、到货统计的分批判断均由包内规则决定。Host 绑定已提交计划并核验读写证据。见[业务规则与 Host 的边界](../agent/service_v2_plugins/README.md#业务规则与-host-的边界)及[协同升级顺序](../agent/service_v2_plugins/README.md#显式计划协议的协同升级)。

## 插件解释器与双槽切换

[Python 迁移演练](../agent/deploy/slots/PYTHON_ACCEPTANCE.md)表明，同为 3.10 仍可能无法互用已安装副本。按[迁移方案](../agent/deploy/slots/PYTHON_MIGRATION.md#再准备全新环境和插件)用原可信材料准备可回退的新版本或新代次。禁止把旧声明扩展到新小版本，或用模拟器结果代替候选预检。

新安装插件的 `pyvenv.cfg` 使用基础 CPython 的 `bin` 目录。预热和正式启动共用同一检查。安装根下的 `venv/bin/python` 必须是可执行的独立普通文件，解释器和配置都禁止软硬链接。配置须有唯一合法的 `home`，明确关闭系统包继承。所有解释器副本逐字节匹配受信基础解释器。历史 Agent 路径仅用于识别受管目录格式，无须访问或挂载旧环境。识别旧 `runtime-deps-<双锁摘要>` 及新 `runtime-deps-v2-<清单摘要>-<实例标识>`。同锁多构建时仍须与当前受信基础解释器逐字节匹配。原副本不兼容时停止预热，另行核准重建插件环境。禁止按历史路径取回旧解释器或在槽位回滚时撤销插件安装。详见[双槽兼容顺序](../agent/deploy/slots/README.md#兼容顺序)。

备用槽显式开启预检，独立于调度器只读开关。只收集启用项目的 `COMMITTED` 代次，激活阶段限 `ACTIVE` 和旧记录的空值。结束数据库读取快照后，在注册服务、投影路由和冻结旧槽前，按安装路径和当轮文件身份去重，串行启动探针。单次最多 5 秒，整轮最多 45 秒。超时终止并回收子进程，身份变化或预检失败均阻止就绪。

探针使用与正式执行相同的 Bubblewrap 隔离、只读挂载、prlimit 和受信 `PYTHONHOME`。它在空的临时目录中以 `-S -s -B` 启动安装副本并核对 Python 版本、基础前缀与 ABI。无网络、无 Broker 挂载或能力，不加载 `.pth`、`sitecustomize` 和业务入口。正式执行仍核验安装完整性并按隔离虚拟环境加载依赖。

回归见 `tests/test_plugin_venv_home.py` 和 `tests/test_automation_plugin_contribution_runtime_v2.py`。

## 只读预览与未启用定时

扫描、自提和分批的后台按钮及预览确认接口支持 Service V2 的实际实例 UUID。扫描首次调用按 V2 目录已验证的 `super_admin_upload/builtin_bundle` 来源识别并执行只读预览；正式调用必须绑定本实例、当前代次、当前账号发起且未过期的预览。Console 按真实 Invocation 的插件身份区分扫描和候选列表，不用浏览器参数推断执行阶段。V1 的签名来源判断不适用于 V2 安装。

扫描批次规则归插件：Host 对 `preview_evidence` 校验结构、候选集合及批次总量约束，将插件给出的 `batch_count/batch_plan_sha256` 原样绑定到本次正式确认，不按 Host 的默认批量重新生成计划。插件正式执行前重读来源并重新计算、比较同一计划摘要，变化时在首个写入前失败；实际提交继续由 Host 写回执和独立账本读回核验。这样插件调整默认批量不需要同步修改 Host。历史 Run 的冻结恢复规则仍只服务历史核验。

回归：`tests/test_direct_preview_state.py` 覆盖预览状态与正式绑定，`tests/test_scan_preview_binding.py` 覆盖正式确认入口条件，`tests/test_scan_codes_action_payload.py`、`tests/test_production_v2_packaged_protocol.py` 覆盖批次计划摘要和确认后漂移时零写入；Broker 使用可核对的测试账本，不代表生产扫描已经执行。

`agent/agent/automation_plugins/harness_permissions.py` 是只读能力投影的单点。注册 Harness、生成模型工具目录和发放实际 read/compute 调用权限时，按 Host 注册表保留明确的只读操作。打卡插件可查询预检及核验接口，但正式提交接口不会进入这次只读调用；service.invoke 仍在分发前核验实际目标及当前调用的 effect ceiling。原签名权限不修改，缺字段或治理伪造直接失败。

实例可以保留已关闭的物理定时配置。未启用的 Scheduler contribution 对应物理行必须关闭且参数为保存层明确写入的空对象；仍核对其声明、实例、代次和配置版本，但不把空对象当作可执行参数。它不产生可调用定时合同，也不阻止已有的手动和 AI 入口；重新启用时必须按当前设置编译并完整校验执行参数。意外开启的物理定时、未声明入口或配置漂移仍报错。

复现回归：`PYTHONPATH=agent:. PYTHON_DOTENV_DISABLED=1 python -m pytest -q tests/test_service_v2_read_capability_lifecycle.py tests/test_service_v2_disabled_schedule_contract.py`。这些测试核验真实生产 Manifest 的编译、注册、代次切换和撤销，以及实际 Broker 的读取放行与提交拒绝；不代表执行了真实打卡。

## 已有页面中的按钮和标签页

在 `contributes.console[]` 中按需增加 `mount`。[声明示例与打包步骤](../agent/docs/service_v2_developer_tooling.md#为既有页面添加功能)展示了实际仓库插件。未声明挂载的旧包维持原入口。宿主只接受 [PAGE_PATHS](../shared/page_extensions.py) 中的页面，插件不能注入 HTML、脚本、跳转地址或新增侧栏。

挂载来自已激活代次，同时检查页面权限、项目权限、配置与入口开关。点击时重新核对当前实例、代次、配置版本和包摘要。配置变化、停用、升级和卸载都会使旧句柄失效。已打开的页面定期同步入口，旧链接不能继续执行。已有手工录单的 actions 和 validators 仍按原固定槽位授权。

页面在前台时，每 20 秒核对插件入口。卸车追踪打开后每 8 秒核对一次，事件版本变化会刷新同一疑点。失去访问权限或收到不完整、重复的入口清单时撤下旧按钮和结果。临时断网会显示状态警告，超过一分钟未能核验时收起入口。切换后台页面后，先前按钮的迟到响应不能跳转当前页面。基础业务仍可单独操作。

代理把旧包请求和新包的工具名解析到同一组已审核的宿主工具。新请求仍受原有角色、参数、调用上限、写入保护和调用证据约束。新增工具或更改公共输入合同先更新核心。详见[执行与升级说明](mcp-execution.md)。

## 用户入口与权限

- `/automations` 管理全部插件的安装、设置、运行、定时、启停、升级和卸载；采集器类插件与模块数据源页已随迁移 102（2026-12-04）删除。
- 后台账号、飞书与微信都按所属人员的身份权限判断：页面与 Console 接口用“后台页面”组，飞书、微信与后台 AI 助手调用插件用“机器人”组（写类插件可设为“需确认”，在创建 Invocation 前要求本人确认）；超级管理员拥有全部权限。权限变更实时影响页面、接口、固定查询及插件调用，见[身份与统一对话](identity_and_unified_chat.md)。
- Console AI 与飞书自然对话共用会话服务、当前激活模型和工具目录。固定关键词直接进入插件，不额外经过模型。账号与渠道身份仍分别核验。
- AI 可以调用当前身份获准使用的已安装插件。扫描、自提、分批先返回预览，正式执行使用宿主持有的一次性确认；模型不能自填账号、资源、执行身份或任意业务参数。
- 安装、升级和权限管理要求真实超级管理员。读取结果和执行插件使用当前角色权限及该插件的入口设置。

## 包合同与开发入口

ZIP 根目录包含 `manifest.json` 和 `payload/`；声明专属设置页时可包含 `settings/`。根目录不能再套一层文件夹。

Manifest 必须明确 `schema_version=2`、`runtime_model=service_v2`、版本、Host API 范围、运行方式、服务、操作、账号/资源角色、能力及贡献入口。解析失败直接拒绝，没有其他格式可回退。

V2 由超级管理员上传无签名 ZIP，按内容摘要确认传输及已安装字节。相同版本不能覆盖不同内容。升级前检查权限、接口和配置兼容性；当前代切换完成后新调用才使用新包，旧调用排空。回退使用该实例已安装过的精确版本，不从同名目录猜测旧包。

现有 Console 入口只新增真正可选的运行时输入时，升级器先以旧合同核验保存的调用模板，再按目标合同迁移新增的 Host resolver。已有的飞书入口可以同步添加同一组同名、同规格的可选输入，前提是两个入口指向相同服务和操作，治理一致且均为低风险只读。飞书单独增加字段、写操作跨入口扩展或新增必填项均不在自动迁移范围。原参数、既有 resolver、服务目标、治理、账号和资源绑定、定时及启用入口必须保持一致；新增必填输入或改写既有字段仍拒绝。模板、配置与策略见证和版本切换在同一事务提交，失败全部回滚，重复请求沿用原请求标识。

主动回退到本实例已经提交过的历史版本时，按相反方向核对上述可选输入变更。宿主及共享仓储分别校验历史版本，要求插件、版本、包和清单摘要、信任来源、运行模型及已提交快照一致。仅注册过、准备失败或只有相同版本号的其他包均不可用于回退。

Manifest Schema 位于 `agent/extension_sdk/schemas/manifest-v2.schema.json`。通用本地开发命令见 [Service V2 开发工具](../agent/docs/service_v2_developer_tooling.md)；现有业务优先使用 `agent/scripts/plugin_maintenance.py` 选择对应插件进行测试和打包。

设置页运行于独立 sandbox iframe，没有主页面同源权限或任意网络权限；通过会话绑定桥读取和保存自身配置。账号和表格只使用宿主返回的不透明引用。设置保存与定时保存分别校验版本并相互保留。“每天指定时间”的时间点属于主系统定时器，只改时间点时以目录提供的定时摘要 `schedule_sha256`（保存参数 `expected_schedule_sha256`）和配置版本 CAS 改写当前已提交代次的定时行并只同步该插件的定时任务，不新建代次；定时方式与开关仍是代次内容。

### 可调整处理流程（积木 + 流程配置）

插件可在 `config_schema.properties.flow` 下以 `x-flow` 声明自己的积木（`blocks`）、条件可用字段（`fields`）和默认流程（`default`）。积木的能力仍写在包内代码里、随插件测试和升级；后台只能调整用哪些积木、顺序、参数和筛选条件。未声明 `flow` 的插件行为完全不变。规则全部由 `shared/plugin_flow.py` 在代码里检查，不靠提示词：

- 安装时检查声明（`manifest_v2.py`）：积木效果只能是 read/compute/internal_write/external_write，带条件的积木必须是 compute；必须积木、锁定积木和默认流程本身要合规。
- 保存时检查流程（`configuration.py`，设置页、宿主简单设置和流程页都走这里）：只能用声明的积木；必需积木不能删；锁定积木保持原先后顺序；`requires_before` 要排在前面；外部写入积木必须是最后一步；条件只能用前面步骤已取得的字段，运算只有 eq/ne/in/not_in/gte/lte 与 all/any 组合；参数按积木的闭合参数 Schema 校验；最多 10 步。
- 流程保存在实例配置的 `flow` 字段，复用配置 CAS、修改记录与恢复；包内解释器（随包携带 `payload/plugin_flow.py`）运行前再校验一次。
- “一句话改流程”：Agent `plugin_flow_editor.py` 经共用 AI 任务网关（任务 `plugin.edit_flow`）让模型在积木范围内给出新流程，必须通过上述校验且最多改动 3 步，不合格带错误重试；需要插件没有的积木时返回 `out_of_scope` 和开发需求文字。AI 只给方案，不保存。
- 试运行用最近的历史记录只计算每一步筛选后的剩余数量，不执行任何积木。
- 接口：Agent `GET /internal/v1/automation/instances/{id}/flow`、`POST .../flow/ai-edit`、`POST .../flow/dry-run`（签名管理员）；Console `/automations/{id}/flow` 页面（仅超级管理员），保存经插件设置接口。

当前试点为 `customer_problem_auto_reply_v2`（1.1.0）。

## 运行与宿主接口

插件采用 `on_demand` 独立进程，在 Linux Python 3.10、Bubblewrap 和资源限制下执行。`resident` 尚未实现，应明确返回 `RESIDENT_RUNTIME_UNAVAILABLE`。隔离环境不可用即失败，不在宿主进程回退执行。

每个服务操作声明精确 effect：`read`、`compute`、`internal_write`、`external_write` 或 `destructive`。预览按预览操作确定权限和读写类型，不因为同一包还有正式写操作而被视为写调用。

`service.invoke` 只接受 Manifest 声明的服务和操作。插件不能任意访问宿主 Python、SQL 连接、文件、网络或第三方凭据。宿主 `production_connectors.py` 注册已实现的到货、扫描、问题件、寄件、签收、财务、客服和每日应签接口。融辉网点打卡复用已审核的 `browser.session` 动作；R7 等新网页业务通过包声明的 `http_requests` 使用通用账号请求，宿主不增加专用业务接口。测试用 tracking fixture 只供显式隔离测试使用，不是生产物流接口。

财务来源连接器 `connector.boyi.finance_sources@1`（不绑账号）只提供三个操作：
- `list_sources`：列出本实例负责的财务来源与待解析账单；
- `read_file`：分块读取本实例负责来源的待解析文件，每次不超过 4 MiB，文件被批次使用后失效；
- `submit_batch`：提交标准流水契约 v1 批次。在线来源的证据只认本次调用中只读 `http.request` 的宿主观测。

记账规则全部在 `shared/finance/`，开发说明见 [财务连接器契约](finance_connector_contract.md)。

Connector 在宿主解析当前账号和资源，验证输入和调用范围，并记录真实操作观测。敏感内部身份不进入模型或插件返回值。缺字段、分页不完整、范围不明、重复游标、空响应或权威回读失败必须给出具体失败结果；退出码或 `success=true` 不能替代业务成功。

统计完成完整查询后得到的明确空记录集合，按“无数据”清理本次统计及分批汇总，并独立回读确认没有旧记录残留。它不同于外部表格空响应、缺表头或解析失败，后者仍明确失败。停用且已退出迁移的 V2 准备失败实例可从后台请求卸载；实际卸载仍由 Agent 核验活动调用、未知写、代次排空和清理结果。

终态执行详情附带本次 Invocation 的写入核验摘要，页面显示已确认、未确认数量及未确认记录编号。查询严格关联本次调用及对应代次租约，不读取其他任务的结果，不暴露业务请求内容；旧失败记录保持原状态。这是只读诊断，不会重试写入或清除未知写。

写动作由宿主记录写尝试，完成后按具体业务进行独立回读和结果验证。写入结果未知时保留事实，不自动重发原写。新调用不查询历史失败记录决定准入；只有仍活跃的同实例调用及真实写目标协调会影响本次执行。

Registry 按已提交代次发布服务和入口。准备新代时完整校验，原子切换后才开放；停用、卸载和空代撤销实际路由。旧代可排空已开始的调用，但不继续接收新调用。

## 定时、飞书、Webhook 与事件

定时复用现有 APScheduler 和已保存时间，不生成默认业务时间、不补跑停机期间的任务。启用的定时贡献必须有真实 schedule。关闭定时仍保留时间和业务设置，但不要求开启定时入口，也不注册可执行 Job；重新启用时按当前设置编译执行参数。默认 cron 只接受当前宿主可无损表达的格式。

固定飞书命令及动态插件命令都使用可信消息身份和精确匹配，沿用登录、确认、取消等交互优先级。命令冲突拒绝整个新代，不选择第一个插件。单号文本使用统一确定性查询；自然语言对话才进入共用模型。

现有扫描、统计、签收状态三个 Webhook 的映射由 `agent/agent/automation_plugins/fixed_entrypoints.py` 单点定义，只发往对应插件唯一启用、当前 contribution 精确声明该路由的实例，不开放任意新公网路由或任意请求参数。

通用 Webhook/Event Dispatcher 的 `READY` 只说明持久注册与当前进程入口绑定有效，不代表已经存在公网传输或外部事件总线。`durable=true` 事件仍不可用，不隐式降级。跨进程调度、持久事件重放及未来长任务不属于本轮短插件运行机制。

## 实例与依赖

插件自身入口按精确实例、包和已提交代次调用；安装其他版本或重复实例不能阻断该入口。目录中的跨插件依赖只计算已启用、已配置且提交稳定的实例，待配置和停用实例不占可调用路由。同一服务存在多个可调用实例时，裸服务名依赖仍明确拒绝，不按安装顺序或版本高低选择。真实 MySQL 安装新版 ZIP 后继续执行原统计实例的回归见 `tests/test_arrival_v2_configuration_mysql.py`。

统计与到货清单 Connector 共用 `list_connectors_v2.encode_arrive_page_result`，将现有读取适配器的固定列数组无损映射为字段对象；缺列、多列仍报错，不新增平台字段或业务默认值。
