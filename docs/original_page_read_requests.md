---
module: 运单录入原页
type: 接口说明
status: active
updated: 2027-01-02
---

# 原页初始化读取与已有任务追踪

## 当前运单录入入口

[录单页](../console/templates/document.html)包含博益本地表单及韵达、融辉、百世三个原站页签。三个原站页签都使用本机浏览器的登录态。旧活动原页代理入口已停用，返回 `410 ACTIVE_ORIGINAL_PAGE_DISABLED`，不能据此判断原站登录是否有效。

韵达内部页签现直接加载 `https://kyinms.yunda56.com/ky_inms/public/index.php/business/waybill/entry/indexNew.html?page=tab&p=nil`，不再调用原页代理，也不改写原站脚本、接口或打印行为。它使用当前浏览器的韵达登录态，与 ECS 业务账号会话独立。登录失效时可从页签提示条打开原站登录，原页助手登记的辅助窗口在登录成功后自动返回并仅重新加载发起登录的页签。

真实跨站验证：在博益 HTTPS 来源内加载韵达录入页，客户检索直接 POST 原站 `like/getCustomer.html`，query 为 `class/info/type/IdNumber`，正文为 `keyword/ShareSiteCode/page/rows`；响应为 `total/rows`，实测返回 8 条记录。仅记录结构和数量，未保存客户资料或凭据，未执行领号、保存、上传或打印。原站完整保存与本机打印仍需真实业务验收，不能由查询成功推定。

韵达、融辉的录单页不自动预填博益资料或报价。原站自行处理保存与打印，博益通过现有寄件同步取得这两个平台的运单数据。

融辉直接嵌入 `https://tms.ronghuiwl.com/module/index?mv=index`，原页助手在登录后通过原站菜单进入“运单录入”，优先激活已有页签。真实录单页地址含临时鉴权参数，不将其复制、固化或通过 Console 拼接。每个融辉页签均提供原站新窗口入口、重新加载及跨站登录限制提示，不再加载代理。真实跨站验证中，浏览器以 `SchemefulSameSiteUnspecifiedTreatedAsLax` 阻止其登录 Cookie，随后登录跳转使用 HTTP，在博益 HTTPS 页面中又被混合内容策略阻止。未安装扩展时仍可能出现内嵌空白或无法登录，不能把 iframe load 当成业务可用。

百世页签直接打开 `https://v5.800best.com/baseService/transOrder/networkProductOrder`。原页助手在浏览器内适配百世登录与站点存储，核实登录成功后返回发起页签。若浏览器不允许访问原站存储，按提示处理权限或在新窗口录单。旧 `createOrder` 地址不再作为自动录单入口。

## 原页助手

仓库[扩展清单](../console/static/browser_extensions/ronghui/manifest.json)当前版本为 0.4.13，作用于韵达、融辉、百世。更新或重新加载扩展后，先保存各页签草稿，再刷新整个博益网页。仅重新加载原站页签无法恢复已断开的扩展连接。支持范围、安装方法与分版本验证记录见[原页助手说明](../console/static/browser_extensions/ronghui/README.md)。

已登录博益的用户可从任一原站页签提示栏下载 `/ocr/browser-extension.zip`。`console/routes/ocr.py` 和 `console/services/browser_extension_package.py` 只打包已发布的扩展源码，不包含凭据、会话或运行态。无需将生成的 ZIP 纳入 Git。

扩展在用户浏览器本机适配融辉 Cookie 的 SameSite/Secure 属性，把已观察到的 HTTP 登录跳转转为 HTTPS；值不输出、不存文件、不上传。收起侧栏、顶部栏和重复页签后仍使用原站当前的 iframe/文档，通过“原站菜单 / 仅显示录单”切换；同一系统页面只自动进入一次，菜单往返不重新申请单号；初次进入仍可能按原站设置领号。布局只作用于博益内嵌的融辉系统入口，不改变登录页和独立原站标签。没有账号隔离，同一浏览器共享融辉账号；删除扩展不会立即还原已有 Cookie 属性，直到原站重新设置或用户正常退出/清理站点数据。

### 韵达与融辉的登录辅助

韵达登录页会尝试切换顶层窗口。博益保留内嵌页沙箱限制，核对登录通知来源和对应的 frame 后，显示“打开韵达扫码登录”。独立窗口沿用原站认证，通知不传递二维码、SSO 参数或账号信息。

