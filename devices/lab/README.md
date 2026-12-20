# 博益 AI 客服便携试用包

Windows 11 x64，个人试用，单条电话线路。使用方法见[包内说明](GUIDE.txt)。此版为原[语音工作站](../pc/README.md)的独立副本，不覆盖旧包，两个程序不能同时控制 ESP32。Agent 和 Console 仍在原业务环境运行，见[协议与发布前提](../../agent/docs/ai_service/module_overview.md#maxkb-独立试用包)。

## 隔离与停止

- 主窗口按需启动随包的 QEMU。使用系统已具备的 WHPX 硬件加速，不启用 Windows 可选功能、不设置服务或自启。发布包只含启动器、使用说明、语音目录与虚拟机目录，缓存和本机授权首次使用时在包内生成。
- Linux 客体使用独立的 110 GiB 动态磁盘，实际占用取决于资料量。容器引擎和 MaxKB 数据均在客体内。运行时用用户态网络限制外连，只把客体 8080 转发到宿主回环 18080。启动器通过匿名管道控制虚拟机，不开放管理端口。工作站发送授权前核对本机监听与已连接进程归属。
- [MaxKB 官方单机建议](https://docs.fit2cloud.com/maxkb/installation/online_installtion/)为 4 核、8 GB 内存以上、100 GB 磁盘。试用策略安排 4 个逻辑处理器和 8 GiB 客体内存，主机启动时至少保留另外 4 GiB 余量。盘上至少剩余 12 GiB 才允许启动。运行中低于 2 GiB 可用内存或 3 GiB 可用磁盘触发关机保护。这些阈值是试用策略，不能代替联合负载验收。
- 系统、知识库、检索授权或发布版本未就绪时，本包不接听电话。试问使用当前审核版本，MaxKB 只返回候选引用。更新后需重新导入公开问句并手动启用。暂停后不自动重试或回退到模拟客服。通话中按既有人工接管机制处理，不发送正式外呼和短信。
- 正常关闭先等待人工交还与试问停止，再请求客体关机，等待数据库落盘、QEMU 退出。关机超时保留提示和磁盘，禁止强行删目录。正常退出后可删除整个试用目录。本机卸载不会删除后台授权、归档及系统自身记录。

## 独立构建

仅构建者需要 Windows PowerShell 7、Windows 自带的 .NET Framework 编译器、可使用的 WSL Ubuntu 和已验证的原语音包。原包构建见 [PC 说明](../pc/README.md)。运行时不调用 WSL。目标须为新建的 NTFS 短路径，初始可用空间至少 35 GiB。不要选择原包、仓库或现有目录。

~~~powershell
pwsh -NoProfile -File .\devices\lab\build.ps1 -Destination C:\Boyi-AI-Lab -OriginalVoice C:\Boyi-Voice
~~~

在独立 PowerShell 进程运行。脚本限定新目录访问权限，按摘要核验 [QEMU](https://qemu.weilnetz.de/w64/)、[Alpine Cloud](https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/cloud/)、归档工具与制盘工具。只解包 Windows 程序，不运行安装器。原语音文件逐一核对 SHA-256，不复制旧缓存和配对信息。

[MaxKB v3.0.0](https://github.com/1Panel-dev/MaxKB/releases/tag/v3.0.0) 使用 Docker Hub 官方 amd64 镜像，清单与各层按摘要验证。中断后可用原包 Python 重新运行 image.py 并指定相同的 build\image 目录，已验证的层会复用，未完成的下载按服务器响应继续。制盘时 Alpine 从其签名软件仓库安装 Docker 与 ACPI 服务，具体补丁版本可能变化。制盘与诊断均仅启用 1 GiB 客体，禁止启动 MaxKB 应用。客体服务在正式启动时显式启动已创建的容器，Docker 只在客体内运行。

完成诊断后只分发全新目录中的 vm（排除 seed.iso）、voice（排除 cache、state）、主程序、使用说明。build 是构建介质，包含临时磁盘，不交付。原语音包及 QEMU 授权声明随对应运行文件保存。仅内部使用，另行分发时应复核各组件许可及源码提供要求。

## 验收

1. 运行 `python -m pytest -q devices/lab/test_labcontrol.py devices/pc/test_workstation_lab.py`。后端和前端按各模块说明运行。检查故障暂停、打断、迟到响应、发布更新、人工接管和挂断竞态。
2. 在全新未配对目录用包内 Python 运行 `verify_guest.py <包根目录>`，需要 build 临时目录。只用快照层引导、检查 Docker 与指定镜像，验证 ACPI 关机与端口释放。仅对一次性快照允许超时结束进程。该项不能证明 MaxKB 已提供检索。
3. 用包内 Python 运行 `verify_voice.py`，仅在内存中合成并回送 8 kHz 与 16 kHz 中文样例，无电话、麦克风或外部连接。记录冷启动、首段时间和识别结果。
4. 在完整副本运行主程序自检参数 `--verify`，再验证暂停提示、退出和整目录移除。核对原包与系统服务、WSL、启动项、环境变量及监听。运行中的知识库数据不可直接复制。
5. 资源足够后验证首次登录、再次启动可读、问句导入、API 身份与跨库权限，比较同一批脱敏问题的命中率和错答率。再进行前后台试问和限时指定号码验收，分别记录检索、首句及峰值内存。未完成的验收必须明确标注。
