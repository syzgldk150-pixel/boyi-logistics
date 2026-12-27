---
module: architecture
type: implementation
status: active
authority: canonical
owner: repository
updated: 2026-12-27
---

# 业务接口与独立插件调用

当前实现依据用户确认的《架构改造方案 V1》（2026-09-09），基线为
`1d7866d092d88c07d7a6e765f288fb7549370c30`。本文定义当前代码职责，验收结果另以新鲜测试报告为准。
该架构替代原“普通查询和插件均提交 Command 并由 Runner 领取”的规定；旧 Command/Run/Step 控制平面（Runner、审批、Outbox、事项中心）代码已于 2026-11 删除，旧表由迁移 066 删除。

## 页面与插件的 MCP 执行入口

[主程序 MCP 工具与插件热更新](mcp-execution.md)约定了当前分支的页面工具、Agent 内部业务传输和插件代理。普通查询在请求内完成。复杂业务使用独立 ZIP 和已有 Invocation。两种入口都用同一套工具调度和各自的可信身份。[逐页清单](mcp-page-tools.md)列出实际路径和权限。

[客户共享](receipt_share.md)的后台刷新由 Agent 就地执行。任务只持有本次匹配运单的取图能力，复用已注册的只读 MCP 工具与账号生命周期。它不需要 Console 管理员会话，也不接受客户端指定工具或图片地址。

## AI 对话调用插件

三平台报价的确定性输入通过 `quote_prices_v2` 的 Console/Feishu contribution 创建同一类 Direct Invocation。Manifest 可在这两类 contribution 中声明独立的闭合 `input_schema`，用于本次地址、重量、体积等业务输入；这些字段不能与保存配置重名，也不能声明账号、资源或执行身份。宿主编译为对应渠道的可信动态解析器，调用时校验字段、类型与当前贡献代次，账号仍只取项目绑定。未声明 `input_schema` 的插件保持原调用方式。需本次输入的 contribution 不投影为空参数的自然对话工具。

飞书输入 `地址，重量，体积` 后，宿主解析器把填写的参数交给精确声明的“三平台报价”命令；地址、重量必填，体积可省略，由插件按 0.1 立方米计算并记录默认值使用情况，显式无效体积仍报错。最终分别展示融辉、韵达、百世的本次报价和失败原因，即使三家都失败，也保留插件返回的各平台结果。重量用公斤、体积用立方米，厘米尺寸表达式由既有解析器转换。

网页 AI 助手与已绑定身份的飞书、微信自然对话共用同一个会话服务、模型与权限目录，可选择当前已安装、启用、配置完成且允许自动执行的插件。目录来自当前 committed generation；模型仅选择不含业务身份的工具句柄，宿主使用已保存的账号、资源与参数，通过该渠道现有的 Console/Feishu 入口直接发起 Invocation。执行前再次核对插件版本、设置、权限与登录状态。

模型工具说明区分插件业务用途与当前渠道的实际授权，旧说明中的“禁止 Agent”或“逐次审批”不能覆盖本次已筛选的调用权限；限制以宿主实际返回为准。界面使用插件名称并保留实例名称以区分同包多实例。

同一句话可选择多个不同插件分别启动；同一次请求重读结果不重复启动。明确的飞书固定命令仍直接进入原入口。普通运单/轨迹/财务查询保持原只读接口，模型不能任意调用 HTTP、业务脚本或修改插件设置。未指定清楚插件实例、要求的参数无法由现有设置满足时先澄清。

扫描、自提、分批首次只生成预览。网页对话展示本次 Invocation 的状态、返回数据与候选确认；确认仅接受用户勾选的候选下标，实际单号、指纹和配置版本由宿主从本次预览恢复。预览被使用或过期时禁用确认。飞书继续使用既有确认文本及最终结果跟随。页面网络读错不会把正在执行改成失败，不自动重试业务写入。

飞书现有自提与分批共用一个候选选择入口，须分别发起并确认；统计、扫描与自提可同时发起。Service V2 自定义候选插件在飞书读取预览后明确引导至自动化页面确认，不把预览称为正式完成；网页 AI 对话可直接勾选确认。

维护入口：`agent/agent/plugin_conversations.py`、`harness_online.py`、`harness_application.py` 与 `feishu/message_handler.py`。执行、预览和生命周期复用现有模块；不新增任务队列。身份由人员统一管理，按后台页面和机器人两组授权（迁移 082、083），详见[身份权限与统一对话](identity_and_unified_chat.md)。

对话上下文只保存在 Agent 进程内。同一会话刷新后可恢复文字，清空会话或重启服务不会删除已持久化的[脱敏轮次和动作判定](../shared/agent_action_audit.py)（迁移 084）。Invocation 结果独立保存，原调用可在自动化页面核对。

