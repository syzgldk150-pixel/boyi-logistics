# agent

Service V2 候选投影必须携带正整数 `selection_limit`，确认按同一预览上限校验，缺失即失败。问题件查询必须显式绑定类型、责任方、说明摘要和顺延标志；分批快照接受插件提交的完整分类，Host 不重算业务规则。

双槽候选只读预热，禁止中断结清、调度、渠道消费及业务写入。交接时核验调用、待确认事项、真实 MySQL 所有权和渠道租约。激活结果不明时禁止重复执行。跨包组合放在 `../release_composition.py`、`../release_channels.py`，核心发布检查使用 `release_safety.py`、`release_history.py`、`release_activity.py`、`release_forward.py` 和中立协议。按[在途任务检查](../../docs/v4_history.md)独立计数。任务失败等终态在收尾后立即退出，历史调用、已释放租约和已终结回执不参与发布核对。仍在执行、未释放或未完成的消费继续保护。常驻收件通过 `channel_inbox.py`、`channel_reader.py` 与[渠道交接](../../docs/v4_channels.md)核对，只有激活后的唯一 Agent 可以取件。已结束的接收故障由持锁读者通过 `channel_history.py` 核实后归档，历史交付结果保持原状。未结消息、未确认回执、半包和身份不明仍阻断交接。

## 当前身份与统一对话边界

微信个人号（官方 iLink Bot）：`wechat_bot/` 不依赖飞书，`ilink.py` 按腾讯官方插件 2.4.10 的请求格式调用，`tokens.py` 只在 `state/wechat_bot/` 以 0600 保存令牌与游标，`service.py` 负责扫码绑定与解绑，`channel.py` 持 MySQL 命名锁轮询并只接受扫码人本人的消息。细节见[维护说明](../../docs/identity_and_unified_chat.md)。

统一对话与身份：`harness_application.py` 是后台与飞书自然对话的唯一会话服务（后台 AI 助手的发起人标为 `channel="agent"`，用身份的机器人组）；机器人“需确认”的写类插件由 `orchestration/agent_confirmation.py` 在 `invoke_direct` 创建 Invocation 前拦截，各渠道问本人确认后在 `person_confirmed()` 内重新提交；`channel_chat.py` 处理可信渠道身份，`chat_text_queries.py` 统一单号与财务文本查询。`core.py` 不再运行第二套 LLM 循环。身份权限在每次工具/插件调用重新核验，不同会话独立并行。统计 V2 的正式连接器位于 `automation_plugins/arrival_connectors_v2.py`。系统只运行 V2；Connector 复用的已审核 Host 原语（`automation_plugins/host_primitive_*.py`、`reviewed_primitives.py`）是当前能力，不是遗留代码。细节见[维护说明](../../docs/identity_and_unified_chat.md)。

当前调用架构见 [直接业务与插件说明](../../docs/architecture_direct_invocation.md)。`direct_readers.py` 管理固定查询的参数、角色与临时能力；`automation_plugins/direct_invocation.py` 管理插件独立调用。

- 客服问题件采集（`customer_collection_*`、`customer_source_projection.py`、`plugin_business_results.py`、Connector `connector.boyi.customer_sources@1`、发布后的“补跑漏掉的定时”）已于 2026-12-04 随迁移 102 删除；问题件一律实时读原平台（`tms_runtime/problem_live.py`），`automation_plugins/customer_connectors_v2.py` 只剩客服自动回复 Connector。

- `business_query.py` 的经营摘要按中国业务日期读取当前 `automation_plugin_invocations.started_at`，计数及新鲜度来自同一只读快照；终态口径复用共享 Invocation 定义，未知写不计成功，空数据明确返回 `NO_DATA`。直接 reader 继续校验角色与参数。`BusinessFinanceQueryService` 由组合根注入 `shared.finance.FinanceRepository`，只读取总账利润表口径（营业收入、营业成本、期间费用、利润、凭证数、已封账月份和提示）；读取失败返回 `BUSINESS_QUERY_UNAVAILABLE`，不输出金额。隔离 MySQL 验证见 `../../tests/test_automation_operations_invocations_mysql.py`。

- 连接器流水用于银行对账。需补登的流水由人勾选并指定收支类型，生成待复核的出纳登记。经会计复核导入后制证，详见[账套与业务导入](../../docs/finance_books.md)。

- `agent_actions/` 是机器人 Agent 层（方案见 `../../docs/identity_and_unified_chat.md`）：P0 的 `recorder.py` 把会话服务交来的每轮对话与动作判定（`SidecarResult.decisions`）经单个后台线程写入迁移 084 的两张表，仓储为 `../../shared/agent_action_audit.py`，写失败只记日志、不改变回复；本包不得导入 `tools` 或 `feishu`。回放评测 `../scripts/replay_agent_utterances.py` 与生产共用 `harness_online.build_system_prompt`/`plugin_tools_visible`，只记录选择、不执行。P1 起：`spec.py` 统一动作声明；`grounding.py` 把模型参数逐项核对到用户原话（文本须是原话片段、数字须在原话出现、单号须在原话且格式通过，其余类型不接受），核对不了就反问；`gateway.py` 按身份、功能、对象、数据、审计五项检查给出执行/确认/复核/澄清/拒绝；模型填了参数的写操作或在提问语句里选中的写操作一律先确认（`orchestration/agent_confirmation.confirmation_required`），预览类首次调用只出候选；写操作提交前经 `recorder.audit_before_write` 同步落库，写不进就不执行；`pending.py` 是后台 AI 助手的待确认存储。插件工具不再按动词正则隐藏，模型可用 `ask_user` 反问。飞书/微信执行在 `../feishu/conversation_plugins.py`。P2 起：业务手册服务 `handbook.py`（编译经 AI 任务网关 `handbook.compile`，规则在 `../../shared/agent_handbook.py`，存储 `../../shared/agent_handbook_repository.py`，接口 `handbook_api.py` 仅超级管理员），`agent_actions/trial.py` 试跑只选择不执行；运行时快照经 `harness_runtime` 交给 `harness_online`：术语附在原话后供参数核对，样例与带条件规则进提示词，不带条件的 `forbid/ask_first` 由网关强制。P3 起：`agent_actions/business_actions.py` 提供问题件查询、回复与回单查询，以及按“业务手册 → 计算规则”全部已生效版本算费用（`agent_actions/fee_actions.py`，2026-11-20 报价 P3 替代 C3 上楼费：费用名称与参数由代码读运单和本人原话；2026-11-27 起 AI 另给“想算的费用”和“标准说法=原话”条件（`grounding.py` 的 `x-ground`，原话须在本句、一段原话只对应一个条件，没说的不补、按规则默认值），只补代码没读出的部分，缺的一次问完，同组取大，每次写 `agent_fee_quotes`），组合根 `main.py` 的 `_agent_business_actions` 注入业务接口与客服账号来源；结果由代码渲染，回复只针对本人上次查询结果并须确认。P4 起：`agent_actions/review.py` 处理“需他人复核”请求（`review_api.py` 仅超级管理员），执行器由组合根注入（后台插件、飞书原会话指令、问题件回复），同意时核对发起人并在 `orchestration/agent_confirmation.reviewer_approved()` 内只执行一次。

