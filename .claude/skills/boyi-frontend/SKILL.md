---
name: boyi-frontend
description: 博益后台（console/）前端一整套工作流：新增或修改页面、改样式/交互/组件、改设计规范、前端验收都走这里。按“查规范 → 用统一组件实现 → 规范有变同步改规范 → 固定验收 → 提交”执行。用户说“改页面/新页面/UI 一致/样式/前端验收/界面检查/设计规范”时使用。
---

# 博益后台前端工作流（2026-12-03 用户定）

用户原话：“将所有前端的东西都放在一个工作流中，后续如果我需要有修改涉及到设计规范的变更，也需要同步修改设计规范，在页面有新增和修改的时候，保持整体页面统一，然后按照验收标准进行验收。”

一次前端任务按下面 5 步走完；不跳步，也不在验收没过时报告完成。回复一律中文。

## 1. 查规范与参照页（动手前）

- 权威规范：仓库根 `DESIGN.md`（令牌、组件基线 §7、统一组件 §7.1、页面类型 §8、交互 §9、响应式与无障碍 §10、禁止项 §11、交付清单 §12、验收标准 §13、规范变更 §14）。
- 数值细节：项目内规格包 `design/frontend-spec/`（`design-system/rules.md`、`components.md`、`tokens.json`，逐页 `pages/NN-*.md` 与 `screens/NN-*.png`）。规格包截图带业务样例数据，只留本机、不提交（`.gitignore` 已排除）；本机没有时如实说明，以 `DESIGN.md` 为准。
- 所有前端文件（规格包、验收结果、截图、对比图）都放在项目文件夹里，不在桌面另放一份（用户 2026-12-03）。
- 模块说明：`console/AGENTS.md`（与 `CLAUDE.md` 同内容）里对应页面的段落；项目约定见仓库根 `CLAUDE.md`。
- 找参照页：同类页面已有的做法就是标准（列表工作台看“问题件处理”，日期看“寄件运单查询”，财务宽表看“派件账单／对账单”）。用户说“与 X 一致”时，先截 X 的电脑和手机图再动手。
- 业务规则不清楚就问用户，不猜。

## 2. 实现：保持全站统一

- 先用 `DESIGN.md` §7.1 的统一组件和页面范式，不另写一套：页头操作区 `page_actions`、问题件处理的 `customer-service-*` 列表工作台、`date_picker.js` 日期、`BoyiFeedback`/`boyiAsk`/`boyiNotify` 反馈、本地 feather 图标。
- 只用 `style.css` 顶部的变量，不写死色值；字号不小于 12px；手机点按区 ≥44px；不用 §11 禁止项（彩色竖条、刷新时变灰、渐变文字、`transition: all`、浏览器自带弹窗等）。
- 动了 `console/static` 下的文件，引用处的 `?v=` 一起改。
- 动态内容用 `textContent`/转义写入；不显示虚构数据；接口失败写明原因、不显示旧数据。
- 现有测试里依赖的钩子（`data-*`、旧类名）保留或同步改测试。

## 3. 规范变更要同步（同一提交里完成）

出现下面任一情况，就是规范变更：用户定了一条新的界面规则或改了旧规则；新增或改了可复用组件、页面范式、令牌（颜色/字号/间距/圆角）；新增了检查规则或验收门槛。用户要求“有更新所有文件也同步更新，文件保持一致”，按 `DESIGN.md` §14 在同一次提交里全部同步：

1. `DESIGN.md` 对应章节（写明日期和用户原话要点），令牌变化同时改开头的 colors／rounded／spacing；
2. `console/static/style.css` 的 `:root`（令牌唯一代码来源）；
3. 规格包 `design/frontend-spec/design-system/` 的 `rules.md`、`components.md`、`tokens.json`；
4. `.impeccable/design.json` 的色板、组件示例和 narrative 规则；
5. 结构、入口、文件位置变了：`console/AGENTS.md` 与 `console/CLAUDE.md`（两份保持一致）；
6. 能自动查的规则：加进 `console/tests/ui_audit/static_checks.py` 或 `antipatterns.js`（回归测试里各放一个样例），需要时在 `acceptance.json` 的 `always_zero` 加门槛。

改完运行 `PYTHONPATH=.:console/tests ~/.venvs/boyi-ci/bin/python -m console.tests.ui_audit.consistency`，必须输出“规范文件一致”（常驻测试 `test_design_consistency.py` 也会拦）。不是规范变更的普通页面修改，不改规范文件。

## 4. 固定验收（`DESIGN.md` §13）

在仓库根运行（结果默认写到项目内 `design/验收结果/<日期时间>/`，不提交）：

```bash
PYTHONPATH=.:agent:console/tests ~/.venvs/boyi-ci/bin/python -m console.tests.ui_audit.accept \
  --pages <改到的整页模板，逗号分隔，如 complaint_cases.html>
```

- 全量跑完约几分钟，后台运行，完成再看结果；改动中途可用 `--tests <测试文件...>` 快速自查，但正式验收必须全量。
- 看 `验收结果.md`：自动判定必须“通过”（必须为 0 / 不许新增 / 测试 / 规范一致 四类）。不通过就修；新问题不能登记进基线，只有改好旧问题后才用 `--update-baseline` 把它移出基线。
- 移动端在内：自动检查覆盖电脑 1440、手机 390、窄屏 320；手机横屏（667×375）和电脑 200% 缩放按人工清单补截图看。
- 人工核对：逐项过 `验收结果.md` 里的清单；用 Read 看 `截图/` 的电脑、手机、窄屏截图，再按需对改到的交互状态（下拉、弹窗、日历、加载/空/失败）用对应浏览器测试的夹具补截图，补的截图也放进同一个结果目录。“与 X 一致”的任务把两页截图放在一起比。
- 改到的页面要有浏览器测试覆盖（没有就补），新组件要有回归测试。
- 已知失败的测试登记在 `acceptance.json` 的 `known_failing_tests`，修好后会被自动移出；不要把新失败加进去。

## 5. 交付

- 按仓库 `CLAUDE.md` 的单 main 流程：`git add -- <明确文件>`，提交信息写清改动，推送 `origin/main`；不提交用户自己的未提交改动。
- 回复里给：提交 SHA、自动判定结果（通过/不通过及数量）、人工核对结论、是否同步了规范（改了哪些文件）、没做或留给用户决定的事。
- 发布只在用户说“紧急发布”时做（见记忆）。
- 有新的用户偏好或规范决定时更新记忆。
