# V3.2 隔离验收环境

入口为 `bash tests/v32_acceptance/isolated_environment.sh setup|run|stop`。所有环境和 MySQL 数据仅在项目 `.task_tmp/v32/environment`；测试 MySQL 为独立进程、端口 `127.0.0.1:33326`、无密码的本地测试 root 身份，不读取系统 MySQL 配置，也不启动系统数据库服务。`run` 清空继承环境并禁用 dotenv；数据库名称必须以 `_test` 结尾。迁移显式使用 `/dev/null`。测试身份及签名私钥仅由各 fixture 在内存生成。

本次实测平台是 Ubuntu 24.04 / WSL，系统普通文件 `/usr/bin/python3.10`（官方 CPython 3.10.20）、MySQL 8.0.46、真实 bwrap/prlimit、锁定 Playwright Chromium。Python 3.12 不能代替正式验收。两套生产锁联合安装，pytest/ruff 版本与 CI 相同。

Node DOM 回归使用锁定 Playwright wheel 自带的 Linux Node（本次实际 `v24.13.0`）；两个隔离 runner 只把该任务虚拟环境的 `playwright/driver` 加入 PATH，不依赖系统 Node 或 Windows PATH，不删除缺失 Node 时被跳过的原断言。`setup` 会实际执行该 Node 的版本检查。

全新 Ubuntu 24.04 先安装编译/运行依赖（不得启动已有 MySQL）：`build-essential libssl-dev zlib1g-dev libbz2-dev libreadline-dev libsqlite3-dev libffi-dev liblzma-dev libncurses-dev uuid-dev tk-dev bubblewrap util-linux libaio1t64 libnuma1`。从 Python 官方发布目录下载 `Python-3.10.20.tar.xz`，在项目临时目录解压，执行 `./configure --prefix=/usr --with-ensurepip=install`、`make -j8`，检查 ssl/bz2/lzma/sqlite3/ctypes 后由管理员执行 `make altinstall`。保留系统默认 Python；沙箱解释器必须为非符号链接的 `/usr/bin/python3.10`。Chromium 所需系统库可按锁定 Playwright 的 `install-deps chromium` 清单安装。

AF_UNIX 路径长度要求短临时目录。以当前项目绝对路径为准创建一次绑定：

```sh
mkdir -p "$PWD/.task_tmp/tmp"
sudo mkdir -p /tmp/boyi-v32-tmp
sudo mount --bind "$PWD/.task_tmp/tmp" /tmp/boyi-v32-tmp
bash tests/v32_acceptance/isolated_environment.sh setup
bash tests/v32_acceptance/isolated_environment.sh run python --version
bash tests/v32_acceptance/isolated_environment.sh run python agent/scripts/verify_locked_environment.py agent/requirements.lock
```

`setup` 下载明确的 Ubuntu MySQL core 包并解包，绝不安装 mysql-server 服务；下载失败显式失败，不换版本。生产锁不改写。Chromium 下载到该临时环境目录；复用已安装的相同浏览器时，仅在命令前显式设置 `V32_CHROMIUM_EXECUTABLE=/absolute/path/to/chrome`。

隔离库与执行入口以 [验收驱动](../../agent/scripts/accept_low_maintenance_v32.py) 中的浏览器、业务及维护用例为准。CI 使用 `agent_control_plane_test`，浏览器使用 `v32_e2e_test`，简单设置与专属设置分别使用 `v32_m01_test` 和 `v32_c04_test`。自提决策演练使用 `v32_m03_test`，插件 CLI 演练使用 `v32_cli_test`。日常扫描和统计使用 `v32_a01_test`，问题件使用 `v32_a01_problem_test`。每个夹具仅重建自己明确指定的合成测试库，不并行重建同一数据库。

四业务并发组合 `python -m tests.v32_acceptance.daily_concurrency` 使用 `v32_a02_test`，通过 `DirectFixture` 验证扫描、统计、自提和分批并发时的资源约束。第五个插件故意失败，核对其余调用与副作用未受牵连。