- `llm_client.py` 只对当前 DeepSeek 配置查官方余额。暂停后由已接管业务的进程每分钟复查，手动刷新与自动复查串行。仅有效结果可改变状态，配置审计与实际调用按本次激活时间恢复暂停状态，不伪造任务成功。
- `ai_tasks/gateway.py` 是 AI 任务的共用网关（阶段 0，迁移 074）：任务契约在 `../../shared/ai_tasks/`（`AITaskSpec` 定义任务 ID、提示词版本、系统提示、校验函数、重试与超时；`model_override` 预留，当前非空即拒绝），审计仓储为 `../../shared/ai_tasks/audit.py`。网关只用全局唯一激活模型：先以 `redact_sensitive` 脱敏输入，再要求 JSON 输出并经任务校验；不合格时带错误重试（最多 2 次），供应商错误不重试。余额不足时暂停当前模型配置，客服建议在收集依据前退出，自动起草还须先确认存在已获授权且未锁定的使用中模板。每次运行写一行 `ai_task_runs`（只存输入哈希、脱敏输出、校验后结果），成功结果写入审计后才返回，审计失败即不返回。`run(..., images=...)` 可带图片（截图报价 `screenshot_quote.py` 使用），审计只记图片哈希。网关不保存业务数据、不调用工具；新增 AI 能力必须经此网关，不得直接调用 `llm_client`。回归见 `../../tests/test_ai_task_gateway.py`。

- `customer_advice_reuse.py` 与迁移 125 让人工和自动起草共用最近一次核验通过的同票建议。复用须核对当前业务指纹、模型配置、提示词、引用和成功审计。自动发送前重读原平台和依据。
- `customer_service_ai.py` 为客服问题件生成 AI 建议并维护案例库（阶段 1，迁移 075）：依据来源由组合根 `../customer_service_ai_composition.py` 注入（本地运单、仓库扫描、物流轨迹、飞书知识库，均只读，已有建议核验失败时不得复用或自动发送）；经共用 AI 任务网关调用，场景只从 `cs_scenarios` 固定集合选择，回复经 `../../shared/customer_service_ai.py` 的 `validate_suggestion` 校验（事实须出自依据、不得承诺）。案例少于 3 个的场景只整理依据不代写回复；破损、丢件/赔付锁定为人工。`record_case` 只记录人已发出的回复，不写平台。接口为 `/internal/v1/admin/customer-service/ai/{suggest,cases,status}`（`customer_service` 权限）。回归见 `../../tests/test_customer_service_ai.py`。 阶段 2 起，建议前用 `rank_similar_cases` 从 `cs_cases` 选最相似的最多 3 个案例交给模型参考（不搬用别的件的事实），`stats` 汇总各场景分档与近 30 天采纳情况（`/internal/v1/admin/customer-service/ai/stats`）。 阶段 3 起，案例落库后在进程内后台判断是否提炼模板（`distill`，满 5 个案例、非锁定、无在用模板），草案经人在 `/internal/v1/admin/customer-service/ai/templates/{id}/review` 审核通过后才用于生成回复；知识库依据编辑时间变化时模板转为需复核并停用。 阶段 4 起，`auto_*` 方法为客服自动回复插件服务：只对人授权自动处理的模板，`auto_reply_plan` 从已存建议与模板重新核对后给出写入计划，平台写入在 `automation_plugins/customer_auto_reply_handlers.py`（写前回读、每件只回复一次、写后回读，不明即 `WRITE_OUTCOME_UNKNOWN`）；组合根经 `plugin_core_adapters/customer_auto_reply.bind_customer_service_ai` 延迟绑定服务。

- `plugin_flow_editor.py` 是插件“一句话改流程”（阶段 5）：规则在 `../../shared/plugin_flow.py`（声明、校验、条件、改动计数、试运行），本模块经共用 AI 任务网关（`plugin.edit_flow`）让模型只在插件声明的积木内给出方案，必须通过校验且最多改 3 步，超出积木范围返回开发需求；不保存配置。保存走插件设置（`automation_plugins/configuration.py` 保存时再校验）。接口 `/internal/v1/automation/instances/{id}/flow`、`/flow/ai-edit`、`/flow/dry-run`。回归见 `../../tests/test_plugin_flow.py`。

- 当前扫描／自提／分批公共预览合同为版本 3：`preview_state` 明确区分 `AVAILABLE/CONSUMED/EXPIRED`，`can_confirm` 只能在 AVAILABLE 时为真。已使用优先于到期状态，正式处理结果仍读取对应 Invocation；不改变签名插件的业务预览绑定或一次性消费边界。
- 扫描插件显式要求跳过选站异常时，只有融辉完整返回且同名网点编号有零个或多个的子单可列入异常。回执须绑定异常单号和原因，核对实扫、已签收或已扫、异常三个集合无重叠且覆盖本批。响应异常、上传失败和回读不明仍停止。
- 扫描批次计划由已安装插件独立生成；Host 校验预览结构、候选集合及批次数量约束，原样绑定插件提交的批次数与计划摘要，不按宿主默认值重新分批。插件在首个写入前重读来源并校验完整计划，Host 仍核验实际写回执与独立读后证据。
- 预览生成与确认的 UTC 时钟允许共享合同中的 3 秒短时回拨容差；超出该窗口的未来时间及真正到期的预览仍拒绝。隔离复现见 `../../tests/test_direct_preview_state.py`。
- 融辉打卡的只读能力检查只接受已核验的“交接任务管理”精确菜单名称，仍要求唯一入口与真实页面标记（`FIND_TAB_SHIFT_HANDOVER_TASK`/`TAB_SHIFT_HANDOVER_TASK_UPT`）；不使用包含匹配或任意首条菜单。

## 目录职责

`ai_service/` 维护电话客服的授权、名单、通话和录音。设备只接入独立认证的 WebSocket。每批需员工确认，断线或执行状态不明时禁止自动重放。

`agent/` 负责直接业务接口、独立插件调用、工具注册、既有定时、账号会话及 Agent 对话；旧 Command/Run/Step 编排代码已于 2026-11 删除。

## 修改入口

重载插件计划时保留由 `agent/main.py` 注册的固定任务 `finance.daily-check`。由 `shared/finance/daily.py` 校验业务日及提醒状态，不在调度器重建财务规则。

- 启动只按持久 committed generation 恢复 Service V2 注册；数据库只存 `runtime_model=SERVICE_V2` 的插件版本与代次（迁移 064 删除旧行并加约束），解码任何其他运行模型都会失败。见 `../../docs/plugin-platform-v2.md`。

- 发布暂停期间的调度刷新必须读取并严格校验全部当前任务，只有停止或暂停中的调度器可保留完全一致的注册。恢复、健康检查及单项目读取使用各自的数据库快照，不得跨写入复用。详见 [发布手册](../deploy/publish_to_ecs.md)。
- `automation_plugins/production.py` 重建 Service V2 入口前读取当前实例启停状态；停用实例只恢复不可调度的持久化证据，不保留命令或路由占用。不能先激活所有已提交代次再停用。生产组合只保留 `reviewed_primitives.py` 列出的 Host 原语，插件存储根来自 `release_config.py`。

- 固定飞书命令与既有 Webhook 的插件归属写死在 `automation_plugins/fixed_entrypoints.py`，只发往对应插件唯一启用的实例。到货统计和到货清单共用 `automation_plugins/list_connectors_v2.py` 的固定列转换。