验证入口：`tests/test_plugin_conversation_intent.py`（模型边界）、`tests/test_plugin_conversations_mysql.py`（真实安装包与对话）、`tests/test_direct_daily_plugins_mysql.py`（真实统计/扫描/自提包及隔离 HTTP、浏览器、MySQL）。模型替身只用于可重复验证工具选择，不能作为真实模型准确率或生产业务执行成功的证据。

```mermaid
flowchart TB
    Console[Console 后台] --> Page[页面 MCP 工具]
    Page -->|录入、查询| Business[主程序业务工具]
    Page -->|插件按钮、财务采集| Plugins[独立插件调用]
    Schedule[定时] --> Plugins
    Feishu[飞书机器人] --> Split{消息分流}
    Split -->|固定关键词| Plugins
    Split -->|自然对话| Agent[Agent 接口调用和数据分析]
    Agent -->|明确执行意图、当前插件目录| Plugins
    Page -->|AI 助手| Agent
    Agent --> Business
    Agent -->|已开放的插件能力| Plugins
    Plugins --> Broker[按声明授权的 MCP 代理]
    Broker --> Business
    Accounts[业务账号登录态] --> Business
    Business <--> DB[(业务数据)]
    Business <--> External[物流平台、飞书]
    Plugins -.保存本次结果.-> Records[(Invocation 执行记录)]
    Long[未来长任务接口：预留，当前不启用]
```

这些边界继续运行在现有 Console、后台服务和 MySQL 中，不新增微服务或流程编辑器。
OCR 仍是录单内的能力；货拉拉接口尚未完成接入，地图功能不等同于货拉拉业务接口。

## 进程所有权与清理

每个运行库只允许一个 Agent 负责中断结清和任务调度。启动时先用独立的非池化连接取得以当前数据库名派生的 MySQL 命名锁。取锁失败则退出，不触碰其他进程的执行记录。开始结清前再次核对连接的锁所有权。服务每 15 秒复核一次，失去所有权会请求进程终止，由服务管理器重新启动。启动时对旧调用仍只结清、不重放。

组合根按取得资源的顺序登记清理操作，正常停服和启动失败都先关闭 Direct 准入并等待调用结束，再逆序关闭消息渠道、调度器、插件和数据库资源。关闭过程中单个清理动作报错仍继续清理。重复取消不得提前释放线程、账号和正在核验的调用，已开始的核验与提交保留实际结果。底层工作由 `shared/async_work.py` 统一等待，阻塞查询仍使用 Direct 专用线程池。

首次从原单服务接管 9000 端口须明确维护窗口。[双槽模式](../agent/deploy/slots/README.md)允许候选以只读会话预热。旧版先关闭准入并排空业务，再核实调度交接与命名锁释放。候选持锁、签名健康和渠道租约验证通过才允许激活。激活意图已记录时，丢失响应必须核实真实会话与业务启动结果，不得重复执行或恢复第二个写者。

## 调用规则

- 普通页面直接返回查询、录入或核验结果。外部平台原页仍保存至原平台，博益录单保存本地。
- 手动、定时、固定飞书关键词、模块扩展、Agent 已注册插件功能使用相同插件调用入口。
- 调用直接启动隔离执行，并记录 `invocation_id`；不创建 Command、WorkItem、Plan、Run、Step 空壳。
- 同实例、执行容量或实际资源暂忙时，本次已受理请求在当前进程内最多等待 30 秒，释放后继续，不要求再次提交；等待可取消，总执行容量不增加，活跃请求总量另有上限。超时、过载、停服和明确业务错误仍显式终结；已结束调用、UNKNOWN 和服务重启不自动重放。
- 不同插件可以并行，当前 Direct 共用执行上限为 16；同实例调用与相同物理目标的实际写入保持互斥。准入等待不占执行名额，不产生代次 lease 或外部写入。实际写目标仍由 Broker 统一协调，公共状态显示等待资源。
- 失败、取消、结果未知均终结本次调用。记录用于追溯，不能阻止新请求或充当待领取队列。
- 同一请求标识重发用于取回同一次调用，新的用户触发使用新请求标识；避免丢响应导致重复写。声明本次输入的 Console/Feishu 贡献在重发时必须保留完整原参数，按原调用持久化代次的输入合同校验，不能省略、增加或改值后取回旧结果。
- 停止旧线程或子进程前不假报已取消。已经发生但尚未确认的写入显示结果未知，不称作回滚成功。
- 插件已执行完而核验仍在进行时，取消也要等核验和结果提交实际结束；结果已经确认完成时如实显示完成。重复取消不会中断正在收尾的核验线程。
- 账号变更通过 `DirectPluginInvocationService.begin_credentials_change` 持有当前调用保护；检查失败不写凭据，项目自动执行意图不被改写。
- 重启仅结清被中断的调用，不重新执行业务；登录恢复仅更新账号可用状态，不续跑旧调用。
- 扫描、自提、分批保留业务需要的预览与明确确认。确认绑定本次预览和原发起人；新的预览不受旧预览状态拦截。

