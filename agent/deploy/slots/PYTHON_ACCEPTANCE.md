---
module: deployment
type: operations
status: active
updated: 2026-12-31
---

# Python 升级验收标准与隔离演练记录

**生产迁移未放行。** 最新结果见[双锁与引导升级复验](#双锁与引导升级复验)。

2026-12-30 的隔离演练通过。原记录对应 `main` 的 [22b70ed3](https://github.com/syzgldk150-pixel/boyi-logistics/commit/22b70ed3510f41f74a8694ae332a8a654a7af829) 运行代码及本次测试夹具。后续执行顺序见[迁移方案](PYTHON_MIGRATION.md)。本次没有连接生产、启动接收器、更新锁或真实摘要，也没有升级系统 Python、安装 unit 或部署。

[最初的插件修复](https://github.com/syzgldk150-pixel/boyi-logistics/commit/73d15b4fe7632f2e3181da1473c187ef35688b84)和[外置扩展修复](https://github.com/syzgldk150-pixel/boyi-logistics/commit/8ffd8c5e39eda704456057ab68fe419b2c972b0a)是历史起点。相对任务书的 [16d77afd](https://github.com/syzgldk150-pixel/boyi-logistics/compare/16d77afdd17c91893c1dcd970bfbbc8e441c19f4...22b70ed3510f41f74a8694ae332a8a654a7af829)，当前版本已加入[写前引用检查和实际启动](https://github.com/syzgldk150-pixel/boyi-logistics/commit/0c0038709fd76de2f61da178e94e0bfc68edd48c)、[统一 SQLite 验收](https://github.com/syzgldk150-pixel/boyi-logistics/commit/028287602c116243d2b0710280371ab26981f4d5)及同锁多构建绑定。两份依赖锁、插件 Python 契约和默认锁校验版本保持原样。本轮只增加隔离验证与文档。

## 构建矩阵

在隔离的 Linux x86-64 命名空间中运行。O、N 分别表示本轮原构建和候选。以下版本用于复现差异，生产实际构建待独立盘点。

| 场景 | O → N 或变更 | 观察与结论 |
|---|---|---|
| 补丁变化 | O 为 [3.10.19](https://www.python.org/downloads/release/python-31019/) 自编译，N 为发行版 3.10.20。均为 cp310，SQLite 均由基础扩展提供 3.45.1 | 两份真实锁相同，解释器字节和前缀不同。新路径构建、原路径复用、双向控制器验证和回滚准备通过。插件跨构建拒绝 |
| 同版本不同构建 | O 为 3.10.20 内建 SQLite 3.53.1，N 为 3.10.20 基础扩展 3.45.1 | 两套环境并存。内建模块没有外置文件。原件和两个原链接保持不变。即使补丁号相同，另一套插件副本仍被拒绝 |
| 仅改变路径 | 将同一解释器逐字节复制到未受信前缀，锁、ABI 和内容不变 | 在创建环境前被拒绝。另在子命名空间只替换已绑定 v2 基础文件，保留原位置与文件所有者，验证不同字节也被拒绝 |
| 跨小版本对照 | 3.12.3，cp312，SQLite 3.45.1 | 78 个锁定包与 4 个测试工具离线安装，`pip check` 通过。两个默认锁校验器只报告版本不符，插件构建器和接收器均拒绝 |
| 拟议目标 | [3.14.11](https://www.python.org/downloads/release/python-31411/)，cp314，SQLite 3.45.1 | 内存事务成功，解释器、ABI、锁校验和接收器准入仍拒绝。匹配到 75/78 个发行 wheel，未尝试安装或启用残缺环境 |

**依赖证据。** [Agent 锁](../../requirements.lock) 73 项、[Console 锁](../../../console/requirements.lock) 42 项，使用[现有锁解析器](../../scripts/verify_locked_environment.py)归一化并集 78 项，交集 37 项，版本冲突 0。逐个读取对应精确版本的 PyPI 文件清单，排除撤回文件和源码包，以各解释器的 pip 兼容标签及 `Requires-Python` 复核。3.14.11 缺 [numpy 2.2.6](https://pypi.org/project/numpy/2.2.6/#files)、[onnxruntime 1.23.2](https://pypi.org/project/onnxruntime/1.23.2/#files)、[zxing-cpp 2.3.0](https://pypi.org/project/zxing-cpp/2.3.0/#files)。numpy 和 zxing-cpp 两端共用，onnxruntime 仅 Agent 使用。此结论限本次平台和公开发行文件。将来必须按目标机重新核对，不能据此推定私有制品存在，或越过增补锁限制。

**路径证据。** 在独立 `--copies` venv 中分别携带和不携带指向对应基础前缀的 `PYTHONHOME`。使用 `-s -S -B` 时 3.10 与 3.12 的 `sys.prefix` 指向基础目录，3.14 指向 venv，均没有 site-packages。开启 site 后四套均指向 venv。`sys.base_prefix` 均为预期基础目录。见 [3.14 路径初始化说明](https://docs.python.org/3.14/library/sys_path_init.html)。迁移时逐项断言实际前缀、模块解析及私有依赖，不从版本推算目录。

**插件证据。** 仓库 24 份 Service V2 清单均声明 3.10，带依赖锁或 wheel 的为 0。演练另造无业务能力的两个版本 ZIP，包含完整性校验、SDK 和哈希固定的测试 wheel。各自在所属构建建私有副本。旧→新→旧每轮同一副本传入两次，实际预检只启动一次，随后独立运行一次无副作用入口，确认依赖来自插件私有目录。外来副本在启动前被拒。模拟器在两前缀同时存在时优先选 `/usr/bin/python3.10`。未读取线上安装树，也未执行生产实例升级。

## 逐项判据

签收时为每一行分别记录原构建、目标构建、核准材料、实际阶段、拒绝原因或通过证据、重建对象、回退验证和责任人。缺失项记为待核实，拒绝用例通过只证明门禁有效。

| 验收对象 | 必须成立 | 本次证据与边界 |
|---|---|---|
| 首次准备与兼容顺序 | 原站和双锁不变，首次无伪造历史。新旧控制器均能读两组合，私有引导与各树一致。缺件、篡改、过旧协议均阻断 | [构建与读者测试](../../../tests/test_slot_runtime_builds.py)、[完整演练](../../../tests/python_upgrade_rehearsal.py)。原管理解释器执行已安装引导，两套解释器各自执行同版控制器双向 `verify_recovery`。真实主机历史版本尚未检查 |
| 重建、复用及回滚 | 首装→首次增补锁→同锁复用→单端新 SHA→上一完整组合回滚→引用检查。另验两锁不变换构建、断开制品后复用。环境、链接、旧记录不变，不留可用半成品 | [跨流程用例](../../../tests/test_slot_runtime_lifecycle.py)使用合成锁和 wheel。真实锁两轮使用两份原锁、发布锁、离线 pip、真实 SQLite、双向控制器及主机回滚准备。未以真实业务接管 |
| 迁移与写保护 | 已迁移库待办为 0，两侧均验证受保护写为 0、计划窗口 60/45。空库、未知历史和漂移禁止交接 | 原演练在专用 MySQL 8 临时库应用当时的 148 份迁移，真实 `--check` 验证。另用空测试库证明回滚被拒。配置、资源、业务和路由仍按独立门禁验收 |
| 插件与 SQLite | 逐代证明启动与目标 wheel 兼容。验证模块来源及实际内存提交、回滚、读取。只在全部写入前提满足时允许一次独占补齐 | [插件沙箱](../../../tests/test_plugin_venv_home.py)、[SQLite 只读](../../../tests/test_slot_sqlite_runtime.py)、[补齐边界](../../../tests/test_slot_receipt_runtime.py)。真实测试覆盖内建、基础扩展和缺失。外置成功路径仅使用合成字节与模拟加载证据，未安装真实外置制品 |
| 回单站 | 原进程与启动身份、两原链接及受管文件不漂移。固定无效链接 404，模板、访问控制、图片和状态可读 | 真实临时 HTTP 处理器加失效记录夹具，另跑专用 MySQL、HTTP 与 Chromium 回归。[独立服务快照](../../../tests/test_slot_independent.py)使用模拟进程证据，未访问生产 8766 或真实 NAS |
| 飞书、微信 | 分别核对来源、unit、环境绑定、SDK、SQLite、状态引用。读者覆盖生产者事件。独立维护时每渠道仅一个消费者 | [离线包测试](../../../tests/test_gateway_bundle.py)和两轮真实双锁分别准备、复验两种包。导入在禁止网络、状态读写和打开数据库的探针内完成。未调用接收入口、真实 SDK 会话或生产消费锁 |
| 交接与清理 | 激活前可安全中止，可能激活后只按实际 owner 收敛。独立告警或清理延期不重放。保护仍有引用的代码、环境与静态资源 | [MySQL 交接](../../../tests/test_v3_transfer.py)、[Nginx 演练](../../../tests/test_v3_rehearsal.py)、[引用](../../../tests/test_release_references.py)和[退役](../../../tests/test_slot_retirement.py)。真实数据库与代理分别演练，业务进程与渠道事件为夹具。未执行生产清理 |

## 失败验收

计数从夹具准备完成起算。下表区分候选服务、验证子进程和目标写入。发布锁、测试工件、日志及独立测试库单独计，不把验证进程计作服务启动。比较环境目录条目的 inode、大小和修改时间，另核对两原链接的 inode 与指向、插件树及状态目录。固定原因按对应内部检查列出，外层仅使用已有脱敏映射。

| 注入点 | 必须停在何处 | 启动与写入判据 |
|---|---|---|
| 同字节新前缀、清单与现有解释器不符 | 制品选择分别报 `sqlite_untrusted_interpreter`、`runtime_base_mismatch` | 准备后新增进程 0、安装 0、写环境 0，原链接不变 |
| 取材后、暂存前替换同名 wheel | 独立清单校验报 `runtime_wheel_unverified` | 安装 0，原环境、目标父目录与链接不变 |
| 替换 v2 基础可执行文件 | 已就绪环境报 `runtime_build_mismatch` | 目标解释器启动 0，目录、绑定及链接不变 |
| 同 SHA 换绑、单端换策略、读者不兼容 | `release_tree_conflict`、`runtime_requires_shared`、`runtime_upgrade_required` | 可只读验证原环境。新建候选 0、服务启动 0、原环境写入 0 |
| 3.12 和 3.14 候选 | 构建检查 `sqlite_abi_mismatch`，未受信解释器 `sqlite_untrusted_interpreter`，锁验证 `locked_environment=mismatch`，SDK 前置 `unexpected_interpreter` | 每种小版本分别执行 Agent 单锁、Console 单锁和 `--check-pair`，均须因版本不符拒绝。两个接收器探针也须拒绝。接收器启动 0，目标写入 0。3.12 另验安装器在创建 venv 前报 `PLUGIN_RUNTIME_UNAVAILABLE` |
| 新小版本清单与旧插件副本 | 清单 `PLUGIN_MANIFEST_INVALID`、模拟器 `SIMULATOR_SANDBOX_UNAVAILABLE`。跨构建副本 `PLUGIN_EXECUTION_FAILED` | 清单拒绝不回退解释器。跨构建预检子进程 0，旧树改写 0。匹配构建只探测一次，失败不得投影或冻结 |
| 在子命名空间隐藏基础 `_sqlite3` | 只读检查 `sqlite_missing`，尝试跨构建补齐 `sqlite_abi_mismatch` | 两次检查各启动 1 次布局探针，补齐写入 0，就绪写入 0。原解释器及系统扩展未被改动 |
| 外置扩展被遮蔽、摘要不符、第二次普查才出现引用 | 异常文件仍校验，摘要不符拒绝。迟到引用报 `channel_environment_in_use` | 迟到引用普查 2 次、目标写入 0、就绪写入 0。合成成功对照普查 2 次、目标落盘 1 次，复用不再写 |
| 空库回滚、有待办或历史不匹配 | 非零待办 `migration_requires_maintenance`。历史异常按迁移器失败处理 | 空库分支执行 `--check` 1 次，DDL、后续预热和服务启动均为 0，两个环境不变 |
| 代理切换或激活确认不明、独立证据中断 | 按实际 owner、启动标识、路由和日志核实。已提交时 `slot_independent=unverified` 保留完成结果 | 追加激活 0、自动回滚 0。证据不足不得清理，不重发任何外部动作 |
| 新缓存标签或无对应源文件 | 退役检查排除该目录，整轮证据不足可返回 `slot_cleanup=deferred` | 不删除相关暂存和缓存，不重启、不重发 |

## 隔离复跑

### 场地与材料

1. 使用可销毁的 Linux x86-64 测试系统或私有挂载、PID、网络命名空间。只提供核对过的干净 Git 源码和测试依赖，运行期断外网，仅保留私有回环。禁止挂入生产主目录、配置、服务套接字或真实业务数据。项目内临时目录独占，独立 HOME。需要可嵌套 Bubblewrap、prlimit、完整标准库、venv 和离线 pip。缺项先补测试场地，不修改生产信任配置。
2. 准备两轮独立镜像。两轮 `/usr/bin/python3.10` 都是 3.10.20 基础扩展构建，`/usr/bin/python3.12` 是 3.12.3，`/opt/proposal/bin/python3.14` 是 3.14.11。第一轮在镜像内把 3.10.19 基础扩展构建只读挂载到 `/usr/local`，第二轮在同一位置提供 3.10.20 内建构建。测试驱动用该轮 `/usr/local` 下的 3.10。禁止在真实系统路径上替换。本次 3.10.19 按[发布者签名](https://www.python.org/downloads/metadata/pgp/)验真，3.14.11 对照发布页 SHA-256，均在私有命名空间从源码构建。
3. 在取材端分别解析两个锁，逐个按精确版本、目标标签、Python 版本约束和发行文件摘要核对。每个归一化项目恰好一个匹配 wheel，拒绝源码包、撤回项、额外文件和缺包。只读挂载两端 3.10 并集到 `/opt/wheels`。从独立核对的发行清单提取所选文件名到预期 SHA-256 的映射，作为 `/opt/approved-wheels.json` 单独只读挂载。键排序、紧凑 JSON、ASCII 转义、文件末尾单个 LF。解析后校验文件全集，构建器逐件比对字节再交给 pip。不得用待安装文件现算的哈希生成审批表。测试专用清单、策略和标签均位于临时树，不能用来授权生产。
4. 每轮使用全新 MySQL 8 实例，仅本机私有回环 `127.0.0.1:33330`。确认数据目录在本轮临时目录，预先提供空的 `agent_control_plane_test`。测试环境显式设置 `RUN_MYSQL_INTEGRATION=1`、`V3_ISOLATED_MYSQL=1`，按现有测试方式注入专用连接参数。迁移夹具另建临时 UUID 库，空库仅用于拒绝测试。不得指向共享实例。
5. 源码根执行下列命令。`python` 指向本轮测试驱动 venv。显式矩阵需上述完整场地，不能把缺材料或少跑一轮计作通过。下列第二条命令的常规回归由 `test_*.py` 收集，使用项目现有测试依赖。

```bash
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHON_DOTENV_DISABLED=1
export PYTHONPATH="$PWD/agent:$PWD" PIP_CONFIG_FILE=/dev/null
python -B -m pytest -q -p no:cacheprovider --tb=short --show-capture=no tests/python_upgrade_rehearsal.py
python -B -m pytest -q -p no:cacheprovider --tb=short \
  tests/test_slot_python_upgrade.py tests/test_slot_runtime_builds.py \
  tests/test_slot_runtime_identity.py tests/test_slot_runtime_lifecycle.py \
  tests/test_plugin_venv_home.py tests/test_slot_sqlite_runtime.py \
  tests/test_slot_receipt_runtime.py tests/test_slot_independent.py \
  tests/test_gateway_bundle.py tests/test_release_references.py tests/test_slot_retirement.py
```

另按[专用数据库与 Nginx 演练](README.md#可重复验收)运行交接、资源、发布范围和恢复回归。独立回单 HTTP 回归另备隔离 Chromium。3.12 对照另建私有 venv，以该解释器对应的独立 wheel 集合离线安装两锁与测试工具。分别用 Agent 单锁、Console 单锁与 `--check-pair` 运行默认版本校验。三次都只应报告 Python 版本不符。另运行插件安装器的空测试包拒绝检查和 `tests/test_service_v2_developer_simulator.py::test_manifest_python_probe_rejects_wrong_interpreter_version`。不得通过改默认期望版本、复用 3.10 的 site-packages 或跳过断言取得成功。

<details>
<summary>展开四组配套回归的完整命令</summary>

分别在 3.10.19 和发行版 3.10.20 的隔离场地运行，每组使用独立测试进程，沿用上面的数据库与网络限制。为回单组提供测试专用 Chromium，为最后一组设置指向隔离 Nginx 可执行文件的 `V3_NGINX`。检查实际收集数和跳过原因，缺少前置条件导致的跳过不能计作通过。

```bash
python -B -m pytest -q -p no:cacheprovider --tb=short --show-capture=no \
  tests/test_slot_receipt_runtime.py tests/test_gateway_bundle.py tests/test_v3_slots.py \
  tests/test_slot_sqlite_runtime.py tests/test_release_references.py tests/test_release_boundaries.py \
  tests/test_slot_retirement.py tests/test_slot_static_archive.py tests/test_v3_agent_runtime.py \
  tests/test_v3_console_runtime.py tests/test_v3_channels.py tests/test_v3_channels_wechat.py \
  tests/test_release_hold_recovery.py tests/test_release_freeze_guard.py \
  tests/test_release_identity_permissions.py tests/test_release_policy_contract.py \
  tests/test_release_scope.py tests/test_release_archive.py tests/test_v3_transfer.py \
  tests/test_v3_agent_mysql.py tests/test_slot_independent.py tests/test_slot_runtime_builds.py \
  tests/test_slot_runtime_identity.py tests/test_slot_runtime_lifecycle.py tests/test_plugin_venv_home.py \
  tests/test_slot_history.py tests/test_slot_reader_upgrade.py tests/test_slot_package_verification.py \
  tests/test_v4_transport.py tests/test_v11_release_observation.py tests/test_v4_channels.py \
  tests/test_v4_wechat_gateway.py tests/test_v4_memory.py tests/test_v4_release_history.py \
  tests/test_schedule_release_preflight.py \
  tests/test_agent_lifecycle.py::test_only_standby_builds_with_candidate_preflight \
  tests/test_automation_plugin_contribution_runtime_v2.py::test_candidate_validates_enabled_interpreters_before_projecting_routes \
  tests/test_slot_python_upgrade.py tests/test_migration_runner.py tests/test_compact_plugin_venvs.py \
  tests/test_receipt_share_rules.py tests/test_receipt_share_composition.py

python -B -m pytest -q -p no:cacheprovider --tb=short --show-capture=no \
  tests/test_automation_plugin_repository.py tests/test_plugin_maintenance.py \
  tests/test_automation_plugin_generation.py tests/test_automation_plugin_generation_recovery.py \
  tests/test_automation_plugin_upgrade.py tests/test_automation_plugin_execution_generation.py \
  tests/test_automation_plugin_package_v2.py tests/test_service_v2_developer_cli.py \
  tests/test_service_v2_developer_cli_core.py tests/test_service_v2_developer_simulator.py \
  tests/test_service_v2_activation_contract.py tests/test_plugin_service_v2_foundation.py

python -B -m pytest -q -p no:cacheprovider --tb=short --show-capture=no \
  tests/test_receipt_share_public_mysql.py tests/test_receipt_share_refresh_mysql.py

python -B -m pytest -q -p no:cacheprovider --tb=short --show-capture=no tests/test_v3_rehearsal.py
```

</details>

### 2026-12-30 的验收结果

| 项目 | 结果 |
|---|---|
| [专用矩阵](../../../tests/python_upgrade_rehearsal.py)和[消费者探针](../../../tests/python_upgrade_consumer.py) | 两轮各 7 项通过。每轮 1 项完整重建、4 项真实前缀和版本验证、2 项文件故障注入 |
| 双槽、发布、渠道、迁移、清理及共享回归 | 3.10.19 和发行版 3.10.20 各 1,002 项和 67 个子用例通过，各有 8 条警告。包含真实 MySQL 唯一执行权与 100 次交接测试 |
| 插件包、安装、代次、开发工具和模拟器 | 3.10.19 和发行版 3.10.20 各 245 项和 15 个子用例通过。1 项因主机正好为 3.10 按已有条件不适用，已在真实 3.12 下单独运行通过 |
| 公开回单服务与刷新 | 3.10.19 和发行版 3.10.20 各 32 项通过，覆盖独立 MySQL、HTTP、模拟 NAS 和真实 Chromium |
| Nginx | 3.10.19 和发行版 3.10.20 各 3 项通过，每轮覆盖 10 次普通、10 次紧急、2 次回滚及在途请求阻断 |

3.10.19 的 8 条警告均为弃用提示，来自飞书 SDK 使用的 `pkg_resources` 及飞书 SDK、Uvicorn 使用的 `websockets` 旧接口。升级前需复验所选 SDK 和服务端的实际导入及启动。

复跑插件回归时，将 `tests/test_automation_plugin_repository.py` 与 `tests/test_automation_plugin_generation.py` 按仓库模块先初始化的顺序放在同一测试进程。本次单独收集代次子集时遇到既有循环导入，联合收集后通过，未修改导入实现或 CI 流程。

## 双锁与引导升级复验

2026-12-31 以 [a562b856](https://github.com/syzgldk150-pixel/boyi-logistics/commit/a562b856279c6b582baf3d4498827ea3a789ff35) 为基线，加入本次对 pip 子进程的禁写和隔离修复，以及相应演练断言。原记录保留在上文。两份锁、原站七个受保护文件和三件引导文件与原演练一致。隔离 MySQL 的迁移清单已从 148 份增加至 150 份。

**只读检查。** 在没有外层禁写变量的临时环境中，修复前直接运行 `python -IB` 加 `--check-pair` 虽然成功，仍新增 1 个缓存目录和 13 个字节码文件。对照组单独执行 `pip check` 可复现相同的 14 个条目。原发布脚本设置了禁写变量，未复现写入。[校验器](../../scripts/verify_locked_environment.py)现在向 pip 子进程显式传递 `-B`。修复后单锁和双锁均无文件、目录变化。两个构建均在双锁校验后立即比较环境快照，回滚后再核对新旧环境和原链接。历史调用继续使用原脚本和原参数。

**解释器隔离。** 在 `PYTHONPATH` 中放入一个带未满足依赖的测试包。修复前父进程以 `-IB` 启动，pip 仍会看到该包并误报失败。修复后[进程级回归](../../../tests/test_slot_package_verification.py)要求隔离校验通过，普通校验仍须报告该依赖错误，两者均不得改变目录。隔离调用维护脚本的 `verify_dependency_locks` 函数复验了真实双锁。外部测试包不再干扰判断，向临时 Console 锁追加一个未安装的包仍会阻断。

**版本与制品。** 两轮分别从 3.10.19 基础扩展构建和 3.10.20 内建 SQLite 构建，迁至同一发行版 3.10.20 基础扩展构建。按各解释器实际兼容标签和发行文件清单复核，三套 3.10 和 3.12.3 均匹配 78 个锁定 wheel。3.12.3 离线安装全部锁定包后，两个单锁命令及双锁命令均仅因 Python 版本不符被拒。3.14.11 仍缺上文列出的三个匹配 wheel，未安装残缺的依赖集合。24 份插件清单仍要求 3.10。历史 64 包双锁及当前 78 包双锁均按原始文件通过复验。

**复验结果。** 专用矩阵的两轮按上文 O、N 构建组合执行。四组配套回归分别以 3.10.19 和发行版 3.10.20 为驱动。下表按每轮通过数列示，同一场景复跑只计一次。

| 范围 | 每轮通过 | 说明 |
|---|---|---|
| 真实双锁矩阵 | 7 项 | 原站与候选分别运行双锁命令，复核两端引导、SQLite 来源、插件副本、接收器包及回滚绑定 |
| 双槽、渠道、迁移与清理 | 1,223 项和 67 个子测试 | 含[历史一致性](../../../tests/test_slot_history.py)、[双锁核验](../../../tests/test_slot_package_verification.py)、[引导升级](../../../tests/test_slot_reader_upgrade.py)和隔离 MySQL 交接。每轮 8 条警告 |
| 插件、代次及模拟器 | 245 项和 15 个子测试 | 两个 3.10 环境按原条件各跳过同一项错误版本测试，该项在真实 3.12.3 上另跑 1 次通过 |
| 独立回单站及刷新 | 32 项 | 隔离 MySQL、HTTP、Chromium 和模拟 NAS |
| Nginx | 7 项 | 连续发布、在途请求、受审引导交接、应答丢失、分端回滚和退役 |

3.10.19 的 Agent 单端回滚与退役用例在准备阶段触发一次 `available_memory_dropping`，保留原阈值，单独复跑通过。发行版 3.10.20 的 7 项一次通过。

引导升级使用测试专用的两套组件。默认策略仍为协议 1，`APPROVED_BOOT_PAIR` 为空。未核准生产制品，未启动真实接收器，未修改生产 Python 或部署。

**上线前仍须另行验收。** 先提供实际 O、N 的独立核准清单、完整可恢复前缀、主机引导与历史控制器双向证据、每个插件实例的兼容与回退证据，以及独立站、飞书和微信各自的窗口与回退演练记录。新小版本还需完整二进制供应链及所有消费者显式支持。任一门禁不通过即维持原组合。真实签名健康、流量、数据、消息连续性、外部交付及生产资源余量均未验收。隔离结果不计入[连续三次生产普通发布](README.md#可重复验收)。
