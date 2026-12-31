"""Offline TMS page inventory. Never load platform sessions, business records or runtime modules."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
from collections import Counter
from datetime import datetime
from itertools import combinations
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = "agent/agent/tms_runtime/"
SCRIPTS = RUNTIME + "scripts/"
ROUTES = SCRIPTS + "original_page_processing.py"
PLATFORMS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世"}
ENTRY = "docs/original_page_read_requests.md"
QUOTE = "agent/docs/three_platform_quote.md"
PRINT = "docs/direct_waybill_query.md"
MONITORING = "docs/monitoring_messages.md"
PROCESSING = "docs/original_page_processing_inventory.md"
RECEIPTS = SCRIPTS + "receipts_sync.py"
AUDIT = SCRIPTS + "receipts_audit.py"
PROBLEMS = SCRIPTS + "customer_service_problem.py"
Y_ENTRY = SCRIPTS + "yunda_waybill_entry.py"
PREPAY = RUNTIME + "platform_prepay_bills.py"
PHOTOS = RUNTIME + "waybill_photos.py"
SESSION = RUNTIME + "session_provider_base.py"
DRIVER = RUNTIME + "driver_delivery.py"
FORMS = "agent/scripts/boyi_mcp_forms.py"
MCP = "agent/agent/boyi_mcp/"
ORDER_WATCH = MCP + "order_watch.py"
CUSTOMER = "agent/docs/customer_service/module_overview.md"

DRAFT = "预填或修订未提交草稿、比对可见字段和原页系统报价"
AMEND_LIMIT = "仅预览或核对可见原值，不改原页字段，不能据此认定平台已保存"
FOLLOW = "按开单日核对寄件清单、登记后匹配同日新单、复核唯一主单详情"
FOLLOW_LIMIT = "清单限近七日，只跟进本人在本客户端开单前登记的订单，不代开单"
SITE_SEARCH = "按名称或编号查网点、合并跨账号候选"
SITE_LIMIT = "每账号最多 20 个，不自动选站，不能据此判断派送范围或价格"
PICKUP_LIMIT = "仅限当日已复核且无收费确认或加收风险的待接单，结果不明不重试"
AUTO_REPLY_LIMIT = "须有模板授权并重查原单，条件不符时不自动发送"
RECEIPT_CHECK = "按主单与回单号核对登记、审核状态及整票可见图片数量"
RECEIPT_LIMIT = "工作台只读，图片数量达到上限时不认定总数，不作审核决定"

# Human-reviewed mappings. A logical domain path can cover multiple UI panels.
# No part of this catalogue is a runtime allowlist or an execution instruction.
# platform / domain path / capabilities or clues / actual boundary / source
MAPPINGS = (
    ("ronghui", "账号登录", "登录网点核对、图片验证码识别与人工补录",
     "限所选业务账号，后台会话与本机原页登录分开维护", SESSION),
    ("ronghui", "运单管理/运单录入", "原页登录辅助、初始化、网点、称重比例、电子主单领号与查重",
     "打开或重载页面可能领号，禁止用试开单核验，定价和正式保存仅人工", ENTRY),
    ("ronghui", "运单管理/运单录入", "地址匹配、网点与计划路由、产品与计重、保价与折扣、自提及派送试算",
     "只读，按配送方式区分本票提示和网点资料", QUOTE),
    ("ronghui", "运单管理/运单录入", DRAFT,
     "仅用已打开的页签，有号时须核实本次自动领号和原站查重结果，不重新领号", FORMS),
    ("ronghui", "运单管理/运单基础资料修改", "按主单定位、收件人姓名或手机更正预览、原值比对",
     AMEND_LIMIT, FORMS),
    ("ronghui", "运单管理/寄件运单查询", "按日期或单号补查、详情、签收及回单照片",
     "范围补查会更新博益库，照片单独读取", PRINT),
    ("ronghui", "运单管理/寄件运单查询", "按开单日分页、核对来源网点、发货计费吨位统计",
     "只读，按日核实完整来源，不用旧重量补缺", "agent/plugin_core_adapters/shipment_source.py"),
    ("ronghui", "运单管理/寄件运单查询", "按运单号批量查询签收状态",
     "原站只读，状态同步另行更新博益记录和业务表", SCRIPTS + "Delivery_status.py"),
    ("ronghui", "运单管理/寄件运单查询", FOLLOW, FOLLOW_LIMIT, ORDER_WATCH),
    ("ronghui", "运单管理/主面单打印", "按主单定位待打印记录", "原页仅查询，不触发打印", FORMS),
    ("ronghui", "运单管理/主面单打印", "取面单、模板校验、预览、补打、登记打印次数",
     "后台出纸与原站记录分开核对，工作台不补打", PRINT),
    ("ronghui", "运单管理/主面单打印", "核对客户联首打状态、授权门店客户联首打",
     "限唯一已同步主单，核对款项和设备，结果不明只查原记录", MCP + "printing.py"),
    ("ronghui", "运单管理/主面单打印", "检查司机已申请的签收联、按申请首打、回查打印次数",
     "限指定门店设备，未到齐或款项不明时停止，入队不能证明出纸", MCP + "fulfillment_print.py"),
    ("ronghui", "运单管理/订单管理", "待接单查询、核实网点和状态、插件接单并回读",
     "只接本网点符合规则的订单，需确认收费的来源交人工", MONITORING),
    ("ronghui", "运单管理/订单管理", "工作台逐单接单与回执查询", PICKUP_LIMIT, MCP + "service_pickup.py"),
    ("ronghui", "运单管理/网点代取件业务", "查未揽收的代取件、编辑入口", "列表可查，编辑仅原页线索", PROCESSING),
    ("ronghui", "客服管理/快件跟踪", "主单轨迹、子单扫描、到货进度、运单详情与到付款",
     "客户资料受登录网点及原站权限限制", SCRIPTS + "ronghui_tms_tracking.py"),
    ("ronghui", "客服管理/快件跟踪", "批量核对运单详情与签收状态", "只读，按请求单号核对返回明细", SCRIPTS + "query_waybill_detail.py"),
    ("ronghui", "客服管理/快件跟踪", "分批读取未签收运单的主子单最新扫描、刷新在途进度",
     "只读原站，插件另行更新博益寄件记录", "agent/service_v2_plugins/sync_ronghui_route_status_v2/payload/action.py"),
    ("ronghui", "客服管理/快件跟踪", "按主单查签收及异常扫描、问题件、发货网点电话、到齐和放货状态",
     "司机派送核对，电话须匹配轨迹网点，不登记扫描或放货", DRIVER),
    ("ronghui", "客服管理/快件跟踪", "查询签收图片及回单附件", "按票读取，两类图片分别判断是否取全", PHOTOS),
    ("ronghui", "客服管理/工单管理/工单接收方查询", "待响应与处理中列表、处理记录、附件、插件按配置响应",
     "按账号和网点筛选，插件不接单，响应后核对原站记录", MONITORING),
    ("ronghui", "客服管理/工单管理/工单接收方查询", "工作台首次响应普通催派、查询响应回执",
     "仅限当日未答的明确催派，固定回复，涉及费用或判责时停止", MCP + "service_ack.py"),
    ("ronghui", "客服管理/公告查询", "未读列表、正文", "读取不标已读", MONITORING),
    ("ronghui", "客服管理/收到问题件查询", "查询、详情、查看图片、回复", "打开回复框可能标已读，回复不可附图", PROCESSING),
    ("ronghui", "客服管理/收到问题件查询", SITE_SEARCH, SITE_LIMIT, MCP + "site_lookup.py"),
    ("ronghui", "客服管理/收到问题件查询", "实时读取未回复问题件、按模板自动回复、复核我方历史回复",
     AUTO_REPLY_LIMIT, CUSTOMER),
    ("ronghui", "客服管理/登记问题件查询", "已登记列表、详情", "按账号和方向查询", PROBLEMS),
    ("ronghui", "客服管理/问题件录入", "发布、上传图片、核对关联", "确认后上传并独立回读", PROCESSING),
    ("ronghui", "客服管理/问题件录入", "自提到货、分批及有发未到问题件预览与登记、查重与回读",
     "按已授权插件及候选范围提交，未确认结果时只回查", "agent/plugin_core_adapters/problem_actions.py"),
    ("ronghui", "客服管理/问题件录入", "司机确认问题类型、登记问题件、核对通话截图与原登记",
     "限已分派主单和真实截图，同类结果不明时不重提", RUNTIME + "driver_problem.py"),
    ("ronghui", "投诉管理/投诉方登记", "按日期查询投诉", "限制网点", MONITORING),
    ("ronghui", "投诉管理/被投诉方查询", "查询被投诉记录", "操作场查四站，处理须核对被投诉网点", MONITORING),
    ("ronghui", "投诉管理/申诉登记", "申诉列表、状态筛选", "涉及索赔时仅人工", MONITORING),
    ("ronghui", "扫描管理/发件扫描", "验单、过滤已签收、查下一站、上传发件扫描、回查",
     "上传会写平台，不能凭上传回执判成功", SCRIPTS + "scan_next.py"),
    ("ronghui", "扫描管理/发件扫描", "工作台预览当日批次、按原预览提交、查逐票回执",
     "限已授权的全自动实例和本客户端预览，批次变化或结果不明时停止", MCP + "dispatch_scan.py"),
    ("ronghui", "扫描管理/扫描记录查询", "按类型和时段查扫描记录、提取到件明细",
     "统计使用已获取的到件记录，不登记到件", SCRIPTS + "get_scan.py"),
    ("ronghui", "扫描管理/收件清单", "分页查询收件扫描", "只读", SCRIPTS + "get_wangdiansendlist.py"),
    ("ronghui", "扫描管理/收件清单", "按单补查包装类型、整理网点出港清单",
     "原站只读，发布清单另核对目标", "agent/plugin_core_adapters/host_primitives.py"),
    ("ronghui", "扫描管理/派件预报", "按登录网点和日期读取派件预报、生成到货清单",
     "预报不代表实际到件", SCRIPTS + "fetch_dispatch.py"),
    ("ronghui", "扫描管理/交接任务管理", "查询当日交件和接件任务、分拨代打卡、逐次回读",
     "限已绑定站点的待打卡任务，每次提交均写原站", SCRIPTS + "clock_in_dual.py"),
    ("ronghui", "签收管理/签收查询", "汇总、明细、分段读取", "查询状态不产生签收", SCRIPTS + "get_sign_records.py"),
    ("ronghui", "签收管理/签收录入", "复核今日应签清单、逐票检查派送任务和凭证、按需衔接签收与归档",
     "仅限当日完整发布的应签任务，逐票重查授权和原件", MCP + "delivery_desk.py"),
    ("ronghui", "签收管理/签收录入", "核对交付事实与条码、上传签收联及回单、提交签收、核验扫描和图片",
     "限既有司机派送场景，异常签收或收款非零、不明时交人工", DRIVER),
    ("ronghui", "回单管理/回单查询", "按主单定位回单记录", "仅查已打开的原页，不登记或审核", FORMS),
    ("ronghui", "回单管理/寄方回单跟踪", "列表、处理记录、附件", "读取", RECEIPTS),
    ("ronghui", "回单管理/派方回单处理", "列表、处理记录、附件", "读取", RECEIPTS),
    ("ronghui", "回单管理/寄方回单跟踪", RECEIPT_CHECK, RECEIPT_LIMIT, MCP + "receipt_review.py"),
    ("ronghui", "回单管理/派方回单处理", RECEIPT_CHECK, RECEIPT_LIMIT, MCP + "receipt_review.py"),
    ("ronghui", "回单管理/寄方回单跟踪", "审核、回读、审核通过且无需返单时完结回单", "后台操作，需同步本地状态与审计", AUDIT),
    ("ronghui", "回单管理/派方回单处理", "审核、回读", "后台操作，需同步本地状态与审计", AUDIT),
    ("ronghui", "回单管理/派方回单处理", "核验司机回单原图与平台凭证、私有归档、回读归档文件",
     "限已核实的派方回单，另需归档授权，不覆盖原件或发布共享链接", MCP + "fulfillment_archive.py"),
    ("ronghui", "预付款管理/结算明细查询", "余额、统计与明细下钻、笔数和最近结算日、结算类型、按运单分批核对派费明细",
     "只读，按单查派费限大祥 S 站，资金操作仅人工", PREPAY),
    ("yunda", "账号登录", "图片和短信验证、初始化网点运营、报表、问题件、消息及工单会话",
     "按所选账号核实各子系统登录状态，本机页签与后台会话分开", SESSION),
    ("yunda", "首页", "从客户端首页启动快运工单系统、核验工单子系统身份",
     "仅供工单会话初始化，不读取首页报表或确认通知、对账", SESSION),
    ("yunda", "消息管理/待办事项", "登录后初始化消息子系统、检查待办页筛选控件是否已加载",
     "仅核验会话初始化，不读取、确认或处理待办。业务监控单独查询四类来源", SESSION),
    ("yunda", "网点运营系统/运单录入", "登录辅助、客户搜索、面单库存、模板、行政区与优惠提示、手工领号",
     "当前入口为内嵌原页，定价和正式保存仅人工", ENTRY),
    ("yunda", "网点运营系统/运单录入", "解析地址、查网点、服务限制、计重与保价、一口价和非一口价试算",
     "只读，按原页条件核对韵重货及自提、派送提示", QUOTE),
    ("yunda", "网点运营系统/运单录入", DRAFT, "须选独立原页，已有单号时停止，不保存或领号", FORMS),
    ("yunda", "网点运营系统/运单录入", "草稿存取与删除、模板下载与维护、地址和费用反馈、反馈图片与电子回单附件上传、单号与线路限重校验",
     "适配器线索，旧代理已停用，不据此开放上传、保存或收费", Y_ENTRY),
    ("yunda", "网点运营系统/寄件运单查询", "寄件列表、历史查询、详情及授权收寄信息核对",
     "范围补查会更新博益库，按授权账号和单号匹配明细", PRINT),
    ("yunda", "网点运营系统/寄件运单查询", "寄件运单管理单票定位、收件人姓名或手机更正预览、原值比对",
     AMEND_LIMIT, FORMS),
    ("yunda", "网点运营系统/寄件运单查询", FOLLOW, FOLLOW_LIMIT, ORDER_WATCH),
    ("yunda", "网点运营系统/寄件填仓", "按寄件日期分页查填仓列表（专线来源）", "只读，原页可见打印入口，实际出纸待核", SCRIPTS + "yunda_send_waybills.py"),
    ("yunda", "网点运营系统/寄件填仓", "新湘对账核对寄件和填仓详情、取件员及计费字段",
     "只读，同号归属冲突或详情不全时提示复核", "agent/agent/xinxiang_reconciliation.py"),
    ("yunda", "网点运营系统/运单跟踪", "单票主子单轨迹、签收状态、回单号、到付款与代收货款",
     "读取，受身份限制，区分应签时限和实际签收", SCRIPTS + "yunda_waybill_tracking.py"),
    ("yunda", "网点运营系统/主单打印", "核对面单可生成性、取模板、预览、打印、登记打印日志",
     "后台核实出纸，平台日志无独立回读，工作台只预检", PRINT),
    ("yunda", "网点运营系统/子单打印", "打开子单打印", "适配器线索，出纸待验", Y_ENTRY),
    ("yunda", "网点运营系统/三联单打印", "打开三联单打印", "适配器线索，出纸待验", Y_ENTRY),
    ("yunda", "网点运营系统/回单标签", "回单标签提示", "适配器线索，出纸待验", Y_ENTRY),
    ("yunda", "网点运营系统/寄方回单", "寄件回单管理单票定位", "在已打开的原页查询，不审核", FORMS),
    ("yunda", "网点运营系统/寄方回单", "列表、详情、回单附件", "只读，按来源核实方向", RECEIPTS),
    ("yunda", "网点运营系统/寄方回单", RECEIPT_CHECK, RECEIPT_LIMIT, MCP + "receipt_review.py"),
    ("yunda", "网点运营系统/寄方回单", "审核通过或不通过、回读", "后台操作，不通过须填原因，需同步本地状态与审计", AUDIT),
    ("yunda", "网点运营系统/派方回单", "派件回单管理单票定位",
     "仅查已打开的原页，派方回单未接入服务端查询。本次可见编辑与保存，未核实审核能力", FORMS),
    ("yunda", "网点运营系统/寄件运单查询", "读取快件跟踪签收图和寄件回单附件", "分别核对来源，查照片不产生签收", PHOTOS),
    ("yunda", "网点运营系统/调拨件确认", "查待接单、异常图片、罚款登记", "罚款仅人工，图片删除与罚款仅原页线索", PROCESSING),
    ("yunda", "网点运营系统/调拨件确认", SITE_SEARCH, SITE_LIMIT, MCP + "site_lookup.py"),
    ("yunda", "网点运营系统/调拨件确认", "插件接单、回读和通知", "特殊区域、自提或仓库提示可能加收时交人工", MONITORING),
    ("yunda", "网点运营系统/调拨件确认", "工作台逐票接单与回执查询", PICKUP_LIMIT, MCP + "service_pickup.py"),
    ("yunda", "报表系统/派件预报", "主单、扫描件数、时间及路由", "读取，预报不代表实际派送", SCRIPTS + "yunda_dispatch_forecast.py"),
    ("yunda", "问题件系统/问题件查询", "查询、详情、标已读、回复、附件", "标已读和回复会写平台", PROBLEMS),
    ("yunda", "问题件系统/问题件查询", "实时读取未回复问题件、按模板自动回复", AUTO_REPLY_LIMIT, CUSTOMER),
    ("yunda", "问题件系统/发布问题件", "已发布列表、发布、上传图片", "发布和上传会写平台", PROBLEMS),
    ("yunda", "快运工单系统/工单处理", "列表、正文、处理记录、插件接单和立即响应、响应后通知",
     "立即响应与首次回复分开，插件不做首次回复", MONITORING),
    ("yunda", "快运工单系统/催单", "待回复列表", "读取", MONITORING),
    ("yunda", "仲裁系统/仲裁查询", "按申报和处理时间核对仲裁列表、处理记录、图片、留言详情", "其他仲裁页面待核", PROCESSING),
    ("yunda", "财务管理/账户钱包/一级交易明细(运单号)", "新湘结账单按运单号读取逐票扣款、补扣和退款",
     "原站只读，制证由会计确认", PREPAY),
    ("yunda", "快运预付款系统/交易明细及汇总查询", "三个页签、列定义、明细下钻", "只读，资金操作仅人工", PREPAY),
    ("yunda", "快运预付款系统/分部预付款/账户余额(二级网点)", "查询网点余额", "只读，资金操作仅人工", PREPAY),
    ("best", "V5/微信扫码登录", "获取二维码、扫码状态、账号及站点核对、菜单可用性校验",
     "失效后人工重扫，菜单校验不能证明页面功能", RUNTIME + "session_best_adapter.py"),
    ("best", "V5/运单录入", "打开新版录单页、登录辅助、浏览器存储适配", "内嵌入口，正式开单仅人工", ENTRY),
    ("best", "V5/运单录入", "发站、默认产品、服务权限、自提及派送地址、异常区域、保价、费用试算",
     "只读测算，停发或无法唯一匹配时不报价", "agent/service_v2_plugins/quote_prices_v2/payload/best.py"),
    ("best", "V5/运单录入", DRAFT, "限运单录入子页，避开草稿箱，已有单号时停止，不提交", FORMS),
    ("best", "V5/开单列表", "按本站开单日期查询寄件，子单归集为主单",
     "只读，按天核对页数和站点，仅输出已核实范围", SCRIPTS + "best_send_waybills.py"),
    ("best", "V5/运单跟踪", "主子单轨迹、扫描记录、计费重量与到付金额、派送和首末扫描网点电话",
     "按单号和网点标识核实，只读，不支持独立关键词查站", SCRIPTS + "best_waybill_tracking.py"),
    ("best", "V5/运单跟踪", "按正式主单号比对收件资料、货物、件数、重量和体积",
     "仅核对本人提供的主单详情，字段遮蔽或冲突转人工，不凭轨迹认定开单", MCP + "best_order.py"),
    ("best", "V5/运单修改", "预填主单号、收件人姓名或手机更正预览、原值比对",
     "填号不回车，预览仅比对已打开的原单，不写修改框或保存", FORMS),
    ("best", "V5/运单补打", "按主单定位补打记录", "只查询，不生成面单、不打印或回写次数", FORMS),
    ("best", "V5/扫描综合查询", "在扫描查询子页核对主单、统计本页可见扫描行",
     "全部可见行须匹配，不代表全量，不登记扫描", FORMS),
    ("best", "V5/签收查询", "按主单定位、读取可见签收状态和件数",
     "只读，缺失件数不补零，不登记签收", FORMS),
    ("best", "V5/签收查询", "联查指定的扫描、签收和回单页，核对件数与最新轨迹",
     "只查指定主单及已打开的空结果页，页内状态不能代替交付凭证", "agent/scripts/boyi_mcp_page_checks.py"),
    ("best", "V5/回单管理", "按主单定位、读取可见回单状态和张数",
     "只读，不证明图片有效，不上传或审核", FORMS),
    ("best", "V5/本公司问题件处理", "在“我是接收方”和“我是登记方”子页分别核对单票可见行及状态",
     "仅核对本页，不读取全量收件箱，不回复或确认处理", FORMS),
)

# Each entry maps a reviewed operation family to its parent page for desk research.
# Auxiliary dialogs are not extra menu pages.
FAMILIES = {
    "ronghui": {
        "problem": "客服管理/收到问题件查询",
        "work_order": "客服管理/工单管理/工单接收方查询",
        "complaint_against": "投诉管理/被投诉方查询",
        "complaint_filed": "投诉管理/投诉方登记",
        "appeal": "投诉管理/申诉登记",
        "order": "运单管理/订单管理",
        "pickup": "运单管理/网点代取件业务",
        "site": "客服管理/收到问题件查询",
        "appeal_form": "投诉管理/申诉登记",
        "complaint_form": "投诉管理/投诉方登记",
    },
    "yunda": {
        "cssp": "快运工单系统/工单处理",
        "cssp_cui": "快运工单系统/催单",
        "transfer": "网点运营系统/调拨件确认",
        "arbitration": "仲裁系统/仲裁查询",
        "arbitration_form": "仲裁系统/仲裁查询",
        "problem": "问题件系统/问题件查询",
        "site": "网点运营系统/调拨件确认",
    },
}
LABELS = {
    "mark_seen": "标已查看", "forward": "转发", "respond": "响应", "finish": "完结", "urge": "催工单",
    "appeal": "申诉", "reply": "回复", "create": "新增", "update": "修改", "cancel": "取消", "claim": "理赔",
    "delete": "删除", "revoke": "撤销", "accept": "接单", "prompt_resp": "立即响应", "first_reply": "首次回复",
    "reply_handling": "回复处理", "statement": "结单", "extend": "延长时效", "turn_site": "转站点",
    "appoint": "转人员", "receive": "普通接单", "urgent_receive": "加急接单", "receive_all": "整池接单",
    "transfer": "转单", "abnormal": "异常登记", "delay": "延迟发货", "job": "转业务员", "message": "留言",
    "redeclare": "继续申报", "contact": "联系人", "search": "查网点", "process_types": "处理类型",
    "bill": "查运单", "categories": "类别", "types": "类型", "type_info": "类型详情", "subjects": "附件科目",
    "existing": "查重", "czc_site": "操作场", "collars": "围板箱编号", "side_sites": "被投诉网点",
    "sites": "网点", "depts": "部门", "employees": "员工", "appeal_types": "申诉类型",
    "reply_often": "常用回复", "people": "人员", "salesman": "业务员", "detail": "详情",
    "modules": "模块", "duty_depts": "责任部门", "receive_count": "普通待接数量",
    "urgent_receive_count": "加急待接数量",
}


def registrations() -> list[dict]:
    """Read only literal keys and literal tuple expansions, never import or eval handlers."""
    tree = ast.parse((ROOT / ROUTES).read_text(encoding="utf-8"))
    result = []
    seen = set()
    for node in tree.body:
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        table = node.target.id
        if table not in {"PROCESS", "LOOKUP"}:
            continue
        if not isinstance(node.value, ast.Dict):
            raise ValueError("原页注册表结构变化，请核对清点器")
        for key, value in zip(node.value.keys, node.value.values, strict=True):
            if key is not None:
                entries = [ast.literal_eval(key)]
            elif isinstance(value, ast.DictComp) and len(value.generators) == 1:
                loop = value.generators[0]
                if (loop.ifs or not isinstance(loop.target, ast.Name) or not isinstance(value.key, ast.Tuple)
                        or len(value.key.elts) != 3 or not isinstance(value.key.elts[2], ast.Name)
                        or value.key.elts[2].id != loop.target.id):
                    raise ValueError("原页操作生成式变化，请核对清点器")
                platform, kind = map(ast.literal_eval, value.key.elts[:2])
                entries = [(platform, kind, operation) for operation in ast.literal_eval(loop.iter)]
            else:
                raise ValueError("原页操作注册方式变化，请核对清点器")
            for platform, kind, operation in entries:
                identity = table, platform, kind, operation
                if identity in seen or kind not in FAMILIES.get(platform, {}) or operation not in LABELS:
                    raise ValueError("原页操作重复或缺少映射，请核对清点器")
                seen.add(identity)
                result.append(dict(platform=platform, path=FAMILIES[platform][kind], kind=kind,
                                   operation=operation, label=({"complaint_filed": "提交理赔材料", "cssp": "转至理赔"}[kind]
                                          if operation == "claim" else LABELS[operation]), table=table,
                                   source=ROUTES))
    if {row["table"] for row in result} != {"PROCESS", "LOOKUP"}:
        raise ValueError("原页注册表缺失")
    return result


def snapshot_pages() -> list[dict]:
    """Only extract curated menu and button lines. Never publish captured requests or records."""
    base = ROOT / "agent/tms_docs"
    index = (base / "tms_index.md").read_text(encoding="utf-8")
    result = []
    for group, filename, count in re.findall(
        r"^- \[([^\]]+)]\(\./([a-z_]+_management\.md)\)：叶子页 .(\d+). 个", index, re.M
    ):
        subgroups = {}
        for title, children in re.findall(r"^- `([^`]+)`：分组节点，下挂 (.+)$", index, re.M):
            for label in re.findall(r"\x60([^\x60]+)\x60", children):
                subgroups[label] = title
        source = base / filename
        text = source.read_text(encoding="utf-8")
        if "status: snapshot\n" not in text or "captured_at: 2026-03-25\n" not in text:
            raise ValueError("历史快照日期或类型有变化，请复核")
        pages = []
        for section in re.split(r"^### ", text, flags=re.M)[1:]:
            if "- 页面类型：分组节点" in section:
                continue
            path_match = re.search(r"^- 菜单路径：\x60([^\x60\n]+)\x60", section, re.M)
            if not path_match:
                raise ValueError("历史菜单路径缺失")
            parent, name = path_match[1].split(" / ")
            if parent != group:
                raise ValueError("历史菜单分组不匹配")
            path = "/".join(filter(None, (parent, subgroups.get(name), name)))
            labels = []
            for line in re.findall(r"^- (?:查询|保存类)按钮：(.+)$", section, re.M):
                labels.extend(re.findall(r"\x60([^\x60\n]{1,20})\x60", line))
            # Historical DOM scrapes also contain headings, prompts and status labels.
            pages.append(dict(platform="ronghui", path=path, hints=list(dict.fromkeys(labels)),
                              source=source.relative_to(ROOT).as_posix(), captured_at="2026-03-25"))
        if len(pages) != int(count):
            raise ValueError("历史快照页面计数与索引不符")
        result.extend(pages)
    if not result or len(result) != len({row["path"] for row in result}):
        raise ValueError("历史快照索引缺失或页面重复")
    return result


def _valid_label(text: object) -> bool:
    """Labels only, no page bodies, URLs, query strings, identifiers, HTML or newlines."""
    return (isinstance(text, str) and 0 < len(text) <= 80 and text.strip() == text
            and text.isprintable() and not re.search(
                r"[:：]//|www\.|\]\(|[\\@<>{}=#?\x60|]|\d{7}|[a-zA-Z0-9_]{32}|"
                r"cookie|bearer|token|authorization|password|sessionid|secret|credentials", text, re.I))


def _unique_object(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("证据含重复字段")
    return obj


def load_evidence(path: Path) -> tuple[datetime, list[dict]]:
    """The MCP catalog accepts only the original menu and visible-control format."""
    return _read_capture(path, notes=False)


def _capture_json(path: Path) -> dict:
    # Bound and validate the path *before* opening a candidate.
    for candidate in (path, path.resolve()):
        if (candidate.suffix.lower() != ".json" or any(
                re.search(r"^\.env|^\.ssh$|credential|secret|private.?key|token|cookie|auth.?state|session.?state",
                          part, re.I) for part in candidate.parts)):
            raise ValueError("仅接收脱敏菜单 JSON")
    if not path.is_file() or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("证据文件不存在或过大")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)


def _capture_time(value: str) -> datetime:
    if not isinstance(value, str):
        raise ValueError("缺少采集时间")
    stamp = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
    if stamp.utcoffset() is None:
        raise ValueError("采集时间必须带时区")
    return stamp


def _read_capture(path: Path, *, notes: bool) -> tuple[datetime, list[dict]]:
    data = _capture_json(path)
    key = "notes" if notes else "pages"
    if not isinstance(data, dict) or set(data) != {"captured_at", key}:
        raise ValueError("证据缺少时间或页面")
    stamp = _capture_time(data["captured_at"])
    if not isinstance(data[key], list) or not data[key]:
        raise ValueError("证据必须有带时区的采集时间和至少一页菜单")
    fields = ("disabled", "template_actions") if notes else ("actions",)
    optional = {"entry"} if notes else {"complete", "entry"}
    for row in data[key]:
        if not isinstance(row, dict) or set(row) - optional != {"platform", "scope", "path", *fields}:
            raise ValueError("证据页面字段不符")
        if ("entry" in row and (not isinstance(row["entry"], str) or not re.fullmatch(r"e[1-9][0-9]{0,3}", row["entry"]))):
            raise ValueError("同名页面仅接受合成入口编号")
        if (not isinstance(row["platform"], str) or row["platform"] not in PLATFORMS
                or not isinstance(row["scope"], str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", row["scope"])
                or not _valid_label(row["scope"]) or not isinstance(row.get("complete", False), bool)
                or not isinstance(row["path"], list) or not 1 <= len(row["path"]) <= 20
                or not all(isinstance(row[k], list) and all(map(_valid_label, row[k])) for k in ("path", *fields))):
            raise ValueError("仅接受脱敏账号代号、菜单路径及按钮名称")
    return stamp, data[key]


def _page_key(row: dict) -> tuple:
    return row["platform"], row["scope"], tuple(row["path"]), row.get("entry", "")


def _attach_notes(observed: list[dict], notes: Path) -> None:
    """Never feed template-only labels to visible actions, phase matching or the MCP catalog."""
    stamp, rows = _read_capture(notes, notes=True)
    candidates = {_page_key(row): row for row in observed if row["captured_at"] == stamp.isoformat()}
    for note in rows:
        page = candidates.pop(_page_key(note), None)
        if page is None or not set(note["disabled"]) <= set(page["actions"]):
            raise ValueError("补充记录须唯一匹配同批入口，禁用标签须来自该页实见控件")
        page["disabled"] = list(dict.fromkeys(note["disabled"]))
        page["template_actions"] = list(dict.fromkeys(note["template_actions"]))


# Account controls are a later, read-only observation. They never change the MCP menu or its actions.
RH_LIMITS = frozenset({"录入可能领号", "外部系统未加载", "页面未就绪", "页面遮挡", "部分控件未识别",
                       "页面提示", "原站拒绝访问", "部分资源未加载", "初始化读取受限", "同名按钮状态不同"})


def _attach_ronghui_controls(observed: list[dict], path: Path) -> dict:
    data = _capture_json(path)
    if not isinstance(data, dict) or set(data) != {"menu_captured_at", "checks"}:
        raise ValueError("融辉复查文件格式不符")
    stamp = _capture_time(data["menu_captured_at"])
    if not isinstance(data["checks"], list) or not data["checks"]:
        raise ValueError("缺少融辉复查明细")
    pages = [r for r in observed if r["platform"] == "ronghui"]
    if any(r["entry"] or r["captured_at"] != stamp.isoformat() for r in pages):
        raise ValueError("融辉复查仅匹配同批次、账号内路径唯一的菜单")
    remaining = {(r["scope"], r["path_id"]): r for r in pages}
    lists = ("visible", "disabled", "hidden", "obscured", "limits")
    fields = {"scope", "path_id", "checked_at", *lists}
    for item in data["checks"]:
        if not isinstance(item, dict) or set(item) - {"content_only"} != fields or not all(
            isinstance(item[k], str) for k in ("scope", "path_id")
        ):
            raise ValueError("融辉复查字段不符")
        page = remaining.pop((item["scope"], item["path_id"]), None)
        checked_at = _capture_time(item["checked_at"])
        if page is None or checked_at < stamp:
            raise ValueError("融辉复查账号、路径或时间不匹配")
        for key in lists:
            values = item[key]
            if not isinstance(values, list) or not all(map(_valid_label, values)) or len(set(values)) != len(values):
                raise ValueError("融辉复查只能记录去重的脱敏标签")
        visible, disabled, hidden, obscured, limits = (set(item[k]) for k in lists)
        no_page = limits & {"录入可能领号", "外部系统未加载", "原站拒绝访问"}
        content_only = item.get("content_only", False)
        if (not isinstance(content_only, bool) or (content_only and any(item[k] for k in lists))
                or disabled - visible or visible & hidden or (visible | hidden) & obscured or limits - RH_LIMITS
                or (obscured and "页面遮挡" not in limits)
                or (no_page and (visible or hidden or obscured or len(limits) != 1))
                or ("录入可能领号" in limits and page["path"][-1] != "运单录入")
                or (not visible and not limits and not content_only)):
            raise ValueError("融辉控件状态与复查说明不符")
        page["control_check"] = {k: item[k] for k in ("checked_at", *lists)}
        if content_only:
            page["control_check"]["content_only"] = True
    if remaining:
        raise ValueError("融辉复查未覆盖本批全部账号入口")
    return _ronghui_summary(pages)


def _button_state(check: dict) -> tuple[frozenset, frozenset]:
    return frozenset(check["visible"]), frozenset(check["disabled"])


def _ronghui_summary(pages: list[dict]) -> dict:
    by_scope = {}
    states = {}
    for row in pages:
        check = row["control_check"]
        by_scope.setdefault(row["scope"], {})[row["path_id"]] = check
        if not check["limits"]:
            states.setdefault(row["path_id"], set()).add(_button_state(check))
    coverage = Counter(k for records in by_scope.values() for k in records)
    accounts = {}
    for scope, records in by_scope.items():
        checks = list(records.values())
        skipped = sum("录入可能领号" in c["limits"] for c in checks)
        checked = sum(not c["limits"] for c in checks)
        accounts[scope] = dict(entries=len(checks), unique=sum(coverage[k] == 1 for k in records),
                               checked=checked, limited=len(checks) - checked - skipped, skipped=skipped,
                               labeled=sum(bool(c["visible"]) for c in checks),
                               **{key: sum(len(c[key]) for c in checks) for key in ("visible", "disabled", "hidden", "obscured")})
    pairs = []
    for left, right in combinations(by_scope, 2):
        a, b = by_scope[left], by_scope[right]
        shared = a.keys() & b.keys()
        comparable = [k for k in shared if not a[k]["limits"] and not b[k]["limits"]]
        pairs.append(dict(left=left, right=right, shared=len(shared), left_only=len(a) - len(shared),
                          right_only=len(b) - len(shared), compared=len(comparable),
                          different=sum(_button_state(a[k]) != _button_state(b[k]) for k in comparable)))
    # Bind the published comparison to the exact dated observations, even when totals stay the same.
    snapshot = json.dumps([pages[0]["captured_at"], by_scope], sort_keys=True, separators=(",", ":"))
    return dict(paths=len(coverage), common=sum(n == len(accounts) for n in coverage.values()),
                different_paths=sum(len(variants) > 1 for variants in states.values()),
                accounts=accounts, pairs=pairs, fingerprint=hashlib.sha256(snapshot.encode()).hexdigest())


# Fully qualified review leads from the menu comparison. Names alone never prove identity.
ALIASES = {
    (platform, tuple(observed.split("/"))): (platform, tuple(reference.split("/")))
    for platform, observed, reference in (
        ("ronghui", "客服管理/快件跟踪新", "客服管理/快件跟踪"),
        ("ronghui", "问题件管理/收到问题件查询", "客服管理/收到问题件查询"),
        ("ronghui", "问题件管理/登记问题件查询", "客服管理/登记问题件查询"),
        ("ronghui", "问题件管理/问题件录入", "客服管理/问题件录入"),
        ("ronghui", "客服管理/工单管理/工单接收方查询-工单裁定申诉", "客服管理/工单管理/工单接收方查询"),
        ("yunda", "运单管理/运单管理/运单录入", "网点运营系统/运单录入"),
        ("yunda", "运单管理/运单管理/寄件运单管理", "网点运营系统/寄件运单查询"),
        ("yunda", "运单管理/惠填仓管理/寄件填仓管理", "网点运营系统/寄件填仓"),
        # Previous inventory label for the same special_line source.
        ("yunda", "网点运营系统/专线", "网点运营系统/寄件填仓"),
        ("yunda", "运单管理/运单管理/面单补打", "网点运营系统/主单打印"),
        ("yunda", "运单管理/回单管理/寄件回单管理", "网点运营系统/寄方回单"),
        ("yunda", "运单管理/回单管理/派件回单管理", "网点运营系统/派方回单"),
        ("yunda", "运单管理/调拨件管理/调拨件确认", "网点运营系统/调拨件确认"),
        ("yunda", "报表管理/网点派件量预测/网点派件量预测主单表", "报表系统/派件预报"),
        ("yunda", "客服系统/快件跟踪", "网点运营系统/运单跟踪"),
        ("yunda", "客服系统/问题件查询", "问题件系统/问题件查询"),
        ("yunda", "客服系统/问题件发布", "问题件系统/发布问题件"),
        ("yunda", "客服系统/仲裁管理/仲裁查询", "仲裁系统/仲裁查询"),
        ("yunda", "财务管理/账户钱包/交易明细及汇总查询", "快运预付款系统/交易明细及汇总查询"),
        ("best", "基础服务/录单/运单录入", "V5/运单录入"),
        ("best", "基础服务/日常跟踪/开单列表", "V5/开单列表"),
        ("best", "基础服务/日常跟踪/快件跟踪查询", "V5/运单跟踪"),
        ("best", "基础服务/更改与退件/运单修改", "V5/运单修改"),
        ("best", "基础服务/其他/运单补打", "V5/运单补打"),
        ("best", "基础服务/派签/签收查询", "V5/签收查询"),
        ("best", "基础服务/其他/回单管理", "V5/回单管理"),
        ("best", "基础服务/扫描/扫描综合查询", "V5/扫描综合查询"),
        ("best", "考核与异常/其他/本公司问题件处理", "V5/本公司问题件处理"),
    )
}

# Reviewed aggregates and selected findings only. No per-account capture is shipped.
REVIEW_DATE = "2026-12-29"
RH_ROLES = {"scope1": "操作场", "scope2": "大祥站", "scope3": "大祥 S 站", "scope4": "自提部"}
RH_REVIEW = dict(
    paths=127, common=34, different_paths=18,
    accounts={
        "scope1": dict(entries=59, unique=16, checked=58, limited=1, skipped=0,
                       labeled=58, visible=226, disabled=0, hidden=109, obscured=7),
        "scope2": dict(entries=108, unique=1, checked=105, limited=2, skipped=1,
                       labeled=104, visible=384, disabled=0, hidden=174, obscured=7),
        "scope3": dict(entries=107, unique=0, checked=104, limited=2, skipped=1,
                       labeled=104, visible=389, disabled=0, hidden=175, obscured=7),
        "scope4": dict(entries=63, unique=3, checked=61, limited=2, skipped=0,
                       labeled=61, visible=206, disabled=0, hidden=118, obscured=7),
    },
    pairs=[
        dict(left="scope1", right="scope2", shared=43, left_only=16, right_only=65, compared=42, different=9),
        dict(left="scope1", right="scope3", shared=43, left_only=16, right_only=64, compared=42, different=8),
        dict(left="scope1", right="scope4", shared=34, left_only=25, right_only=29, compared=33, different=7),
        dict(left="scope2", right="scope3", shared=107, left_only=1, right_only=0, compared=104, different=4),
        dict(left="scope2", right="scope4", shared=60, left_only=48, right_only=3, compared=58, different=10),
        dict(left="scope3", right="scope4", shared=60, left_only=47, right_only=3, compared=58, different=8),
    ],
    fingerprint="31c88e089225846dc31b48f73baebf31bbaeb499fb29bee92d079a831334def7",
)

RH_FINDINGS = [
    "### 四个账号的主要区别",
    "",
    "- **操作场**独有中心运单查询、中心主面单打印、分拣清单和装卸车任务等入口。交接任务管理中的“代打卡”、"
    "有到未发查询和有发未到查询中的“导出”仅在操作场可见。寄件运单查询、派件运单查询和发件清单显示“导出-加密”，"
    "两个网点的对应页面显示“导出”。",
    "- **大祥站**比**大祥 S 站**多“新开网点须知”，该说明页未见按钮。两站可比较的共同页面中，大祥 S 站在回单查询多“重置”，"
    "在围板箱管理、预付款充值申请多“导出”，在客户资料多“下载导入模板”和“批量导入”。",
    "- **自提部**独有数据修改记录查询、留仓扫描和到付款查询结果。未列寄件运单查询和运单录入。"
    "派方回单查询、申诉登记显示“导出”，两个网点均未见。到件清单和代收货款查询结果则是两个网点有“导出”，自提部未见。",
    "- **预付款与结算**方面，预付款账户管理在自提部只见“查询”，两个网点还显示“修改”和“平账”。"
    "网商结算账户维护中的“查子户余额”也只在两个网点可见。",
    "- **员工管理**中，只有两个网点显示“删除”。操作场和两个网点均显示“新增”“重置密码”“账号解锁”和“导出”，自提部未见。"
    "无头件认领的“导出”则在操作场和自提部可见，两个网点均未见。",
    "",
    "本轮在 2026-12-29 使用四个已登录的账号核对初始界面。受限的 7 个入口包含 3 个跳转外站的云呼系统和 4 个问题件录入。"
    "前者未跟随跳转，后者因初始化读取受限，提示层遮住操作区。两站的运单录入可能自动领号，均未打开。"
    "未按业务记录测试按钮，未调用打印组件。完整菜单、逐页标签和复查时间仅保存在本机。",
]

REVIEW_COUNTS = {
    "ronghui": dict(entries=[59, 108, 107, 63], paths=127, labeled=38, labels=130, disabled=0,
                    direct=72, candidates=20, historical=142, ambiguous=0, unmatched=103, templates=209, template_labels=825),
    "yunda": dict(entries=[135], paths=134, labeled=35, labels=165, disabled=10,
                  direct=3, candidates=12, historical=0, ambiguous=2, unmatched=118, templates=0, template_labels=0),
    "best": dict(entries=[122], paths=122, labeled=22, labels=73, disabled=24,
                 direct=0, candidates=9, historical=0, ambiguous=0, unmatched=113, templates=0, template_labels=0),
}

# Platform, actual menu path, selected labels and the limit shown alongside them.
REVIEW_SAMPLES = (
    ("ronghui", "运单管理/寄件运单查询", "查询、导出、查询测试、通知放货", "通知放货涉及货权。查询测试的行为待核"),
    ("ronghui", "运单管理/运单基础资料修改", "查询、删除、编辑", "原页出现写入入口，工作台仅预览单项更正"),
    ("ronghui", "运单管理/订单管理", "揽收、接单、撤销登记、重推、取消申请", "接单受授权及收费条件限制"),
    ("ronghui", "运单管理/网点代取件业务", "新增、编辑、撤销、打印面单、打印预览", "需分清预览、出纸和状态变更"),
    ("ronghui", "运单管理/主面单打印", "查询、打印面单、打印预览", "模板另有测试新打印，本次界面未见"),
    ("ronghui", "运单管理/电子标签打印", "打印面单、打印面单-预览", "与主面单打印和中心电子标签补打分列"),
    ("ronghui", "扫描管理/交接任务管理", "查询、新增加班任务、导出", "新增任务的前置条件待核"),
    ("ronghui", "扫描管理/到件预报查询", "查询、到件、导出", "到件登记可能修改状态"),
    ("ronghui", "回单管理/寄方回单跟踪", "登记、审核、导出", "独立审核需另行授权"),
    ("ronghui", "回单管理/派方回单处理", "登记、开单、导出", "此处开单属于回单流程，须人工处理"),
    ("yunda", "运单管理/运单管理/寄件运单管理", "编辑、保存、删除、打印电子面单", "编辑和保存当时禁用，另见主单、子单、三联单及回单、回箱标签打印"),
    ("yunda", "运单管理/惠填仓管理/寄件填仓管理", "查询、导出、打印主单、打印子单、打印三联单、打印回单标签、打印回箱标签",
     "对应寄件填仓列表。填仓打印仍待验收"),
    ("yunda", "运单管理/运单管理/面单补打", "打印主单、打印子单、打印三联单、打印回单标签、打印回箱标签、电子回单上传",
     "所列按钮当时均禁用，未点选运单"),
    ("yunda", "运单管理/运单管理/批量开单查询", "下载模板、导入、打印子单、打印电子面单、上传、编辑、删除",
     "复查补见下载模板。未下载、导入、选单或打印"),
    ("yunda", "运单管理/运单管理/签收单打印", "查询、打印、清空", "仅作为打印线索"),
    ("yunda", "运单管理/调拨件管理/调拨件确认", "接单、确认开单、异常登记、转单、延迟发货、转业务员", "接单与确认开单分开，正式开单由人操作"),
    ("yunda", "运单管理/回单管理/寄件回单管理", "签收确认、审核不通过、批量下载", "签收确认出现在回单页，不能据此认定货物已签收"),
    ("yunda", "运单管理/回单管理/派件回单管理", "查询、编辑、保存、导出、批量下载", "保存当时禁用。工作台仅在已打开的原页定位单号"),
    ("yunda", "运单管理/运单管理/派件运单管理", "查询、导出、清空", "与派件回单管理分属不同入口"),
    ("best", "基础服务/日常跟踪/开单列表", "清空、查询、发件、留仓", "关联 V5/开单列表。发件和留仓可能改变业务状态，须另核"),
    ("best", "基础服务/日常跟踪/综合查询", "开启安全查看、异步导出、打印寄件清单、显示寄件联、批量预览主单",
     "打印寄件清单、显示寄件联和批量预览主单当时禁用"),
    ("best", "基础服务/其他/运单补打", "批量打印主单、批量打印子单、批量打印主单和子单、打印标签", "所列按钮当时均禁用，工作台仅定位记录"),
    ("best", "基础服务/其他/回单管理", "打印寄出标签、打印返回标签、下载返回回单、下载寄出回单", "所列按钮当时均禁用，寄出和返回分开核对"),
    ("best", "基础服务/派签/派件列表", "查询、批量指派、批量打印", "批量指派和批量打印当时禁用"),
    ("best", "基础服务/派签/派件任务单", "查询、按运单号补打", "补打涉及出纸与平台计数"),
    ("best", "基础服务/更改与退件/更改单查询", "查询、查看详情、附件查看", "查看详情和附件查看当时禁用，与运单修改分开"),
    ("best", "考核与异常/投诉(新)/投诉查询", "查询、分配、导出当前页", "跨域页可读到控件，分配当时禁用，未验收投诉处理"),
)


# This is a review of the previous gaps, never a list of executable actions.
IMPLEMENTED = "已实现但遗漏"
NOT_IMPLEMENTED = "尚未实现"
PENDING = "待核实"
REVIEW_STATES = (IMPLEMENTED, NOT_IMPLEMENTED, PENDING)
MENU_REVIEW = Path(__file__).with_name("tms_menu_review.json")


def _path_id(platform: str, path: tuple[str, ...]) -> str:
    """Identify a reviewed path without publishing the per-account menu capture."""
    raw = json.dumps([platform, path], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _menu_review(mappings: list[dict]) -> tuple[list[dict], dict]:
    """Fail on duplicate assignments, stale implementation links and unknown statuses."""
    data = json.loads(MENU_REVIEW.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    if not isinstance(data, dict) or data.keys() != PLATFORMS.keys():
        raise ValueError("复核表的平台不完整")
    sources: dict[str, set[str]] = {}
    for row in mappings:
        key = _path_id(row["platform"], tuple(row["path"].split("/")))
        sources.setdefault(key, set()).add(row["source"])
    aliases = {_path_id(*key) for key in ALIASES}
    groups = []
    index = {}
    fields = {"topic", "status", "finding", "source", "paths"}
    for platform, reviews in data.items():
        if not isinstance(reviews, list) or not reviews:
            raise ValueError("平台缺少复核分组")
        for review in reviews:
            if not isinstance(review, dict) or set(review) not in (fields, fields | {"origin"}):
                raise ValueError("复核字段不符")
            paths = review["paths"]
            status, source = review["status"], review["source"]
            if (status not in REVIEW_STATES or not _valid_label(review["topic"]) or not _valid_label(review["finding"])
                    or not isinstance(source, str) or not re.fullmatch(r"(?:agent|shared)/[\w/]+\.(?:py|js)", source)
                    or not (ROOT / source).is_file() or not isinstance(paths, dict) or not paths):
                raise ValueError("复核结论或对照代码无效")
            # A page observation only describes the exact route inspected. It never supplies account controls.
            if "origin" in review and (not _valid_label(review["origin"]) or len(paths) != 1):
                raise ValueError("原站复查须按单一路径记录脱敏依据")
            detail = {k: v for k, v in review.items() if k != "paths"}
            for key, count in paths.items():
                if (not re.fullmatch("[0-9a-f]{64}", key) or key in index
                        or type(count) is not int or not 1 <= count <= len(REVIEW_COUNTS[platform]["entries"])):
                    raise ValueError("复核路径重复或入口数无效")
                if status == IMPLEMENTED:
                    if source not in sources.get(key, set()):
                        raise ValueError("已实现入口缺少同路径和同来源的业务映射")
                elif key in sources or key in aliases:
                    raise ValueError("复核结论与当前业务映射冲突")
                index[key] = (platform, detail, count)
            groups.append(dict(platform=platform, **detail, entries=sum(paths.values()), paths=len(paths)))
    return groups, index


def _implementation_totals(groups: list[dict]) -> dict:
    totals = {}
    for group in groups:
        counts = totals.setdefault(group["platform"], dict(entries=0, paths=0, **dict.fromkeys(REVIEW_STATES, 0)))
        counts["entries"] += group["entries"]
        counts["paths"] += group["paths"]
        counts[group["status"]] += group["entries"]
    return totals


def _observed_reviews(observed: list[dict]) -> dict:
    """Only count reviewed paths present in the supplied scopes, once per actual entry."""
    by_path = {}
    for row in observed:
        if row["implementation"]:
            group = by_path.setdefault(row["path_id"], dict(platform=row["platform"], paths=1, entries=0,
                                                             status=row["implementation"]["status"]))
            group["entries"] += 1
    return _implementation_totals(list(by_path.values()))


# Only reviewed menus and exact observed labels can point to these adapter clues.
YUNDA_PRINT_PAGES = {
    ("运单管理", "运单管理", "寄件运单管理"),
    ("运单管理", "运单管理", "面单补打"),
    ("运单管理", "惠填仓管理", "寄件填仓管理"),
    ("运单管理", "运单管理", "批量开单查询"),
}
YUNDA_PRINT_HINTS = {
    "打印主单": "网点运营系统/主单打印",
    "打印子单": "网点运营系统/子单打印",
    "打印三联单": "网点运营系统/三联单打印",
    "打印回单标签": "网点运营系统/回单标签",
}
SHIPPING_LISTS = {
    ("ronghui", ("运单管理", "寄件运单查询")),
    ("yunda", ("网点运营系统", "寄件运单查询")),
    ("yunda", ("网点运营系统", "寄件填仓")),
    ("best", ("V5", "开单列表")),
}

# Manual review hints only. Never turn menu text into executable permissions.
PRIORITY = {
    "开单": r"开单|录单|运单录入|订单转运单|运单登记",
    "寄件清单": None,  # Full paths only, including the reviewed aliases above.
    "修改": r"运单修改|更改单|运单调整|运单基础资料修改|寄件运单管理|改单|编辑|提交修改",
    "打印": r"打印|补打|面单重打",
    "签收": r"签收|签单|派签",
    "回单": r"回单|回执",
}
READ = "只读候选"
CHECK = "副作用待核"
HUMAN = "保留人工"
FUNDS = re.compile(r"财务|付款|支付|收款|现金|费用|扣款|退款|代收|到付|调价|调账|充值|提现|结算|赔付|理赔|罚款|运费|派费|定价|赔偿|金额|返款|绑卡|扣费|返利|钱包|收钱")


def review_label(path: tuple[str, ...], label: str) -> dict:
    """One cautious review hint per observed control. This does not validate the operation."""
    context = "/".join(path)
    if FUNDS.search(context + "/" + label):
        category, reason = HUMAN, "涉及资金或财务页面，交人工处理"
    elif label in {"查询", "搜索", "检索", "测算", "批量测算", "试算"}:
        category, reason = READ, "核实查询或试算不会标已读、落库或计费"
    elif re.search(r"开单|下单|一键录单|订单转运单|确认价格|领取运单号|获取电子单号|上传并打印|上传服务器", label) or (
        re.search(r"录单|运单录入|开单|运单登记", context)
        and re.search(r"上传|保存|提交|确认|揽收|导入|打印", label)
    ):
        category, reason = HUMAN, "可能生成正式运单、领号或触发费用"
    elif re.search(r"提交修改|修改提交|取消发货|作废|取消订单|通知放货", label) or (
        label in {"保存", "删除"} and re.search(r"运单|录单|开单|订单", context)
    ):
        category, reason = HUMAN, "确认是否改变价格、货权或正式运单状态"
    elif re.search(r"打印|补打", label):
        category, reason = CHECK, "区分预览、出纸与平台计数，未知结果不重打"
    elif re.search(r"下载|导出", label):
        category, reason = CHECK, "核对数据范围、脱敏与导出任务"
    else:
        category, reason = CHECK, "需核实状态变化、当前账号权限和回读依据"
    return {"label": label, "review": category, "reason": reason}


def _capabilities(platform: str) -> dict[str, str]:
    limits = {
        "开单": "prepare_form_transfer 预填、修订已打开的原页草稿或核对显示价。核价和提交仍由人操作。",
        "寄件清单": "review_shipping_day 按授权账号和开单日核对清单，不执行发件、留仓或开单。",
        "修改": "prepare_waybill_lookup 定位原单，收件人姓名或手机更正只做隔离预览和原值比对，不提交。",
        "打印": "inspect_print_label 查已入库寄件面单可生成性，precheck_waybill_print 核对首打和补打。无出纸或回写权限",
        "签收": "query_tracking 查轨迹，query_delivery_photos 查图片数量。不能据此签收",
        "回单": "query_receipts 查寄件回单，precheck_receipt 核对完整结果。无上传或审核权限。",
    }
    if platform == "ronghui":
        limits["开单"] += "勿自动打开或重载融辉录入页，可能真实领号。"
        limits["打印"] = "授权门店可首打已同步主单客户联或司机已申请的签收联。核实原站计数、设备和款项，不补打"
        limits["签收"] = "大祥 S 站可用 inspect_delivery_proof 检查司机原始凭证，符合条件后 process_delivery_proof 上送正常交付"
        limits["回单"] = ("query_receipts 查寄件和派件回单，precheck_receipt 核对完整结果。"
                        "正常签收可随附原图，可独立核验并归档已完成回单，无独立审核权限。")
    if platform == "yunda":
        limits["回单"] += "派件回单管理仅能在已打开的原页定位单号。"
    if platform == "best":
        limits["修改"] += "百世改单只填单号，不回车查询。"
        limits["打印"] = "只在运单补打页定位主单，未接通原站面单生成、打印预检或出纸"
        limits["签收"] = "review_best_delivery 核对主单轨迹、可见状态与件数，不登记签收"
        limits["回单"] = "原页可定位单号并核对可见状态和张数。百世回单服务端查询、预检、上传和审核均未接通"
    return limits


def _title(row: dict) -> str:
    return " / ".join(row["path"]) + (f" ({row['entry']})" if row["entry"] else "")


def _review_summary(row: dict) -> str:
    groups = []
    for category in (HUMAN, CHECK, READ):
        labels = [item["label"] + ("（禁用）" if item["label"] in row["disabled"] else "")
                  for item in row["reviews"] if item["review"] == category]
        if labels:
            groups.append(f"**{category}** " + "、".join(labels))
    return "<br>".join(groups) or ("未见按钮" if row["complete"] else "待核")


def phase_rows(observed: list[dict], platform: str, scope: str, phase: str) -> list[dict]:
    """Find menu leads for manual review without inferring execution permissions."""
    pattern = PRIORITY[phase]
    matches = []
    for row in observed:
        if (row["platform"], row["scope"]) != (platform, scope):
            continue
        if re.search(r"财务|报表|监控|看板|统计|质量控制台", "/".join(row["path"])):
            continue
        if phase == "寄件清单":
            key = platform, tuple(row["path"])
            if not row.get("entry") and ALIASES.get(key, key) in SHIPPING_LISTS:
                matches.append(row)
            continue
        # Lists of issued bills and receipt orders are not new shipments.
        if phase == "开单" and ("回单" in row["path"][-1] or row["path"][-1] in {"开单列表", "批量开单查询"}):
            continue
        if phase == "修改" and not re.search(r"运单|改单|录单|开单|更改", row["path"][-1]):
            continue
        if phase == "签收" and re.search(r"打印|回单", row["path"][-1]):
            continue
        if re.search(pattern, row["path"][-1]):
            matches.append(row)
        else:
            relevant = [a for a in row["reviews"] if re.search(pattern, a["label"])
                        and not (phase == "签收" and "打印" in a["label"])]
            if relevant:
                if phase == "修改":
                    relevant.extend(a for a in row["reviews"] if a["label"] in {"保存", "删除"})
                matches.append({**row, "reviews": relevant})
    return matches


def priority_rows(observed: list[dict]) -> list[str]:
    """Match navigation hints to the transport scope. No name-based execution grant."""
    output = ["", "### 优先运输流程的实际菜单、已见控件与 MCP 限制", "",
              "当前 [MCP 工具目录](../agent/agent/boyi_mcp/server.py)支持离线预检，本地还可检索菜单和生成人工交接资料。"
              "轨迹、签收及回单图片数量、回单列表、面单可生成性四项查询只在部署后的私网 HTTP 服务上按授权可用。"
              "**菜单清单不授予写权限**。融辉客户联和签收联首打、司机签收与派方回单须单独部署及授权。"
              "寄件清单按完整路径筛选，其余环节按末级菜单与控件文字筛选，每页只列与该环节相关的线索，不表示所有按钮都已加载。"
              "财务页、监控和统计报表请查下方完整表。", "",
              "**保留人工** 表示可能涉及资金、收费、货权或正式开单，须先交人工处理。"
              "**副作用待核** 包括导出、打印、提交及性质未明的操作。"
              "**只读候选** 仍须核实后台没有写入、标已读或计费。"
              "三类标注仅供人工复核，不能按名称开放执行。", "",
              "录入页的上传、保存或上传并打印可能同时生成正式运单，统一交人工。只打印已存在的有效运单。"]
    for platform, scope in sorted({(row["platform"], row["scope"]) for row in observed}):
        output.extend(["", f"#### {PLATFORMS[platform]} · {scope}", "",
                       "| 环节 | 实采菜单与子页 | 已见控件及初审 | MCP 可以做到哪一步 |", "|---|---|---|---|"])
        limits = _capabilities(platform)
        for phase in PRIORITY:
            matches = phase_rows(observed, platform, scope, phase)
            if not matches:
                output.append(f"| {phase} | 本次未见匹配入口 | 待核 | {limits[phase]} |")
            matches.sort(key=lambda row: (row["path"][-1] not in {"运单录入", "运单修改", "签收录入"},
                                           not row["reviews"]))
            for index, row in enumerate(matches):
                output.append(f"| {phase} | {_title(row)} | {_review_summary(row)} | "
                              f"{limits[phase] if index == 0 else '同一环节限制相同'} |")
    return output


def _verify_review_coverage(observed: list[dict], by_id: dict) -> None:
    """Check the original cohort without applying the dated counts to partial or new captures."""
    expected = {key: count for key, (_, _, count) in by_id.items()}
    actual = Counter(row["path_id"] for row in observed if row["implementation"])
    if actual != expected or any(r["match"] == "未映射路径" and not r["implementation"] for r in observed):
        raise ValueError("复核表与实采路径或入口数不一致")


def build_inventory(evidence: list[Path] | None = None, *, control_notes: Path | None = None,
                    verify_review: bool = False, ronghui_controls: Path | None = None) -> dict:
    rows = []
    for platform, path, operations, boundary, source in MAPPINGS:
        if not (ROOT / source).is_file():
            raise ValueError("清点依据已移动或缺失")
        rows.append(dict(platform=platform, path=path, actions=operations.split("、"),
                         boundary=boundary, source=source))
    groups, by_id = _menu_review(rows)
    routes, historical = registrations(), snapshot_pages()
    current = {(row["platform"], tuple(row["path"].split("/"))) for row in rows + routes}
    past = {(row["platform"], tuple(row["path"].split("/"))) for row in historical}
    actual = []
    # Never infer a permission from a similar-looking label or union the rights of accounts.
    scopes: dict[tuple, dict[tuple, set[str]]] = {}
    for file in evidence or []:
        stamp, pages = load_evidence(file)
        for row in pages:
            platform, scope, path = row["platform"], row["scope"], tuple(row["path"])
            entries = scopes.setdefault((platform, scope), {}).setdefault(path, set())
            entry = row.get("entry", "")
            if entry in entries or (entries and (not entry or "" in entries)):
                raise ValueError("同一账号的菜单路径重复，需核实同名入口")
            entries.add(entry)
            key = platform, path
            if entry:
                match = "同名入口待核"
            elif key in current:
                match = "同路径有代码线索"
            elif ALIASES.get(key) in current:
                match = "候选关联 · " + "/".join(ALIASES[key][1])
            elif key in past:
                match = "仅历史同路径"
            else:
                match = "未映射路径"
            path_id = _path_id(platform, path)
            reviewed_platform, implementation, _ = by_id.get(path_id, (None, None, None))
            if entry or reviewed_platform != platform:
                implementation = None
            actions = list(dict.fromkeys(row["actions"]))
            hints = {}
            if not entry and platform == "yunda" and path in YUNDA_PRINT_PAGES:
                hints = {label: YUNDA_PRINT_HINTS[label] for label in actions if label in YUNDA_PRINT_HINTS}
            actual.append(dict(platform=platform, scope=scope, path=list(path), entry=entry, match=match,
                               path_id=path_id, implementation=implementation,
                               control_hints=hints, disabled=[], template_actions=[],
                               actions=actions, reviews=[review_label(path, label) for label in actions],
                               complete=row.get("complete", False),
                               captured_at=stamp.isoformat()))
    actual.sort(key=lambda item: (item["platform"], item["scope"], item["path"], item["entry"]))
    if verify_review:
        _verify_review_coverage(actual, by_id)
    if control_notes:
        _attach_notes(actual, control_notes)
    comparison = _attach_ronghui_controls(actual, ronghui_controls) if ronghui_controls else {}
    if verify_review and comparison and comparison != RH_REVIEW:
        raise ValueError("融辉账号、按钮记录或统计与本次复查不一致")
    gaps = []
    for (platform, scope), paths in sorted(scopes.items()):
        missing = sorted(path for system, path in current | past if system == platform and path not in paths)
        records = [r for r in actual if (r["platform"], r["scope"]) == (platform, scope)]
        gaps.append(dict(platform=platform, scope=scope, observed=len(records),
                         pages_with_labels=sum(bool(r["actions"]) for r in records),
                         labels=sum(len(r["actions"]) for r in records),
                         buttons_unverified=sum(not r["complete"] for r in records),
                         pages_with_templates=sum(bool(r["template_actions"]) for r in records),
                         template_labels=sum(len(r["template_actions"]) for r in records),
                         disabled_labels=sum(len(r["disabled"]) for r in records),
                         ambiguous=sum(r["match"] == "同名入口待核" for r in records),
                         unmatched=sum(r["match"] == "未映射路径" for r in records),
                         absent_hints=[list(path) for path in missing]))
    return {"mappings": rows, "registered": routes, "historical": historical,
            "reference_review": {"date": REVIEW_DATE, "counts": REVIEW_COUNTS, "samples": REVIEW_SAMPLES,
                                 "groups": groups, "implementation_summary": _implementation_totals(groups),
                                 "ronghui_controls": RH_REVIEW},
            "ronghui_controls": comparison, "implementation_summary": _observed_reviews(actual),
            "summary": _summarize(actual, gaps),
            "observed": actual, "gaps": gaps, "platforms_without_evidence": [
                p for p in PLATFORMS if not any(r["platform"] == p for r in actual)]}


def _summarize(observed: list[dict], gaps: list[dict]) -> dict:
    """Compute the same aggregates as the dated review without substituting it for new evidence."""
    result = {}
    for platform in PLATFORMS:
        scopes = [r for r in gaps if r["platform"] == platform]
        if not scopes:
            continue
        pages = [r for r in observed if r["platform"] == platform]
        result[platform] = dict(
            entries=[s["observed"] for s in scopes], paths=len({tuple(r["path"]) for r in pages}),
            labeled=sum(s["pages_with_labels"] for s in scopes), labels=sum(s["labels"] for s in scopes),
            disabled=sum(s["disabled_labels"] for s in scopes),
            direct=sum(r["match"] == "同路径有代码线索" for r in pages),
            candidates=sum(r["match"].startswith("候选关联") for r in pages),
            historical=sum(r["match"] == "仅历史同路径" for r in pages),
            ambiguous=sum(s["ambiguous"] for s in scopes), unmatched=sum(s["unmatched"] for s in scopes),
            templates=sum(s["pages_with_templates"] for s in scopes),
            template_labels=sum(s["template_labels"] for s in scopes),
        )
    return result


def _control_cell(check: dict | None) -> str:
    if check is None:
        return "未列菜单"
    if check.get("content_only"):
        return "说明页，未见按钮"
    lines = []
    if check["limits"]:
        lines.append("**" + "、".join(check["limits"]) + "**")
    if check["visible"]:
        lines.append("、".join(a + ("（禁用）" if a in check["disabled"] else "") for a in check["visible"]))
    for key, label in (("hidden", "隐藏"), ("obscured", "被遮挡")):
        if check[key]:
            lines.append(label + "　" + "、".join(check[key]))
    return "<br>".join(lines)


def _ronghui_rows(summary: dict, observed: list[dict] | None = None) -> list[str]:
    if not summary:
        return []
    accounts = summary["accounts"]
    # Synthetic account numbers are only meaningful within their own capture.
    names = {k: k for k in accounts}
    if summary == RH_REVIEW:
        names = {k: RH_ROLES[k] if observed is None else f"{RH_ROLES[k]}（{k}）" for k in accounts}
    totals = Counter()
    for counts in accounts.values():
        totals.update(counts)
    out = ["## 融辉账号的菜单与按钮差异", "",
           f"共核对 {len(accounts)} 个账号的 {totals['entries']} 个入口。按完整路径合并后有 {summary['paths']} 个菜单，"
           f"其中 {summary['common']} 个出现在所有受查账号中。"
           "对照范围为登录后打开页面时的初始界面。未选中业务记录，未测试保存、审核、打印等操作。"
           "菜单未列、按钮隐藏或禁用不能证明服务端拒绝操作，按钮可见也不代表获准执行。", "",
           "| 账号 | 菜单入口 | 仅此账号 | 已查看 | 受限 | 跳过 | 有可见按钮的入口 | 可见标签 | 其中禁用 | 隐藏标签 | 被遮挡标签 |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for scope, c in accounts.items():
        out.append(f"| {names[scope]} | {c['entries']} | {c['unique']} | {c['checked']} | {c['limited']} | "
                   f"{c['skipped']} | {c['labeled']} | {c['visible']} | {c['disabled']} | {c['hidden']} | {c['obscured']} |")
    out += [f"| 合计 | {totals['entries']} | {totals['unique']} | {totals['checked']} | {totals['limited']} | "
            f"{totals['skipped']} | {totals['labeled']} | {totals['visible']} | {totals['disabled']} | "
            f"{totals['hidden']} | {totals['obscured']} |", "",
            "已查看、受限和跳过三列合计为菜单入口数。已查看仅表示能核对初始界面，受限页仍记录实际看到的按钮。"
            "每个入口按标签去重。隐藏标签来自已渲染但初始界面未显示的控件，包括其他页签、弹窗和首屏以外的控件。"
            "被提示层遮挡的标签单列。隐藏和被遮挡的标签均不计入可见数。", ""]
    if summary["pairs"]:
        out += ["| 账号甲 | 账号乙 | 仅甲 | 仅乙 | 共同菜单 | 可比较 | 可见按钮或禁用状态不同 | 暂不比较 |",
                "|---|---|---:|---:|---:|---:|---:|---:|"]
        for pair in summary["pairs"]:
            out.append(f"| {names[pair['left']]} | {names[pair['right']]} | {pair['left_only']} | "
                       f"{pair['right_only']} | {pair['shared']} | {pair['compared']} | {pair['different']} | "
                       f"{pair['shared'] - pair['compared']} |")
        out += ["", "共同菜单中，双方都已查看的入口按可见标签和禁用状态比较。标签顺序和隐藏区差异不计入。"
                f"受限或跳过的入口暂不比较。按完整路径去重后，共 {summary['different_paths']} 个菜单在不同账号间存在按钮差异。", ""]
    if summary == RH_REVIEW:
        out += RH_FINDINGS + [""]
    if observed is None:
        return out
    pages = {}
    for row in observed:
        if "control_check" in row:
            pages.setdefault(tuple(row["path"]), {})[row["scope"]] = row["control_check"]
    parts = {"同一菜单的按钮有差异": [], "仅部分账号列出的菜单": [], "其余共同菜单": []}
    for path, checks in sorted(pages.items()):
        states = {_button_state(c) for c in checks.values() if not c["limits"]}
        title = ("同一菜单的按钮有差异" if len(states) > 1 else
                 "仅部分账号列出的菜单" if len(checks) < len(accounts) else "其余共同菜单")
        cells = [_control_cell(checks.get(scope)) for scope in accounts]
        parts[title].append("| " + " | ".join([" / ".join(path), *cells]) + " |")
    out += ["下表每条路径只列一次。复查时间见 JSON 中的 `control_check.checked_at`。"
            "后文的菜单、模板与控件初审保留首批记录。复查结果不改变 MCP 的执行权限。", ""]
    for title, items in parts.items():
        if items:
            out += [f"### {title}（{len(items)} 条）", "", "| 完整菜单路径 | " + " | ".join(names.values()) + " |",
                    "|---|" + "---|" * len(accounts), *items, ""]
    return out


def _origin_rows(groups: list[dict]) -> list[str]:
    """Keep the follow-up observations separate from the original per-account control counts."""
    checked = [g for g in groups if "origin" in g]
    if not checked:
        return []
    counts = Counter()
    for group in checked:
        counts[group["status"]] += group["entries"]
    out = ["", "#### 原站与代码逐项对照", "",
           f"上轮待核实的 {sum(counts.values())} 个入口对应 {len(checked)} 条路径。"
           f"本次确认已实现但遗漏 {counts[IMPLEMENTED]} 个，尚未实现 {counts[NOT_IMPLEMENTED]} 个，"
           f"仍待核实 {counts[PENDING]} 个。以下结论已计入上表。", "",
           "上轮核对融辉各账号的菜单和页面模板，并在一个网点账号查看实际控件。韵达和百世核对已登录页面。"
           "融辉后续按账号复查初始界面，首批控件计数和下表的代码结论保持独立。未选择业务记录、提交、确认、导出或打印。", "",
           "| 平台 | 菜单 | 入口数 | 原站所见 | 实现结论 | 代码范围与依据 |",
           "|---|---|---:|---|---|---|"]
    for g in checked:
        source = g["source"]
        out.append(f"| {PLATFORMS[g['platform']]} | {g['topic']} | {g['entries']} | {g['origin']} | "
                   f"{g['status']} | {g['finding']} [{Path(source).name}](../{source}) |")
    return out


def _implementation_rows(totals: dict, groups: list[dict] | None = None) -> list[str]:
    if not totals:
        return []
    entries = sum(c["entries"] for c in totals.values())
    paths = sum(c["paths"] for c in totals.values())
    count = {s: sum(c[s] for c in totals.values()) for s in REVIEW_STATES}
    scope = "上轮未映射的入口" if groups else "本批与复核表匹配的入口"
    out = ["", "### 菜单入口实现复核", "",
           f"{scope}共 {entries} 个，对应 {paths} 条不同的平台菜单路径。同一菜单在不同账号下分别计数。"
           "复核范围包括原站适配器、插件、工作台、浏览器脚本和相关测试。通用菜单展示、控件比对、代理转发及测试样例不能证明业务功能已接入。", "",
           "| 平台 | 入口数 | 不同路径 | 已实现但遗漏 | 尚未实现 | 待核实 |",
           "|---|---:|---:|---:|---:|---:|"]
    for platform, name in PLATFORMS.items():
        if platform in totals:
            c = totals[platform]
            out.append(f"| {name} | {c['entries']} | {c['paths']} | {c[IMPLEMENTED]} | {c[NOT_IMPLEMENTED]} | {c[PENDING]} |")
    out += [f"| 合计 | {entries} | {paths} | {count[IMPLEMENTED]} | {count[NOT_IMPLEMENTED]} | {count[PENDING]} |", "",
            "- **已实现但遗漏** 指有现行代码直接使用该入口，原清单未单列。只有列明的步骤已接入。",
            "- **尚未实现** 指当前仓库中未找到对应入口的独立实现。范围限本项目，原站本身可能已提供该功能。",
            "- **待核实** 指有相近代码、共享接口或停用路径，仍需核实页面、字段或业务范围。", ""]
    if groups is None:
        out += ["明细按分类列出，各类优先显示有原站复查记录的入口。复查依据不补入本批按钮或权限。"
                "未匹配复核表的入口保留原有基线判断，不自动归类。"]
        return out
    out += ["韵达“消息管理 / 待办事项”原先只归在账号登录下。"
            "[初始化流程](../agent/agent/tms_runtime/session_provider_base.py)进入该页并等待已读状态筛选控件加载。"
            "[业务监控](../agent/agent/tms_runtime/monitoring_yunda.py)仍分别读取问题件、仲裁、调拨件和工单，"
            "没有通过此入口读取或处理待办。"]
    out += _origin_rows(groups)
    out += ["", "其余入口按平台和判断依据分组。对照代码列用于说明已覆盖的范围。逐账号明细只在本机报告中展示。"]
    for platform, name in PLATFORMS.items():
        selected = [g for g in groups if g["platform"] == platform and "origin" not in g]
        if not selected:
            continue
        out += ["", f"#### {name}入口复核", "",
                "| 业务范围 | 入口数 | 不同路径 | 分类 | 判断依据或待核事项 | 对照代码 |",
                "|---|---:|---:|---|---|---|"]
        for g in sorted(selected, key=lambda r: (IMPLEMENTED, PENDING, NOT_IMPLEMENTED).index(r["status"])):
            source = g["source"]
            out.append(f"| {g['topic']} | {g['entries']} | {g['paths']} | {g['status']} | {g['finding']} | "
                       f"[{Path(source).name}](../{source}) |")
    return out


def _review_rows(review: dict) -> list[str]:
    counts = review["counts"]
    total = sum(sum(row["entries"]) for row in counts.values())
    labeled = sum(row["labeled"] for row in counts.values())
    labels = sum(row["labels"] for row in counts.values())
    disabled = sum(row["disabled"] for row in counts.values())
    unmatched = sum(row["unmatched"] for row in counts.values())
    templates = sum(row["templates"] for row in counts.values())
    template_labels = sum(row["template_labels"] for row in counts.values())
    out = [
        f"## {review['date']} 原站只读核对", "",
        f"首批按登录账号分别记录 {total} 个菜单入口。{labeled} 个入口取得 {labels} 个可见控件标签，"
        f"其中 {disabled} 个在采集时禁用。同一入口内按标签去重，跨入口分别计数。"
        "融辉后续逐账号的页面复查另见下方“融辉账号的菜单与按钮差异”。"
        "未点选业务记录，未测试提交、领号、出纸或回写。依赖选行、弹窗或特定业务状态的操作仍待核。", "",
        "| 平台 | 各账号入口数 | 平台内不同路径 | 有标签入口 | 可见标签 | 采集时禁用 |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for platform, row in counts.items():
        entries = "、".join(map(str, row["entries"]))
        out.append(f"| {PLATFORMS[platform]} | {entries} | {row['paths']} | {row['labeled']} | "
                   f"{row['labels']} | {row['disabled']} |")
    out += ["", "按完整菜单路径与现行代码、人工核对的别名及历史索引比较。"
            f"同名多入口单列。补齐已确认的关联后，仍有 {unmatched} 个入口没有独立代码映射，分类见下表。"
            "同一菜单可出现在多个账号下，部分能力也可能通过独立接口或页内按钮实现。", "",
            "| 平台 | 代码同路径 | 候选关联 | 仅历史同路径 | 同名待核 | 未映射 |",
            "|---|---:|---:|---:|---:|---:|"]
    for platform, row in counts.items():
        out.append(f"| {PLATFORMS[platform]} | {row['direct']} | {row['candidates']} | {row['historical']} | "
                   f"{row['ambiguous']} | {row['unmatched']} |")
    out += _implementation_rows(review["implementation_summary"], review["groups"])
    out += ["", "### 本次补齐的入口与按钮", "",
            "下表摘列需区分的菜单和操作。可见、禁用和已接入分别记录。完整账号清单仅存本机。", "",
            "| 平台 | 原站菜单 | 实见按钮摘录 | 复核结论 |", "|---|---|---|---|"]
    for platform, path, labels_seen, note in review["samples"]:
        out.append(f"| {PLATFORMS[platform]} | {path} | {labels_seen} | {note} |")
    out += ["", "### 仍需区分的入口", "",
            f"- 融辉另核对 {templates} 份菜单对应的页面模板，共 {template_labels} 个模板标签。"
            "模板标签不计入可见控件。首批只抽查了一个网点账号，后续复查覆盖四个账号的菜单。"
            "中心运单查询、中心主面单打印、中心回单查询与网点入口分列。为避免自动领号，未打开运单录入。",
            "- 韵达的 `客服系统/快件跟踪` 有两个不同去向。一个指向网点运营系统，另一个指向不同系统的运单明细页。"
            "按同名入口分别保留，不能共用按钮或套用同一查询能力。首页对账确认未处理，问题件查询页弹出提示，未取得该页按钮。",
            "- 韵达[回单同步](../agent/agent/tms_runtime/scripts/receipts_sync.py)保留的派方地址指向派件运单管理。"
            "实际派件回单管理另有入口。同步任务已排除韵达派方，保持原页定位限制。",
            "- 百世开单列表归入寄件清单。综合查询、运单补打、派件任务单均有打印线索，"
            "分别核对清单、主子单和任务单用途。部分内嵌报表未取得可靠的按钮标签。", "",
            "保有本次脱敏菜单和补充记录的本机可按文末命令重建逐页报告。离线生成时不会登录原站。", ""]
    return out


def _reviewed_entries(observed: list[dict]) -> list[str]:
    output = []
    for status in (IMPLEMENTED, PENDING, NOT_IMPLEMENTED):
        rows = [r for r in observed if r["implementation"] and r["implementation"]["status"] == status]
        if not rows:
            continue
        output += ["", f"#### {status}（{len(rows)} 个入口）", "",
                   "| 平台和代号 | 菜单入口 | 判断依据或待核事项 | 对照代码 |", "|---|---|---|---|"]
        for row in sorted(rows, key=lambda r: "origin" not in r["implementation"]):
            review = row["implementation"]
            source = review["source"]
            finding = review["finding"]
            if "origin" in review:
                finding = f"**原站复查**　{review['origin']}<br>**代码范围**　{finding}"
            output.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {_title(row)} | "
                          f"{finding} | [{Path(source).name}](../{source}) |")
    return output


def _unmapped_rows(observed: list[dict]) -> list[str]:
    groups: dict[tuple, list[str]] = {}
    for row in observed:
        if row["match"] == "未映射路径" and not row["implementation"]:
            *parents, leaf = row["path"]
            group = row["platform"], row["scope"], " / ".join(parents) or "顶层菜单"
            groups.setdefault(group, []).append(f"**{leaf}**" if row["actions"] else leaf)
    if not groups:
        return []
    output = ["", "### 尚未复核的未映射菜单", "",
              "按账号和上级菜单分组。粗体为已取得可见控件的入口，可到逐页表查看按钮。"
              "各账号分别计数，未映射入口数不能当作缺失功能数。", "",
              "| 平台和代号 | 上级菜单 | 入口数 | 末级菜单 |", "|---|---|---:|---|"]
    for (platform, scope, parent), leaves in groups.items():
        output.append(f"| {PLATFORMS[platform]} {scope} | {parent} | {len(leaves)} | {'、'.join(leaves)} |")
    return output


_ORIGINAL_READS = """## 2026-12-31 统一只读查询

