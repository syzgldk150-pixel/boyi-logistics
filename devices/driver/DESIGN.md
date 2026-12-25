# 博益派送 Android 设计规范

2026-12-25 起，司机端新增页面、改版和验收以 [Material 3 布局总览](https://m3.material.io/foundations/layout/layout-overview/overview) 为准，沿用[博益物流的品牌与状态色](../../DESIGN.md)。司机在车辆旁、仓库和收货点需要快速核对一票货。界面先回答“哪一票、送到哪、要收多少、下一步做什么”。

## 窗口与导航

[Material 3 的断点](https://m3.material.io/foundations/layout/breakpoints)依据当前可用窗口。Android 用 dp，现有 WebView 通过 `width=device-width,initial-scale=1` 按 CSS 像素实现同值断点。以下栏宽、间距和页面分区是博益对[布局框架](https://m3.material.io/foundations/layout/scaffold)的具体取值。

| 可用宽度 | 导航 | 工作区 |
| --- | --- | --- |
| 紧凑 < 600 | 底栏高 72，另留安全区 | 单栏，左右各 16，宽度不足 370 时各 12 |
| 中等 600–839 | 80 宽侧栏，图标在文字上方 | 单栏，左右各 24 |
| 展开 840–1199 | 80 宽侧栏 | 接单、送货和有站点的路线可分两栏，栏距 24 |
| 大 1200–1599 | 168 宽侧栏，图标和文字同行 | 保持两栏，工作区含外边距最宽 1120 |
| 超大 ≥ 1600 | 沿用展开的侧栏 | 工作区居中限宽，避免运单文字和操作离得太远 |

- [可用高度不足 480](https://developer.android.com/develop/ui/views/layout/use-window-size-classes) 时工作区回到单栏，给清单留出滚动空间。横屏取景器可将画面和相机控件左右并排。登录、账户、个人设置等单一任务保持限宽单栏。
- 顶栏保留博益标识、站点和同步入口，任务导航顺序固定为「接单、送货、路线、我的」。账户明细归属「我的」。登录和相机不展示任务导航。选中项用浅红底、加粗图标、文字和 `aria-current` 标识。
- 宽屏将扫码和筛选、派送统计、路线规划放在各自清单的起始侧，清单一票或一站一组，维持阅读和操作顺序。筛选和选择只保留一套控件。旋转或分屏不重新发起查询、接单、打印或签收，不清空搜索、筛选和勾选。
- 顶栏、内容和操作条对齐。勾选后打印条贴近清单下沿，避开导航，最后一票能完整滚到操作条上方。紧凑窗口的弹窗靠下，其他窗口居中，长内容在弹窗内滚动。遵循 [Android 安全区要求](https://developer.android.com/design/ui/mobile/guides/layout-and-content/layout-basics)，由宿主处理系统栏、刘海和输入法，页面不再硬编码这部分高度。

## 博益的视觉与交互

- [构建任务](app/build.gradle)从 Console 打包原版 Logo、Inter、思源黑体、本地 Feather 图标和共享颜色、圆角、间距变量。保持浅灰底、白色运单卡、细边框和 12 圆角。品牌红 `--brand-red`（#BE1B22）用于选中态和扫码、接单、拍照等关键操作。一般确认用近黑，次要操作用描边或文字。成功、提醒和错误使用对应的状态色与中文说明。禁用壁纸动态取色、在线字体和第二套图标。
- 单号、金额和时间用等宽数字对齐。正文、动作、地址常规为 16、18、21，默认大字为 18、20、24，窄于 370 的大字为 17、19、22。地址、金额和异常说明允许换行，避免省略决定下一步操作的信息。保留「我的 → 大字模式」。
- 按 [Android 触控建议](https://developer.android.com/guide/topics/ui/accessibility/apps)，每个交互目标至少 48 × 48。复选框计入关联标签整行，图标可以更小。提供清晰可见的焦点和可访问名称。筛选按钮公开 `aria-pressed`，开关公开 `aria-checked`。正文对比度至少 4.5:1，保留键盘、读屏和减少动效支持。
- 接单时突出地址、收货人、件数和单号尾号，电话和接单并列。扫码先看单，接单后留在原页。送货时将导航与较宽的拍照操作并列，撤销与打印勾选分开。到付运费、代收货款、派费分列，真实零、待核、无数据和读取失败要能区分。操作结果不明时提示核对，不自动重做。

## 开发与验收

复用 [base 和 taskPanes](app/src/main/assets/driver.js) 以及 [driver.css](app/src/main/assets/driver.css) 的布局变量。相机和账户、路线的专项样式分别维护在 [camera.css](app/src/main/assets/camera.css) 与 [account-route.css](app/src/main/assets/account-route.css)。共享品牌变量以 [Console 样式](../../console/static/style.css) 为准。改动司机端规则时同步本页、实现和[断点回归测试](tests/test_adaptive_layout.py)。

1. 按[发布与验收](README.md#发布与验收)构建后，用打包资产运行司机端测试。设置 `DRIVER_SHOTS` 指向项目内的验收结果目录，仅用虚构数据留图。
2. 核对 320、390、599/600、839/840、1200、1600 宽和 667 × 375 横屏。跨断点切换时检查当前页、输入、筛选、勾选、弹窗、长地址及末票可达性，页面不能横向溢出。
3. 实机复核系统手势、软键盘、字体放大、TalkBack、取景和返回。模拟相机和练习数据的验证范围仅限界面与交互。