- 插件版本升级：`automation_plugins/mysql_repository.py` 在同一 Unit of Work 内准备目标合同配置并暂存版本，失败整体回滚，已提交代次保持不变；`../../shared/automation_plugin_configuration_contract.py` 统一配置 witness 与精确升级目标校验。真实 MySQL 回归见 `../../tests/test_service_v2_optional_console_upgrade_mysql.py`。
- Service V2 升级仅在旧合同与保存模板一致时接纳新增的可选 Console 运行时输入。既有飞书入口仅可同步同一低风险只读操作、同一组同规格的可选输入。原调用参数、治理、目标、绑定和定时不变，目标模板与升级在同一事务提交。仅本实例已提交且历史快照与包摘要吻合的旧版本可反向撤销可选输入迁移。兼容边界见 `../../docs/plugin-platform-v2.md`。
- 改直接调用、权限、执行记录和历史查询：
  - 当前入口为 `automation_plugins/direct_invocation.py`、`orchestration/direct_project_invocation.py` 与 `tms_runtime/direct_business.py`。
  - 当前 Invocation 开始/结束使用明确 UTC，数据库历史时区不猜测。
  - 普通查询经组合根注入的 DirectBusinessService/reader，插件经 DirectPluginInvocationService 调用 PluginExecutionRouter；代次租约、写回执与 Broker 收据只绑定 Invocation。
  - `main.py` 是唯一组合根；`orchestration/` 不得导入 `tools`、`feishu` 或 Console。持久化统一走 `../../shared/orchestration_repository.py` 的显式 Unit of Work。
  - 已开始外部写且结果未证实时，本次 Invocation 终结为 WRITE_OUTCOME_UNKNOWN；保存真实回执，不重放旧调用。新请求建立独立 Invocation，必要历史核验不得隐式继续原业务。
  - 新请求的业务参数必须通过当前 schema、权威账号、项目权限与代次校验。
  - 当前直接执行受有界并发与实际资源控制；已受理请求遇临时资源忙时，仅在当前进程内有界等待，默认最多 30 秒且可取消；超时、过载、登录、数据或业务错误明确终结，无持久等待队列和自动补跑。调用生命周期持有实际账号使用登记，取消/超时后等线程或子进程真正结束及必要业务落库完成才释放。
  - `orchestration/execution_resources.py` 只从 `workflow_resource_store.get_saved_workflow_resource` 的宿主完整性校验记录归一已审核 Sheet/Bitable 写范围。已知同表别名跨插件／角色／凭据互斥，缺少子表 ID 或创建归档表时持有整个父资源；未知动作、URL-only、未知 locator 保留同账号保守锁，并与该账号已知资源双向冲突。无权威物理身份的跨凭据范围及多个独立服务进程之间的资源协调仍是明确限制，不可描述为已覆盖。
  - 混合步骤按已审核 Broker 动作持有写范围并集：扫描提交只保护实际写账号，本地投影按真实共享表跨账号互斥，飞书保留物理范围；只读账号角色不扩大成全账号写锁。签名唯一声明可选、绑定键完全缺失且无账号歧义的资源角色可排除，Broker 仍在写前拒绝该角色。Direct 调用冻结的逐动作范围沿执行上下文进入 Broker 收据，无法证明的动作保留原保守范围。
  - 内部配置拒写与预览只读裁剪由 `automation_plugins/code_owned_fields.py` 统一执行（当前没有插件有宿主专有字段，机制保留）。
  - Session 登录使用按 profile 隔离、默认 120 秒的 staged 子进程；token/epoch 防止迟到提交，同 profile 登录中直接 `BLOCKED_LOGIN`。业务适配器不得先跑全系统鉴权，只打开保存态并以实际目标响应判断登录；完整 capability 矩阵仅供后台监控。
- 改 HTTP API、健康检查、Webhook 入口：
  - `../main.py`
  - `runtime_config.py`（只在 Agent 服务入口显式加载环境；模块导入不得读取 `.env`）
  - `http_security.py`（公开路径白名单和统一内部 Token 策略）
  - `core.py`
- 改工具执行、超时、并发控制、子进程调用：
  - `tool_executor.py`
  - 工具参数、实时 stdout/stderr、异常和 MySQL `tool_logs` 必须先经 `../../shared/redaction.py`；不得保存原始请求体或凭据字段。
- 改工具注册、参数定义、工具发现：
  - `tool_registry.py`
  - `../tools/registry.yaml`
  - 工具清单在启动和热加载时完整校验：名称唯一、执行器存在且位于项目内、`parameters` 是合法 object schema；发现错误必须启动失败，不能降级为警告。
  - 新的内部接口放在 `/internal/v1/*`，统一通过 `shared.contracts.api_success/api_failure` 返回 `ok/data/error`；旧接口保留兼容时标记 deprecated 并保持内部 Token 鉴权。
- 改 Service v2 Manifest、Host API、跨插件服务或逐 contribution 治理：
  - `automation_plugins/host_capability_registry.py` 是精确 `(api_version, capability, action)` 的唯一 Host capability/effect 权威；`manifest_v2.py`、`service_v2_contract.py`、`service_registry.py`、`capability_proxy_v2.py` 和 `core_adapter.py` 只能消费其关闭失败的描述，不能按操作名或 lifecycle `effect_kind` 推断。
  - Provider 的 `provides[*].operations` 必须是闭合 `{name,effect}` 对象；Host `capabilities[*].operations` 仍只声明 action 字符串，插件无权自报 Host effect、风险或 Harness 资格。
  - `read/compute/internal_write/external_write/destructive` 逐 contribution 进入 invocation contract、compiled invocation 与本次 Invocation；风险、锁、Evidence、Harness 与 Broker `read/write` 投影从 effect 机械派生。`service.invoke` 的静态 grant 只开放受保护的动态 effect 分发，真正的 effect ceiling 来自调用 contribution 的精确治理，实际调用还要核对 Provider effect。
  - 当前 Direct 调用与 `result_verifier.py` 使用同一精确治理。读/计算不得产生写尝试；写成功必须有 committed generation、宿主写开始回执、Python-only Host 调用观测、独立 Evidence 和严格 postcondition proof，任一漂移都进入失败或未知写而非重放。Registry output Schema 只约束业务 `data`；Host 调用引用属于独立 Broker 信封和 observation，禁止校验后注入 `data`。
  - `automation_plugins/connector_registry.py` 是与 ZIP ServiceRegistry 分离的 Host Connector 权威。生产注册由 `production_connectors.py` 组合实际业务接口，包含经审核的读取、内部写入与外部写入；账号和资源由 Host 按已提交绑定解析，插件只取得受控结果。effect、Schema、独立写后核验与 Host 观测仍为必需。tracking fixture 仅由离线 `connector-test` 显式加载，不进入生产 Registry，不代表生产授权或连通性。
- 新网页业务默认使用通用账号 `http.request`：包内声明接口及读写类型并维护全部业务规则，Host 只处理账号认证、传输、回执和基于真实响应的字段比较。不得把每个新页面操作新增为主程序业务 Connector；新认证协议才扩展账号适配。详见 `../docs/plugin_account_http.md`。新增或拆分插件先按 [插件与主程序的边界](../docs/plugin_host_boundary.md) 判断每项放在插件还是主程序。
- 改 Service v2 动态飞书命令：
  - `automation_plugins/service_v2_projection.py` 只维护全局 exact command digest、整代冲突和 active generation；不得导入飞书或业务工具。DRAINING 旧代不接流量、不占命令，权威空 generation 必须原子清 active map。
  - `orchestration/automation_project_entrypoints.py` 的 `ServiceV2FeishuDispatcher` 从 Registry 取得项目/代际/contribution，接收 verified event/sender/chat，以及当前 contribution `input_schema` 明确声明的本次业务输入；`automation_project_policy_service.py` 在 Invocation 接受事务内再次核对 exact `COMMITTED/READY` identity。service、operation、账号和资源不得来自消息。Console 同样只接收声明的 `runtime_inputs`，本次输入不得覆盖项目保存配置；未声明输入的旧 contribution 仍只使用保存配置。
  - 当前是否运行只认 Direct 调用的实际生命周期，停止的历史 UNKNOWN 不阻新请求。
  - 扫描投影写入仍由 `shared/scan_snapshot_recovery.py` 维护日期所有者 head 与写入身份（迁移 041 的表）；历史扫描未知写只读保留，不再提供核验或恢复入口，停止历史的 UNKNOWN 不阻止新请求。保留边界见 `../../docs/scan_recovery_v32.md`。
  - `feishu_command_contract.py` 是宿主无条件取消、扫描确认和审批绑定文本的纯解析单点；`direct_tool_router.py` 复用它和登录/固定命令 parser，并通过组合根注入的纯判定器阻止动态 contribution 安装同文案。动态未知才可继续既有 Agent/LLM；匹配后身份缺失必须停止，不得回退。