[统一物流入口](boyi_mcp.md)按账号读取当前菜单，只开放已逐项核对的列表、页签和筛选条件。下方早期表格记录当时的按钮证据和未完成项。是否可用以账号本次清单和实际调用结果为准。页面标题带“编辑”“审核”“发布”“打印”的报表也只查现有记录，禁止提交、登记已读、打印、领号或触发其他状态变化。

| 平台 | 原站识别和约束 | 表单维护位置 |
|---|---|---|
| 融辉 | 校验当前网点、完整菜单、查询标识及可见表格。子母单要求完整单号。扫描记录按本站类型和日期核对，分拣和分拨统计锁定本账号网点，分拨货量按全天或分时独立查询，派件清单逐行保留。回单按本站寄出或派送合并，打印日志按创建站点核对，异常报备按报备本站核对。云呼通话记录不作本站统计，跨网点目录不相加 | [列表定义](../agent/agent/tms_runtime/ronghui_report_catalog.py)和[网点校验](../agent/agent/tms_runtime/reports_ronghui.py) |
| 韵达 | 校验当前机构、站点、菜单、已知子系统和页签。留言只查列表，差错和仲裁按菜单路径区分。到付代收按本站编码和名称核对，批量试算只查本站指定导入日的历史记录。[网点与分部定价](../agent/agent/tms_runtime/yunda_site_quotes.py)只读本站已有报价列表。[GIS 网点查询](../agent/agent/tms_runtime/yunda_gis.py)只核本站名称和编码。财务表格只取核对过的可见列，单向收支不补零 | [业务列表](../agent/agent/tms_runtime/yunda_report_catalog.py)、[财务页签](../agent/agent/tms_runtime/yunda_template_catalog.py)、[模板查询](../agent/agent/tms_runtime/reports_yunda_finance.py)、[消息计数和代收列表](../agent/agent/tms_runtime/yunda_service_reports.py)和[流程本人计数](../agent/agent/tms_runtime/yunda_workflow.py)、[本站签收扫描](../agent/agent/tms_runtime/yunda_signed_scans.py) |
| 百世 | 通过已登录 V5 上下文校验站点、公司和启用的可见菜单。指定登录站点的报表不得使用全网空筛选。嵌入报表只读原站指定表格。[派件地图历史](../agent/agent/tms_runtime/best_map_history.py)只查本站修改记录，不加载外部地图。路由按唯一目的省市区和查询日期对应的星期查计划。延期派送只核对指定运单的本站登记记录，不新增、不查留仓。本公司问题件处理分接收方和登记方，先核对本站和登记日期再筛单号 | [列表定义](../agent/agent/tms_runtime/best_report_catalog.py)、[分页校验](../agent/agent/tms_runtime/reports_best.py)、[内嵌查询](../agent/agent/tms_runtime/best_embedded.py)、[网点列表](../agent/agent/tms_runtime/best_list_pages.py)、[本站资料和计数](../agent/agent/tms_runtime/best_site_views.py)、[当日实时到货](../agent/agent/tms_runtime/best_arrivals.py)、[质量控制台](../agent/agent/tms_runtime/best_analysis.py)和[预付款](../agent/agent/tms_runtime/best_prepay_bills.py) |