`automation_plugin_invocations` 状态为 `STARTING/RUNNING/CANCELLING` 和
`COMPLETED/FAILED/CANCELLED/WRITE_OUTCOME_UNKNOWN`。代次租约与写回执只绑定 `invocation_id`；
发布激活前健康检查要求 Direct 调用为零。

## 共用状态与定时接口的响应

后台读取单次 Invocation 时，实时权限检查、当前插件目录/配置、执行记录和终态写回执共用一次数据库连接及请求内快照。鉴权后的公开结果保存在该请求的服务端状态中，路由按精确 `invocation_id` 返回，不再重复读取；请求结束释放连接，下一次请求重新校验当前权限，不跨请求缓存授权或执行结果。

配置/定时保存返回本实例的 `runtime_model` 与 `entrypoint_kinds`，入口判断直接使用保存后的元数据，避免为判断一个定时入口再次遍历所有插件。调度器刷新仍在提交后等待真实结果，使用既有刷新锁，由工作线程执行；只改时间点的定时保存只同步该插件自己的定时任务（`scheduler.sync_project_jobs`，未变的时间点保留原任务），其他保存仍全量刷新；刷新失败仍区分已经保存的配置与未刷新的运行态，不假报定时已生效。

Service V2 调用中的同步 manifest 读取（同一调用 lease 只读一次，见 `capability_proxy_v2.py`）、服务查找、Provider 代次读取与写入起始登记通过 `drain_thread` 执行。慢数据库操作不占用服务事件循环，取消仍等待实际线程结束才退出资源保护范围，签名、权限与写后核验保持原合同。后台只有收到明确的资源等待状态时才显示等待资源，普通执行中提示不猜测资源繁忙。

2026-10-10 线上采样发现，定时任务受理（`scheduler.job_func → invoke_trusted_and_wait → invoke_direct`）曾在事件循环线程同步执行跨地域数据库查询，整点多个定时同时触发时 40 秒内阻塞事件循环约 11 秒，期间所有 Agent HTTP 请求（包括自动化目录）排队。现与 HTTP 手动执行入口一致，`invoke_trusted_and_wait` 通过 `asyncio.to_thread` 执行同步准入，提交仍由 `DirectPluginInvocationService` 回到其事件循环启动。回归见 `tests/test_automation_project_policy_service.py` 的 `test_trusted_wait_admits_off_the_event_loop_thread`。

回归入口：`tests/test_automation_request_responsiveness.py` 检查请求复用、调度刷新期间并发响应及取消排空；`tests/test_direct_plugin_invocation_mysql.py` 使用真实 MySQL、签名包和隔离进程验证完整终态读取由 6 次连接变为 1 次、公开结果相同且撤权立即生效。该连接数不包含 Console 自身的登录会话查询，测试不代表线上延迟承诺。

## 预览与失败提示修正（2026-09-10）

扫描、自提和分批的公共预览合同升级为版本 3，新增 `preview_state`，由持久化消费记录和服务端时间生成。`CONSUMED` 表示已经提交过正式执行，即使之后超过确认时间也显示“已使用”；只有未使用且超时的预览显示 `EXPIRED`。已使用不代表业务成功，业务结果仍读取正式 Invocation。Agent、Console、飞书须一起更新；现有签名插件包和数据库结构不变。

2026-10-20 起融辉网点打卡改为“扫描管理 / 交接任务管理”：分拨账号按网点查询当天任务（`FIND_TAB_SHIFT_HANDOVER_TASK`），勾选“待打卡”任务后点“代打卡”，页面把整行改为 `TASK_STATUS=1`、打卡人和 `CHECKER_TYPE=分拨代打`，以 `TAB_SHIFT_HANDOVER_TASK_UPT` 提交 `/dataOperation/saveTables`，实际到港时间与打卡结果（及时/迟到）由原站生成。宿主原语只对当天唯一正班“待打卡”任务提交，账号须属于该网点目的分拨，写后按 GUID、打卡人和实际到港时间独立回读；“网点到离港记录”旧入口不再使用。Console 对 `FAILED` 和 `CAPABILITY_UNAVAILABLE` 给出失败提示，不再把终态描述为等待刷新。

