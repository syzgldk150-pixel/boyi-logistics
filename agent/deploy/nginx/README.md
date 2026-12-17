---
module: deployment
type: operations
status: active
updated: 2026-12-18
---

# Nginx 生产边界

[双槽首次接管](../slots/README.md)从主站模板生成 5 处共用 boyi_console 上游的配置。由管理员在已确认窗口备份并安装。接管后不得直接用以下原单服务模板覆盖主站。仅允许固定路由助手切换 A/B，9000 只监听环回，禁止重试上游写请求，8766 分享站点保持独立。

当前生产站点使用 `boyi.homes.conf`。主站 `https://boyi.homes` 保留 `SAMEORIGIN`，只有
`https://www.boyi.homes/original/` 代理到 Console，供韵达/融辉原页在独立 origin 内运行；
`www` 的其他路径一律跳回主站。系统配置不由应用发布脚本自动覆盖；管理员必须先备份
`/etc/nginx/sites-enabled/boyi.homes.conf` 解析到的实际站点文件，把当前提交中的同名文件
安装到受管的 `sites-available`/`sites-enabled` 路径，执行 `sudo -n nginx -t`，成功后才 reload；
测试或 reload 失败时恢复备份并再次测试。

其他配置文件：`reload-nginx.sh` 为证书续期后的 reload 钩子。

`r.boyi.homes.conf` 是客户共享链接的独立站点：只把 `/r/` 反代到只读共享服务 `127.0.0.1:8766`，其余路径 404，不转发到 Console 或 Agent，且不记访问日志（链接码在路径中）。首次启用需先为 `r.boyi.homes` 签发证书，见 [客户共享说明](../../../docs/receipt_share.md)。


## 后台实时查询的耗时诊断

应用与 Nginx 独立发布。应用代码不会自动安装站点配置、轮转规则或调整 Linux 内存策略。站点更新前需核对实际日志路径、现有轮转匹配范围、备份与回滚条件。将同目录的 `boyi-reads.logrotate` 安装为独立 logrotate 规则，先用 `logrotate -d` 核对，与站点配置一起验收或回滚。

- Nginx 对概览汇总、正文、待确认、自动化列表和任务输出使用固定路由名，记录请求编号、HTTP 状态、总耗时和上游耗时（秒）。专用日志位于 `/var/log/nginx/boyi-reads.jsonl`。每天或检查时超过 8 MiB 轮转，最多保留 14 份，超过 14 天清理。其他请求沿用常规访问日志。
- Console 的 `runtime/logs/reads/` 和 Agent 的 `logs/` 使用 `reads-YYYY-MM-DD.jsonl`，按日期保留 14 天，每个服务每日上限 8 MiB。队列满时丢弃诊断事件，避免反向阻塞业务。以固定路由和同一 `id` 对齐请求，记录鉴权、线程池排队、数据库、目录读取、策略、外部平台和响应发送耗时（毫秒）。并发合并的等待方记录 `shared_wait_ms`。
- 每分钟按路由统计最近至多 4096 次请求的 P50/P95/P99。Agent 另记事件循环最大延迟、常驻与换出内存（KiB）、系统换入换出页数和进程主缺页增量。仅记录数值及固定标识，不录入请求原文、用户身份、业务数据或查询参数。公开健康检查不增加诊断字段。
- 优先对照同一时段的 `/health` 延迟和换页增量。Agent 本机健康检查正常时，按请求编号查看目录数据库、外部平台等阶段。499 也可能来自正常取消请求，不能单独据此判定服务超时。

鉴权总时间 `auth_ms` 包含等待鉴权线程的 `auth_queue_ms` 以及核验账号、权限和授权记录的 `access_db_ms`。业务线程排队为 `queue_ms`，数据库、平台和响应发送分别为 `db_ms`、`external_ms`、`send_ms`。目录另记读锁等待、投影生成和策略查询。不同层的计时有包含关系，不能直接相加。同一管理员同参数的请求合并时，等待方记录 `shared_wait_ms`，只有发起方调用 Agent。

### 实时读取验收

| 请求 | Agent / Console / 浏览器上限（秒） |
| --- | --- |
| 概览、消息正文、待确认 | 45 / 50 / 55 |
| 自动化目录 | 15 / 18 / 22 |
| 指定任务运行状态 | 8 / 10 / 12 |

自动化页在原地址加载页面框架，再用 `X-Boyi-Automation-List: 1` 读取列表。管理员鉴权、操作授权和实例校验仍由原链路执行。失败时显示具体原因并隐藏任务数，只对临时读取失败自动重试。已受理的任务保留原执行标识。查不到状态不能重发执行请求。可用 `console/tests/test_live_read_recovery.py` 和 `agent/tests/test_read_performance.py` 做离线回归。
