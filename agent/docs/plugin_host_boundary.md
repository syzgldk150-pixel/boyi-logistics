---
module: 自动化插件平台
type: 设计规范
status: active
authority: canonical
owner: repository
updated: 2026-12-26
---

# 插件与主程序的边界

新增或拆分插件时先按本文判断每一项放在哪里。目标：插件（Service V2 ZIP）能独立安装、启停、升级、卸载（热插拔），卸载后主程序照常运行；主程序只提供经过审核、多处共用的底层能力，不保存插件的业务规则。

## 一句话分工

- **插件决定“做什么、什么时候做、怎么说”**：筛选哪些记录、业务判断、批次与数量、文案和提醒内容、默认参数、处理流程、本插件的运行记忆。
- **主程序负责“能不能做、用谁的身份做、做了有没有成”**：账号登录态与凭据、权限、定时、执行记录（Invocation）、资源锁、写开始回执、写后回读核验、飞书/数据库等外部通道。

## 放进插件的内容

| 内容 | 说明 |
|---|---|
| 业务规则 | 筛选条件、分类、计算公式、是否处理某条记录。主程序不保存同一规则，也不重新计算插件交来的判断。 |
| 原站接口编排（新页面） | 新网页业务的路径、参数、分页、字段解析、提交条件和成功判断，经通用 `http.request` 声明在 manifest 的 `http_requests` 里（见 [通用账号请求](plugin_account_http.md)）。 |
| 文案 | 推送、提醒、结果说明的措辞。 |
| 默认参数 | 在 `config_schema` 声明可调整字段，在插件代码中实现缺省行为。开关默认值写入字段说明，供共享设置页显示。Schema 不接受 `default` 属性。 |
| 运行记忆 | 已处理过哪些记录、连续失败几轮等，存在插件自己的 `storage.kv`/`storage.collection`（主程序按 `automation_id` 隔离持久化，同一实例重启后可继续读取，新实例不自动继承）。 |
| 处理流程 | 需要用户可调整时声明 `x-flow` 积木（见 `customer_problem_auto_reply_v2`）。 |

## 留在主程序的内容

| 内容 | 说明 |
|---|---|
| 账号与凭据 | 插件只声明账号角色（`account_roles`），实例在后台选账号；凭据、Cookie、Token 不进插件。 |
| 定时 | 插件只声明 `contributes.scheduler`；具体时间由后台项目设置，主程序调度。 |
| 已有的共用业务动作 | 主程序里已经被其他入口使用的动作（例如消息中心“接单”按钮用的原页接单），以 Host Connector 开放给插件调用，规则只留一份。插件不复制这段逻辑。 |
| 外部通道 | 飞书消息/表格、数据库投影、NAS 等，以经审核的 Connector 或 capability 提供。 |
| 安全兜底 | 写前重新读取、写后回读核验、结果不明记 `WRITE_OUTCOME_UNKNOWN` 且不自动重试、账号是否属于本次绑定。即使插件写错也不能绕过。 |

## 运输待办与原站执行

[运输工作台](../../docs/transport_automation.md)只将分类所需的脱敏事实交给 `transport_desk_v2`。该插件没有账号、写入或网络能力。插件按序给出建议，主程序对照输入摘要和条数，重新核对权限、范围、金额、原站资料和目标，再决定是否可以执行。付款、定价和正式开单不能通过建议放行。

私网只能按[授权清单](../../docs/mcp-client-tools.md)调用指定贡献。报价、融辉发件扫描与待办复核分别绑定实例和包摘要。更新业务插件时核对新摘要，不自动扩大授权。自动工单响应和取件接单在主程序共用唯一防重记录，实例自己的存储用于计划、进度和提醒。

## 判断顺序

1. **主程序已有、且别处也在用的动作** → 开放为 Host Connector（`connector.boyi.<名称>@1`），插件经 `service.invoke` 调用。
2. **新页面、只有这个插件用** → 不加 Connector，插件用通用 `http.request` 自己声明接口。
3. **需要主程序新能力**（新的定时方式、新外部通道、新认证协议） → 做成通用能力，所有插件都能声明使用，不为某个插件写专用分支。
4. **业务规则** → 一律放插件。改规则只升级 ZIP，不发布主程序。

## 新增 Host Connector 的写法

参考 `customer_auto_reply`、`route_status`：

- 处理函数：`agent/agent/automation_plugins/<名称>_handlers.py`，只接受闭合参数（多余字段拒绝），校验调用上下文（`tool_name/role/action`），返回值带 `evidence_ref`；外部写在真正写之前调用 `context.mark_write_started()`。
- 生产端口：`agent/plugin_core_adapters/<名称>.py`，把处理函数接到实际业务代码。
- Connector 声明：`agent/agent/automation_plugins/<名称>_connectors_v2.py`（输入/输出 Schema、effect、大小上限），在 `production_connectors.py` 注册。
- 动作名登记：`reviewed_primitives.py`、`connector_namespaces.py`，处理函数在 `plugin_core_adapters/host_primitives.py` 汇总。
- 测试：处理函数单测 + 真实 ZIP 隔离运行（`tests/service_v2_production_protocol_support.PackagedConnectorHost`）。

## 插件包的写法

- 目录：`agent/service_v2_plugins/<plugin_id>/`，`manifest.json` + `payload/`；共用打包器 `_shared/build_zip.py` 或独立入口（`payload/main.py`），在 `agent/scripts/release_scope.py` 登记。
- manifest 声明：`provides`（入口与 effect）、`requires`（依赖的 Connector）、`capabilities`（用到的主程序能力与动作）、`account_roles`、`contributes`（后台按钮、定时、飞书命令）、`config_schema`、`storage`。
- 定时默认关闭（`default_enabled: false`），安装后在后台选账号、设定时间再启用。
- 结果：业务数据放 `data`，Host 调用凭证放 `meta.evidence_refs`；有任一写入结果不明，本次返回 FAILED/`WRITE_OUTCOME_UNKNOWN`。

## 从主程序拆出插件时

1. 先把要开放的底层动作做成 Connector，消息中心等原入口继续直接用同一段代码。
2. 写插件、真实 ZIP 测试通过。
3. 删除主程序里原来的循环或定时，避免和插件重复执行；在发布说明里写明：主程序发布后到插件安装启用前，这项功能暂停。
4. 发布主程序，插件 ZIP 放桌面，由管理员在后台安装、选账号、启用定时。

## 相关文档

- [通用账号请求](plugin_account_http.md)
- [插件维护](plugin_maintenance.md)
- [当前插件维护入口](../service_v2_plugins/README.md)
- [平台手册](../../docs/plugin-platform-v2.md)
