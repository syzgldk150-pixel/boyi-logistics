# 博益派送 · Android 内部试用版 0.1.0

供邵阳大祥S站试用。安卓和 Windows 两端独立于客服工作机、生产 Console 和 ECS，运行时不需要融辉密码。手机打开后默认为体验模式，办公室助手启动并配对后才接收派送任务。此版本不向融辉写签收、回单或派件扫描，也不更新财务分单和 R13 应签表。

## 只试手机

1. 把 APK 传到 Android 10 或以上手机，手动安装。相机需要授权，保持 Android System WebView 为受支持的新版。语音使用手机已有的中文语音引擎，在「更多」中切换。
2. 在电脑打开随包的「扫码练习」图片或网页，手机点击「扫码领货」，依次扫前三个条码。也可以直接点「用示例条码练习」。第四个是第一票的子单，应提示重复。未到齐可领、可打印，到齐前不开放拍照。
3. 在「领取区」全选或勾选待打印的运单，点「批量打印」。也可以在「待派」直接点「领取并打印」。体验模式只模拟打印。
4. 在首页点「拍照签收」，用练习条码当作示例纸单。尾号 6832 需要再拍另一张回单，2190 只拍一张。体验照片只在本机，试完可从「更多」重置体验数据。请勿用真实客户照片做练习。

## 办公室联调

- 将整个 Windows 包放到能使用汉印 HPRT N31C 的 Windows 电脑上。保留同级的 `_internal`，运行 `BoyiDispatch.exe`。助手需保持打开。一个站点运行一份助手，勿让多份独立清单重复派货。
- 先核对派送范围，导入**仅包含待派未签单**的 Excel 工作表（.xlsx，工作簿当前活动页，第一行为标题）。沿用到货统计导出的「运单编号、目的站点、派送方式、件数、累计到货件数、收件地址」。主单号使用文本。跳过非本站、自提和「签收状态」为「已签收」的记录。累计件数空缺显示待核，不开放拍照。运单号重复、子单、件数冲突等会拒绝整批。
- 可附「货物名称、收件电话、到付款、回单号、需要回单、经度、纬度」。需要回单填“是”或“否”，有回单号表示需要，字段冲突须核对。两者均为空时显示待核，可交办公室核实，不能据此认定已完成。地图使用高德坐标 GCJ-02，经纬度成对填写。无坐标的地址只能逐站查找。
- 更新清单时，表外未领取单会隐藏，已领单保留，已收图单不重开。单纯补齐到货件数保留原单和打印进度。其他资料变化后需重新核对打印原件。有人在外送货时避免更改原票，手机保存的旧版本照片需要办公室核对，不能直接覆盖。
- 在融辉电脑网页用现有签收联版式输出 PDF，每页一票、原热敏纸大小，可合在一个 PDF 内。用「导入原版签收单 PDF」按 Code 128 或 Code 39 主单条码匹配，确认联次和纸张。无法唯一匹配时整批不导入。不要用寄件客户联替代，更不要另加二维码。助手以原页等比例适配打印机可打印区域，首次请试打一张，核对条码、签名区和纸张方向。
- 办公室选择手机可访问的内网地址，输入唯一司机姓名并生成配对码，手机从右上角或「更多」扫码。每个码有效两分钟且只能用一次。助手在生成配对码时才监听所选内网 IP 的 TCP 18443。使用受信任的办公室局域网，勿做公网端口映射。手机核对二维码携带的证书指纹。助手重开后按原姓名重新配对，同名重配会使旧手机会话失效。配对时当面核对司机身份，不得共享配对码。
- 领货、退回、打印要求连接办公室。办公端统一核验版本、归属及打印记录。待核打印不自动重发，先查纸张和 Windows 队列，再决定是否单票补打。「已交打印机」只表示 Windows 已接收打印任务。
- 已领取清单可随车离线使用。相同地址和点位合并显示，选择「先送这里」后按点位远近建议顺序。通过外部高德地图查看点位（每组最多十个）和逐站导航，无货车限行算路。地图查询会将所选坐标或查询地址发往高德。练习点位为虚构示例，勿作为真实送货目标。
- 照片经确认后保存到手机应用私有存储，APP 在前台且连接办公室时自动传图，收到确认后删除本机待传副本。回到办公室打开 APP 或点「更多 → 同步清单和照片」。待传期间请勿卸载、清除应用数据或切换司机。断线后只按原身份重新绑定。助手会在当前 Windows 用户的 `%LOCALAPPDATA%\BoyiDriver` 保存清单、原单和照片，双击对应单可查看照片。受限办公电脑和手机均需设置锁屏，妥善管理本地资料。
- **办公室收到照片后，仍须在融辉完成正式签收、回单处理和应签核对。** 试用阶段验证原网页打印与签收链路后，才能独立接入原站自动化。助手无后台管理权限，不自动判定照片中的签名真假、代收款结果或平台签收成功。

## 构建与验证

在仓库根运行。安卓使用 JDK 17、Gradle 8.10.2、Android SDK 35 和 Build Tools 35.0.0。独立包名 `cn.boyi.driver`，初版采用本机 Android 调试签名，禁用应用调试、备份及 WebView 外部页面加载。正式分发前应使用受管的发布签名并安排旧版待传照片清空。

```bash
gradle -p devices/driver :app:assembleDebug :app:lintDebug
apksigner verify devices/driver/app/build/outputs/apk/debug/app-debug.apk
# Playwright Python 和 Chromium 可用时，测 APK 打包所用的页面资源
python devices/driver/tests/test_driver.py -v
```

Windows 端使用 Python 3.12，以下命令在仓库根的原生 PowerShell 执行，使用全新的本任务构建目录。

```powershell
py -3.12 -m venv .task_tmp\driver-build\winenv
$base = Join-Path (Get-Location).ProviderPath '.task_tmp\driver-build'
$py = Join-Path $base 'winenv\Scripts\python.exe'
& $py -m pip install -r devices\driver\office\requirements.txt
& $py -m unittest devices.driver.tests.test_office -v
& $py -m PyInstaller --windowed --onedir --name BoyiDispatch --paths (Get-Location).ProviderPath --distpath "$base\dist" --workpath "$base\build" --specpath $base --collect-all pypdfium2_raw --collect-all zxingcpp --add-binary 'winenv\Lib\site-packages\zxing_cpp.libs\*:zxing_cpp.libs' (Join-Path (Get-Location).ProviderPath 'devices\driver\office\assistant_app.py')
$probe = Start-Process -FilePath "$base\dist\BoyiDispatch\BoyiDispatch.exe" -ArgumentList '--check' -WindowStyle Hidden -PassThru -Wait
if ($probe.ExitCode -ne 0) { throw '助手自检失败' }
```

助手自检验证打包后的图形库、试验 PDF 识别、二维码、证书和 Excel 依赖，无真实出纸。手机端仅使用构建期提取的 Console 字体、颜色令牌、Logo、Feather 和 ZXing。页面脚本仅运行在 APK 内部来源，外部地图和电话交给系统处理。设备侧本地库不接入生产 SQL 迁移器，升级时不得用测试目录覆盖用户数据。
