---
module: 博益物流 MCP
type: 接入与验收
status: active
updated: 2026-12-24
---

# 博益物流 MCP

运输业务分成本机工作和私网查询两种连接。本机启动时不登录平台，不读取业务数据库，不启动飞书、定时任务或生产 Agent。私网连接由受信任的客户端按授权使用，必须先完成服务发布、私网代理和身份配置。开发测试通过不表示已经部署。

## 在本机使用

在 Codex 里用 `/mcp` 核对 `boyi-logistics`。新注册后如旧会话未刷新，在 MCP 设置里重启连接或打开新会话。可直接说“查一下百世运单修改页面有哪些按钮”，或“按韵达整理这份录单资料，指出缺项，留给我核价”。

| 工具 | 数据来源和结果 |
|---|---|
| `lookup_platform_actions` | 用平台及关键词搜索本机脱敏菜单，返回采集日期、匿名账号范围、页面路径和当时看到的控件。每页 10 条，不推断权限 |
| `prepare_waybill_draft` | 检查非金额录单资料、货物行和件数，仅返回脱敏摘要、缺项和人工入口 |
| `create_local_handoff` | 显式要求本地交接时，用原始非金额资料生成离线 HTML。逐项复制，人工核价、领号、提交。不会写入平台 |
| `precheck_waybill_update` | 比对相同字段的前后值，可能影响计费时阻止继续，不能替代平台重算 |
| `precheck_waybill_print` | 检查融辉、韵达主单及首打、补打条件。缺可靠打印记录时拦截，不产生打印任务 |
| `precheck_delivery_sign` | 仅检查融辉正常交付的票、件数和凭证条码。未交付、未到齐、有收款或金额未知时停止。不能替代原图核验 |
| `precheck_receipt` | 用同一票、同一范围的完整回单结果检查身份与照片数量。不上传、不审核 |

预检的 `executed=false` 表示未执行原平台操作。`blocked` 查看阻止原因，`human_required` 交给本人，`prechecked` 只表示输入资料通过检查。照片、交付、费用和打印状态不得推测。资金收付、运费变更、费用确认、索赔承诺、是否接受系统价格和正式开单都留给人。客户端提供“已确认”不能改变权限。

本地交接文件保存在仓库的 `.task_tmp/boyi_mcp/handoffs/`，仅当前 WSL 用户可读写。文件内含原始客户资料，不会自动失效，用后删除并清理剪贴板。脚本不收任意输出路径。也可以用受信任程序将一份与 `prepare_waybill_draft` 同结构的 JSON 通过 stdin 输入 `python -m scripts.boyi_mcp_handoff`。禁止把真实资料写入命令行或提交到 Git。

### 新设备安装

在 WSL Ubuntu 的仓库根目录建立独立环境。只安装本地工具的依赖，遵守项目锁文件。

```bash
python3.10 -m venv "$HOME/.venvs/boyi-mcp"
"$HOME/.venvs/boyi-mcp/bin/python" -m pip install -c agent/requirements.lock mcp jsonschema PyYAML
PYTHONPATH="$PWD/agent:$PWD" "$HOME/.venvs/boyi-mcp/bin/python" -m scripts.boyi_mcp_local
```

最后一行是标准输入输出服务的启动命令，交由 MCP 客户端运行。Windows 客户端以 `wsl.exe` 为命令，参数为 `-d Ubuntu --cd <仓库绝对路径> -- /usr/bin/env PYTHONPATH=<仓库>/agent:<仓库> <环境>/bin/python -m scripts.boyi_mcp_local`。所有占位符均填 WSL 的绝对路径。只要五项纯预检时可换成模块 `agent.boyi_mcp.server`。用 `codex mcp remove boyi-logistics` 可移除本机注册。

本地菜单只读固定的 `outputs/boyi_mcp/pages.json`。这是用户本机的脱敏实采副本，不随代码分发。资料结构、同名入口、空结果和复核边界见[三平台清点](tms_page_inventory.md)。核验后在仓库根运行以下命令刷新本地 Markdown 报告。

```bash
python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --local-report
```

## 私网查询