韵达真实飞书包装页为 `/public/feishu/login`，外层 250×294 且禁滚动。扩展只在精确页面调整样式：包装页标题设为 24px 行高与 12px 下间距，原站登录页 `/login` 的 `#third_qrcode_container` 高度设为 294px，使博益内嵌的嵌套窗口可视与内容高度均为 294px、二维码窗口底边 286px；二维码本身不缩放、不读取或改写。

登录辅助窗口由扩展显式打开，`storage.session` 只登记平台、来源浏览器标签和录单页签。真实系统页面就绪后，后台核对精确来源、路径、顶层 frame 和已登记辅助页，只通知发起登录的页签重新加载，返回主站并关闭辅助页；其他原站页面与正在填写的页签不受影响。独立原站不自动开单。韵达内嵌登录后的 `/index/index.html` 跳转既有录单地址；融辉只点击真实 `#mainMenu` 中唯一且非重复折叠菜单的“运单录入”，不拼接含鉴权参数的地址。

## 原页请求的读写边界

运单录入页的三个原站页签通过本机浏览器直连原站。已停用的活动代理入口不能用于录单。[共享请求契约](../shared/manual_entry_contracts.py)用于核对已识别的原站请求，不授予操作权限。核验时须同时检查方法、路径、查询参数、正文和内容类型。初始化也会使用 POST，不能仅凭请求方法判断是否发生写入。

### 初始化读取

已核实范围：

- 韵达：电子面单库存 `elecStock.html`、录单模板列表 `business/waybill/entry/getTemplateList.html`、费用提示 `getCostInfoPrompt.html`。
- 2026-09-16 在已登录韵达真实录入页补充核实初始化 POST：`getCurrentTime.html` 无参数，返回 `info/data`；`Region/province.html` 仅 query `state`，`Region/city.html` 与 `Region/county.html` 为 query `state` 加正文 `bm`，返回区域选项；`checkBoxIsDiscount.html` 与 `checkTextIsDiscount.html` 正文均为 `CreatedDotCode/SettlementTotalNumber`，分别返回优惠开关显示状态与优惠说明数据。全部取得 HTTP 200，未领号、保存或修改运单。共享契约只增加这些精确读取路径和字段集合，额外操作、重复参数与其他未核实 POST 继续拒绝。
- 融辉 `/dataQuery/findAllByCallId`：`FIND_SYS_DATE`、`FIND_SITE_INFO_BY_SITE_CODE`、`FIND_SITE_AND_CENTER`、`FIND_TAB_SITE_BY_AGENT`、`FIND_TAB_QUOTE_SWITCH_SITE`、`FIND_TMS_SYS_SHARE_SET`、`FIND_TAB_SITE_BUSINESS_TYPE`、`FIND_BILL_CHECK`、`FIND_TAB_COLLAR_CURRENT_SITE`。
- 融辉 `/minic/combobox`：`optionCode=WEIGHT_RATIO`。
- 融辉领号后的存在性检查：`/dataQuery/findAllByCallId`，`id=GET_BILL_BY_BILLCODE`，正文仅非空 `BILL_CODE`。

同一查询编号重复、查询参数与正文冲突或正文无法解析时拒绝请求。未知写入和已退役入口继续拒绝。

后续增加读取接口时，先在真实登录原页记录方法、路径、query/body 字段、响应结构及用途，再更新这份共享契约及两端测试。不得保存凭据或业务原始值。页面初始化验证不等于已验证真实保存、领号、上传、删除或打印。

### 2027-01-02 韵达按件复核与百世录入页

已登录韵达 `business/waybill/entry/indexNew.html` 的空白录入页中，原页费用函数从 `ItemTotalNumber` 取件数，从 `ServiceType` 取派送或自提，派送另取 `ShippingMethods`。空白运单按原页试算规则使用 `LogisticsId=0` 查价。`SettlementTotalNumber` 表示计费重量，不能代替件数。`PaymentType` 现金和 `ProductType` 标准快运使用当页选项核对，不沿用历史编码。

在已登录的空白页按普通派送、一口价、100 件、1,000 公斤、4 立方米、公开地点进行一次只读核对。以下均为 `/ky_inms/public/index.php/` 下的 POST，不发送收发人姓名、电话和博益客户运费。仅在唯一可用网点下继续。