核对范围时区分菜单、可执行查询、原站成功空结果、非空明细、详情下钻、全量分页和导出。带写入副作用的页面和原站未授权页须分别列出，不能借其他账号代查。[逐账号验收记录](../agent/scripts/boyi_mcp_read_acceptance.py)只保留在本机，提交代码不等于生产启用。"""


def markdown(report: dict) -> str:
    routes = report["registered"]
    counts = {table: sum(row["table"] == table for row in routes) for table in ("PROCESS", "LOOKUP")}
    breakdown = "、".join(
        f"{name} {sum(row['platform'] == platform for row in report['mappings'])} 条"
        for platform, name in PLATFORMS.items()
    )
    out = [
        "---", "module: 三平台页面与操作清点", "type: 业务接口索引", "status: active", "updated: 2026-12-31", "---", "",
        "# 韵达、百世、融辉页面与操作清单", "",
        f"本表整理了 {len(report['mappings'])} 条业务映射（{breakdown}）。"
        f"原页处理模块另有 {counts['PROCESS']} 项处理动作和 {counts['LOOKUP']} 项辅助查询。"
        f"文末保留 {len(report['historical'])} 个融辉历史菜单入口。"
        "同一功能可以同时出现于这三组，不能相加为页面数。"
        "目前没有覆盖三个平台全账号及不同业务状态的完整菜单和按钮证据，覆盖率待计算。", "",
        "**权限边界**　资金变动、调价、承诺赔付、收费确认及最终开单均由人工操作。"
        "报价只读。改动可能触发重算运费、收到加收提示或收款金额不明时，暂停该票。"
        "能力清点结果不能用于授予 MCP 权限，菜单可见或有代码不代表允许执行或已经验收。", "",
        _ORIGINAL_READS, "",
        "## 优先运输流程", "",
        "本机可用 `list_platform_capabilities` 分阶段分页查看实采入口，以 `inspect_platform_action` 核实控件及接口限制。"
        "下表列出[运输工作台](transport_automation.md)的能力边界。后台和独立插件的操作另列在各平台的业务映射中。"
        "接入要求见[博益 MCP](boyi_mcp.md)和[客户端工具授权表](mcp-client-tools.md)。", "",
        "| 环节 | 融辉 | 韵达 | 百世 | 必须核实 |", "|---|---|---|---|---|",
        "| 网点与报价 | 按名称或编号查站、按地址试算 | 按名称或编号查站、按地址试算 | 参与三平台地址试算，不能单独按关键词查站 | "
        "核实网点、配送方式、计重和本票提示。历史试算不能作为本次开单价 |",
        "| 开单 | 已有网点录入页可预填，打开可能自动领号 | 独立录入页可预填 | V5 录入子页可预填 | "
        "逐站核实草稿与正式保存是否分离。禁止用领号或试开单探测。人工决定系统价格并正式开单 |",
        "| 人工开单后核对 | 事先登记后关联同日新单 | 事先登记后关联同日新单 | 由本人提供正式主单号 | "
        "收件人、电话、地址、货名、件数、重量、体积逐项核对，歧义转人工 |",
        "| 寄件清单 | 近七日任选单日 | 近七日任选单日 | 按授权站点及开单日查询，子单归集到主单 | "
        "`review_shipping_day` 按同一快照翻页，未核实完整范围时不能报告无数据 |",
        "| 修改 | 基础资料修改页可查单 | 寄件运单管理可查单 | 只填单号，不自动查询 | "
        "可预览或比对收件人姓名或手机的一项更正，不保存，不触发重算 |",
        "| 打印 | 客户联首打、司机申请的签收联首打及次数回读，限授权门店 | 只核对面单能否生成 | 仅定位运单补打记录 | "
        "核实首打、补打、打印设备回执及平台记录。出纸结果不明时不重打 |",
        "| 扫描 | 预览并提交当日发件扫描，核对货物是否到齐、是否放货 | 查轨迹 | 查轨迹和本页扫描明细 | "
        "发件仅限授权实例，状态不明只查原回执。未开放到货或派送登记 |",
        "| 客服与接单 | 查待办、首次响应普通催派、接符合条件的订单 | 查待办、接无加收提示的调拨件 | 分接收方和登记方定位问题件 | "
        "写入前复核当日原单与账号，涉及收费确认、赔付或判责交人工 |",
        "| 签收 | 大祥 S 站已发布应签任务，凭司机原件核实正常签收 | 查轨迹与签收图数量 | 对照轨迹、签收状态和件数 | "
        "核实实际交付、原图、主子单和回单号。无证据不签收 |",
        "| 回单 | 寄派查询、正常签收随附派方回单、已核司机原图私有归档 | 寄方查询和图片数量比对、派方原页定位 | 仅核对可见状态和张数 | "
        "分别核实登记、上传、审核、平台回读与本地审计，遇资金动作交人工 |", "",
        "### 跨页核对与独立来源", "",
        "- [原页核对](../agent/scripts/boyi_mcp_page_checks.py)仅使用本人选定的已登录页签。`review_waybill_contact` 比对更正前后的收件资料。"
        "百世 `review_best_delivery` 可按主单联查指定的扫描、签收和回单页，件数不齐或与轨迹冲突时转人工。",
        "- [按日巡检](../agent/scripts/boyi_mcp_day_sources.py)分开查寄件、登记订单、应签和客服等来源。"
        "[财务寄件清单](../agent/agent/shipping_register.py)支持三家，按所选平台、授权账号和开单日核对完整列表，"
        "不返回平台价格。客户运费由经办人核实。",
        "- [跨平台核验](../agent/agent/boyi_mcp/workflow.py)和[批量工具](../agent/agent/boyi_mcp/batch.py)复用单票能力。"
        "每票分别检查授权和结果，前一票已执行时不得重放整批。",
        "- [共享补图](../agent/agent/tms_runtime/receipt_share_photos.py)按已匹配的融辉或韵达运单读取缺失的签收图和回单图。"
        "客户共享刷新与司机原件私有归档分开，详见[客户共享链接](receipt_share.md)。",
        "- 融辉、韵达的[售后查询](../agent/agent/boyi_mcp/after_sales.py)按方向核对问题件及附件或回复数量，按日期查未结投诉、申诉或仲裁。"
        "[工作台](../agent/agent/boyi_mcp/service_desk.py)按分类复核最近三天的待办与风险，当日响应和接单须单独授权。",
        "- [自动化插件](../agent/service_v2_plugins/README.md)按实例分别授权。"
        "融辉体系的 [R13 应签来源](../agent/agent/tms_runtime/scripts/get_qianshou.py)与 [R7 车线到达待卸打卡](../agent/docs/r7_vehicle_checkin.md)"
        "使用各自的账号，不能用网点 TMS 菜单证明这些权限。", "",
    ]
    if not report["observed"]:
        out += _review_rows(report["reference_review"])
        out += _ronghui_rows(report["reference_review"]["ronghui_controls"])
    else:
        out += _ronghui_rows(report["ronghui_controls"], report["observed"])
        out += ["## 按账号核对的菜单证据", ""]
        if report["ronghui_controls"]:
            out += ["本节保留首批菜单、可见控件和模板记录，便于追溯。融辉账号之间的差异见上一节。", ""]
        unknown = report["platforms_without_evidence"]
        if unknown:
            out += ["本批未导入" + "、".join(PLATFORMS[p] for p in unknown) + "的菜单证据，入口数和按钮数未知。", ""]
        out += [f"本批实采 {len(report['observed'])} 个账号内菜单入口。"
                f"其中 {sum(row['pages_with_labels'] for row in report['gaps'])} 个入口取得了"
                f" {sum(row['labels'] for row in report['gaps'])} 个控件标签。不同账号的同名入口分别计算。", "",
                "同一平台同一账号代号下按完整路径对照。候选关联仅用于定位代码，不合并页面或推断权限。"
                "按钮完整性沿用采集方标记，未出现的按钮不能视为无权限。", "",
                "同页同名标签去重，跨页分别统计。未见标签的页面可能仍有动态按钮。", "",
                "| 平台和代号 | 已采入口 | 有标签入口 | 已见标签 | 按钮待核入口 | 同名待核 | 未映射入口 | 无同路径的基线数（含历史） |",
                "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for row in report["gaps"]:
            missing = len(row["absent_hints"])
            out.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {row['observed']} | "
                       f"{row['pages_with_labels']} | {row['labels']} | {row['buttons_unverified']} | "
                       f"{row['ambiguous']} | {row['unmatched']} | {missing} |")
        if any(r["pages_with_templates"] or r["disabled_labels"] for r in report["gaps"]):
            out += ["", "### 控件补充记录", "",
                    "“禁用”表示采集时见到该标签的禁用控件。未标注的控件也需核实可用性。"
                    "模板中的标签可能被隐藏或受条件限制，单独计数，不参与可见按钮匹配。", "",
                    "| 平台和代号 | 采集时禁用 | 有模板标签的入口 | 模板标签 |", "|---|---:|---:|---:|"]
            for row in report["gaps"]:
                if row["pages_with_templates"] or row["disabled_labels"]:
                    out.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {row['disabled_labels']} | "
                               f"{row['pages_with_templates']} | {row['template_labels']} |")
        out += _implementation_rows(report["implementation_summary"])
        out += _reviewed_entries(report["observed"])
        out += _unmapped_rows(report["observed"])
        out += priority_rows(report["observed"])
        out += ["", "### 全部实采入口", "",
                "下表所有标签按入口分组。可见控件不代表 MCP 获准执行。"
                "未取得标签时保留待核。逐个控件的初审原因见同一份证据生成的 JSON 中的 reviews。", "",
                "| 平台和代号 | 采集时间 | 入口 | 已见控件及初审 | 按钮完整性 | 基线对照 | 实现复核 |",
                "|---|---|---|---|---|---|---|"]
        for row in report["observed"]:
            title = _title(row)
            actions = _review_summary(row)
            status = "采集方已核" if row["complete"] else "待核"
            match = row["match"]
            for label, target in row["control_hints"].items():
                match += f"<br>按钮候选 · {label} → {target}"
            finding = row["implementation"]["status"] if row["implementation"] else "—"
            out.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {row['captured_at']} | "
                       f"{title} | {actions} | {status} | {match} | {finding} |")
        templates = [r for r in report["observed"] if r["template_actions"]]
        if templates:
            out += ["", "### 模板与可见控件对照", "",
                    "只列模板中尚未在本次界面观察到的标签。未采到界面按钮时，整组模板标签均待核。", "",
                    "| 平台和代号 | 入口 | 模板中另见的标签 |", "|---|---|---|"]
            for row in templates:
                extra = [label for label in row["template_actions"] if label not in row["actions"]]
                if extra:
                    out.append(f"| {PLATFORMS[row['platform']]} {row['scope']} | {_title(row)} | {'、'.join(extra)} |")
        out.append("")
    out += ["## 现行代码与原页线索", "",
            "以下路径用于归类。有些适配器只能定位到功能或子系统，实际菜单层级仍需按账号核对。"
            "同一入口按状态和依据分行，字段核验和辅助弹窗归在所属页下。"
            "本机原页定位只检查指定页签。填入单号、查到记录和提交业务操作须分别核实。", ""]
    for platform, name in PLATFORMS.items():
        out += ["### " + name, "", "| 入口 | 功能 | 现状及限制 | 依据 |", "|---|---|---|---|"]
        for row in report["mappings"]:
            if row["platform"] == platform:
                source = row["source"]
                out.append(f"| {row['path']} | {'、'.join(row['actions'])} | {row['boundary']} | "
                           f"[{Path(source).name}](../{source}) |")
        out.append("")
    out += ["## 已注册的原页处理和辅助查询", "",
            f"逐项取自 [原页处理分派表](../{ROUTES}) 的注册键。"
            "具体表单和按钮条件见[操作清点](original_page_processing_inventory.md)"
            "和[原页规则](../shared/original_page_actions.py)。处理动作须核实原站权限、当前状态及实际写后证据。"
            "融辉点选未查看的问题件可能写入已查看标记，不能当作无副作用的详情读取。", "",
            "| 平台 | 所属页 | 动作 | 注册键 | 性质与限制 |", "|---|---|---|---|---|"]
    for row in routes:
        kind, op = row["kind"], row["operation"]
        limit = "辅助查询" if row["table"] == "LOOKUP" else "处理"
        if op in {"claim", "appeal", "redeclare"} or (kind == "appeal" and op == "create"):
            limit = "涉及赔付或金额，交人工"
        elif op == "accept":
            limit = "收费或可能加收时交人工"
        out.append(f"| {PLATFORMS[row['platform']]} | {row['path']} | {row['label']} | "
                   f"`{kind}.{op}` | {limit} |")
    out += ["", "## 融辉历史菜单", "",
            "[2026 年 3 月 25 日快照](../agent/tms_docs/tms_index.md)按原索引保留分组下的叶子入口。"
            "云呼系统与客服记录查询当时共用页面。按钮列只摘取快照的短标签，可能混有字段或状态，"
            "不能直接推断读写性质。空白线索仍须查看原页。", "",
            "| 菜单路径 | 当时的控件线索 | 快照依据 |", "|---|---|---|"]
    for row in report["historical"]:
        labels = "、".join(row["hints"]) or "待核"
        out.append(f"| {row['path']} | {labels} | [{row['path'].split('/')[0]}](../{row['source']}) |")
    out += ["", "## 复查与补齐", "",
            "在仓库根运行[离线清点脚本](../agent/scripts/tms_page_inventory.py)。业务映射按实现和权限人工核对，"
            "处理与辅助查询从分派表提取。新增原页入口时同步核对[菜单绑定](../agent/scripts/boyi_mcp_catalog.py)和"
            "[表单用途](../agent/scripts/boyi_mcp_forms.py)。同路径不同角色分别取证。"
            "对登录失败、不可见、菜单未加载、按钮权限未知等情况单独记录原因，不填空页面冒充采集成功。"
            "先查菜单、模板和按钮条件，再核实各状态下的操作、禁用原因、必填项、读写副作用和回读依据。"
            "禁止试点会写入的控件。仅在已有授权和真实业务条件下另做写入验收。", "",
            "[实现复核表](../agent/scripts/tms_menu_review.json)保存判断依据和脱敏路径标识。"
            "`--format json` 在 `observed` 中提供 `path_id` 和 `implementation`。复查时逐路径记录原站所见（`origin`）"
            "和对照代码后的判断（`finding`）。按平台和完整路径匹配，"
            "相同路径的代码结论可跨账号复用，按钮及权限仍须逐账号核对。同名编号入口不套用路径结论。"
            "标识由平台及路径分段的紧凑 JSON 数组经 UTF-8 编码后计算 SHA-256，不包含账号或控件。"
            "新增菜单时先核实真实调用，再登记对应标识和入口数。更新已实现项时同步维护业务映射和依据文件。", "",
            "```bash", "python3.10 agent/scripts/tms_page_inventory.py",
            "python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json --format json",
            "python3.10 agent/scripts/tms_page_inventory.py --evidence outputs/boyi_mcp/pages.json "
            "--control-notes outputs/boyi_mcp/control_notes.json --ronghui-controls outputs/boyi_mcp/ronghui_controls.json "
            "--local-report", "```", "",
            "用本次完整菜单重现复核时，可加 `--verify-review`。脚本在写报告前逐项核对复核表的路径和出现次数，"
            "遇到缺失、多余或新增的未映射入口即停止。导入融辉复查文件时还会校验逐页记录的摘要、账号统计及两两比较结果。"
            "局部核对或新一轮采集时省略该参数。", "",
            "可选的 `--ronghui-controls` 只读取本机脱敏复查文件。根字段 `menu_captured_at` 对应首批菜单的时间，"
            "`checks` 中每条记录含 `scope`、`path_id`、带时区的 `checked_at`，以及可见、禁用、隐藏、遮挡标签和限制原因"
            "五个列表（`visible`、`disabled`、`hidden`、`obscured`、`limits`）。禁用标签必须可见，可见、隐藏和遮挡三类互斥。"
            "只有已正常显示、未见操作控件的说明页可加 `content_only: true` 并将五个列表都留空。"
            "复查应覆盖所导入的全部融辉入口，每个账号的路径须唯一。对不上账号、路径或批次时不写报告。"
            "没有此文件时省略该参数，脚本不会用历史汇总补齐当前账号的按钮。", "",
            "`--evidence` 可重复，输入 UTF-8 脱敏 JSON，默认输出 Markdown。同一账号有多个同名同路径入口时，分别用 entry 字段指定 e1、e2 等合成编号。"
            "`scope` 用合成代号，`complete` 仅表示本页按钮是否全部核实，默认 false。"
            "仅有菜单时传空按钮列表并保留 false。勿传网址、账号、客户资料、票号、原始响应或凭据。"
            "实采文件限本机保存。`--local-report` 将逐页报告写入 `outputs/boyi_mcp/三平台页面与操作清单.md`。", "",
            "可选的 `--control-notes` 仅供离线对照。补充文件用相同的 `captured_at`，将 `pages` 换成 `notes`。"
            "每条记录保留对应的 `platform`、`scope`、`path` 和已有的 `entry`，另填 `disabled` 和 `template_actions` 两个标签列表。"
            "前者只列实见控件中的禁用标签，后者只列模板中的控件标签。无补充文件时省略该参数。以下为虚构菜单示例。", "",
            "```json", '{"captured_at":"2026-12-24T09:00:00+08:00","pages":[',
            '  {"platform":"best","scope":"scope1","path":["示例分组","示例页"],"actions":["查询"],"complete":false}',
            "]}", "```", ""]
    return "\n".join(out)


def save_local_report(report: dict) -> None:
    """Replace only the task report, after validation and rendering succeed."""
    if not report["observed"]:
        raise ValueError("本地报告需要导入实际菜单")
    destination = ROOT / "outputs/boyi_mcp/三平台页面与操作清单.md"
    scratch = ROOT / ".task_tmp/boyi_mcp"
    if destination.resolve() != destination or scratch.resolve() != scratch:
        raise ValueError("输出目录不应重定向至其他位置")
    # In the checked-in inventory, links are relative to docs/. The local copy is two levels down.
    body = re.sub(r"\]\(([^()]+)\)", lambda m: "](../../" + (
        m[1].removeprefix("../") if m[1].startswith("../") else "docs/" + m[1]) + ")", markdown(report))
    destination.parent.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=scratch, mode="w", encoding="utf-8", delete=False) as temporary:
        tmp = Path(temporary.name)
        try:
            temporary.write(body)
            temporary.close()
            tmp.replace(destination)
        finally:
            tmp.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="离线生成三平台菜单、操作及核实缺口清单")
    parser.add_argument("--evidence", type=Path, action="append", default=[])
    parser.add_argument("--control-notes", type=Path, help="同批次禁用标记和模板标签，仅供离线报告")
    parser.add_argument("--ronghui-controls", type=Path, help="融辉逐账号复查的可见、禁用和隐藏标签，仅供离线对照")
    parser.add_argument("--verify-review", action="store_true", help="核对复核表覆盖的路径和出现次数，须导入完整批次")
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    parser.add_argument("--local-report", action="store_true", help="更新本地 Markdown 报告，需导入脱敏证据")
    args = parser.parse_args()
    if args.verify_review and not args.evidence:
        parser.error("复核覆盖检查须导入完整菜单")
    if args.ronghui_controls and not args.evidence:
        parser.error("融辉按钮复查须同时导入对应菜单")
    if args.control_notes and not args.evidence:
        parser.error("补充记录必须与同批菜单一并导入")
    if args.local_report and (not args.evidence or args.format != "markdown"):
        parser.error("本地报告需要 --evidence，格式为 markdown")
    try:
        report = build_inventory(args.evidence, control_notes=args.control_notes, verify_review=args.verify_review,
                                 ronghui_controls=args.ronghui_controls)
        if args.local_report:
            save_local_report(report)
            return
    except (OSError, ValueError, SyntaxError, TypeError, RecursionError):
        parser.error("清点失败。请检查复核表、基线映射、证据格式、入口唯一性及同批次记录是否一致。")
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(markdown(report), end="")


if __name__ == "__main__":
    main()
