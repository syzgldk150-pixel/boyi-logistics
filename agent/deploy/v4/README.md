---
module: deployment
type: operations
status: active
updated: 2026-12-19
---

# V4 异地构建与北京双槽

北京 A 是唯一业务主机。马来西亚 B 只处理已经推送到 main 的发布白名单，不持有生产数据库、渠道或客户资料。蓝绿槽都在 A。B 离线时在 A 上运行的服务不依赖构建机。已选择 B 的操作失败后结束该次发布，不能自动改走其他发布策略。

## 操作

在已核对的 Windows PowerShell 7 项目目录运行 [现有发布器](../publish_to_ecs.md)。A 沿用系统 OpenSSH 固定连接身份。B 使用本机已有的 boyi-b SSH 别名及该别名对应的已验证主机密钥，实际连接目标必须是在线的同名 Tailscale 节点。两端都检查主机名、对端、系统同步状态与 Chrony 时差，联合误差界达到 1 秒或无法核实就停止。无须互存 SSH 私钥。B 需要系统 Python、systemd-run 和 cgroup 限额。构建使用临时非特权用户，禁止外网，不安装软件，不改变现有服务。

| 命令参数 | 作用 |
|---|---|
| `-TestV4Transport` | 从与 origin/main 一致的 HEAD 生成包。在 B 打包、检查，在 A 专用临时目录验证后清除。不会解压到生产、运行迁移、激活或记录为正常发布。允许无关本地改动，部署控制文件必须干净。 |
| `-UseV4Builder -PrepareSlots` | 核验完整干净提交，先传包再由北京执行原有预检。只生成不可变版本与离线接管材料。 |
| `-Target auto` 或指定发布目标 | 双槽普通发布默认经 B 增量传输，仍兼容显式 `-UseV4Builder`。要求工作区干净，main 跟踪并与 origin/main 一致。 |
| `-Target auto -EmergencyUserAuthorizedScheduledWindowOverride` | 获明确授权的紧急发布也默认经 B，仅放宽计划时间限制，保留业务、交接与回滚检查。 |
| `-UseV4Builder:$false` | 仅在明确选择本次直传时使用。B 不可用时脚本中止，不自动重试直传或转维护。 |
| `-CheckOnly`、`-CheckConnection`、`-Rollback`、`-ResolveHandover` | 不依赖 B。维护发布和未显式选择 B 的 `-PrepareSlots` 沿用原有传输路径。 |

发布前 WSL 从 Git 对象生成允许的文件、清单与两个 SHA-256。压缩包可重新编码，解压出的 tar 必须逐字节一致。B 缓存最近一次 A 已确认的版本包，以文件内容摘要识别复用项。增量保留完整路径、权限、文件头和新旧文件顺序，缺失或错误的缓存引用直接失败。有缓存且差分更小时，本地只向 B 上传差分。无缓存或差分不更小时，向 B 上传完整白名单包。B 始终向北京转发重组后的完整压缩包。不得把运行目录、备份、数据库、账号文件或整个工作区作为输入。

传输预检对 B 要求 1,024 MiB，对北京 A 要求 350 MiB。接收压缩包后，北京另行检查候选进程启动所需内存。禁止为满足内存门槛重启或停服。

B 每个任务使用独立的 0700 工作目录，构建进程限制为 384 MiB、单核 65%、12 个任务、120 秒，禁用 Swap，最大输入 64 MiB，展开最多 192 MiB。隔离进程执行清单、Python 语法和插件范围检查，不启动应用。发布所需的 Python 3.10 依赖验收、MySQL 交接和 Nginx 演练另行执行。B 的构建器不能证明生产业务安全。

两端由 Windows OpenSSH 分别启动短时任务。A 以 boyce 在私网地址临时监听一次，只接收 B 的字节流。先检查长度、压缩摘要和 WSL 指定的原始 tar 摘要，再把验证通过的文件放入本次私有暂存目录。无持久监听或防火墙规则。B 不接收生产回传的数据。成功后 B 只保留私有 `/var/cache/boyi-release-v4/basis.gz`，作业目录由发布器清理。连接丢失时先核实两端作业、文件与发布记录，不凭通信异常重放激活。

## 验收与故障处置

- 时间漂移时先核对时间源、不可跨越的定时任务和连接。发布器不会自动跳时、重启业务或关闭校验。
- 预演独立记在 trial，实际普通和紧急发布分别记在 normal 与 emergency。按[发布计时说明](../publish_to_ecs.md#压缩传输与计时)区分预演、准备、发布、回滚与恢复。Tailscale 探测只覆盖客户端至北京的短时路由，不能替代两段传输的实测。外层 `assisted_upload` 已包含 `builder_input` 和 `builder_to_ecs` 等步骤，统计总耗时只使用外层值。
- [单机交接手册](../slots/README.md) 描述[分范围启动内存](../slots/README.md#启动内存)和运行保护、锁归属、真实激活和异常恢复。[在途任务检查](../../../docs/v4_history.md) 只等待未完成的工作和未释放的执行资源。[渠道手册](../../../docs/v4_channels.md) 说明常驻消费者的独立接管与回退。[内存验证](../../../docs/v4_memory.md) 区分冷导入与运行峰值。
- 仅在用户另外明确同意的维护窗口执行首次接管。按线上实际文件路径备份和原位安装，尤其区分 conf.d 的直接文件与 sites-enabled 链接。确认可恢复的备份、发布锁、旧版排空与所有渠道安全证据。先核实已有持锁者，禁止新旧进程抢占。

## 两段传输的观测口径

| 字段 | 范围 |
|---|---|
| `archive_bytes` | WSL 压缩包大小。不能替代实际增量或构建机输出大小。 |
| `builder.input_kind`、`builder.delta_bytes` | 选用全量 full 或差分 delta。仅生成过差分才记录差分大小。差分不更小时仍发送全量。 |
| `builder.input_bytes`、`builder.output_bytes` | 成功上传到构建机的实际文件大小、构建机生成的压缩包大小。均不包含 SSH 等协议开销。 |
| `builder_input` | 构建输入总耗时，包含可选的 `builder_delta` 差分生成和摘要计算、`builder_upload` 文件上传。 |
| `builder_check` | 构建机远程调用、隔离构建、语法与范围检查、摘要校验。构建输入边复制边计算校验值，传给隔离进程前仍须完全匹配。 |
| `builder_to_ecs` | 北京端验证对端后开始计时，包含 `builder_receive` 接收落盘和 `builder_verify` 压缩摘要及原始 tar 校验。结束后仍须时钟复核、落入目标和应答。 |

父子阶段不能累加。只有对应步骤成功才记录确认字节，未完成的调用不得据整包大小推算速率。预演的 `transport_trial` 与正式发布的 `assisted_upload` 均包含各子阶段外的控制连接等耗时。
