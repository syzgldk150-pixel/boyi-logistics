# agent

本目录是 Agent 运行时工程根目录，对齐服务器上的 `/home/boyce/agent`。

## 这里负责什么

- HTTP 运行时入口
- 普通业务直接接口、独立插件调用与结果核验
- 飞书消息接入
- [后台 AI 助手、飞书和微信](../docs/identity_and_unified_chat.md)共用的对话服务、人员身份与机器人权限
- 财务为复式记账总账（见 `docs/finance_module.md`）；三平台报价由 `service_v2_plugins/quote_prices_v2/` 插件承担

## 不在这里改什么

- 控制台页面
- OCR 工作区模板与前端样式
- `/automations` 图形化配置页

这些统一在并列目录 `../console/`。

## 关键目录

- `agent/`
  业务接口、Direct Invocation、插件运行时、模型接入和历史查询
- `feishu/`
  飞书消息入口与回复格式
- `service_v2_plugins/`
  当前业务插件算法、打包入口与包内设置，先读[维护入口](service_v2_plugins/README.md)
- `tools/`
  Host 采集、存储、回读及受控接口；不复制 V2 业务算法
- `docs/`
  项目文档、模块说明、代码定位索引
- `../shared/finance/`
  财务领域包，涵盖账套、总账、寄件归集、客户结算和制证。操作流程见[财务账簿与业务导入](../docs/finance_books.md)

## 常见修改入口

- 改 `/health` 或 `/internal/v1/*`
  看 `main.py`、`agent/core.py`；`/chat`、`/run-tool` 仅是已弃用兼容入口，不得新增调用方
- 改工具执行或超时并发
  看 `agent/tool_executor.py`
- 改工具注册与参数
  看 `tools/registry.yaml`、`agent/tool_registry.py`
- 改飞书机器人不回话
  看 `feishu/bot.py`、`feishu/message_handler.py`
- 改统计、扫描、寄件、应签等插件逻辑
  看 `service_v2_plugins/<plugin_id>_v2/payload/`，用 `scripts/plugin_maintenance.py` 局部测试与打包
- 改 AI 助手、飞书或微信自然对话
  看 `harness_composition.py`、`agent/plugin_conversations.py` 与 `agent/channel_chat.py`；固定关键词直接分发

## 本地运行

本目录本身没有独立 Web 控制台。

- Agent 服务入口：`main.py`
- 稳定后台启动脚本：`./start_agent.sh`
- 停止脚本：`./stop_agent.sh`
- 本地虚拟环境必须使用 WSL/Linux 结构：`.venv/bin/python`
- 不要在当前目录保留 Windows 虚拟环境结构（如 `.venv/Scripts`、`.venv/Lib`），否则会与 WSL 本地启动链路冲突
- 控制台本地启动：去 `../console/start_backend.sh`

以下命令均从要验证的工作树根目录执行。可用 `git rev-parse --show-toplevel` 核对路径。单独启动 Agent 前，确认已准备好 `agent/.venv/bin/python`。

```bash
./agent/start_agent.sh
```

停止：

```bash
./agent/stop_agent.sh
```

## TMS 本地验证

- Console 的普通跨服务业务请求使用签名的 `/internal/v1/mcp/business/{operation}`，账号状态与登录使用 `/internal/v1/admin/accounts/{account_id}/*`。`/tms/*` 为受控兼容接口，详见[调用边界](../docs/mcp-execution.md)。
- 验证完整页面时，从仓库根目录启动 Console。脚本默认同时启动同一工作树的 Agent。

```bash
./console/start_backend.sh
```

- 然后默认打开首页大盘 `http://127.0.0.1:8765/`；需要验证业务账号登录态时进入 `/automation-accounts`
- 凭据和登录态只在“业务账号”模块管理；`/automations` 项目卡只保存当前账号角色绑定，不回显凭据，也不选择默认或首项账号
- 项目设置保存成功后会显示明确反馈并自动收起设置面板；账号改绑在下一次运行生效
- 本地未验证通过前，不执行 ECS 发版或旧服务切换

## 飞书机器人接入

- `FEISHU_EVENT_MODE=websocket`：沿用现有飞书长连接模式。
- `FEISHU_EVENT_MODE=webhook`：启用飞书事件订阅模式，飞书请求地址指向 `POST /feishu/webhook/event`。
- Webhook 模式建议配置 `FEISHU_EVENT_VERIFICATION_TOKEN`；当前未实现 Encrypt Key 解密，飞书事件订阅请保持不加密。
- Webhook 与 WebSocket 把 `im.message.receive_v1` 送入同一受管消息路由；当前固定命令以
  `agent/direct_tool_router.py`、`feishu/message_handler.py` 和受管工具注册表为准，不在此处复制清单。
- 报价文本可使用 `地址，重量，体积` 形式；这只是报价入口示例，不代表机器人只有这一项能力。
- 报价必须提供地址和重量，缺少时先提示补齐；省略体积时仅由 `quote_prices_v2` 插件按 0.1 立方米计算并在结果中注明，Host 不补其他默认值。平台协议、金额和网点资料由插件维护，详见 [三平台报价](docs/three_platform_quote.md)。

## 发布到 ECS

Windows PowerShell 7 运行 [发布脚本](deploy/publish_to_ecs.ps1)。先用 `-CheckConnection` 核对北京 A 的连接身份和服务目录，再用 `-CheckOnly -Target auto` 检查能否交接。正式发布在干净且与 `origin/main` 一致的 `main` 工作树执行 `-Target auto`。完整命令见[发布手册](deploy/publish_to_ecs.md)。

普通和紧急发布默认经[马来西亚 B](deploy/v4/README.md)传输。差分不可用或不够小时，仍经 B 传全包。北京 A 核验后按指纹进行[双槽交接](deploy/slots/README.md)，业务和数据均留在北京。构建机故障时中止，不自动改为直传或停服。只读检查不经过 B，可用 `-TestV4Transport` 单独验证两段传输。

自动范围比较忽略经核实的说明文件，仍检查业务知识、提示词和插件。内存按[实际发布范围](deploy/slots/README.md#启动内存)核验。禁止为满足内存门槛重启或停服。资源不足保留原服务，任何另行重启或停服须提前取得用户明确确认。

## 先读哪些文档

1. `AGENTS.md`
2. `docs/code_navigation_index.md`
3. 对应子目录下的 `AGENTS.md`

## 与服务器的对应关系

- 本地为当前工作树的 `agent/`
- 服务器：`/home/boyce/agent`

目录结构应尽量保持一致，避免本地可改、服务器难同步。