- 改 AI 会话、插件选择、只读 Tool Catalog 或受限 sidecar：
  - 发货与知识局部入口为 `shipment_queries.py`、`shipment_conversation.py`、`knowledge_answers.py`（知识问题只发原文：`quote_knowledge` 工具 + 代码核对，见 `../../docs/shipment_knowledge_queries.md`；“试问”用 `harness_runtime.trial_sidecar` 只读运行），计算合同在 `shared/shipment_metrics.py`；来源未核实明确不可用，过期查询条件不从旧文本猜测。范围见 `../../docs/shipment_knowledge_queries.md`。
  - `plugin_conversations.py` 从启用且配置完成的 committed 插件生成不含账号资源的选择句柄；网页 AI 和已绑定管理员的飞书自然对话复用各自入口，执行前复核版本、设置及完全自动权限。模型无权确认预览、提供账号资源或改写已保存设置；只有入口 `input_schema` 声明的本次输入（如报价的地址、重量、体积）可由模型照抄用户原话填写，经 `agent_actions/gateway.py` 核对后才提交；同一请求只重读原 Invocation。实现与隔离验证见 `../../docs/architecture_direct_invocation.md`。
  - `harness/` 只放无环境、数据库、网络、文件、TMS 和飞书依赖的领域模型、内存 Session、Catalog、协议与 fail-closed launcher；`harness_application.py` 绑定真实签名 MySQL 管理员、可信项目调用 adapter 和组合根注入的只读处理器；`harness_api.py` 只承载闭合内部 HTTP 请求、响应投影和错误映射。
  - 动态工具只从 `ManagedContributionRegistry` 的 immutable active snapshot 读取，并在调用前重解 exact active generation。贡献必须绑定 generation 中真实签名的闭合 `runtime_permissions`，只接受 `read/compute + harness_allowed=true + broker_effect=read`，权限由 `automation_plugins/harness_permissions.py` 按 Host 精确操作统一投影：保留 read/compute 操作及受调用 effect ceiling 限制的 service.invoke，浏览器只开放逐项受审的只读 action；Catalog、贡献注册和实际只读调用发放权限复用此规则。缺字段、伪造治理或无对应操作的权限标志均拒绝，正式提交不进入只读授权。
  - `harness_runtime.py` 复用当前启用的 LLM；固定网关由组合根注册，只返回真实查询数据，财务汇总不触发采集。动态插件能力按当前 committed generation 和签名声明开放；调用使用真实 Invocation，内部账号/资源身份不交给模型。历史离线 sidecar 测试不作为当前生产能力声明。
- 改 Service v2 Webhook/Event 进程入口：`service_v2_process_runtime.py` 在 composition root 启动时绑定唯一 `orchestration/service_v2_managed_ingress.py`，只暴露 `dispatch_verified_webhook(method, route, source_event_id)` 和 `dispatch_verified_event(event_name, source_event_id)` 两个闭合调用。只有持久注册与当前进程绑定同时有效才可投影 `READY`；绑定失败阻止启动，未绑定返回 `PROJECT_RUNTIME_PROJECTION_STALE`，关机先撤销 availability 再解绑。不得新增公网/内部 HTTP 路由、接管 `shared/runtime_events.py`；真实验签、外部事件源和 ACK/retry/replay 仍为 `PRODUCTION_GATED`。
- 改调度任务、热重载、启停：
  - `scheduler.py`
- 改 TMS 兼容接口、短信验证码登录态、共享 cookies / storage state：
  - `tms_runtime/routes.py`
  - `tms_runtime/session_broker.py`
  - `tms_runtime/session_adapters.py`、`session_state.py`、`session_validators.py`、`session_models.py`
  - `tms_runtime/dispatch.py` 通过既有直接调用线程池解析账号、加载脚本，阻塞操作不得放回事件循环。保留按目标限流、身份检查和执行中请求的生命周期。
  - `read_performance.py` 只为指定只读接口设置响应期限，分段计时和系统采样遵循 [诊断规则](../deploy/nginx/README.md)。不得记录请求内容、查询字段和认证信息，不得自动重发写操作。
  - `tms_runtime/scripts/`
  - `tms_runtime/scripts/scan_next.py` 不打开浏览器，按真实发件扫描页（2026-10-21 采集）的接口直接提交：使用调度器所选账号的精确 `session_profile` 读取共享登录态，不得固定落到默认会话；扫描员/网点只取原页 `$Z.user.getUserInfo()` 所读 `userInfo` Cookie 中的 `loginUserName/loginUserAccount/loginSiteName/loginSiteCode`，缺字段或员工编码超过 20 字节显式停止，禁止页头文字或默认网点。请求头 `authenticationKey/pageId` 取自菜单中唯一且含 `TAB_SCAN_SEND_ADD` 的“发件扫描”页；单号规则 `FIND_TMS_SYS_SHARE_SET`（含 VehicleCode）每次调用只读一次，不符合即失败；`FIND_WAYBILL_SIGN_STATE` 有记录则跳过该单，本网点今日已发件扫描到同一下一站的单也跳过，避免中断后重扫重复记录，两者响应结构异常均显式失败；发件账本 `FIND_SEND_SCAN_RECORD` 只按“扫描记录查询”页的单号方式查询（逗号拼接 `BILL_CODE` 加 `LOGIN_SITE_CODE`，每次 100 单且须单页取全）：该接口忽略 `searchOrderInput`，按日期查会返回全网点记录，超过一页时分页不稳定（行重复或遗漏），写前跳过与写后核验共用 `query_send_scan_records`；下一站使用页面 init 的同一查询（分拨中心 `FIND_SCAN_SEND_SITE_COMBOBOX_BY_CEN1`，其他 `FIND_SCAN_SEND_SITE_COMBOBOX_NEW`）且同名只接受唯一网点编号（接口重复返回同一网点视为一个）；上传行与页面表单 `getData()` 加录入处理一致（快件类型 `汽运`、14 位清单编号），每个连续下一站一次 `saveTables` `TAB_SCAN_SEND_ADD`，`success` 非真即失败，成功仍以扫描账本回读为准。首页登录提醒弹窗不再影响扫描；Broker 动作名沿用 `browser.invoke`/`ronghui.scan_next.submit`，不代表使用浏览器。每批最多 200 单，不同主单的子单可同批录入。
  - `tms_runtime/scripts/` 中的模块（如 `login_manager`）必须使用 `agent.tms_runtime.scripts...` 包内导入，不得裸 `import login_manager`，避免工作目录或 `sys.modules` 缓存串线。
  - `SessionBroker` 是对旧调用方的统一门面；融辉/韵达验证码及百世微信扫码流程分别经 provider adapter，文件状态只由 state store 管理。融辉图片验证码必须点击真实登录页 `newLogin()` 入口，保留原页密码加密和 `userInfo` 写入回调；`userInfo` 必须保持 JavaScript 可读，且四个页面身份字段完整后才能标记 authenticated。历史错误 `httpOnly=true` 状态只允许由共享状态迁移器修正，不得在扫描脚本中从页头或默认值补身份。调度器不得访问 broker 私有状态或按目录顺序加载脚本。
