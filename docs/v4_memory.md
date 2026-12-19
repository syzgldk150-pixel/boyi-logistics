---
module: deployment
type: operations
status: active
updated: 2026-12-19
---

# V4 P5 候选 Agent 内存测量

## 生效范围

- `agent/agent/llm_settings.py` 与 `agent/agent/llm_client.py` 共用按需创建的客户端。首次请求在工作线程里导入 SDK，完成后在事件循环中创建客户端。普通对话、候选模型列表及兼容性测试仍使用各自的配置快照，每次用完关闭，不缓存客户端或访问凭据。
- `shared/send_data_workbook.py` 在读写寄件工作簿时加载 openpyxl。表头校验、合并和插件目录初始化无需先加载工作簿库。此共享模块变更需要 Agent 和 Console 协同发布，不涉及独立的 receipt-share 受管文件。
- 发布和回滚使用的 `agent/scripts/verify_locked_environment.py` 在短生命周期进程内按锁文件实际导入并检查必需的客户端、工作簿构造和读取函数。缺包、版本不符或符号不可用仍会阻断发布。原有候选只读校验、插件沙箱、调度器准备和业务交接条件保留。

## 离线复测

使用 Linux 和与部署一致的 Python 3.10 依赖环境，在仓库根目录执行以下命令。

```bash
python -I -B agent/scripts/probe_agent_memory.py --samples 5 --with-dependencies
```

每个样本使用独立解释器和受限环境。脚本只导入真实的 `agent/main.py` 入口，禁止网络连接、文件写入及子进程启动，不进入应用生命周期，不连接数据库或启动消息消费者。输出 JSON 仅含聚合数值和已导入的指定模块名。缺少 PSS 统计或导入失败时测量失败。

| 字段 | 含义 |
| --- | --- |
| `pss_kib` | 入口导入并回收临时对象后，按比例分摊共享页的本进程内存 |
| `delta_pss_kib` | 相对于导入入口之前的 PSS 增量 |
| `peak_rss_kib` | 完成入口导入时该进程的历史 RSS 峰值 |
| `import_ms` | 入口导入时间，不含解释器启动和后续的按需导入 |
| `loaded` | 入口导入时是否已加载 openai、openpyxl、numpy、lark_oapi |
| `pss_with_dependencies_kib` | 仅带 `--with-dependencies` 时再导入 openai 和 openpyxl 后的 PSS |

2026-12-18 在 WSL Ubuntu、Python 3.10.20 下，以 `e4a8f616` 的同一份独立 Python 源码树分别保留原代码和应用 P5 变更，交替启动。每版各 10 次，后 5 次另测补载依赖后的 PSS。下表为各项中位数，共享页分摊会随同时运行的进程而变化。

| 项目 | 原版 | P5 |
| --- | ---: | ---: |
| 入口 PSS | 101.47 MiB | 73.83 MiB |
| 入口导入完成前的峰值 RSS | 109.08 MiB | 80.51 MiB |
| 入口导入时间 | 2,107.5 ms | 1,559.5 ms |

配对样本的 PSS 降幅中位数为 27.61 MiB。P5 补载两组依赖后的 PSS 中位数为 99.90 MiB。首次模型调用及工作簿读写会承担导入开销，使用过这些功能的长期运行进程不能按冷启动节省量做容量预算。

## 交接验收

1. 隔离环境使用[双槽手册](../agent/deploy/slots/README.md)中的真实 MySQL 候选测试，核实预热阶段无业务写入。Agent 的 `release_phase` 日志在各阶段末尾增加 `pss_kib`，可对比数据库初始化、插件构建、调度器准备和渠道激活后的进程占用。无法读取时记录 `unavailable`，不计为零。采样只覆盖当前进程，不能相加计算整机用量。
2. 生产门槛由北京宿主机实际 `MemAvailable` 和[本次发布范围](../agent/deploy/slots/README.md#启动内存)决定。运行保护线为 350 MiB。必须另测旧槽及候选槽并存时的实际最低可用内存、子进程、Swap、消息长连接、OCR 和浏览器业务峰值。离线入口测量不能证明完整候选达到 300 MiB 目标或线上可用内存达标。
3. 定向回归覆盖 `tests/test_v4_memory.py`、`tests/test_ai_task_gateway.py`、`tests/test_send_data_export.py`、`tests/test_release_archive.py` 和 `tests/test_v3_agent_runtime.py`。

## 启动预算依据

12 月 19 日上线前回看 `publish_timings.jsonl`，按完整记录去重，取交接开始到最低可用内存的降幅。两次成功的联合发布为 250、241 MiB，两次单独 Agent 为 149、152 MiB。另一次搜索版本在交接前中止，降幅 188 MiB，不能计为成功样本。此前没有独立 Console 的同口径生产记录。联合交接记录里的候选 Console 进程 PSS 约 55 MiB，未覆盖全部子进程。

按 Console 600 MiB、Agent 750 MiB、联合 850 MiB 试行。扣除运行保护线后分别有 250、400、500 MiB 余量。历史样本少，不能据此承诺业务峰值安全。后续按范围分别记录正常与紧急发布的启动值、最低值、换页速率、长连接、OCR 及浏览器负载，结合隔离演练复核。生产环境只做低频只读观察。禁止为满足内存门槛重启或停服。

## 双槽运行采样

宿主机从交接协调器启动到退出采样，包括其内部的异常核实。开始、结束各采一次，中间每 200 毫秒读取 MemAvailable。低于 350 MiB 或采样失败会保留原阻断信号，继续观察后续低点。初检和首个候选启动前各做一轮稳定性检查。连续换页压力、内核新增 OOM 及监测异常均会锁定本次风险状态。已发出激活的情况下不会因采样结果自动重启第二个写者。已核实切换完成但内存采样不合格时，记为 `completed-memory-warning`，保留实际版本状态，排查资源后再安排后续发布。

- `minimum_available_mib` 为样本最低值。`slot_memory.start_mib`、`end_mib`、`samples` 是首末可用量和有效样本个数。`swap_max_kib` 是已用 Swap 样本最高值，未区分进程或换页速率。出现 `sampling_error=1` 说明观测有缺口。
- 在控制请求和 systemd 对应主 PID 验证后，分四个服务槽采样，每槽最多每秒一次。例如 `agent_b_rss_hwm_kib` 是该进程自启动以来的 VmHWM，`agent_b_pss_max_kib` 是已取得的 PSS 样本最高值。旧进程可能在本次交接前已有峰值。未取得的数值不填零。
- 这些样本不含传输、此前的准备步骤或之后的持续运行。瞬时低点可能漏采，子进程、独立网关和浏览器另行观察，不能将不同时间的槽位峰值相加当作整机内存。仅记录数值，不输出命令行或业务正文。
