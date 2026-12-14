"""韵达工单自动响应：插件身份与提醒里的名称；响应流程见 ``respond_engine.py``。

韵达快运工单系统要先“接单”到本账号名下才能“立即响应”（用户 2026-12-04 定：先自动接单再响应）：
每轮先把本站加急、普通待接单全部接到所选韵达账号，再对“已接单”的工单“立即响应”，外呼人按原页默认用投诉人。
核验成功后飞书、微信逐张提醒。首次回复和预计解决时间由人工判断。
"""

PLUGIN_ID = "auto_respond_yunda_work_orders_v2"
PLUGIN_VERSION = "1.1.0"
SERVICE_NAME = "plugin.auto_respond_yunda_work_orders_v2.respond@1"
LABEL = "韵达工单"
RECEIVE_FIRST = True
REPLY_MAX = 200