| 路径 | 本次核对内容 |
| --- | --- |
| `joinlgs/MakeLogisticsApi/getAchieveSiteByAddress.html` | 目的网点、覆盖范围、区域及加收规则 |
| `weight.html` | 体积、实重、产品开关参与计重 |
| `joinlgs/MakeLogisticsApi/getInsuredAmount.html` | 普通货物和本次计费重量对应的保价区间 |
| `price.html` | 实际件数和配送方式参与询价，`info`、`lb` 和 `data` 区分结果及费用层级。按该层级读取 `CostTotal` 或 `DotCostTotal` 及相应分项 |

四个请求均成功，原页空白单号未变。核验范围止于算价，未触发 `getLogisticsNum.html` 或 `business/waybill/entry/save.html`。保留现有人工领号边界，未确认真实库存变化、正式提交或结果不明时按原请求查回。

百世 `networkProductOrder` 已登录页可见草稿列表、件数、计费重量、上传服务器及上传并打印。列表上传会先核对所选记录，再走批量创建。未点击上传或创建草稿。报价接口的计费重量和系统价未证明适用于按实际件数正式提交，不得将列表选择、预打印或草稿编号视为正式运单回执。

### 韵达电子单号领号

2026-09-29 线上访问日志确认“获取电子单号”的 POST 请求被原页代理返回 405；不是初始化读取或登录失败。已在登录后的韵达真实录入页核实按钮处理器，并在发送前终止请求，取得请求结构：`/ky_inms/public/index.php/joinlgs/MakeLogisticsApi/getLogisticsNum.html`，无 query，表单正文仅 `CreatedDotCode/UserCode`。页面以响应 `info` 判断结果，并从 `logistics` 取单号；此次检查未实际申请单号，也未保存运单。

该接口归入受审手工写入，共享契约只允许精确 POST 路径及上述两个非空字符串字段，拒绝额外字段、重复字段、query/body 冲突与 GET 领号。账号与来源权限继续由独立原页 capability、管理员身份、Origin 和 Agent 签名校验承担；不进入只读初始化清单。Console 与真实 Agent 路由/代理运输测试使用合成字段验证放行及参数原样转发，不替代生产真实领号验收。

### 融辉电子主单领号

真实原页的 `crud.init()` 会恢复 `FIND_BILL_CHECK` 返回的“电子主单”保存偏好，并调用 `crud.refreshBillCode()`；电子主单开关、重置及无单号订单带入也会调用该函数。函数以 POST 请求 `/dataQuery/findAllByCallId?id=FIND_TMS_BILL_CODE_BY`，正文 `vCount=1`，将返回的单号填入 `BILL_CODE` 并设为只读，再调用上述存在性检查、本地生成子单号。现有证据只观察到一次领号请求被原代理规则拒绝，不能据此声称重复领号已发生。

这条接口是申请单号的**受审手工写入**，不属于只读初始化白名单，不进入查询缓存，也不自动重试。共享契约只接受这个精确 selector、唯一的 `vCount=1`；重复参数、额外操作、批量数量和 GET 领号均拒绝。授权沿用现有独立原页 capability、真实 `super_admin` 会话、Origin 与 Agent 签名校验。保留原页开关、保存偏好及初始化行为，不新增领号按钮或改写原生流程。因此用户打开带有该偏好的原页可能触发真实领号；维护人员不能把该页面刷新当成无写入的验收。

隔离测试只验证调用链、授权、查重和响应丢失时不重试的行为。测试不能证明生产领号已完成，也不能推断上游库存的持久化方式。

### 原页账号会话

原页代理必须使用调度层解析业务账号后注入的 session_profile；不得固定使用历史会话。未取得非空字符串会话标识时返回 ACCOUNT_SESSION_PROFILE_REQUIRED，不尝试其他账号。融辉只读查询缓存按会话标识隔离，相同 URL 的不同账号不能共享结果。

本机原生浏览器登录不会自动更新 ECS 的账号会话。服务器会话须通过现有“业务账号”登录流程维护，不导出或复制浏览器凭据。

韵达录入页初始化还会产生后续接口需要的服务端会话状态。2026-09-08 使用 ECS 现有 Broker 进行独立只读对照：每个接口从新建 Session 开始时，模板返回 HTTP 200 空正文、费用提示返回 HTTP 404 的 System Error 页面；在同一 Session 内加载实际录入页后，两者均返回 HTTP 200 与原站对应的 JSON 结构；再次新建 Session 又分别复现。该对照只处理响应格式和已核实的查询字段，不读取或输出凭据、Cookie 值及业务记录。

