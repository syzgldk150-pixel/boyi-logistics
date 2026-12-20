---
module: 项目维护
type: 维护边界
status: active
updated: 2026-12-20
---

# V3.2 第一轮维护边界

第一轮验收仍按 `BOYI-PHASE1-FINAL-CLOSEOUT-R1` 及后续资源等待修订执行。[验收矩阵](low_maintenance_v32_acceptance.json)保留原要求与生效要求。部分必需测试引用已失效，详见[验收矩阵与当前缺口](README.md#验收矩阵与当前缺口)。每次验收须使用被验提交本次产生的证据。

本文说明模块归属、权限、接口校验、数据正确性和性能要求。当前调用方式见[业务接口与独立插件调用](architecture_direct_invocation.md)，源码、协议及升级方式见 [V2 维护入口](../agent/service_v2_plugins/README.md)。

## 核验范围

源码以 Git 提交为准。线上服务和插件版本分别核对 ECS 发布标识及已安装实例清单。

扫描、自提、分批均先预览再确认。到货统计保留对扫描快照的依赖。后台、飞书与 AI 助手按各自权限调用插件。实例 ID 以持久化项目和当前已提交代次为准，不按显示名称猜测。

## 维护归属

| 范围 | 常改内容与位置 | 日常更新单位 | 需要核心更新的变化 |
|---|---|---|---|
| 扫描 | `agent/service_v2_plugins/sync_scan_codes_v2/payload/` | 对应已安装插件及相关测试；账号引用和计划从设置保存 | Host 写入/核验协议、共享资源身份、授权或运行器 |
| 到货统计 | `agent/service_v2_plugins/sync_arrival_stats_v2/payload/` | 对应统计插件；继续核对扫描发布快照依赖 | 快照共享契约、金额/计数公共口径、整表写保护 |
| 分批问题件 | 唯一业务源码 `agent/service_v2_plugins/split_pending_problem_upload_v2/payload/action.py`；v2 包由 `agent/service_v2_plugins/split_pending_problem_upload_v2/` 和共享打包器引用 | 当前实际安装的分批插件；局部候选筛选和判断连同测试，不另写 v2 算法副本 | 预览确认契约、共享问题件身份、Host 能力 |
| 自提问题件 | 唯一业务源码 `agent/service_v2_plugins/self_pickup_problem_upload_v2/payload/action.py`；v2 包由 `agent/service_v2_plugins/self_pickup_problem_upload_v2/` 和共享打包器引用 | 当前实际安装的自提插件；局部业务判断连同测试，不另写 v2 算法副本 | 共享审批、结果核验或账号会话协议 |
| 财务采集 | 旧融辉统计查询抓取插件已随迁移 067 删除；总账重建后由连接器按标准流水契约提交，见 `agent/docs/finance_module.md` | 字段解析与采集编排属于连接器，契约校验与总账保持核心 | 契约版本、金额规则、入账条件、数据库迁移 |
| 客服问题件 | 采集插件已随迁移 102（2026-12-04）删除；问题件只认原平台，实时读取见 `agent/docs/customer_service/module_overview.md` | 自动回复规则在 `customer_problem_auto_reply_v2` 包内 | `shared/ronghui_customer_problem_fields.py` 公共字段协议、学习记录表、数据库 |
| 账号 | 既有 Agent 账号库、SessionBroker 与默认账号设置桥 | 维护已有账号引用；多个插件复用 | 凭据存储、会话互斥和 Host 授权协议 |
| 页面 | `console/services/automation_catalog_projection.py` 与对应模板/脚本 | 常规参数修改不改页面；专属设置随插件包 | 通用设置桥、模块目录、主导航 |

实际局部测试/打包入口见 [`agent/docs/plugin_maintenance.md`](../agent/docs/plugin_maintenance.md)。工具根据明确插件 ID 选已有测试与打包器；相对基线发现共享代码、运行器或其他包变更时拒绝宣称插件兼容更新。打包前须核验对应插件的测试报告、源码及包成员，V2 包由超级管理员通过后台安装。

## 产品入口与契约

所有插件都在 `/automations` 管理。2026-12-04 迁移 102 删除了最后一个采集器（客服问题件）及财务/客服“数据源”页和采集表（删除前逐行导出到迁移备份目录）；主程序不再接受采集器包。

Manifest 可选 `management`，字段精确为 `purpose/module/dataset/version`，只接受 `action/automation/空/空`；`collector` 包在上传检查及安装前被拒绝（迁移 102 起）。

没有 Harness/AI contribution 的合法插件可安装。只有账号角色时使用宿主默认账号页，无账号无需填额外参数；平铺的字符串、数字、布尔值与枚举使用简单设置。需要复杂必填业务配置或资源选择时由插件提供专属设置页面。专属页面保持 sandbox、CSP、会话绑定及 Host 桥权限，不能获得原始凭据。保存配置保留当前计划和明确关闭的入口。历史恢复只接受同清单且曾成功应用的已保存代际，经现有配置 CAS 与验证重新提交；不能恢复任意历史 JSON。

已有实例的资源引用完整时，简单设置可修改账号和常用标量参数并保留这些引用；保存仍重新验证当前资源与账号。安装时缺少必填资源，或者存在必须填写的复杂结构，仍要求对应专属设置。预览指纹、候选集合等宿主管理字段不能通过简单设置编辑。

定时计划以“什么时候运行”的选项为准；只有选择“每天指定时间”才显示并保存时间列表。“不设置定时”和“服务启动后补跑一次”隐藏时间框及添加按钮。声明支持“每隔几分钟”的插件另设间隔和运行时段。只改“每天指定时间”的时间点由主系统定时器直接保存：一个事务改写当前代次的定时行并只同步该插件的定时任务，不切换插件代次。开关定时或切换方式仍走配置代次，最多等待 Agent 90 秒完成配置、运行代际和调度同步，同一请求内复用数据库连接；连接中断或超时不代表保存失败，页面保留本次请求标识。保持设置不变再次保存会核对同一请求；刷新或修改设置前先读取最新配置，不重复创建不确定的保存请求。

迁移 040 记录的是旧采集器的发布来源。迁移 067、102 退役旧财务采集与客服采集后，原生产者切换、来源别名和分区发布规则仅用于追溯。当前业务须核实来源，缺少依据或存在歧义时明确失败。

## 查询和执行约束

- **财务**按[标准流水契约](finance_connector_contract.md)和[账套授权](finance_books.md)接收批次。连接器实例须唯一对应一个未归档账套。已接受流水用于银行对账，不能直接记账。来源、证据或核对结果异常时，不能把历史成功批次当作本次结果。
- **客服问题件**由 Agent 实时读取原平台，同一进程内可共享 55 秒缓存。建议、案例和自动回复等业务记录按业务账号、原平台编号和方向关联。没有本地采集明细可供回退。详见[客服系统](../agent/docs/customer_service/module_overview.md)。

目录按模块先查询项目身份，再验证各实例；同一请求复用只读事务，权限范围和模块均纳入 Console 缓存键。并发刷新合并，配置/卸载使旧响应不可重新填充缓存。账号候选和外部资源探测在设置需要时读取，首屏不全量探测。

目录内的项目配置、定时行、代次和包版本按本模块实例批量读取，复用原单项读取的 SQL 与校验；缓存只在本次目录读取事务中有效。执行、加锁、配置修改和代次切换继续读取当前权威数据，不能使用页面读缓存。对应真实 MySQL 回归见 `tests/test_automation_plugin_catalog_batch.py`。

插件由 Invocation 直接执行，旧 Runner 已于 2026-11 删除。写目标有界协调只发生在本次存活调用中，不生成持久等待队列；取消不能在线程尚在执行时假报零副作用。通知或展示失败不重新执行业务写。

## 复现与发布准备

先按[隔离验收环境](../tests/v32_acceptance/environment.md)准备专用测试库、浏览器和短临时路径。在仓库根目录确认宿主源码均已提交，用[冻结工具](../tests/v32_acceptance/host_freeze.py)为本次演练创建新清单。下面两段命令在同一个 Bash 会话执行。

```bash
mkdir -p .task_tmp
run_dir=$(mktemp -d .task_tmp/v32-check.XXXXXXXX)
bash tests/v32_acceptance/isolated_environment.sh run \
  python -m tests.v32_acceptance.host_freeze freeze "$run_dir/host.json"
```

核对清单中的宿主提交和文件摘要，确认符合本轮要求后，再运行[完整验收驱动](../agent/scripts/accept_low_maintenance_v32.py)。

```bash
bash tests/v32_acceptance/isolated_environment.sh run \
  python agent/scripts/accept_low_maintenance_v32.py --phase all \
  --host-freeze "$run_dir/host.json" --output-dir "$run_dir/results"
```

`--phase ci` 仅供局部诊断。必需测试缺失、未运行、受阻或失败时不得判为通过。按[验收矩阵与当前缺口](README.md#验收矩阵与当前缺口)核对场景、轮次和证据，不得删去失效引用来降低要求。

相容的业务规则变化通过 V2 ZIP 升级。宿主接口、公共字段或数据库变化按 [ECS 发布手册](../agent/deploy/publish_to_ecs.md)处理，涉及多个包时按[协同升级顺序](../agent/service_v2_plugins/README.md#显式计划协议的协同升级)核对。每日应签顺延规则由包内维护。

插件回退沿用现有升级入口上传本实例的原 V2 ZIP，只允许本实例曾实际提交、已排空的历史版本。宿主核对历史快照与目标包的版本、包摘要、清单摘要、信任来源和运行模型，重新验证当前配置、账号、资源、计划与调用契约，再经原 CAS 和代际切换；未提交的准备版本、其他实例的历史、坏摘要或不相容配置均明确拒绝。审计记录标注 rollback，不以改旧代码再发布更高版本冒充回退。配置通过同版本历史恢复，计划保持独立。核心回滚使用发布备份与兼容应用版本，新增业务数据保留，不删除新表或回滚后手工覆盖账本。存在未知写、迁移不兼容或共享协议变化时停止插件级回滚，按核心发布流程处理。

回退时保留迁移 052 的运单回执和迁移 053 的问题件写入事实。不得通过清空记录解除 `UNKNOWN`，也不得用旧备份覆盖发布后新增的业务数据。若旧核心不具备相同的防重保证，保持相关写入口暂停，直至核实所有未决目标。
