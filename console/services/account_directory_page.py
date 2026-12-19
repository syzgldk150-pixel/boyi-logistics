"""Only a successful authenticated directory read can supply account page controls."""


def read_directory_page(app, handler, *, title):
    browser = getattr(handler, "command", None) == "GET"
    if browser and handler.headers.get("X-Boyi-Account-Page") != "1":
        template = app.template_env.get_template("automation_loading.html")
        app._send_html(handler, template.render(
            app_title=app.settings.app_title, settings=app.settings, directory_title=title,
        ))
        return None

    # Metadata belongs to this request. Concurrent administrators cannot share
    # a cached error, stale bit or permission decision on the app singleton.
    result = {}
    options = {"read_meta": result} if browser else {}
    accounts, warning = app._fetch_automation_accounts(force=False, prefer_cached=True, **options)
    if browser and (warning or result.get("stale")):
        status = result.get("status")
        denied = status in (401, 403)
        app._send_json(handler, status if denied else 503, {
            "ok": False,
            "message": warning or "业务账号状态尚未更新，请稍后重试。",
            "retryable": not denied,
        })
        return None
    return accounts, warning
