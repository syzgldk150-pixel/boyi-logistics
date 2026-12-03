"""韵达调拨件自动接单：插件身份与提醒里的名称；接单流程见 ``accept_engine.py``。

读的是韵达“调拨件确认”里最近 3 天待接单的调拨件（消息中心同一查询，韵达账号）。原页对特殊区域、
镇上自提、仓库会提示可能有加收：照常接单，提醒里带上这句。
"""

PLUGIN_ID = "auto_accept_yunda_transfers_v2"
PLUGIN_VERSION = "1.0.0"
SERVICE_NAME = "plugin.auto_accept_yunda_transfers_v2.accept@1"
LABEL = "韵达调拨件"
