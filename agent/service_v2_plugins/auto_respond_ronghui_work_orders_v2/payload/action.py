"""融辉工单自动响应：插件身份与提醒里的名称；响应流程见 ``respond_engine.py``。

读的是所选融辉账号“工单接收方查询”里“待响应”的工单（与消息中心同一查询，操作场账号只留邵阳操作场的），
按原页“响应”提交实例设置的回复内容并读回核对。融辉每张工单最多响应 2 次，本插件每张只响应一次。
"""

PLUGIN_ID = "auto_respond_ronghui_work_orders_v2"
PLUGIN_VERSION = "1.0.0"
SERVICE_NAME = "plugin.auto_respond_ronghui_work_orders_v2.respond@1"
LABEL = "融辉工单"
RECEIVE_FIRST = False
REPLY_MAX = 500
