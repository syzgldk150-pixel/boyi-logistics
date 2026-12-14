"""Same-origin Console facade. No credentials, business decisions or media on disk."""

import re


def handle_get(app, handler, path, _raw_path, query):
    if path != "/modules/ai-service":
        return False
    if app._control_plane_read_context(handler) is None:
        return True
    user = handler.current_admin_user or {}
    flags = user.get("access_permissions") or ()

    def allowed(key):
        return app._is_super_admin_user(user) or key in flags

    template = app.template_env.get_template("ai_service.html")
    app._send_html(
        handler,
        template.render(
            app_title=app.settings.app_title,
            voice_roles={
                "operate": allowed("ai_service:operate"),
                "publish": allowed("voice.publish:operate"),
                "play": allowed("voice.media:view"),
                "upload": allowed("voice.media:operate"),
                "device": allowed("voice.device:operate"),
            },
        ),
    )
    return True


def handle_post(app, handler, path, _raw_path, _query):
    if not re.fullmatch("/ai-service/[a-z]+", path):
        return False
    context = app._control_plane_write_context(handler)
    if context is None:
        return True
    size = int(handler.headers.get("Content-Length") or "0")
    if size < 0 or size > (28 * 1024 * 1024 if path == "/ai-service/upload" else 262144):
        app._send_json(handler, 413, {"ok": False, "message": "请求太大，请检查录音或表单。"})
        return True
    result = app._agent_request(
        "POST",
        "/internal/v1/admin" + path,
        payload=app._parse_json_body(handler),
        timeout=120,
        console_principal=context["_console_principal"],
    )
    if result.get("ok"):
        app._send_json(handler, 200, {"ok": True, "data": result["data"]})
    else:
        error = result.get("error")
        message = error.get("message") if isinstance(error, dict) else error
        status = result.get("status")
        app._send_json(
            handler,
            status if status in (403, 409, 422, 503) else 502,
            {"ok": False, "message": message or "客服服务暂时不可用"},
        )
    return True
