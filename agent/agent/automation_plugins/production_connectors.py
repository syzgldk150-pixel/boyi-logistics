"""The code-owned production Connector catalog; no offline fixture backends."""
from agent.automation_plugins.arrival_connectors_v2 import build_arrival_connectors
from agent.automation_plugins.problem_connectors_v2 import build_problem_connectors
from agent.automation_plugins.scan_connectors_v2 import build_scan_connectors
from agent.automation_plugins.list_connectors_v2 import build_list_connectors
from agent.automation_plugins.yunda_connectors_v2 import build_yunda_connectors
from agent.automation_plugins.daily_send_connectors_v2 import build_daily_send_connectors
from agent.automation_plugins.delivery_connectors_v2 import build_delivery_connectors
from agent.automation_plugins.customer_connectors_v2 import build_customer_connectors
from agent.automation_plugins.daily_sign_connectors_v2 import build_daily_sign_connectors
from agent.automation_plugins.route_status_connectors_v2 import build_route_status_connectors
from agent.automation_plugins.finance_source_connectors_v2 import build_finance_source_connectors
from agent.automation_plugins.auto_accept_connectors_v2 import build_auto_accept_connectors
from agent.automation_plugins.auto_respond_connectors_v2 import build_auto_respond_connectors
from agent.automation_plugins.connector_registry import ConnectorRegistry
from agent.automation_plugins.warehouse_connectors_v2 import build_warehouse_connectors


def build_production_connector_registry(reviewed) -> ConnectorRegistry:
    return ConnectorRegistry((*build_arrival_connectors(reviewed), *build_problem_connectors(reviewed),
                              *build_scan_connectors(reviewed), *build_list_connectors(reviewed), *build_yunda_connectors(reviewed),
                              *build_daily_send_connectors(reviewed), *build_delivery_connectors(reviewed),
                              *build_customer_connectors(reviewed), *build_daily_sign_connectors(reviewed),
                              *build_route_status_connectors(reviewed), *build_finance_source_connectors(reviewed),
                              *build_auto_accept_connectors(reviewed),
                              *build_auto_respond_connectors(reviewed), *build_warehouse_connectors(reviewed)))
