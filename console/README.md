---
status: active
updated: 2026-12-29
source_of_truth: console/AGENTS.md
---

# Console

Console 是 `boyi-logistics` 单仓中的 Web 控制台。组合入口位于 `console/app.py`。

## 仓库位置

- 在 WSL Ubuntu 中用 `git worktree list` 查找检出 `main` 的工作树。在该目录运行 `git rev-parse --show-toplevel` 即可确认仓库根目录。
- 本地用同一工作树下的 `console/`、`agent/` 和 `shared/`，分别维护控制台、Agent 服务及共享契约与仓储。
- ECS 的配置与运行目录保留在 `/home/boyce/console` 和 `/home/boyce/agent`。V3 槽位从 `/home/boyce/releases/<SHA>/` 加载本次发布的代码。

## 职责边界

Console 负责：

- 后台登录、管理员会话、统一导航和页面壳层
- OCR、博益手工录单、寄件运单、物流跟踪和回单工作台
- 客服、财务、货拉拉地图调度与比价、专线分流页面
- Service V2 插件安装与维护、自动化项目、业务账号和智能模型设置
- MySQL 中 Console 业务数据的校验、查询与受控写入
- 以签名管理员身份代理 Agent 的 `/internal/v1/*` 接口

Console 不负责：

- Agent 的业务编排、工具执行、定时调度或飞书长连接
- 绕过已审核的业务接口、账号绑定和权限去直接写第三方平台
- 在运行时创建或修改数据库结构
- 在主站同源上下文中运行韵达或融辉活动原页

## 代码分层

- `app.py`：组合根、HTTP 生命周期、认证门禁和最终请求分发；业务逻辑不应继续堆入这里。
- `routes/`：按业务域识别 GET/POST 路径，再把请求交给对应服务。
- `services/`：认证、Agent API、自动化、身份权限、业务模块、客服、财务、TMS 代理、回单/运单和 OCR 文档等领域服务。
- [导航注册表](navigation.py)登记 31 个菜单及子菜单，按用户权限显示。它们对应 [17 个固定业务模块](../shared/business_modules.py)，其中财务模块有多个独立入口。插件管理归入自动化。
- `database.py`：MySQL 文档仓储；只验证结构及读写数据。
- `config.py`：无副作用配置解析；`runtime_config.py` 只由服务入口执行一次运行时 bootstrap。
- `templates/`、`static/`：页面模板、样式和浏览器交互。
- `tests/`：Console 路由、服务、模板和契约回归测试。

数据库迁移统一维护在 `../agent/migrations/`。Console 保留 `ThreadingHTTPServer`，但路径识别应进入 `routes/`，领域处理应进入 `services/`。

## Agent 接口边界

所有 Console 到 Agent 的调用统一经过 `services/agent_api.py` 的 `_agent_request()`，使用 `/internal/v1/*` 与统一的 `ok/data/error` 响应契约。

- 普通服务连接使用内部服务 Token。
- 插件管理、业务账号操作和历史模块审计等受保护请求绑定真实 MySQL 管理员会话，由服务端签名。
- 浏览器不能声明或覆盖管理员 principal、角色或来源。
- 物流跟踪页 `/tracking` 提交 `POST /tracking/query`，通过 `page.post.tracking_query` 调用 Agent 的 `POST /internal/v1/mcp/business/tracking_query`。
- 普通查询和人工操作由[页面工具](../docs/mcp-page-tools.md)发起，跨服务时使用签名的 `/internal/v1/mcp/business/{operation}`；常规插件调用使用 `/internal/v1/automation-projects/{automation_id}/invoke`。扫描和候选操作的预览读取与确认流程见[自动化服务](services/automation.py)。旧 `/internal/v1/commands|runs|work-items|approvals` 已于 2026-11 删除。
- Basic Auth 仅为应急兼容入口，不能代替需要真实管理员签名的会话。

## 数据库

Console 与 Agent 共用同一 MySQL 实例，实体按运行、运单回单、财务分为 `agent_db`、`waybill_db`、`finance_db`；没有 SQLite 运行时回退。默认连接 `agent_db`，业务通过其中的跨库视图访问实体表。连接不可达或结构不满足要求时应显式失败，不得静默切换后端。