现有 Agent 的 `POST /mcp` 使用 MCP Python SDK 的无状态 Streamable HTTP，按请求重新验证人员。保留双槽准入与 Direct 读取生命周期。未配置返回 404，绝不将本接口加入内部 API 的免鉴权白名单。仅 HTTPS 私网入口可接入，不向公网主站和分享站点添加转发。

| 工具 | 可用范围 |
|---|---|
| `query_tracking` | 三平台按明确平台和单号查扫描轨迹，关闭额外解密。区分无记录、无扫描、查询失败 |
| `query_delivery_photos` | 融辉、韵达签收图及回单图的可见数量，各至多 12 条。部分读取失败会显式标记，不输出图片、链接或客户资料 |
| `query_receipts` | 融辉寄件或派件、韵达寄件，指定主单号、方向和起止日期，最多 7 天。原平台范围完整后按单号精确筛选，每页 20 条。先核对总数再合并分页 |
| `inspect_print_label` | 融辉、韵达已入库且未作废的唯一主单，按同步账号检查能否生成面单。不输出面单，不发起打印或登记次数 |

另可授权五项预检。私网接口不会读取本机清单或创建文件。查单沿用后台平台默认用途账号，照片和回单沿用融辉报价、韵达通用账号，面单用该票唯一同步来源。客户端无权选择账号。本版按平台、工具和人员限制，未提供网点行级隔离，只向获准使用相应平台完整查询范围的本人开放。

### 部署配置

1. 按[生产发布手册](../agent/deploy/publish_to_ecs.md)验证依赖、备份和双槽。仅在 Tailscale 接口上配置专用 HTTPS 反向代理，限指定节点和精确路径。代理验证 Host，清除外来转发头并根据真实连接重设 Host、X-Forwarded-For 和 X-Forwarded-Proto。Uvicorn 仅信任回环代理。确认应用看到的都是 HTTPS、真实私网客户端地址和配置的 Host。代理不得记录请求正文、认证头或自动重试。禁止直接开放 Agent 监听端口。
2. 通过现有运行环境注入 `BOYI_MCP_HOST`（精确小写主机名，非默认端口时含端口）及 `BOYI_MCP_CLIENTS`（非空 JSON 数组）。两项均缺省时关闭。无效配置记录固定错误并关闭私网入口，其他通道不受影响，变更后按发布流程重新加载。紧急撤销先在私网代理阻断该客户端。
3. 每项仅有下表字段。每个客户端单独分配至少 32 个随机字节的 URL 安全无填充字符串作为 Bearer 凭据，交给受控凭据管理工具，服务端只配置其 SHA-256 摘要。勿在文档、仓库、命令参数和日志中放真实值。配置不复用服务内部调用令牌。
4. 客户端选择 Streamable HTTP，地址为专用私网 HTTPS 主机的 `/mcp`。客户端从其私有环境读取 Bearer，不能发送浏览器 Origin。先验证未授权请求被拒、工具清单正确，再用获准单号对照原站。同一客户端修改后重新发现工具。

| 配置字段 | 约束 |
|---|---|
| client_id、peer | 独立小写客户端代号、该设备经过代理验证的 Tailscale IPv4 |
| account_id、person_id | 博益后台数字账号 ID 和对应人员 UUID，每次查询复核启用状态、绑定和机器人业务查询权限 |
| sha256、expires | 64 位小写十六进制摘要、含时区的 ISO 8601 到期时间 |
| platforms、tools | 非空明确清单，平台只用 ronghui、yunda、best。工具仅允许五项预检及四项查询，不支持通配符 |

## 验收与未开放范围

在根目录用 Python 3.10、项目锁依赖和 pytest 运行 `PYTHONPATH=agent:. python -m pytest -q tests/test_boyi_mcp_*.py tests/test_tms_page_inventory.py`。隔离测试覆盖真实 MCP 客户端握手、权限交集、越权拒绝、三平台查询的隔离响应、非金额草稿及本地文件保护。

真实开单、自动修改、门店出纸、正式签收、回单上传和审核均不属于本版 MCP 工具。后续接入须逐项核实账号菜单、表单联动、费用变化、实际提交、独立回读和结果不明时的防重。不得用通用浏览器脚本、任意 URL 或内部管理接口代替。线上登录失效后仅恢复账号，旧请求不补跑。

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