原财务字段演练（M02）已随旧财务采集包退役。旧客服采集和调度复测的库名也不代表当前驱动会执行这些场景。参见[验收矩阵与当前缺口](../../docs/README.md#验收矩阵与当前缺口)。完整入口见 `python agent/scripts/accept_low_maintenance_v32.py --help`。缺少测试、场景或轮次时保留未验证状态，不沿用旧结果。

浏览器库的持久准备入口是 `python -m tests.v32_acceptance.prepare_database`，默认只迁移，显式加 `--reset-owned-fixture` 才重建。完整验收驱动在页面段开始时自动使用该显式重置，再依次执行 `tests.v32_acceptance.management_fixture`、`tests.v32_acceptance.browser_performance --scope-only`、`tests.v32_acceptance.navigation_probe`、`tests.v32_acceptance.legacy_page_smoke`、`tests.v32_acceptance.browser_performance`、`tests.v32_acceptance.run_acceptance`（均使用 `python -m`；采集数据夹具与来源详情页检查随迁移 102 删除，2026-12-04）；独占锁会拒绝仍有参与者的重置。简单设置实际生效入口为 `python -m tests.v32_acceptance.settings_effective`，要求明确 `--database v32_m01_test`；通过真实页面保存参数和账号，执行下一次插件，再从页面恢复原历史设置并再次执行。

E2E 显式 reset 必须在所有参与者退出并转存旧证据后执行：它在独占文件锁内重建 `v32_e2e_test`，同时清理该环境内精确的 `plugin-installed`、`synthetic-plugins`、`console-runtime`，避免新数据库与旧不可变插件目录冲突。清理直接复用插件存储的只读树删除实现：数据库变更前先验证全部目标及内部文件，拒绝软/硬链接，再只为这些已验证目录恢复删除所需权限；宿主运行时的不可变保护保持原样。普通准备不清理运行目录；E2E ManagementFixture 持共享锁，使用中或路径被符号链接重定向时 reset 明确拒绝。解释器、MySQL daemon/data、其他测试库和报告目录均不删除。安全重置命令为 `bash tests/v32_acceptance/isolated_environment.sh run --database v32_e2e_test python -m tests.v32_acceptance.prepare_database --reset-owned-fixture`，完成后再顺序 seed 与 all 验收；禁止在旧版本未持锁的验收进程尚未退出时使用该命令。

已有固定页面的真实登录与导航冒烟为 `python -m tests.v32_acceptance.legacy_page_smoke`（`v32_e2e_test`）；该检查不运行本地打印程序、OCR业务或外部系统写操作。已有专属插件设置页的账号、配置保存及并发版本验证为 `python -m tests.v32_acceptance.custom_settings`，只使用自己的 `v32_c04_test`。[CLI 演练](plugin_cli_batch.py)按 `PLUGINS` 选择扫描、到货统计、自提和分批四个包。使用 `v32_cli_test` 并禁用自动加载本地配置。`--report` 只接受已有目录下尚不存在的文件路径。原日志与 ZIP 按本轮单独保存。

`custom_settings` 使用现有 `clockin_daxiang_v2` 的真实业务 payload、设置 HTML/JS/CSS 与账号 schema，只在隔离副本中把版本改为 `98.4.0`、移除可选 `contributes.harness`，经原 packager、检查及正常安装。原包版本由[测试夹具](custom_settings.py)读取并记录在 `candidate_scope.original_version`。早期 1.2.0 的权限拒绝只作历史记录，本演练未验证 AI 入口。报告包含 TEST_ONLY ZIP、逐成员不变比较和精确 Manifest patch；真实默认停用实例只进行设置/账号保存、并发版本冲突、历史恢复与重开，不启用定时或调用打卡。

该入口还会从已登录 Console 实际 `window.open` 设置 HTML 资源，验证响应 CSP `sandbox allow-scripts`、顶层 `window.origin=null`，以及访问 `opener.document`、`document.cookie` 均被浏览器以 `SecurityError` 拒绝；不把 iframe 属性单独视为顶层资源隔离证明。

全部参与者结束后执行 `bash tests/v32_acceptance/isolated_environment.sh stop`，确认没有本任务子进程，再卸载 `/tmp/boyi-v32-tmp` 绑定并移除本任务临时目录。保留验收报告和交付工件后清理临时运行数据。此文档及入口不在临时目录，清理后仍可重建。

## Console 首屏、目录故障与页签验收

在新建且专用的上述合成库完成迁移和管理夹具准备后，依次运行以下检查。运行器会写入同名结果文件，复测前请将上轮产物转存到独立目录。

```sh
bash tests/v32_acceptance/isolated_environment.sh run --database v32_e2e_test python -m tests.v32_acceptance.browser_performance --scope-only
bash tests/v32_acceptance/isolated_environment.sh run --database v32_e2e_test python -m tests.v32_acceptance.browser_performance
bash tests/v32_acceptance/isolated_environment.sh run --database v32_e2e_test python -m tests.v32_acceptance.navigation_probe
```

- 自动化页的首个 GET 只返回框架。直接打开时，浏览器与静态资源并行请求同一个地址，带上 `X-Boyi-Automation-List: 1`。这个请求使用当前管理员身份，重新读取签名目录和权限。后台的 `assemble_ms` 统计任务组装，`render_ms` 统计模板渲染。插件包解析结果仅在当前读取范围内复用。真实执行前的状态、版本和权限校验保持生效。
- 整页打开时，头部内联同一份本地 `static/automation_loading.js`，在样式表请求之前发出带会话的首次读取。页签导航继续使用外部脚本。目录摘要由 Agent 逐请求鉴权，仅相同角色、渠道、服务和模块的公共数据可在查库前的 90 毫秒内成批查询。首次查库前封闭本批，后续请求不加入旧读。完整目录、账号资源、用户页面、执行与写入不共享结果。
- `catalog_delivery` 通过后台确认对话框卸载，拦住延后返回的旧目录，并在数据库不可用时核对警告、重试按钮和可操作实例数。两次恢复均从页面重新读取，再验证独立插件仍可执行。`settings_effective` 分别等待设置保存和历史恢复的旧代次退出，再验证下一次已确认的实际执行。
- 性能检查登录四个独立管理员，每批最多四人并发，共三十次冷开，每次要求五十个合成实例。命中门槛需同时满足加载骨架和真实列表容器的 P95 各不超过 1000 ms、列表和操作控件可用 P95 不超过 1500 ms。原脚本的 shell 观察真实列表容器，现由 list_container 单独保留原门槛。另用页签探针测量二十次切换，P95 不超过 200 ms。以最近秩法取分位数，单次失败或样本不足都不能算通过。
- 浏览器按帧记录骨架、列表容器和监听器绑定时刻。每个实例的卸载按钮必须可启用、有实际点击监听器并脱离 `inert`。探针只观察绑定，绝不触发卸载。`list_response_end_ms` 是实时列表请求完成时刻，`dom_and_bind_ms` 包含解析、插入页面和初始化控件的耗时。换用事件委托时同步更新探针，并保留真实交互验收。
- 业务账号与问题件处理页首个 GET 只返回框架。第二次 GET 带 `X-Boyi-Account-Page: 1`，保留原路径、查询参数和登录验证。账号不可用、已过期或内容异常时不呈现业务控件。401 提示重新登录，403 显示权限不足。临时故障使用现有退避逻辑，切走页面时取消读取。运行 `console/tests/test_deferred_directory.py` 校验成功、失败和横屏交互。
- 检查静态资源时使用全新浏览器上下文冷开同一典型页面，再在该上下文打开第二页测缓存。拦截请求会禁用 Chromium HTTP 缓存，缓存检查需在断网环境中单独运行。使用资源计时的 `transferSize` 统计每次实际传输量，保留 `encodedBodySize` 供核对。常见页面无需预载完整中文字体，含生僻字的地址和打印内容仍可触发完整字体回退。

前端探针、模拟目录和测试数据库只证明隔离环境内的行为。应分别报告页面框架、后续数据接口和实际操作的结果，并记录是否同时运行了其他浏览器或编译任务。