回归入口为 `tests/test_direct_preview_state.py`、`tests/test_direct_invocation_feedback.py` 和 `agent/tests/test_session_process_isolation.py`，并联动 Console 预览及飞书确认用例。真实页面只读核验不等于重新执行打卡。

## 维护归属

| 需要修改的内容 | 归属与主要位置 | 更新单位 |
|---|---|---|
| 插件的字段、筛选、统计、局部决策 | `agent/service_v2_plugins/<plugin_id>_v2/payload/`；每日应签位于其 `payload/business/` | 该插件的局部测试、打包、升级/回退 |
| 账号引用、资源、可公开标量参数 | 已有插件简单设置和账号模块 | 配置，不改主程序 |
| 调用生命周期、隔离、凭据变更保护 | `agent/agent/automation_plugins/direct_invocation.py`、Broker、执行路由 | 核心更新 |
| Invocation 持久化 | `shared/plugin_invocation_repository.py`、迁移 044 | 核心与数据库迁移 |
| 插件身份与入口授权 | `agent/agent/orchestration/direct_project_invocation.py`、项目策略和入口 API | 核心更新 |
| 普通页面查询与人工操作 | `console/services/page_tools.py`、`console/services/business_calls.py`、`agent/agent/tms_runtime/direct_business.py` | [MCP 业务工具](mcp-execution.md)，不建任务 |
| 寄件补查与数据完整性 | `agent/agent/send_waybills_business.py`、`shared/waybill_source_coverage.py`、迁移 045 | 共享语义改变时核心更新 |
| 财务（复式记账总账） | `shared/finance/`、`agent/agent/business_query.py`、`agent/agent/automation_plugins/finance_source_*.py` | 旧账本与采集插件已随迁移 067 退役；财务查询读取总账利润表口径；连接器经 `connector.boyi.finance_sources@1` 按契约 v1 提交流水 |
| Agent 固定只读接口 | `agent/agent/direct_readers.py`、Harness 网关 | 注册接口；保留权限与实际结果检查 |
| 全系统接线 | `agent/main.py`、`agent/business_composition.py`、`agent/harness_composition.py` | 核心更新 |

财务模块已按 `agent/docs/finance_module.md` 重建为总账；数据来源由连接器按标准流水契约提交。

插件运行输出按需读取本项目的真实 Invocation 列表，包含手动、飞书和定时触发。刷新页面后可重新选中和查看原执行；查询与取消使用精确执行标识，不重提执行请求。输出是当前结果快照，每次替换显示，避免将旧状态当作追加日志保留。
目前 Agent 不新增模型框架、自动修复、通用节点编辑器或新的后台长任务系统。业务 AI 任务只经 `agent/agent/ai_tasks/gateway.py`（脱敏、校验、审计）；插件“处理流程”只是插件声明积木内的受限配置，由 `shared/plugin_flow.py` 校验，保存走既有插件设置 CAS，执行仍是原插件的 Direct Invocation。

## 寄件数据的完整性

默认读取数据库；精确单号缺失或日期覆盖不足时，通过受审平台接口补查，再做局部 upsert。
局部补查不能删除当日其他单号，不能声明整日完整。
完整同步只有在来源组织、权限范围、分页总量和当前登录账号绑定均验证通过时才能发布完整覆盖。
当日 23:55 的采集不代表午夜前最后时间段已经完整；缺来源范围证据时必须显示部分数据及缺口。
账号更换不应改变同一真实业务来源的身份，也不能把其他组织的数据合并为同一来源。

## 验证与发布边界

局部入口沿用 [插件维护工具](../agent/docs/plugin_maintenance.md)，原验收要求保留在
[V3.2 逐组矩阵](low_maintenance_v32_acceptance.json)。验收必须通过真实 Invocation、MySQL、隔离子进程和业务边界完成。
宿主冻结后的字段及决策演练必须分别记录升级、真实结果、回退和无关调用持续执行。

原 Direct Invocation 架构已随后续标准发布上线。本文新增的 MCP 入口和仓库事件表随配套核心更新，实际安装状态以目标环境的发布记录为准。
发布准备应先备份、检查迁移、安装匹配插件，按 [既有发布手册](../agent/deploy/publish_to_ecs.md)
更新共享核心；账号、真实定时保持原有配置。回退使用同次发布备份及已验证兼容插件，
保留新增执行和业务数据，不删除新表或伪造已撤销的外部写。

项目的“仅允许手动操作”仍允许具备插件权限的后台管理员明确触发；固定关键词、定时和 Agent 的写调用要求项目已授权自动执行，拒绝后不进入待审批队列。