原页代理必须通过 Broker 延续每个账号的请求状态，不能在每次请求时重置为最初登录快照，也不能靠失败后额外加载页面或重试写入掩盖状态丢失。上游会话更新只保存在 Agent，独立原页响应仍剥除 `Set-Cookie`；会话提交须与并发原页请求串行，并以当前登录代际校验，禁止旧响应覆盖新登录或退出状态。此修复属于账号运行器的核心更新，不是业务插件 payload 更新。

### 原页错误原因

Agent 的旧 TMS 返回可能使用 HTTP 200、"ok: false" 与字符串错误。内部 API 必须将其转换为标准失败信封，保留机器码、脱敏原因及原有数据；不能包装成成功或丢失原因。Console 原页代理继续传递该机器码与原因。

"AUTH_REQUIRED" 既可能来自登录响应，也可能来自上游空响应。应依据实际原因核验，不应仅凭该机器码认定用户没有登录。

## 已有任务追踪

自动化页面按当前 Invocation 追踪调用。同实例或资源暂忙时，已受理的请求可在当前进程内等待。若收到 `AUTOMATION_ALREADY_RUNNING`，Console 核验 `blocking_kind=ACTIVE`、`active_invocation_id` 和 `active_status`，校验通过后在 `existing_run` 中返回标识、状态和阻断类型。页面用 `existing_run.invocation_id` 请求 `/automations/tasks/output`，不重复提交、取消或解除锁。

仅有旧 `active_run_id` 或缺少有效调用标识时，页面提示“已有任务，状态暂不可达”，由用户刷新核对。不得用旧结果替代当前调用。后端校验见[自动化服务](../console/services/automation.py)，冲突处理见[自动化页面](../console/templates/automation.html)。

## 验证与发布

原页入口和登录回跳可参考 `console/tests/test_original_page_lifecycle.py`、`console/tests/test_best_entry_embed.py` 和 `console/tests/test_yunda_entry.py`。已有调用标识、冲突提示和状态追踪见 `console/tests/test_automation_submission.py`、`console/tests/test_automation_run_controls.py`。

按[标准 ECS 发布流程](../agent/deploy/publish_to_ecs.md)核对修改范围。发布浏览器扩展源码与下载入口后，各浏览器仍需安装或更新。融辉可能按原站偏好在打开录单页时申请单号，只读验收不得打开或刷新该页。真实业务写入须有对应授权，并沿用正常入口、目标确认与写后核验。回滚时保留新增业务数据。

## 电子标签打印核对（2027-01-02）

核对范围为已登录调试浏览器中三票指定样例、原页面查询与选择控件。未真实打印、未回写打印次数、未领号或开单。打印指令只在本人核对后由原站发出。不得将读到主单或勾选成功视为已经打印。

- 融辉独立 `/module/index` 的 MiniUI `mainTabs` 通过“运单管理”菜单打开 `/widget/home`。电子标签页初始为 `findPageByCallId`，按 `CODE_TYPE=BILL_CODE`、`searchOrderInput` 查询后改用 `findAllByCallId` 的 `FIDN_FACE_SINGLE_PRINT`。核对唯一主单、子单清单与件数，选中后由原页处理范围、分拨扫描限制和打印次数。回单打印使用 `findPageByCallId` 的 `FIDN_FACE_SINGLE_PRINT_RETURN`，须有回单号。样例回单查询无记录，未验证有回单时出纸。独立打印不打开融辉录单页。
- 韵达 INMS 批量打印主子单页使用 POST `business/waybill/batch_print/list.html`，字段 `LogisticsId[]`、`page`、`rows`。核对 `total` 和 `rows` 唯一匹配，主单使用 `Logistics_Id`，内部记录为 `Id`。原站录单脚本的 `active.tip` 按主单打开 `printer/sub/tip.html` 的子单选取页，样例已验证可选多件。`active.returnLabel` 使用内部记录号打开回单标签窗口，未验证回单实打。助手不调用 `printData`、打印日志或任何单号分配动作。
- 百世 V5 历史单由“运单补打”页 `/baseService/others/printSupplement` 查询。核实可见运单号输入框、唯一查询按钮、列表精确匹配且原站选中、打印标签可用。由本人在原站选主单、子单、主子单或标签。录入页的上传并打印涉及创建运单，不能用作补打入口。
