---
module: deployment
type: operations
status: active
updated: 2026-12-18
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
2. 生产门槛仍由宿主机实际 `MemAvailable` 决定。启动前至少 1,024 MiB，运行期间保护线 350 MiB。必须另测旧槽及候选槽并存时的实际最低可用内存、子进程、Swap、消息长连接、OCR 和浏览器业务峰值。离线入口测量不能证明完整候选达到 300 MiB 目标或线上可用内存达标。
3. 定向回归覆盖 `tests/test_v4_memory.py`、`tests/test_ai_task_gateway.py`、`tests/test_send_data_export.py`、`tests/test_release_archive.py` 和 `tests/test_v3_agent_runtime.py`。
