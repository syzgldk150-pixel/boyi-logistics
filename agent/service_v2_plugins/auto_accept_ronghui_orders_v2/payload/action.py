"""融辉订单自动接单：插件身份与提醒里的名称；接单流程见 ``accept_engine.py``。

读的是融辉“订单管理”里等我方接的单（状态待接单、接单网点是本网点，实例所选账号，默认大祥、大祥S）。
原页规则要求先确认收费的（风火递、万邦等平台订单）主程序返回 ``blocked``，本插件只提醒不接。
"""

PLUGIN_ID = "auto_accept_ronghui_orders_v2"
PLUGIN_VERSION = "1.0.0"
SERVICE_NAME = "plugin.auto_accept_ronghui_orders_v2.accept@1"
LABEL = "融辉订单"
