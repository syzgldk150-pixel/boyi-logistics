---
module: deployment
type: operations
status: active
updated: 2026-12-31
---

# 单机双槽发布与首次接管

[Windows 发布入口](../publish_to_ecs.md)仍使用 PowerShell 7，所有选项由同一脚本解析。普通、紧急、回滚都禁止自动转维护。首次安装会占用当前 Agent 的 9000 端口，必须另行确认维护日期、时区、时段和负责人。

## V4 兼容边界

普通和紧急发布默认经[马来西亚构建机](../v4/README.md) 增量传输。北京 A 运行两个本地槽，启动和交接前检查 NTP 与 Chrony 误差。仅在启用 [独立渠道](../../../docs/v4_channels.md) 并核实常驻收件、进程与消费锁后，飞书 SDK 才可在 Agent 切换期间保持连接。旧版飞书 SDK 仍阻止自动交接。微信独立接收与原轮询模式互斥，语音通话、待确认或未交付事件仍阻断。两槽使用一致的渠道模式。

首次准备额外生成 `_infrastructure/optional-gateways`，只供离线审查。每个接收器按[独立目录手册](GATEWAYS.md)提前验证各自的代码和依赖环境。仅在已确认的维护窗口内，完成旧消费者安全退出及相应状态目录准备后，才可以接管。对应的 `.conf` 须同时用于两个 Agent 的 systemd drop-in，禁止只改一个槽。未采用的接收器与 drop-in 不安装。不得把这两个接收器随每次 Agent 发布一起重启。两个接收器上线后，按[接收故障归档](../../../docs/v4_channels.md#接收故障归档)一次性核验并安装本地审计。已结束的接收异常归档后不阻断发布，未结回执与持续故障仍阻断。回退前要保留收件箱并核对未结事件、实际持锁者和执行事实。

在停止原服务前运行[在途任务检查](../../../docs/v4_history.md)。任务终结后立即退出发布计数，无需核对历史结果。仍有运行中调用、未释放租约或正在写入时保留旧服务。另见[启动内存测量](../../../docs/v4_memory.md)。

## 操作选择

| 目的 | 传给 publish_to_ecs.ps1 的选项 | 行为 |
|---|---|---|
| 检查连接 | `-CheckConnection` | 核实主机身份、账号和工作目录 |
| 检查能否交接 | `-CheckOnly -Target auto` | 不上传、不改本地发布记录。未安装时报告设施缺失、内存与未核实的业务状态。若有与 HEAD 匹配的暂存树，Agent 和 shared 范围还会检查在途任务。安装后 auto 按线上指纹和本地 HEAD 选择实际范围。`slot_check=unchanged` 仅表示没有待切换内容。显式 console 核实该服务就绪和当前共用环境，正式发布仍会检查共享变更 |
| 只生成首次安装材料 | `-PrepareSlots` | 备好完整候选代码，输出本次暂存目录内的 `_infrastructure`，不执行服务切换 |
| 日常发布 | `-Target auto` | 默认与 `-Strategy bluegreen` 采用相同安全条件。未安装、正在交接、证据缺失或忙碌均阻止发布 |
| 紧急修复 | `-Target auto -EmergencyUserAuthorizedScheduledWindowOverride` | 仅在用户明确要求紧急发布时用。计划写入保护范围从前 60 后 45 分钟缩到前后各 1 分钟。受保护写、执行锁、渠道、资源和健康条件不变 |
| 回到上一版 | `-Rollback` | 核对[交接历史](#回滚与终态恢复)，用同一份上一组合选择服务及目标版本，重新预热和交接，使用新 epoch。不会逆转数据、插件安装或外部操作 |
| 核对中断 | `-ResolveHandover` | 在同一发布锁内依据 journal、系统 PID、Unix 对端及真实锁归属收敛。不能确认就保留现场，不重复激活 |
| 明确维护 | `-Strategy maintenance -MaintenanceWindowConfirmed -Target shared` | 仅用于已约定窗口、处于原单服务布局的主机。双槽已接管时必须先按下文离线退出，禁止旧发布器操作运行中的槽位 |

## 回滚与终态恢复

跨数据库版本先核对[迁移 149、150 与双槽回滚验收](MIGRATION_ROLLBACK.md)。候选预热前分别用目标和在用组合的 Agent 迁移器及解释器执行只读检查，双方均须零待执行。只读检查当前组合通过，不能证明上一组合仍能回滚。双槽不自动执行或逆转 DDL。

[控制器](coordinator.py)在发布锁内一并核对 `handover.json`、`current.json` 和 `previous.json`。正常发布、回滚、恢复和清理共用这项核验。只读检查与版本预览也会拒绝矛盾的历史。每个变更服务须翻转 A/B 槽，使用原组合最大 epoch 加一。未变更服务的记录须完全相同。交接范围和 epoch 必须与实际组合吻合。

| 登记状态 | 允许继续的证据 |
|---|---|
| 首次接管、无交接记录 | 两端都是 A 槽、同一 SHA、epoch 为 1，且没有上一组合。可正常预检和发布，不能回滚 |
| `complete` | 当前组合等于日志的 `new`，上一组合等于 `old`。旧版完整成功记录仍可核验 |
| `aborted` | 当前组合等于 `old`，上一组合等于本次开始前保存的 `previous_before`。初装后尚无成功切换时该字段为 `null`，且不得有上一组合。旧版中止记录缺少该字段时也仅允许这一初装情形 |
| 交接未结束 | 阻止新发布与回滚。按[安全边界与处置](#安全边界与处置)核实实际执行权、进程启动身份和路由，再用 `-ResolveHandover` 收敛，禁止重放激活 |

回滚按同一份历史选择内存门槛、切换范围和目标 SHA。独立服务预检后、首次写入 `preparing` 前再次核对。恢复已结束的交接只读核实原结果，输出的 `slot_registry` 来自与该结果匹配的当前记录。遇到 `registry_changed`、`unsafe_journal` 或历史证据缺失时，保留原记录和两套版本，核对上次成功交接、路由、执行权和备份。未经单独核实和授权，不补造或改写历史、不重发、不自动降级。回滚与恢复使用当前 Agent 随附的控制器，回到旧 Agent 后需按该版本重新核实能力。

## 首次安装

1. 对齐 Git 与上游，完成质量检查和隔离演练。核实 ECS 用户为 boyce，agent.service 和 console.service 的工作目录分别为 /home/boyce/agent 和 /home/boyce/console。确认没有遗留 hold、本机 Agent、另一次发布或不可恢复的数据库迁移，核实可恢复数据库快照、当前提交、依赖和受管文件备份。无需复制任何凭据。Console 原运行目录必须已有当前模板标记、对应模板和稳定的会话签名配置。确保 Console 与 Agent 通过原有配置加载器连接各自的库。
2. 在现有服务运行时执行 `-PrepareSlots`。安装包仅暂存。若待执行 SQL、共享依赖或独立的 receipt-share 受管文件有变化，先按原有明确维护流程处理再备包。检查 /home/boyce/releases/下的目标 SHA，核对生成文件与本次发布版本。只接受 9001、9002、8767 空闲的主机，8766 始终留给 receipt-share。确认应用能沿用 /home/boyce/.boyi-venvs 下的锁定环境和 /home/boyce/.boyi-automation-plugins 中已安装的插件。
3. 由管理员复核生成的四个 service、两个站点文件、boyi-slot-route、boyi-slots.sudoers 和 control。路由助手由系统 Python 3 独立运行，要求 /usr/sbin/nginx、/usr/bin/systemctl 和 /run/nginx.pid；确认 /etc/nginx/conf.d/*.conf 已被 http 上下文加载。先用 `visudo -cf` 校验规则，确认实际命令路径、现有授权及主站模板没有未经处理的本机差异。备份两个服务的实际 unit、drop-in、原 enabled 状态、主站实际文件与链接、受影响的 Nginx 配置及 sudoers。保留还原清单，不覆盖同名的非本项目文件。
4. **以下操作仅限确认的维护窗口。** 由管理员和 boyce 共同按原维护手册暂停新工作、核对业务已结束，并在整个操作持有 /home/boyce/.boyi-deploy/release.lock 的独占 flock。停止旧 Console 和 Agent，确认旧进程、MySQL 运行锁和消息消费者均已退出。窗口外以及业务状态无法确认时禁止执行。首次接管不能靠旧版提供 V3 的交接证据。
5. 以 boyce 将已审查的 control 目录原子放到 /home/boyce/.boyi-deploy/v3，要求目标原先不存在、目录 0700、JSON 0600。管理员将四个 unit 放在 /etc/systemd/system，所有者 root、0644。将助手安装到 /usr/local/sbin/boyi-slot-route，root 所有且 0755；校验后将规则安装为 /etc/sudoers.d/boyi-slots，root 所有且 0440。将 00-boyi-slots.conf 安装到 /etc/nginx/conf.d，将 boyi.homes.conf 原位安装到事先核验并备份的受管主站文件（当前是 /etc/nginx/conf.d/boyi.homes.conf），禁止再启用同名站点，均由 root 管理。保留原主站证书、域名隔离及独立 r 站点。
6. 管理员执行 `systemctl daemon-reload`，enable 四个 unit，启动 agent.service 与 console.service。启动器只恢复已提交的槽位，未分配的 unit 直接退出。验证 9001 的 /health、8765 的 /login、两侧进程与 A 槽注册一致。执行 `nginx -t` 成功后再 reload。用 boyce 执行 `sudo -n /usr/local/sbin/boyi-slot-route --check`，检查 9000 的 /_boyi_slot_pair 返回 AA，/_boyi_console_slot 经上游返回 8765，对主站登录页、www 原页入口、语音设备、微信、飞书接收及定时状态做无写入验证。运行 `-CheckOnly` 记录阻断项。业务忙与飞书交付证据不足会阻止下次自动交接，须和启动失败区分。
7. 初装失败时先确认是否已经启动真实业务。若工作已启动，核对数据库执行事实、消息回执和持锁连接，保持单写，不自动重放或回退。仅在业务排空、能证明安全且仍处于维护窗口时停止并禁用四个槽位，确认均退出后保留 v3 目录为离线备份，将四个 unit、站点、路由助手与授权按备份清单还原。先使 Nginx 释放 9000，再启动原服务，复核原 SHA、签名健康、业务及渠道。已安装双槽后如需维护迁移，也先按此顺序离线退出，再执行显式维护发布和重新接管，勿把过时单服务代码直接连到新库。

## 同锁多构建与重建

更换 Python 补丁、发行构建或前缀前，按[迁移方案](PYTHON_MIGRATION.md)先验证引导、两端控制器和已安装插件代次。跨小版本尚未开放。独立站与两个接收器另行验收，详见[隔离演练和放行条件](PYTHON_ACCEPTANCE.md)。

[运行策略](runtime_policy.json)属于共享发布指纹。两份锁不变而构建、核准清单或重建代次改变时，也要提交新的策略和 Git SHA，走 `shared`。显式单端发布不能覆盖这一判断。单端只更新代码时沿用现役组合的确切环境。生产和 CI 仍限 Linux CPython 3.10，保留旧基础解释器及动态库，禁止原地替换。

### 兼容顺序

1. 默认策略 `{"protocol":1}` 只复用已验收的 v1。首次准备只接受与原站相同的双锁和原环境。联合 SHA-256 沿用 `agent=<Agent 锁摘要>\nconsole=<Console 锁摘要>\n`，其中 `\n` 表示单个 LF。目录 `runtime-deps-<联合摘要>` 与 `.boyi-requirements.sha256` 保持不变。策略文件出现前的历史树按 v1 读取。新暂存包缺策略直接拒绝。
2. 已安装的旧系统先在 v1 下发布兼容控制器。在另行确认的维护窗口复核并备份受管启动器及其目录权限，持有原发布锁，以同一受审版本的 `launch.py`、`runtime_identity.py`、`sqlite_runtime.py` 更新私有 `.boyi-deploy/v3/` 引导文件。保留登记表、交接日志、分配文件和其他运行态，禁止用初装套件覆盖既有控制目录。日常发布不代装。核实原站管理解释器、当前与上次完整组合都能读新格式。若上一版仍旧，先通过正常的 v1 代码发布完成过渡，禁止伪造历史或改写旧发布树。
3. 只有已验证下一步所需的控制器和引导文件后，才可采用带核准清单摘要的协议 2。首次接管尚无上次组合时只能从已核实的初始登记开始。已完成交接却缺上次组合、登记漂移或交接未完都要停止。遇到 `runtime_upgrade_required` 先补齐兼容过渡。旧发布树一经绑定就不再更换环境，同 SHA 跨构建报 `release_tree_conflict`，保留原 `release.json` 和启动路径，换新提交重新走共享发布。

### v2 引导组件升级

默认仍逐字节核对三件套，受管目录、文件类型、链接和权限检查不变。[控制器](host.py)的 `APPROVED_BOOT_PAIR` 默认为空。日常发布不能改装私有引导。若已进入 v2，后续更换引导组件按以下顺序操作。

1. 从两份经审查的不可变源码分别取 `launch.py`、`runtime_identity.py`、`sqlite_runtime.py`。用 `boot_digest` 对每套计算一个身份。对每个文件的原始字节求 SHA-256，将文件名和小写十六进制摘要组成按键排序的紧凑 JSON 对象，末尾加一个 LF，再对整体求 SHA-256。不得从安装现场自动采信摘要，不得拼装散件。
2. 先在隔离环境验明两套引导均能启动保留组合，两个方向的控制器都能复验环境、回滚并恢复中断。仅核准这两个完整身份，将其作为二元组随 `host.py` 受审提交，保持原三件套不变。正常共享发布直至当前和上一完整组合都具备逐字节一致的核准控制器。禁止改写旧树或交接历史。
3. 更换三件套须用新 SHA 走 `shared`。混用期间，已安装引导、执行中的控制器配套文件和各参与版本必须各自完整匹配其中一套。暂存、当前、上一版本都须使用 v2 和相同的核准 `host.py`。不能仅凭协议号或另一对兼容记录放行。构建前检查上一版，落盘前、交接、回滚和中断恢复再核对相关两端。引导未核准报 `runtime_upgrade_required`，单端换套件报 `runtime_requires_shared`。
4. 私有引导只在另行授权的维护窗口、持原发布锁且无未完交接时整套更新。先备份并核实可恢复性，复验两端和原站。异常时保留证据，按原交易恢复，禁止重发激活。直到安装目录、当前、上一完整组合都使用同一套且无旧套件回退需求，才通过共享发布撤销这对核准。下一次过渡需重新审查。

隔离验收见 [引导升级回归](../../../tests/test_slot_reader_upgrade.py) 和 [Nginx 交接演练](../../../tests/test_v3_rehearsal.py)。覆盖不完整过渡、激活应答丢失后引导漂移、修复后只继续未发出的动作及反向交接。演练使用合成套件，不批准任何线上摘要。

### 核准制品与就绪记录

清单由独立审查确认来源、构建、ABI、锁和离线验证记录。本仓库默认不含生产构建清单或新摘要。策略和清单均使用排序键、无额外空格、ASCII 转义、末尾一个 LF 的 UTF-8 JSON。按清单完整字节计算 SHA-256。策略为 `{"manifest_sha256":"<64 位小写十六进制>","protocol":2}`，占位符不能用于发布。在私有目录 `~/.boyi-deploy/runtime-artifacts/<清单摘要>/` 放置 `manifest.json` 与核准 wheel，父目录 `runtime-artifacts` 也须私有。不得按现场发现的文件反向批准。

| 清单字段 | 核验内容 |
|---|---|
| `protocol`、`generation` | 协议为整数 2。代次为正整数，同构建需要另建环境时提升代次并重新审定清单 |
| `locks` | `agent/requirements.lock` 和 `console/requirements.lock` 的完整文件摘要 |
| `python`、`build` | 受信基础解释器的规范绝对路径，以及 `implementation`、`version`、`executable_sha256`、`platform`、`machine`、`soabi`、`suffix`，取值与 [Build](sqlite_runtime.py) 一致 |
| `sqlite` | `source` 为 `builtin`、`base` 或 `external`，另含实测 `version`、核准规则编号 `rule` 和扩展文件摘要 `module_sha256`。无规则或无文件时相应字段为 `null`。清单不扩大固定制品的适用范围 |
| `wheels` | 两锁并集内每个包各一个匹配版本的 wheel 文件名及 SHA-256。禁止索引、其他下载源、源码包和自动依赖解析 |

[构建器](runtime_build.py)在同一发布锁下核验管理环境、控制器和制品。用全新最终路径 `~/.boyi-venvs/runtime-deps-v2-<清单摘要>-<32 位随机十六进制>` 创建环境，安装时再次验哈希，禁止移动 venv。两锁、`pip check`、实际 Python 构建、SQLite 和隔离验收通过后，独占发布 `.boyi-runtime.json`。记录包含联合锁摘要、清单、目录名、设备号和 inode。发布树原子落盘时在 `release.json` 中绑定具体路径、协议、清单摘要和就绪记录摘要。

未就绪残留保留待核查，重试使用全新路径。同清单若有多个就绪实例且无明确绑定，拒绝猜选。已绑定记录丢失、目录调换、解释器或能力失效时不重封、不补写、不退回同锁的其他目录。先保留现场和全部引用，单独维护恢复有效组合。核实过的环境可在制品目录离线时复用。

回滚和激活应答丢失后的恢复仅按登记核实。分别按真实 Agent 和 Console SHA 读两锁，核对共享代码、共享指纹、相同绑定、就绪记录、运行能力和依赖。回滚沿用旧环境，以新 epoch 交接。恢复只核实原交易，经原有启动身份、执行权与路由门禁完成交接。均不构建、不补齐，不撤销业务、插件安装或外部动作。

### 双锁与环境验收

[锁校验器](../../scripts/verify_locked_environment.py)分别解析 Agent 和 Console 的精确锁。同一锁内归一化后重名、跨锁同包异版都必须停止。依赖差异、离线 wheel 核准、独立接收器和核心环境使用同一合并规则。文件摘要始终按各自原始字节计算。回单站的严格增补检查仍逐锁保留原包名和版本，不能用并集掩盖移除、换版或改名。

双槽按实际组合读取两端的锁，可来自不同 SHA。[环境核验](host.py)将去重后的精确版本通过 Linux `/dev/stdin` 交给该次核验指定的脚本，沿用历史单锁命令，不改旧树、不写临时锁。脚本须正常退出并返回预期成功行。缺包、错版、导入失败、超时或异常应答均阻断，不再逐锁重试。新版校验器也拒绝同一锁定包有多份安装记录。

一次环境核验只扫描一次安装版本，按需检查延迟导入并执行一次 `pip check`。只读复验用 `python -IB` 启动校验器，校验器以同一解释器执行 `python -IB -m pip check`，防止外部包目录影响结果或写入字节码。普通调用保留原包搜索范围，只给 pip 增加 `-B`。调用历史脚本仍须保留禁写字节码和隔离用户包的环境设置。

管理环境、当前组合、上一组合、候选、原站隔离及交接恢复分别取证。即使路径相同，也不跨阶段或组合复用检查结果。原站链接、SQLite 运行能力和写前引用检查照常独立执行。

## 候选依赖差异

`slot_dependency_diff` 的方向固定为 `from=current to=candidate`。Agent 和 Console 可能来自不同提交，始终取当前 Agent 的 Agent 锁和当前 Console 的 Console 锁。

- `preview` 出现在已接管双槽的 `-CheckOnly -Target auto`。按同一份已核实的登记快照，从本地 Git 读取两端提交和候选 HEAD 的受管锁。即使 `slot_check=unchanged` 也会显示差异报告。预览与正式构包都忽略本地 Git 替换引用。原始提交、树或所需文件对象缺失时中止。预览不打包、不上传、不构建环境，不能证明候选、回滚或接收器已通过运行检查。
- `locked` 出现在实际进入依赖准备的双槽发布中。持有发布锁，复核登记表、控制器及已绑定的环境后，再读取当前两棵发布树和候选暂存树的锁，逐一核对摘要。缺少证据、锁不安全、解析失败或同一组合内同包异版时停止，不以零差异代替失败。首次准备没有当前组合，显式范围只读检查不选候选，回滚和中断恢复只核验登记的组合，这些入口都不生成候选报告。

每次报告含 `agent`、`console`、`combined` 三行。`lock=same|changed` 比较文件字节。包名按现有锁解析器归一化，`added`、`removed`、`version_changed` 分别统计新增、移除和同名包固定版本变化。合并行按共用环境去重，包仅在两端间转移时不会计为环境增删。注释或拼写变化可能只改变锁字节。报告不含包名、版本、路径或摘要。

例如原站为 A，当前为 A＋X，候选为 A＋Y。若 X 和 Y 各为一个独有包，合并行显示 `added=1 removed=1 version_changed=0`。发布前应核对移除或换版是否符合预期。差异计数不参与选端，也不决定能否发布。[原站隔离](#独立回单站)仍逐锁对照原目录，回滚仍按上一个完整组合核验。

## 独立回单站

回单站继续使用原目录和原虚拟环境。首次准备要求两份依赖锁和回单站受管文件与原目录逐字节一致。已接管的双槽发布仍逐字节比较回单站文件。变锁时由原 Agent 执行[隔离检查](receipt_runtime.py)，分别核验变动的锁只新增精确固定版本的包，复核原环境的两份锁、联合摘要及 Agent 和 Console 原链接。候选必须使用独立环境。成功时输出 `slot_receipt_runtime=isolated`。仅切换双槽服务，回单站和常驻接收器不随之重启。交接后复核回单站进程、原链接和本机 8766 端口。

[独立服务复核](independent.py)在登记交接前及路由确认、排空后，比较原站受管文件、两个原链接、环境、进程和启动身份。按原维护判据请求本机 8766 的固定无效链接 `/r/AAAAAAAAAAAAAAAAAAAAAA`，必须返回普通 404。检查不调用维护重启函数。渠道须核对运行进程、下次启动包、实际环境和状态目录、事件协议、心跳及消费锁，详见[接收器手册](GATEWAYS.md)。

前置证据缺失时不开始交接。日志只存 `independent_before` 摘要和 `independent_ok` 结果。已确认切换后出现 `slot_independent=unverified`，保留 `slot_transaction=complete` 及实际登记表，推迟清理并单独核实独立服务。严禁重发、自动回退或重启。旧日志缺证据时不据此清理。

### SQLite 验收范围

| 入口 | 只读检查对象 | 可否补齐扩展 |
|---|---|---|
| 首次准备、与原站同锁发布 | 封存前检查候选。生成离线材料或迁移检查前按已落盘的两份锁再核验 | 否 |
| 变锁发布 | 隔离后检查候选。发布前按实际选中的 Agent、Console 各自的 SHA 复核组合 | 仅本次新建且满足下述全部条件的环境 |
| 回滚 | 按上一个完整组合分别核对两端源码、共用环境和两份锁，再执行原有锁验证、迁移与交接门禁 | 否 |
| `check` | `role=current` 仅证明当前组合。候选、回滚和接收器列入 `unchecked`。设施缺失或 auto 无变更提前返回时，`slot_sqlite=not_checked`，连当前组合也未检查。旧管理器未返回检查证据时显示 `slot_sqlite=unverified` | 否 |
| [独立接收器](GATEWAYS.md) | 准备或携带受审来源摘要的离线验证检查各自绑定的环境、两锁精确版本及 SDK。无摘要时仅静态核验 | 否 |

[只读探针](sqlite_runtime.py)先核验解释器、`pyvenv.cfg` 和受信基础目录。当前支持 Linux CPython 3.10，基础目录限受信管理解释器前缀、`/usr` 和 `/usr/local`。用目标自己的 `-I -B -S` 解释器报告安装方案，不运行用户站点、`.pth` 或 `sitecustomize`。内存中关联两锁摘要、实现、完整版本、基础解释器文件摘要、平台架构、`SOABI`、`EXT_SUFFIX`、虚拟环境的 `platlib`、实际模块来源、规则编号和 SQLite 库版本。核准来源后再导入，核对实际位置，在私有内存 URI 中验证立即写事务、提交、回滚和读取。每次启动限 15 秒，不打开业务收件箱。

优先使用内建模块或受信标准库的 `lib-dynload`。指定外置文件即使被前者遮蔽也要验摘要。唯一规则 `receipt-v1-8ffd8c5e` 沿用[原提交](https://github.com/syzgldk150-pixel/boyi-logistics/commit/8ffd8c5e39eda704456057ab68fe419b2c972b0a)两份一致制品的固定 SHA-256。历史材料没有独立核定的基础构建摘要，故仅限双链接和标记核实的原环境及与其基础解释器同文件、构建和 ABI 完全匹配的候选，原件也须验摘要。不能据现场探测新增信任、跨 ABI 复制或联网下载。新构建须单独审定来源、构建、ABI 和离线验收记录。最后一个依赖此制品的原站、槽位、回滚组合和接收器均退役后才能复核移除规则。

### 变锁发布的受控补齐

仅探针明确报告扩展不存在（退出码 42 与结构化结果一致），且原环境实际加载核定外置文件时才考虑补齐。导入损坏、动态库缺失、已有异常目标、摘要或 ABI 异常均停止。

- 仅本次在发布锁内独占创建的目录有写入资格。写前及独占链接落盘前均复核锁、目录身份、已结束的交接、当前与上次完整组合，并执行[引用检查](release_references.py)。原 Agent、Console 与回单站、已准备或停用的两渠道接收器、新旧进程及维护链接都受保护。无法核实即停止，管理进程也参加检查。
- 文件在候选目录外暂存并刷新，独占链接后由候选复测实际加载位置、构建、库版本和事务。两锁与相应隔离检查全部通过才独占生成 v2 就绪记录。历史 v1 标记仅用于只读核验。复用现役或预备环境时只读核验标记和运行能力。未验收残留、标记异常或复用环境损坏时须隔离重建，维护回滚保留依赖目录。
- 首装后若缺 `previous.json` 或终态 `handover.json`，禁止自动补齐或制造历史。需要扩展时，在独立维护窗口按最终绝对路径、相同 Python 构建和两份精确锁离线准备全新环境，使用已核定的同 ABI 制品，完成双锁、固定摘要和内存库探针验收后再按只读复用流程发布。已有同名残留先保留并单独查明引用，禁止原地覆盖或直接补写标记。

候选槽在注册路由和冻结现役服务前，用正式沙箱实际启动启用插件的受信解释器副本。失败即停止，探针不触发插件业务或 Broker。详见[插件环境](../../../docs/plugin-platform-v2.md#插件解释器与双槽切换)。

原发布器仍以 `INDEPENDENT_SERVICE_REQUIRES_MAINTENANCE` 阻断。先看 `detail`，按 `RECEIPT_SOURCE_CHANGED`、`LOCK_NOT_ADDITIVE`、`ORIGINAL_LINK_INVALID` 区分原站问题。遇到 `SQLITE_ABI_MISMATCH`、`SQLITE_DIGEST_MISMATCH`、`SQLITE_CANDIDATE_IN_USE` 或 `SQLITE_REPROBE_FAILED` 时保留原环境及残留，分别核实构建、制品、引用或复测证据。禁止原地补写标记或覆盖文件。

## 启动内存

按北京 A 实际要启动的服务选用 `MemAvailable` 门槛。普通、紧急发布和回滚均执行相同规则。回滚先比较当前和上一套已验收组合。首次离线准备和未知范围使用保守门槛，未识别的正式发布范围直接拒绝。

| 范围 | 启动前最低 MiB |
|---|---:|
| console | 600 |
| agent | 750 |
| shared | 850 |
| 首次准备或未指定 | 1024 |

所有范围的运行保护线为 350 MiB，磁盘至少 5 GiB。初检和首个候选启动前各核对时钟，再连续采样 3 次，间隔 250 毫秒。任一样本不达标、相对本轮峰值下降至少 64 MiB、连续两个间隔换入与换出合计速率均达到 8 MiB/s、出现新 OOM 或采样证据不全，均不启动候选。只看新增换页，不把已占用的 Swap 当作持续换页。运行期间每 200 毫秒监测内存、换页和 OOM，后续起槽和激活前复核，异常中止。激活已发生时先核实真实执行权和路由，禁止重复激活。详见[内存测量](../../../docs/v4_memory.md)。

禁止为满足内存门槛重启或停服。不得清缓存、清 Swap 或杀业务进程。保留原服务，等待资源自然回升或另行安排维护，任何重启或停服须提前取得用户明确确认。正式交接使用暂存包里的控制器。只读检查和回滚运行当前 Agent 随附的控制器，升级前或回滚至旧 Agent 后可能仍要求 1,024 MiB。仅更新 Console 不会升级 Agent 控制器。检查门槛以线上输出为准，不得跳过预检。

## 安全边界与处置

- 所有操作使用原发布锁。Git 内容从受管清单构建，远端校验压缩包及源码摘要。当前两槽的指纹是 auto 的依据，发布在加锁后复核读取时的注册表摘要。Agent 和 Console 同时有变更时整批切换。已验证代码按 SHA 独立保存，运行期只共享 Agent 的 runtime、agent/state、agent/tms_runtime/state、feishu/state，Console 的 runtime、config 及跨槽原页授权。候选阶段禁止启动真实调度、消息轮询、崩溃结清和 OCR。共享数据库不能有待迁移项或历史校验差异。
- 纯说明文档不触发自动切换。预检和正式发布按[相同范围规则](../publish_to_ecs.md#发布范围)计算。禁止用单端目标绕开共享依赖和迁移。
- 控制端只接收同 UID、限定目录、与服务/槽/SHA/epoch/进程启动标识及修订号匹配的请求。先拦截新请求，再复查 Direct、插件租约、外部写、财务/调度、司机发送、通话、语音待办、确认与消息交付。原进程内飞书 SDK 长连接没有可核验的排空回执，启用时禁止 Agent 自动交接。微信长轮询没有在 1.5 秒内交回完整批次或存在未确认发送时也中止；待确认记录留在共享 wechat_bot/delivery.sqlite3，核对来源与实际结果后人工处置，禁止盲目重发。Console 独立发布不会释放 Agent 的执行权。
- 初检和冻结前若唯一阻断是司机任务及其对应调度计数，旧服务照常运行，每隔 350 毫秒最多再检查四次。每次核对 PID、启动身份、版本和执行权，只有全部计数清零才继续。若轮询在最后一次检查和冻结请求之间进入，新 Agent 在关闭入口和变更修订号之前，每隔 100 毫秒最多复核 3 次。仅 `driver_job` 与等量 `scheduler_jobs` 可等待，其他计数、请求或投递未清零则拒绝。冻结、交锁或激活操作不自动重试。
- `scheduled_write_window_active` 表示命中计划保护窗口，`protected_write_running` 表示受保护写尚未完成。`count` 为对应检查的命中数量。无法核实旧版返回值或子进程异常时仍中止，不得将 `host_operation_failed` 当作无在途业务。
- 遇到 `slot_failure`，查看本地计时记录中的服务、动作、拒绝码和脱敏计数。明确拒绝与未确认应答都不能当成功。旧版本只提供错误码时计数记为 `unknown`，`other` 记录未列出的类别数，不输出其原名。冻结失败会在 `handover.json` 保留原阶段与失败信息，恢复后复核旧服务、持锁者与路由。
- 旧 Agent 交出命名锁后，候选获取锁、承接计划、核对签名健康才允许激活。Nginx 等待旧 worker 停止接入，确认路由后再放行 Console。只允许未进入业务的环回请求向已核实的新 Agent 转交一次，等待上限 5 秒，每侧最多 128 个等候者。等待超限会明确失败。旧 worker、在途请求或 OCR 未排空时保留旧进程，按阶段核验后再回收。
- 已激活且丢失响应时先核对两端实际 owner、会话、微信租约和业务启动标识。不能确认时停止后续操作，保存 handover.json、current.json、previous.json、槽位文件、调度交接记录和当次 _rollback。禁止手删锁文件、重试激活或启动另一进程抢占。未激活时须确认候选已退出后才让旧 Agent 重新取得执行权。若出现 unknown 状态、PID 或启动身份漂移，人工核验后按维护预案恢复。
- 业务验收前保留两侧 SHA、引用的环境、旧静态资源、共享运行态和备份。不得把旧版清理脚本直接用于 releases 或 v3。管理脚本不会自动安装或覆盖系统配置。

## 发布后清理

- 普通或紧急双槽发布在路由和业务执行权验收、旧槽排空、交接记录为 complete 后，由[发布入口](cli.py)在原发布锁内调用[清理程序](retirement.py)。只读、首次准备、失败、内存告警、回滚和丢失应答后恢复均不触发清理。清理异常只报告 `slot_cleanup=deferred`，禁止重发或回退已成功的业务版本。成功输出 `slot_cleanup=complete` 及释放版本、暂存树、归档、过期和保留计数。
- 交叉核对 current.json、previous.json、handover.json 及本次 _rollback/slot-manifest.json。始终保留当前和最近一次一键回滚的两个完整组合。单端发布可能涉及三个以上的不同 SHA。核对[服务和进程引用](release_references.py)，新旧布局均须核实已安装 unit 和实际进程的环境，保护两个接收器的已配置目录、实际运行目录及共享环境。尚未[独立保存原始双锁](GATEWAYS.md#双锁归档与历史包复验)的历史包若仍有来源 release，清理时须保留该目录。两套独立网关未核实或存在未结渠道状态时推迟清理。
- 每次至多各处理 4 个更早的受管代码目录、成功暂存目录和过期静态归档。按完整清单、摘要、文件类型、权限和共享链接核对。首次核验时记录目录的设备号、inode 和成员身份。移出前再做引用普查，持有目录文件描述符执行隔离移动。移动前及隔离后均核对原目录身份、成员、元数据、摘要、挂载和交接历史。单独保留 agent/logs 至 v3/retired-logs 后再核对剩余成员。暂存树须有本机制写入的 _rollback/published.json、对应完整清单和回滚摘要，且成功已满 24 小时。未识别文件、无成功记录的暂存树、维护及初装材料、虚拟环境、业务数据、插件和凭据均不自动清理。隔离后复核失败会保留私有目录。遇到 v3 下的 `.retiring-*` 或静态归档下的 `.expired-*` 时，先单独核实，禁止自动放回或批量删除。
- 仅对实际提供过页面的版本归档。当前及可回滚 Console 均支持归档后，才可将旧页面资源按 SHA 核对并复制到 `/home/boyce/static-archive/<sha>/static`，再移走代码。保留完整 7 天，重新启用同一版本后从再次退役重新计算。满期后在下次成功发布时，移出前后复核目录身份、清单、服务标记和两套登记，确认原代码目录仍不存在，证据一致才按批清理。过渡期可能保留额外旧目录。
- 回归覆盖 `tests/test_gateway_bundle.py`、`tests/test_release_references.py`、`tests/test_slot_retirement.py`、`tests/test_slot_static_archive.py`。隔离预演可在已验证的交接上下文调用 `retire(manager, dry_run=True)`，不会写入成功记录、创建归档或删除文件。

## 可重复验收

先运行 `tests/test_slot_migration_bridge.py`、`tests/test_slot_history.py`、`tests/test_slot_retirement.py`、`tests/test_slot_static_archive.py`、`tests/test_slot_runtime_identity.py`、`tests/test_slot_runtime_builds.py`、`tests/test_slot_runtime_lifecycle.py`、`tests/test_slot_independent.py`、`tests/test_gateway_bundle.py` 和 `tests/test_release_references.py`。使用合成 wheel 和隔离目录演练首次准备、首次变锁、同锁复用、单端更新、回滚与清理检查，不使用生产资料。

运行 `tests/test_v3_slots.py`、`tests/test_v3_agent_runtime.py`、渠道、Console 及现有发布回归。仅在专用本机 MySQL 8 实例 127.0.0.1:33330 使用项目隔离测试设置并显式开启 RUN_MYSQL_INTEGRATION=1、V3_ISOLATED_MYSQL=1，执行 `tests/test_v3_agent_mysql.py`、`tests/test_v3_transfer.py` 和[隔离迁移往返测试](MIGRATION_ROLLBACK.md#隔离回归与验收标准)。给 V3_NGINX 指定本机 Nginx 可执行文件，再执行 `pytest -qs tests/test_v3_rehearsal.py`。该演练使用临时高端口、模拟业务进程和真实 Nginx，覆盖 10 次普通、10 次紧急和 2 次回滚。

生产验收须连续完成 3 次真实普通业务版本发布，每次记录 SHA、范围、链路、包大小、上传、交接、总耗时、内存最低点、用户请求错误、重复写入、消息连续性与回收结果。只读、跳过、失败、紧急、回滚及演练均不得计入。按模式分别统计，目标为正常链路上传不超过 10 秒、交接 P95 不超过 5 秒、日常总耗时约两分钟。未达标先核对阻断阶段及真实业务负载，不放宽业务门禁。

## 交接观测

使用发布器的[分模式计时](../publish_to_ecs.md#压缩传输与计时)核对健康检查与交接。每条阶段耗时取自同一台宿主机单调时钟，单位为毫秒。辅助计时只保存在本次执行内存中，不修改交接日志格式，不参与所有权或激活决策。

- `slot_check` 检查当前槽、路由及资源。`slot_prepare` 准备代码与环境。`slot_warm_agent`、`slot_warm_console` 分别统计启动至待命。`slot_preflight` 覆盖候选复核和冻结前检查。
- `handover` 从开始冻结至旧 Console 解冻，包含 `slot_freeze`、`slot_promote`（交出执行权、候选接手和签名健康）、`slot_activate` 和 `slot_route`。后者含路由验证、注册表提交及解冻。
- `slot_verify` 记录上线后的实际访问验证。`slot_retire` 记录旧连接、等待者和旧进程回收。激活确认丢失时，已核对同一批候选启动身份的原进程从首次冻结起点计至恢复解冻，包含等待确认的时间。仅报告已完成的阶段。独立恢复进程不推测起点，只读或独立恢复不作为新交接样本。
- `minimum_available_mib` 和 `slot_memory` 详见[内存测量](../../../docs/v4_memory.md#双槽运行采样)。额外核对 [微信交接证据](../../../docs/v4_channels.md#微信失败标记的只读核查)。控制端原有门禁和回滚范围保持不变。