ECS 的 Console 使用独立 `console@%` 账号，由 `/home/boyce/console/.env` 的 `DOCFLOW_MYSQL_USER`、`DOCFLOW_MYSQL_PASSWORD` 提供连接身份；systemd drop-in 清除旧继承变量后由现有配置加载器读取。三个库权限必须按 Console 实际身份核验。账号切换与配置优先级见[分库说明](../docs/database_domains.md#当前数据库连接身份)。单号预览查询失败时显示错误并禁用当前页面保存，不能用空白或旧号码掩盖故障。

数据库 DDL 只能由 Agent 的顺序迁移和部署迁移器执行。原图、处理产物、临时上传、日志和其他运行态文件位于 `console/runtime/`，不属于源码或数据库迁移。

## 第三方原页隔离

旧的同源代理路径 `/ocr/yunda/*`、`/ocr/ronghui/live/*`、`/receipts/yunda/live/*` 和 `/receipts/ronghui/live/*` 对所有方法固定返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`，且不会调用 Agent。

保留的代理入口从主站已登录页面请求 `/original-pages/{provider}/launch`，获取一次性短期 ticket 后跳转到独立来源 `https://www.boyi.homes/original/{yunda|ronghui}/`。主站会话 Cookie 不会发送到该来源；独立来源使用路径限定 capability，写请求还需校验独立 Origin。

保留的代理响应复用 Console 的编码协商与 gzip 压缩，保留上游缓存策略及独立来源的安全响应头。当前录单页签直接嵌入真实原站，禁止原页接管博益顶层窗口；需扫码时从明确的新窗口入口登录，原页助手收到匹配的登录完成消息后返回发起页签并重新加载；未自动返回时可手动点“重新加载”。初始页及动态页签均先绑定加载监听再开始导航，重载重新计时，15 秒未完成时显示登录与扩展检查指引；跨域 iframe 的 `load` 只结束加载提示，不代表业务登录或录单功能已验证，不自动刷新或重放业务操作。韵达/融辉内嵌需本机安装/更新原页助手（当前 0.4.13），支持从博益首页切换到录单模块，且在首次加载/手动重载前先完成登录适配；缺失或准备失败不发出融辉原站请求。0.4.2 检测到韵达内嵌登录时显示独立窗口扫码入口，避免原站顶层跳转被沙箱阻止后一直转圈；保留 0.4.1 对韵达登录外层窗口高度与飞书包装页标题间距的调整，修复沙箱内嵌时二维码底部裁切；登录后韵达进入既有录单地址，融辉通过原站菜单打开或激活录单页。ECS 发布不会自动更新本机扩展，安装目录更新后仍需在浏览器重新加载扩展。融辉初始页与动态页签在设置地址前统一使用 `referrerPolicy=no-referrer`：真实对照验证中，携带博益来源的首页请求返回“无权访问”，省略来源后同一登录状态正常返回 HTML 与 MiniUI 主界面；不伪造原站来源、不修改鉴权或业务内容。

融辉内嵌页会话过期时显示原站登录页。原站登录成功后用 MiniUI 以不带 SameSite/Secure 的 `document.cookie` 写入 `userInfo`，Chrome 会在跨站 frame 中丢弃该写入，导致录单页网点、地图和地址匹配失效。从 0.4.11 起，原页助手只在博益内嵌的融辉 frame 中让原站自身写入的 Cookie 使用 `SameSite=None; Secure`，单独打开的原站窗口不注入。更新扩展后先保存草稿，再刷新整个博益网页并重新登录融辉。

融辉录单的详细地址匹配、百世登录适配、安装及分版本实测范围见[原页助手说明](static/browser_extensions/ronghui/README.md)。

### 百世原页与账号登录

自原页助手 0.4.10 起默认收起百世内嵌顶部蓝色导航，保留其下的原生页签、录单工具栏、完整表单和地图；可用“原站菜单／仅显示录单”切换，已输入的表单不重载。上传、保存等工具栏随表单滚动，展开菜单时也不吸顶。

录单工具栏“百世原页”在博益内部创建页签，与其他录单页共用六页签上限。当前入口为用户确认的新版 `https://v5.800best.com/baseService/transOrder/networkProductOrder`，与原站包含“仓线计划”的录单页一致；首次内嵌与扫码后的返回统一使用此入口。旧 `createOrder` 不再作为入口，也不安装表单切换和存储适配。原页助手只在内嵌时首次选择唯一的“运单录入”页签，随后手动切换保持；独立原站窗口保留原站默认行为。真实 Chrome 与完整 0.4.9 扩展已验证新版表单内嵌、自动选中录入标签以及已登录辅助窗口返回；详细步骤与边界见扩展 README。

需更新本机原页助手到当前 0.4.13 并允许其访问百世原站。0.4.13 除 `https://boyi.homes` 外也接受备案期间的 Tailscale 后台地址 `https://100.107.181.3:8443`（2026-11-12 用户用该地址时融辉/百世原页一直停在“正在打开”：所有页面与原站脚本都只认 boyi.homes，扩展不启动）；各脚本共用同一地址清单，发往父页的消息改用已核对的实际父页来源，其他行为不变，回归见 `tests/test_original_page_helper_origins.py`。 0.4.12 让百世主包等待原站存储句柄后再执行，修复内嵌时“产品类别”为空、提货/派送环节缺失。扩展复用融辉的浏览器本机登录会话适配，完成后才加载 iframe；未安装、旧版或准备失败时显示更新指引。扫码仍在独立窗口进行，完成后只重新加载发起登录的百世页签。不会刷新其他录单草稿，也不代为填写、上传、保存或打印。本轮真实验证使用已有登录状态，没有重新扫码；模拟扫码由完整 MV3 隔离回归覆盖，真实扫码全过程仍待验。ECS 发布不会自动升级本机扩展。

业务账号页另提供“百世快运”分类及“微信扫码登录”，由 Agent 保存所选账号的独立会话。账号管理会话与本机原站窗口会话是两个用途，不因后台显示已登录就假定浏览器原站也已登录。账号列表缺少已创建条目时先刷新列表并核对真实账号记录，不重复创建。

## 主要页面

- `/`：概览
- `/login`：后台登录
- `/settings/accounts`：系统管理，维护人员、身份与接入账号
- `/settings/modules`：退役兼容入口，只重定向到系统管理；其 data/audit 子路径仅保留只读兼容
- `/ocr`：运单录入与 OCR
- `/waybills`：[寄件运单查询](../docs/direct_waybill_query.md)。按日期查询先核对覆盖范围，补查当日和未完整覆盖的历史日。只填关键词时跨日期查库并核对未签收单。
- `/line-waybills`：[专线运单管理](../docs/line_waybills.md)
- `/tracking`：单票物流跟踪
- `/receipts`：回单管理
- `/dispatch/drivers`：[司机派送](../devices/driver/README.md)，与地图比价分开
- `/modules/ai-service`：AI 客服
- `/modules/customer-service`：问题件处理，投诉与仲裁在其 `/complaints` 子页
- `/modules/finance`：[财务账簿](../docs/finance_books.md)。账套管理、开单确认、出纳日记账、资金对账、工资、固定资产及各账单有独立入口。
- `/dispatch`：map-only 路线、距离与运输方案比价，不包含车辆档案或真实派单
- `/line-haul-contacts`：专线分流资料
- `/extensions` 与旧详情 GET：重定向到自动化或对应插件筛选；旧生命周期 POST 返回 410
- `/automations`：全部插件的安装、设置、升级、启停、卸载、定时和执行（数据源页随迁移 102 删除）。
- `/automation-accounts`：业务账号凭据与登录态的唯一 UI
- `/warehouse-monitor`：[监控查询](../docs/warehouse_monitor.md)
- `/harness`：[AI 助手](../docs/identity_and_unified_chat.md)，按人员的机器人权限查询或执行插件
- `/handbook`：业务手册和内部报价
- `/settings/llm`：智能模型设置

各模块的插件入口复用同一个 Agent Catalog、实例仓储和生命周期状态机。V2 安装先检查 ZIP，再以同一字节、稳定请求 UUID、实例名称和权限确认提交，默认停用。安装后的账号引用与平铺常用参数可用宿主简单设置，复杂配置和资源角色使用隔离专属设置页。配置、定时与启停按各自版本校验保存；凭据只在业务账号页维护。AI 助手与飞书、微信自然对话共用 Agent 会话服务，按身份权限查询或执行已开放插件。

## 本地启动

从仓库根目录运行。启动脚本使用 `console/.venv/bin/python` 和 `agent/.venv/bin/python`，默认后台模式还需要 `tmux`。

```bash
./console/start_backend.sh
```

默认模式会先启动同仓 Agent，再使用固定 `tmux` 会话启动 Console。可选参数：

- `--foreground`：以前台方式运行 Console
- `--no-agent`：不自动启动 Agent
- `--daemon`：显式使用默认后台模式

以下命令同时停止本地 Console 和同仓 Agent。

```bash
./console/stop_backend.sh
```

Windows PowerShell 也可调用同一脚本。将 `$repo` 设为 `git worktree list` 中目标工作树的 Linux 路径，以下是本机示例。

```powershell
$repo = '/home/deng/projects/boyi-mcp'
wsl.exe --distribution Ubuntu --cd $repo --exec ./console/start_backend.sh
```

本地默认入口为 `http://127.0.0.1:8765/`，Agent 存活检查为 `http://127.0.0.1:9000/health`。

## 生产与发布

生产入口为 `https://boyi.homes`。Console 仅监听回环地址，由 Nginx 反向代理。统一发布入口为 [publish_to_ecs.ps1](../agent/deploy/publish_to_ecs.ps1)，完整命令见[发布手册](../agent/deploy/publish_to_ecs.md)。

PowerShell 7 依次执行 `-CheckConnection`、`-CheckOnly -Target auto`、`-Target auto`。普通和紧急发布默认经马来西亚 B 增量传输，在北京按[实际发布范围](../agent/deploy/slots/README.md#启动内存)交接。页面变更附带纯说明文档时仅切换 Console。受保护业务未结束时保留旧服务。禁止为满足内存门槛重启或停服。另行重启或停服须提前取得用户明确确认。验收后保留最近一次完整回滚和仍有引用的版本，旧页面静态资源至少保留 7 天。

### V3 双槽运行约定

- 槽位由部署器启动 `python -B -m console.app`，从 `BOYI_RELEASE_PORT` 读取端口，当前 A/B 为 `8765` 和 `8767`。Console 通过稳定的 `127.0.0.1:9000` 访问 Agent。未配置槽位时沿用本地启动方式。
- `BOYI_CONSOLE_RUNTIME_DIR` 指向已有 `/home/boyce/console/runtime`，`BOYI_CONSOLE_CONFIG_DIR` 指向已有 `/home/boyce/console/config`。首次改造时先确认 `runtime/state/active_template.txt` 指向 `config/templates/` 中有效的 OCR 模板。候选只校验数据库结构、共享目录、模板、会话签名和服务认证配置，启动期间不建管理员、不启动 OCR、不回放历史任务。
- 两槽共用 MySQL 管理员会话和固定的 `DOCFLOW_SESSION_SECRET`。原页票据与授权的摘要只保存在部署控制目录内的私有 `console-grants/`，兑换时原子消费一次，每次使用仍检查有效会话和权限。发布包不得覆盖运行文件、授权状态或配置。更换签名配置或数据库时应先安排维护并核对会话迁移。
- `BOYI_CONSOLE_ASSET_ROOT` 指向 `/home/boyce/releases`。页面按 SHA 请求已激活版本的静态资源，支持旧页跨槽继续加载。已激活版本退役前，发布程序核对发布清单和静态文件摘要，将资源原子归档到 `/home/boyce/static-archive/<SHA>/static`。旧版本目录移除后，Console 凭原激活标记读取对应归档。归档从最后一次退役起至少保留 7 天，期满后仅清理无活动引用且原版本目录已移除的归档。请求准入最多等待 5 秒，超时明确返回 503，不自动重放写入。只有空闲监控流可以断开重连。在途操作、未完成 OCR 或无法核实状态均阻止普通切换。
- 运行 `tests/test_v3_console_runtime.py` 验证跨槽登录、一次性授权、请求排空与激活。额外设置 `V3_NGINX` 为本地 Nginx 可执行文件的绝对路径后，`tests/test_v3_rehearsal.py` 可在临时端口演练真实代理切换、模拟业务写入和回滚。演练结果不能替代生产验证。

更详细且具约束力的规则见 `console/AGENTS.md` 或 `console/CLAUDE.md`。
