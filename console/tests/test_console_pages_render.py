"""没有其他测试渲染过整页的后台页面（2026-12-02 全站界面检查补齐）：每页都能渲染成完整页面。
全站界面检查（ui_audit/plugin.py）靠测试渲染出的整页做检查，这里保证这些页面也在检查范围里。数据全部虚构。"""
import types
from types import SimpleNamespace

import pytest

from console import app_support
from console.tests import test_handbook_console as handbook_console

ROLE = SimpleNamespace(role_id=2, name="合成客服", is_active=True, console={}, agent={})
PERSONS = [
    SimpleNamespace(person_id=1, name="合成员工甲", is_active=True, access_role_id=2, role_name="合成客服", account_id=7,
                    super_admin=False, effective=True, role_active=True, username="demo_staff", feishu_count=1, wechat_count=0),
    SimpleNamespace(person_id=2, name="合成员工乙", is_active=True, access_role_id=2, role_name="合成客服", account_id=None,
                    super_admin=False, effective=True, role_active=True, username="", feishu_count=0, wechat_count=0),
]
BINDING = SimpleNamespace(binding_id=3, active=True, effective=True, person_id=1, person_name="合成员工甲", role_name="合成客服",
                          identity_label="飞书 · 合成用户", identity_hint="ou_demo", bound_at="2026-11-20 10:00", revoked_at=None)
ADMIN = SimpleNamespace(id=7, username="demo_staff", display_name="合成员工甲", role="admin", is_active=True,
                        last_login_at="2026-12-01 09:00", access_role_id=2)


def _app():
    app, _calls = handbook_console._ConsoleCase()._app(lambda method, endpoint: {"ok": True, "data": {}})
    app.sent_html = ""

    def send_html(self, handler, body, status=None):
        self.sent_html = body

    app._send_html = types.MethodType(send_html, app)
    app.settings.warehouse_video_lan_url = ""
    app.settings.warehouse_video_token = ""
    app.repository.identities = SimpleNamespace(list_persons=lambda: PERSONS, list_roles=lambda: [ROLE],
                                                list_bindings=lambda: [BINDING])
    app.repository.list_admin_users = lambda: [ADMIN]
    app.repository.wechat_devices = SimpleNamespace(list_devices=lambda: [])
    app.repository.count_admin_users = lambda: 1
    app._authenticated_user_from_request = lambda handler: None
    return app


PAGES = {
    "AI 助手": lambda app, handler: app._render_harness(handler, {}),
    "智能模型": lambda app, handler: app._render_llm_settings(handler, {}),
    "财务账簿": lambda app, handler: app._render_finance(handler, {}),
    "监控查询": lambda app, handler: app._render_warehouse_monitor(handler, {}),
    "系统管理": lambda app, handler: app._render_identity_accounts(handler, {}),
    "登录": lambda app, handler: app._render_login(handler, {}),
    "复核请求": lambda app, handler: app._render_reviews(handler),
}


@pytest.mark.parametrize("name", list(PAGES))
def test_page_renders_a_complete_console_page(name):
    app = _app()
    token = app_support._CURRENT_ADMIN_USER.set({"id": 1, "role": "super_admin", "username": "owner",
                                                 "is_legacy_basic_auth": False, "access_permissions": []})
    try:
        PAGES[name](app, handbook_console._handler({}))
    finally:
        app_support._CURRENT_ADMIN_USER.reset(token)
    html = app.sent_html
    assert html.lstrip().lower().startswith("<!doctype html") and html.rstrip().lower().endswith("</html>")
    assert "<title>" in html and "/static/style.css" in html