- 融辉、韵达、R7、R13、百世快运全部通过 `/admin/accounts/{account_id}/*` 使用同一账号管理契约；密码类凭据只来自后台账号管理保存值；百世扫码会话由 `session_best_adapter.py` 保存，菜单接口验证通过才记为已登录，多账号要求明确选择，失效后重新扫码。报价使用 `quote_prices_v2` 项目明确绑定的各平台账号，后台登录与飞书报价复用该账号的保存态；`/admin/tms/session/*`、`/admin/tms/price-session/*`、`/admin/tms/yunda-session/*` 只保留旧调用兼容。不同账号仍按 `account_id` 隔离 Cookie/Token，R7/R13 使用可持久和在线校验的 SSO Token/Cookie，韵达登录态继续服务报表、查单、寄件同步、报价、录单原页代理和问题件接口
  - 所有签名项目自动化账号只来自项目当前提交的精确角色绑定；后台改绑后下一次运行使用新账号，Broker 和脚本不得按默认标记、列表顺序或固定 ID 猜测。R13 业务查询在该精确账号登录后按原页协议调用 `/gateway/public/aurora/auth` 读取真实站点范围，请求使用 R13 同源 `Origin` 与 `aurora-token`，不得继承 SSO `Origin` 或附加 Bearer；中心账号传空站点列表，其他账号传其 `siteCode`。账号上下文缺失、刷新后范围漂移或请求体尝试覆盖站点时均 fail closed。
  - Agent `_monitor_tms_session_alerts` 是唯一周期主动登录态检查器，检查结果回写 `/admin/accounts` 共享快照；Console `prefer_cached=1` 只读该快照，即使同时携带 `force=1` 也不得发起外部校验。同账号检查或登录忙时，`BLOCKED_LOGIN` 只跳过本轮，不覆盖快照、不累计失败、不发飞书告警。
  - 登录运行异常由 `tms_runtime/errors.py` 按异常类型、错误码及原因链识别，不按含敏感值的异常文本猜测。超时、页面/进程/网络异常不累计账号失败次数；失败 worker 清理进程组、临时目录并释放锁，不提交部分状态，由现有监控下轮重新尝试。共享快照显示等待重试并标记 `auto_login_retryable`，不发送账号失败告警；明确认证失败仍按三次暂停。R7/R13 保留请求异常原因，手动登录成功同样清零失败并解除暂停。维护与测试见 `../docs/agent_automation/module_overview.md`。
  - 韵达登录后初始化寄件、报表、问题件、待办消息和 CSSP 工单子系统，共享保存登录态并只记录四个查询子系统的固定就绪状态与错误码；后四项各限 10 秒并共享 40 秒预算，单项失败不清除寄件会话，仍受 staged 总期限约束。CSSP 等精确应用链接可见后派发点击事件，不确认客户端业务提醒；消息认证使用真实 export Cookie，查询参数不携带会话值，协议见 [消息监控说明](../../docs/monitoring_messages.md)。已有账号需重新登录取得新增子系统会话；各业务接口仍根据实际响应判断可用性，完整能力监控不作为执行门禁。`tms_runtime/yunda_business_identity.py` 为寄件范围与客服问题件实时读取共用的当前登录组织读取入口，只投影组织代码、网点代码和权限模式，不返回其他个人或认证字段。
  - 融辉收到的问题件不允许附图回复。主动发布时 `tms_runtime/scripts/customer_service_problem.py` 使用同一新 GUID 保存问题件和 `PIC_TYPE=3` 图片，核对登记记录及每条图片路径。结果未确认时不得自动重新发布。
  - 韵达主动发布问题件需核对业务网点、单号、分类、通知网点和附件。按原站表单只提交一次，保存后查发布列表及新记录详情，正文、通知范围和原图回执全部相符才算成功。写入或回读结果不明须交本人核对。
  - 首页消息聚合由 `tms_runtime/monitoring.py` 及两个平台适配器负责，读取融辉四个博益账号（操作场 `default`、大祥 `price_default`、大祥S `daxiang_s`、自提部 `self_pickup_problem_upload`）与韵达 `yunda`，保持超级管理员范围。被投诉方只经操作场按 `EXCEPTIONSITE_SIDE` 精确筛选四站，失败计数未知，处理时核对实际登录网点。主动投诉、申诉列表仅在独立投诉页查询。首页问题件保留近 3 天的原筛选条件，并按 `shared.customer_service_ai.problem_needs_reply` 补入近 30 天收到且仍待我方回复的记录。排除邵阳操作场发布的融辉问题件，按平台和原问题件编号去重后计数、分页。其余多账号分类按原规则过滤，融辉一个账号失败时保留本次成功账号的明细并标“部分账号读取失败”，涉及该类的汇总值为 `null`；问题件条目附 `reply` 标识（融辉账号 ID 在 `monitoring_ronghui.ACCOUNTS`，韵达为 `monitoring_yunda.YUNDA_ACCOUNT_ID`）供消息中心直接回复；工单、投诉、申诉、代取件、调拨件、仲裁条目附 `actions`（原页按钮与对话框字段，`shared/original_page_actions.py`），点按钮经客服 `process`/`lookup` 业务动作由 `tms_runtime/scripts/original_page_processing.py` 重新读取记录、按原页写入并读回（2026-11-27）；正文分页缓存包含 profile，失败数量为 `null`。工单独立于问题件，刷新与正文读取不标已读、不接单或回复；接口和来源协议见 [消息监控说明](../../docs/monitoring_messages.md)。
  - 自动接单（2026-12-03 拆成插件 `auto_accept_ronghui_orders_v2`、`auto_accept_yunda_transfers_v2`）：主程序只提供 Connector `connector.boyi.auto_accept@1`（`automation_plugins/auto_accept_handlers.py` + `../plugin_core_adapters/auto_accept.py`）：`pending` 读实例账号的待接单（消息中心同一查询）、`accept` 走消息中心“接单”同一段代码并读回、`notify` 发登录提醒的飞书目标；插件决定接单范围、提醒和进度。主程序复核资金限制并跨实例防重。融辉普通代取件仅在已核实的待接单格式下区分原有代取成本、重量费与额外收费，单票提交前核对接单网点编码和原站黑名单。原 `tms_runtime/auto_accept.py` 循环已删除。说明见 [消息监控说明](../../docs/monitoring_messages.md#后台自动接单2026-12-02)。
  - 工单自动响应由 `connector.boyi.auto_respond@1`（`automation_plugins/auto_respond_handlers.py`、`../plugin_core_adapters/auto_respond.py`）复用消息中心读写。融辉插件提交一次后限时只读复核本次响应和工单状态，保留防重记录，未核实只转达固定原因。韵达工单列表必须带起止时间，立即响应回读同单状态 2 后才发成功提醒。微信通道由组合根注入，只发给唯一有效且未限制功能的超级管理员设备。业务文案、处理顺序与提醒策略由插件维护，见[消息监控说明](../../docs/monitoring_messages.md#工单自动响应2026-12-04)。
  - `tms_runtime/scripts/yunda_waybill_proxy.py` 与 `ronghui_waybill_proxy.py` 只作为 Agent 内部、受能力约束的原页 target。Console 旧 `/ocr/yunda/*`、`/ocr/ronghui/live/*`、`/receipts/yunda/live/*`、`/receipts/ronghui/live/*` 对所有方法固定返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`，且不得调用 Agent。活动原页只能由主站已验证管理员经 `/original-pages/{provider}/launch` 取得一次性 ticket，再到 `https://www.boyi.homes/original/{provider}/` 独立 origin 兑换路径限定 capability；主站 Cookie、浏览器 Cookie 和鉴权头不得跨 origin 或透传给 Console。
  - `tms_runtime/platform_waybill_print.py` 提供寄件查询“打印”的原站面单：只读 `platform-waybill-print` 按运单行同步账号读取融辉“主面单打印”（`FIDN_FACE_SINGLE_PRINT_ONE4` + 逐行移植并指纹校验的 `printBillNew/printKH`）或韵达 INMS 主单打印（`printer/main/info` + `printer/getTemplate`），只返回白名单 C-Lodop 调用；写 `platform-waybill-print-log`（`business_composition.py` 经 `register_call` 注册、Invocation 记账）在实际打印后写原站打印记录：融辉 `TAB_PRINT_COUNT_ADD` 并以 `PRINT_NUM` 加 1 核实，韵达 `insertPrintLog` 无回读、记为未核实。协议见 `../../docs/direct_waybill_query.md`。
  - `delivery_bills_api.py`（`/internal/v1/admin/finance/delivery-bills`）组财务“派件账单”。按日期查询取每日到货表（组合根注入 `tools.daily_sign_store.list_station_arrivals`）∩ 大祥S站融辉结算明细（只读业务接口 `delivery-bill-settlements`；规则弹窗的结算类型下拉另读 `delivery-bill-balance-types`（原站完整列表＋近三个月各类型合计，2026-12-06），派件账单按单号分批读全分页，每批最多 2000 单，不传结算日期。日期筛选仅用于每日到货表）里有“付派送费”的单，规则与计算在 `../../shared/finance/delivery_bills.py`，存储在 `../../shared/finance/delivery_bill_repository.py`（迁移 093–095）；结果在进程内保留 30 分钟快照，常规确认只用快照里服务端组成的行；增值费（默认付上楼费收入、付卸货费、付清点费收入）与其他收入直接取融辉结算明细，到货时免派费的单按融辉当前配送方式复核，仍属自提等免派费方式才不算派送费（2026-11-26，迁移 095–096，类型与配送方式在设置里改）。2026-12-03 起每单可人工录入“其他增值费”（`POST /extra-fee`，≥0、大于 0 须写原因，算进应付，确认前才能改，迁移 098）。2026-12-04 起增值费类型由每单适用的那版派送费规则勾选（从业务手册计算规则选费用并对应融辉结算类型，迁移 100；`GET /rules` 另给 `handbook_fees`（组合根注入 `fee_rule_repository.approved()`）与 `ronghui_types`，`POST /rules/{id}/value-added` 改勾选），没勾过的旧规则沿用设置。2026-12-03 起 `POST /refresh` 按单号重读融辉，把已确认、没进结算单的单按最新数据重新确认（`confirm_delivery_bill(reconfirm=True)`，没变化不写）。
  - 手机扫码 `POST /query` 可随单号传 `preview_driver_id`。仅待分配、未确认行按预览司机和计费日期选规则，保留真实归属。按单号查询及刷新优先取首次到货日，无记录时用有效“付派送费”最早的 `BALANCE_DATE` 。缺到货记录或到货时免派费的单按有效派费逐票补查 `DISPATCH_MODE`，改派送仍按首次到货日选规则。多笔派费按票合计，司机按一致的结算重量计费一次。迁移 130 保存日期来源。快照重建沿用预览司机，分配和确认校验司机一致。详见[财务模块](../docs/finance_module.md)。
  - 派件账单以大祥S站实际付派送费为准，不限原目的站。`/driver-manual` 人工确认补录和 `/driver-edits` 列表编辑独立于平台明细。执行日期须由超级管理员预览后修改。存储见 `../../shared/finance/delivery_adjustments.py`（迁移 129）。
  - `delivery_bills_api.py` 的 `/rules/reprice/preview` 和 `/rules/reprice` 仅限超级管理员。派费重算使用 `../../shared/finance/delivery_reprice.py` 校验预览，保留手填派费、手工单、已付款或涉及有效凭证的结算单。规则同日替换保留原版，已确认金额须另行确认重算。
  - `delivery_bills_api.py` 的 `/driver-drafts` 管理司机结算草稿，候选接口通过 `draft_id` 读取整份草稿。未付款单退回走 `/driver-settlements/{id}/edit`，限超级管理员。锁定和逐单核对见 `../../shared/finance/delivery_drafts.py`。
  - `tms_runtime/platform_prepay_bills.py` 提供财务“融辉对账单/韵达对账单”的只读 `platform-prepay-bills`：融辉“预付款管理 / 结算明细查询”（先打开菜单 widget 页取 `authenticationKey/pageId`，统计 `FIND_BALANCE_QRY_TJ_WST`、统计行明细 `FIND_BALANCE_QRY_TJ_DETAIL`、明细查询 `FIND_BALANCE_QRY_WST_WITH_SITE`、余额 `FIND_BALANCE_ACCOUNT_INFO`，列取自原页表格声明）；韵达快运预付款系统的 ky-appept 报表（经 ky-sso 跳转建会话，`selectDynamicFileds` 列、`selectInterface` 交易三页签及新湘按单号查询的 `trade_bill_es`、`selectFiledsData` 分部余额）。账号只限 `../../shared/finance/platform_bills.py`，原样返回、小数保留原文、不入库。核实记录见 `../tms_docs/prepayment_bills_capture.md`。
- 改 Phase 7 资源导入、运行时资源存储：
  - `phase7_resource_import.py`
  - `workflow_resource_store.py`
  - 运行时表只能由 `../migrations/` 和 `../scripts/run_migrations.py` 管理；`memory.py`、Phase 7/R7 工具、Console/财务仓储均只做明确的 schema 校验，不能恢复请求路径 `CREATE`/`ALTER`。
- 改记忆、LLM、对话编排：
  - `memory.py`
  - `llm_client.py`
  - `llm_settings.py`
  - `core.py`
  - 全系统只使用一个手工激活的供应商和模型；DeepSeek/GLM 地址固定。调用失败必须显式失败，不得自动切换供应商、回退环境配置或复用旧结果。数据库从未激活过模型版本时才允许继续使用升级前的环境托管配置。
  - 统一会话允许普通能力说明与澄清；只有实际工具返回才能作为业务执行或查询成功的依据，不得把模型描述当作执行结果
  - 确定性单号和财务查询复用共享 formatter；自然对话分析仅依据真实工具结果，插件完成状态来自实际 Invocation
  - 飞书自然语言财务查询是独立的代码拥有只读路由：`query_business_finance` 必须保持 `llm_exposed=false`；日期由中国标准时间的受信任当天确定性解析，混合或模糊期间、写意图、按平台拆分均在提交前拒绝（总账按全公司汇总）；后台页面需身份“后台页面”中“财务”可见，飞书/微信/后台 AI 助手需身份“机器人”组允许“财务数据”（默认“仅私聊”，群聊返回 `PRIVATE_CHAT_ONLY` 并提示私聊查询），经已注册直接查询接口读取，金额只由专用 formatter 输出；回复由 `format_business_finance_reply` 只渲染校验过的总账金额与提示
- 改飞书文本指令直达路由（不走 LLM 的确定性命令）：
  - `direct_tool_router.py`
  - 融辉、韵达和百世主单共用货物摘要，包装类型位于货物名称下方。融辉目的地取 `DESTINATION`，结算重量取 `SETTLEMENT_WEIGHT`。收货资料、目的站、包装或结算重量缺失或脱敏时，融辉仅按唯一匹配单号补查。融辉和韵达展示结算重量，百世只展示计费重量 `transOrderVo.weight`。实际重量不得替代两者。详见[单号查询](../docs/agent_automation/module_overview.md#单号查询)。
  - `tracking_number_validation.py` 在本地校验单号，格式错误不启动 `track_waybill`。百世号段与后台页面共用 `shared/tracking_numbers.py`，明确指定的平台优先。`tms_runtime/scripts/best_waybill_tracking.py` 只用后台百世快运默认账号读取 V5 实时轨迹，核对主单、子单和扫描条码后分开展示。
  - `core.py` / `direct_readers.py`（单号查询由组合根注入直接 reader，真实登录态查询不创建 Command 或 Run）
  - `automation_profile.py`
  - 当前已注册：登录验证码（`登录/登陆/发验证码/重新登录` 先选择大祥账号、操作场账号或韵达账号；带 `大祥/报价/价格/price` 时走大祥账号，带 `操作场/后台` 时走操作场账号，带 `韵达/yunda` 时走韵达账号）、单号查询（裸单号、`查单号 <单号>`、`查物流 <单号>`、`韵达 <单号>`、`百世 <单号>` 先做本地格式预检，通过后走 `track_waybill`）、报价（`报价/价格 ...` 或 `地址，重量，体积`；由 `quote_prices_v2` 项目查询融辉、韵达、百世，地址、重量缺失先澄清，省略体积仅由插件按 0.1 立方米计算；平台协议、金额、网点资料和提醒由包内业务维护）、到货清单同步（插件只声明精确文本 `到货清单`，2026-11-02 起由 `arrive-list` 改名；其他别名宿主能识别但插件不受理）、扫描（`扫描/获取并扫描数据/...`）、分批问题件（仅精确文本 `分批`）、自提到货问题件（`自提到货问题件` / `自提部到货问题件` / `自提部到货问题件上传` / `大祥S站自提问题件上传` / `开单为自提件问题件` 等）、统计到货数据（`统计/到货统计/...`）。旧 R7 到达/发车打卡入口继续停用；新 `r7_vehicle_checkin_v2` 通过通用账号 HTTP 请求执行包内业务，按三天计划发车范围处理状态 55，并独立回读核验；手动、定时与可选飞书入口见 `../docs/r7_vehicle_checkin.md`。
  - 地址报价通过 `quote_prices_v2` 的当前 V2 contribution 直接创建 Invocation；飞书确定性解析完整地址、重量（公斤）、体积（立方米）；地址、重量缺失或显式非法输入先提示补齐，省略体积仅由 ZIP 默认 0.1 并注明。`三平台报价` 是包声明的静态命令，本次业务输入独立于保存设置；三个平台均按本次插件结果分别显示成功或失败，并原样展示插件提供的网点、联系方式和服务范围 `details`；Host 不解析平台专属字段。系统 `get_price` reader 已退役。
  - 韵达新增：`韵达登录/韵达发验证码` 走 `yunda` 登录态；`切换到融辉自动化/切换到韵达自动化/当前自动化状态` 管理当前 Profile；`韵达派件预测/网点派件量预测主单表` 触发韵达派件预测同步
  - 含 `is_confirm_text` / `is_cancel_text` / `parse_verify_code` 用于 pending 状态机
  - TMS 工具返回登录态错误时必须顶层包含 `error_code=AUTH_REQUIRED` / `AUTH_PENDING_CODE`，不能只返回“格式异常”；共享解析在 `../tools/phase7_sync_common.py`
  - 自提问题件两个来源分别使用项目当前显式绑定的 `self_pickup_primary` 与 `self_pickup_daxiang_s` 角色账号；Broker 从精确绑定账号解析会话与站点，后台改绑后下一次运行使用新账号，禁止固定账号、固定站点、默认 profile 或 `price_default` 回落。
- 改"先预览-后确认"或"登录恢复"等多轮交互的待确认状态：
  - `pending_actions.py`（登录等兼容 pending 保留带 TTL 的存储；扫描、自提/分批预览确认使用 persist=False 的进程内状态，重启后不恢复执行）
  - 与 `feishu/message_handler.py` 的选择、登录恢复和验证码 pending 配合；自提/分批选择状态仅保存 `preview_invocation_id`、候选/选择和到期时间，不保存账号或指纹

## 不要先读的内容

- 只改已插件化业务算法时，先看对应 `../service_v2_plugins/<id>_v2/payload/`；公共协议和核心能力变化才进入宿主。
- 只改控制台页面时，不要先扫这里

## 相关文档

- `../docs/code_navigation_index.md`
- `../docs/project_overview.md`

- `split_pending_problem_upload` 仅由精确文本“分批”触发；融辉账号必须由自动化项目的 `split_pending_ronghui` 角色显式绑定，运行时不得注入 `ronghui_default` 或任何默认 profile。dry-run 编号列表后回复“确认”直接执行全部，输入序号、多选或区间时只选择对应运单并在回显后再次确认，运行时目标显式导入 `agent.tms_runtime.scripts.split_pending_problem_upload`。
- 少货/分批直接复用 `agent.tms_runtime.scripts.ronghui_problem_upload` 的真实“问题件录入”能力，固定登记“少货/分批 / 交接异常”，内容为 `应到XX件 实际到XX件`，并从登记问题件列表权威回读；不得调用 `ronghui_split_complaint` 或恢复投诉 target。

- 韵达原页通过 `tms_runtime/session_broker.py` 的 `request_original_page` 延续同账号的上游会话更新；只原子更新变化的保存态，保留 origins 与登录元数据，登录代际变化拒绝旧响应。账号隔离、并发和真实 HTTP 协议回归见 `../tests/test_yunda_proxy_session_state.py`，维护说明见 `../../docs/original_page_read_requests.md`。
# 补充约束

- 问题件来源表的电话与地址校验由 `automation_plugins/connector_registry.py` 按两个已审核 `read_rows` 服务及精确表头保留列含义；仅复用现有业务文本规则，不改写来源单元格或插件筛选。拒绝日志仅记录服务、操作与数组位置，不记录单元格原文；回归见 `../../tests/test_problem_connectors_v2.py`。

- `automation_plugins/production_coeffects.py` 负责读取插件所依赖的账号、资源与接口状态；`production.py` 负责运行时组合与切换。
- V2 预览与正式调用在准入和代次绑定后均按已安装包声明的具体操作确定权限与读写类型，不能用包中正式操作的写权限代替预览权限。
- 扫描、统计、签收状态 Webhook 直接调用当前 V2 入口（归属见 `automation_plugins/fixed_entrypoints.py`），参数只来自入口声明及已保存设置。

## Direct 写入与资源协调

- 自提正式调用的逐票状态由 `automation_plugins/problem_progress.py` 按本次 Invocation 独立记录。仅在创建与独立回读的账号和登记证据一致时确认上传或跳过，插件自报不能覆盖这些结果。

- 后台单次 Invocation 状态读取在请求内复用同一数据库连接完成实时权限校验与结果投影；定时保存使用本实例返回的入口元数据，调度刷新和 Service V2 同步数据库操作不占用事件循环；定时、飞书、Webhook 等异步入口经 `invoke_trusted_and_wait` 受理时，同步准入（幂等查重、合同加载、Invocation 创建）在工作线程执行，定时任务结束后的运行状态写入同样不在事件循环上。取消仍排空真实线程，详见 `../../docs/architecture_direct_invocation.md`。

- `DirectPluginInvocationService.cancel` 先向实际执行任务送达取消，再等待数据库的 CANCELLING 状态写入；仓储不允许迟到状态覆盖终态。真实读取期间取消与核验/持久化期间保留实际结果的边界，分别由 Scheduler 与 Direct MySQL 集成测试验证。

- `orchestration/execution_resources.py` 在 V2 Connector 宿主解析实际绑定后给出物理写范围；同表别名跨插件/凭据互斥，独立表格可并行，投影使用已审共享表范围。`broker.py` 回执记录 Host 实际持锁范围，插件不能自报。
- `automation_plugins/direct_invocation.py` 把同步准入与控制锁分离，重复取消通过 `shared.async_work.drain_thread` 等待真实线程结束；Connector 同步处理器同样不阻塞事件循环。旧 owner 终结后不能迟到发布新结果。
- `plugin_core_adapters/problem_actions.py` 使用共享目标写入事实保护问题件新 UUID 重触发；问题件追加无法权威核验时明确 UNKNOWN，不依据暂时空回读释放目标。
- Harness 后端不可用只关闭相应 AI 入口，不连带禁用相同实例合法固定入口；具体入口仍由 ManagedContributionRegistry 校验。

- 每日应签的动态黄色条件格式由插件 `daily_sign_format.py` 维护，Host 仅提供精确绑定表的格式读写；写后回读与协议依据见仓库根 `docs/identity_and_unified_chat.md`。

- 每日应签先读取 R13 截至今天全部未签收单（无起始日期，含超过30天旧单），再按本次单号批量读取数据库中的累计到货快照，不加载清单外历史明细、不额外查询签收状态。到齐单仍识别最新统计纠正。普通表合并表头与数据读取，内容和尾部均一致时跳过写入、清尾及重复回读；变化时保留完整写后核验。Host 提供 R13 无起始日期的历史范围参数和按单号读取累计快照的接口。

## 财务账套与业务来源

`tms_runtime/yunda_branch_reports.py` 仅经预付款只读接口接收固定报表、账期和整票查询条件。只保留核对所需字段及明确标识，原始备注、授权信息与页面地址不传给前端。见[韵达分部对账](../docs/finance_module.md#韵达分部对账)。

`finance-shipping-day` 的可选账号只返回寄件范围内的编号及业务账号备注。逐日查询按平台和编号重新核对绑定，备注不参与授权。

迁移 116–122、144–148 与岗位操作见[多账套手册](../../docs/finance_books.md)。总账按请求绑定公司，后台任务只用已授权且明确的账套。新增账套表须同步复合键、运行库投影、`book_tables.py` 与隔离测试。开单和出纳登记经会计复核导入，禁用原直记入口。

## 司机派送

使用 `shared.driver_dispatch.validate_photos` 复验原件。派送任务按主单、司机与本次接单版本读取 `review_sign` 复核人，复核提交须明确放货且件数一致，仍使用原凭证的防重编号。只回查不重新提交。

`driver_scan.py` 只读查询大祥 S 站派送主单和子单轨迹。司机扫码和办公室回查按子单去重。子单在邵阳操作场卸车后，最新扫描为该场发往邵阳大祥S站的「发件」时保留到货件数。下一站取该子单的 `PRE_OR_NEXT_STATION`，缺失或同一时间有冲突须核实。卸货时司机可扫一张子单并人工点齐上报，办公室在融辉手动核实到件。此类上报保持人工核照，不能放宽 `driver_worker.py` 的自动签收条件。

`driver_worker.py` 注册六个固定派送任务，重载计划时保留。详情任务先按北京时间执行 `shared/driver_handover.py` 的跨天交接，每轮最多 50 票。仅有可靠未送证据且仍可派送的票可自动退回。交接单保持原司机归属，只允许办公室核验，不重发打印或签收。按融辉主单轨迹保留实际签收日。`driver_reports.py` 仅执行司机确认的收货人联系不上或要求延迟派送的问题件，`tms_runtime/driver_problem.py` 每次写前核对网点字典，按主单和原截图回查，结果不明禁止重传。`driver_printer_admin.py` 负责门店打印检测、保存与单次试打。`driver_printer_settings.py` 读取跨槽配置，未保存过才使用原部署设置。`tms_runtime/driver_delivery.py` 核验原版签收联，`driver_native_print.py` 用 Node 执行已核验的 printQS。仅向指定门店程序交付绘制指令，按任务编号防重，队列接收后再核对融辉次数。客户联仍经 C-Lodop，签收联不得转用该路径。设备和照片不得进入调用日志。司机问题件使用快件跟踪页的 `FIND_PROBLEM_BY_CODE`，按主单和登记编号核对，失败不得显示无记录。签收核查不依赖设备绑定，按批保存历史及新增派送单的主单轨迹核查结果，缺失或失败保留待核。每日应签完整发布后优先复查表外的历史未签结论，已交照片仍走原核验流程。无论司机是否登录，运单详情每轮最多补查 3 票，优先已接单货物，结算重量、到付运费、代收货款分别取融辉对应字段。代收字段返回空值按 0 处理，字段缺失或金额异常须人工核实。详情首次、再次失败分别在 5、15 分钟后重试，之后按 2 小时常规复查。待接单限当天飞书已核验明细中有到货的本站派送单。主单明确改站、转自提或有异常签收的单号暂停派送，表外单单独待核。复查失败保留上次范围及异常签收记录。异常签收不算正常签收。融辉自动签收使用经本站名单核实的「邵阳大祥S站(管理员)」，博益归属保留实际司机。已有异常签收记录交办公室，禁止删除或覆盖。发货人和发货网点来自融辉详情，主单轨迹中网点与对应电话须成对匹配。

`xinxiang_reconciliation.py` 通过当前绑定的韵达会话读取寄件和填仓原页，校验取件员、单号、日期和录单成本。账单无需签收状态，寄件入库仍须校验签收状态。仅财务拉取寄件时标记新湘及取件员冲突，业务查询和同步保留原范围。新湘做账的 `waybill_detail` 只认原账号和完整运单号，按交易流水和单号联合校验，取逐票交易金额，保留跨日补扣和退款。详见[财务模块](../docs/finance_module.md#新湘对账)。

## 司机费用与财务对账

派件账单的 income-sync 只读融辉并同步可追溯的实际流水。driver-claims 管理司机申请及补差。记账与实付登记归公司账套，旧的派件标记付款接口不再受理。见[财务模块](../docs/finance_module.md)。

## 博益物流 MCP

[统一物流入口](../../docs/boyi_mcp.md#一台电脑一个物流入口)按实际人员、账号和可见菜单查询。预付款分账号保留来源，一级与分部不能相加。原站报表只读，禁止动态地址和代填凭据。问题件核对页不得上传或提交，正式操作按独立授权和逐票确认处理。

百世 V5 寄件清单按开单日和授权站点读取，核对子单分页后按主单归集。财务寄件与手写单识别为只读采集，客户收入由经办人核实。

[统一开单](../../docs/unified_waybill_order.md)由本人在后台或绑定飞书私聊操作。独立授权的 Codex 只可传一票非金额草稿和核对本人这次交接，不可询价、选价或提交。独立浏览器预填须本人指定原页，核对所选方案及版本，只填九项并回读。主程序校验人员、原卡、版本和平台回执。按票和网点提示须区分，不能自行计算加收或改写博益运费。三家并发试算，后台逐家可选，飞书普通询价汇总回复。韵达按实际件数复核只读，不得直接当作开单授权。正式提交须本人在后台核对所选平台的开单价并点击确认，先保存或复用博益单，再经已核验的平台端口提交，结果不明只查原单。

[运输工作台](../../docs/transport_automation.md)使用[独立授权清单](../../docs/mcp-client-tools.md)。插件仅按绑定实例与已审核包摘要调用，待办建议由主程序复核。可能加收、原始证据不全或结果不明时交人工。自动工单响应和取件接单跨客户端与插件实例防重。

内部执行遵守[主程序 MCP 工具约定](../../docs/mcp-execution.md)。客户共享的定时与手动刷新仅经 `tms_runtime/receipt_share_photos.py` 的只读 MCP 工具取图，任务无管理员角色，禁止工具失败后直调平台。业务工具与 V2 代理共享工具调度，权限和执行上下文由各入口独立校验。页面挂载应同时核验页面、项目、代次和配置。不得绕过确认或重放未知写入。

[运输快捷查询与耗时](../../docs/identity_and_unified_chat.md#运输快捷查询与耗时)由统一会话按原有身份和手册授权执行。快捷规则只读，复杂对话沿用已有模型。私网批量工具须独立授权并具备对应单票权限，逐票核验，禁止整批重放。

[博益 MCP 接入](../../docs/boyi_mcp.md)的本机预检、菜单检索、Chrome DevTools 原页预填与私网服务分开。不要自动打开、刷新或重置融辉录入页，可能真实领号。融辉主单客户联首打、司机正常签收和派方回单仅按已授权门店、人员及可信证据执行，结果不明不得重放。仅在双槽准入内对精确 `/mcp` 使用独立授权，未配置时关闭。人员查询权限、客户端、设备、平台与工具授权同时生效。不得借用后台会话、将内部接口开放给外部或自动发布新增工具。资金操作、接受价格和正式开单仅由人完成。跨平台核验仅逐票读取，原页控件和历史试算不能作为授权或正式开单价。签收与归档须绑定同一份司机凭证，分步回读，归档失败不得重发签收。实采菜单仅在本机保存，[清点结果](../../docs/tms_page_inventory.md)不作为执行授权。
