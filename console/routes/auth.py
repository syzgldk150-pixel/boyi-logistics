"""Console administrator authentication and account-management routes."""

from __future__ import annotations

from typing import Any

from console.services.page_tools import Get, Post


def handle_get(app: Any, handler: Any, path: str, _raw_path: str, query: dict[str, list[str]]) -> bool:
    if path == "/settings/accounts":
        Get.render_admin_accounts(app, handler, query)
        return True
    if path.startswith("/settings/accounts/wechat/logins/"):
        parts = path.split("/")
        if len(parts) == 6:
            Get.wechat_login_status(app, handler, parts[5])
            return True
    return False


def handle_post(app: Any, handler: Any, path: str, _raw_path: str, _query: dict[str, list[str]]) -> bool:
    if path == "/settings/accounts/identities/save":
        Post.identity_save(app, handler)
        return True
    if path == "/settings/accounts/mcp-clients":
        Post.mcp_client_control(app, handler)
        return True
    if path == "/settings/accounts/persons/save":
        Post.person_save(app, handler)
        return True
    if path.startswith("/settings/accounts/feishu/") and path.endswith(("/update", "/revoke")):
        parts = path.split("/")
        if len(parts) == 6:
            Post.identity_binding_update(app, handler, parts[4], revoke=parts[5] == "revoke")
            return True
    if path == "/settings/accounts/wechat/logins":
        Post.wechat_login_create(app, handler)
        return True
    if path.startswith("/settings/accounts/wechat/logins/") and path.endswith(("/verify-code", "/cancel")):
        parts = path.split("/")
        if len(parts) == 7:
            Post.wechat_login_action(app, handler, parts[5], parts[6])
            return True
    if path.startswith("/settings/accounts/wechat/") and path.endswith(("/update", "/revoke")):
        parts = path.split("/")
        if len(parts) == 6 and parts[4] != "logins":
            Post.wechat_device_update(app, handler, parts[4], revoke=parts[5] == "revoke")
            return True
    if path == "/logout":
        Post.logout(app, handler)
        return True
    if path == "/settings/profile/avatar":
        Post.admin_avatar_upload(app, handler)
        return True
    if path == "/settings/profile/mobile-navigation":
        Post.mobile_navigation_save(app, handler)
        return True
    if path == "/settings/profile/automation-quick-plugins":
        Post.automation_quick_plugins_save(app, handler)
        return True
    if path == "/settings/accounts/create":
        Post.admin_account_create(app, handler)
        return True
    if path == "/settings/accounts/feishu-approval/challenge":
        Post.feishu_approval_binding(app, handler, revoke=False)
        return True
    if path == "/settings/accounts/feishu-approval/revoke":
        Post.feishu_approval_binding(app, handler, revoke=True)
        return True
    if path.startswith("/settings/accounts/") and path.endswith("/toggle"):
        Post.admin_account_toggle(app, handler, path)
        return True
    if path.startswith("/settings/accounts/") and path.endswith("/reset-password"):
        Post.admin_account_reset_password(app, handler, path)
        return True
    if path.startswith("/settings/accounts/") and path.endswith("/role"):
        Post.admin_account_role(app, handler, path)
        return True
    return False
