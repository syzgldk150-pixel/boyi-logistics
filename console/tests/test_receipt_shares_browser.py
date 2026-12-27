"""Customer share page (spec ⑩a / ⑩b) in a real browser against stubbed endpoints."""
import json
from urllib.parse import parse_qs, urlparse

from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app, browser as browser

from shared.receipt_share import match_field_options

SHARE = {
    "id": 3, "record_version": 2, "customer_id": 1, "customer_name": "勇胜贸易有限公司", "customer_code": "KH00001",
    "url": "https://r.example.test/r/AbCdEfGhIjKlMnOpQrStUv", "naming_template": "{客户简称}-{运单号}-{单据类型}.jpg",
    "naming_label": "默认规则", "image_types": ["sign", "receipt"], "image_types_text": "签收图·回单图", "scope": "all",
    "expires_text": "至 2026-12-31", "view_count": 128, "last_viewed_text": "11-13 14:02", "state": "active",
    "state_label": "生效中", "has_access_code": True, "access_code": "Ys7#mQ2&kP", "item_count": 12, "refresh_state": "ok",
    "refresh_message": "运单 5 张，图片 12 张", "last_refreshed_text": "11-13 18:00",
}
CUSTOMER = {"id": 1, "code": "KH00001", "name": "勇胜贸易有限公司", "short_name": "勇胜", "is_active": True,
            "match": {"mode": "any", "conditions": [{"field": "sender_name", "op": "eq", "value": "勇胜"}]}}
DEFAULTS = {"naming_template": "{客户简称}-{运单号}-{单据类型}.jpg",
            "naming_fields": ["客户简称", "运单号", "单据类型", "开单日期", "发货单号"],
            "image_kinds": [{"value": "sender_label", "label": "寄件单"}, {"value": "sign", "label": "签收图"},
                            {"value": "receipt", "label": "回单图"}],
            "match_fields": match_field_options()}


def _listing(shares):
    return {"configured": True, "shares": shares, "customers": [CUSTOMER], "defaults": DEFAULTS}


def test_list_create_and_disable(app, browser):
    state = {"shares": [dict(SHARE)], "posts": [], "errors": []}
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=ORIGIN)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: state["errors"].append(str(error)))
        page.on("dialog", lambda dialog: dialog.accept())
        # 2026-12-02 起页面用后台样式确认框（BoyiFeedback.confirm）代替浏览器 confirm()，测试里同样自动点“确定”。
        page.add_init_script("""new MutationObserver(() => {
          const ok = document.querySelector('.bf-confirm[open]:not(.is-leaving):not([data-auto]) [data-bf-ok]');
          if (ok) { ok.closest('dialog').dataset.auto = '1'; ok.click(); }
        }).observe(document, { childList: true, subtree: true, attributes: true, attributeFilter: ['open'] });""")

        def serve(route):
            parsed, request = urlparse(route.request.url), route.request
            if parsed.netloc != "console.test":
                return route.abort()
            if parsed.path == "/receipts/shares" and request.method == "GET":
                body = app.template_env.get_template("receipt_shares.html").render(can_edit=True, app_title="测试", listing=_listing(state["shares"]))
                return route.fulfill(content_type="text/html", body=body)
            if parsed.path == "/receipts/shares/data":
                return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": _listing(state["shares"])}))
            if parsed.path == "/receipts/shares/access-code":
                return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {"access_code": "Kp4$wz8Hn!"}}))
            if parsed.path == "/receipts/shares/naming-example":
                template = parse_qs(parsed.query)["template"][0]
                if "{运单号}" not in template:
                    return route.fulfill(status=400, content_type="application/json",
                                         body=json.dumps({"ok": False, "message": "命名规则必须包含 {运单号} 和 {单据类型}"}))
                return route.fulfill(content_type="application/json", body=json.dumps(
                    {"ok": True, "data": {"example": "勇胜-R00024388425-签收图.jpg"}}))
            if request.method == "POST":
                payload = request.post_data_json
                state["posts"].append((parsed.path, payload, request.headers.get("x-browser-request-uuid")))
                if parsed.path == "/receipts/shares":
                    created = {**SHARE, "id": 4, "url": "https://r.example.test/r/NewLinkCodeNewLinkCode1", "has_access_code": True}
                    state["shares"].insert(0, created)
                    return route.fulfill(content_type="application/json", body=json.dumps(
                        {"ok": True, "data": {"share": created, "access_code": payload["access_code"]}}))
                if parsed.path.endswith("/renew"):
                    return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {"share": state["shares"][-1]}}))
                if parsed.path.endswith("/disable"):
                    state["shares"][-1].update(state="disabled", state_label="已停用", record_version=3)
                    return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": {"share": state["shares"][-1]}}))
            path = CONSOLE_DIR / parsed.path.lstrip("/")
            if parsed.path.startswith("/static/") and path.is_file():
                return route.fulfill(path=str(path))
            return route.fulfill(status=404, body="")

        context.route("**/*", serve)
        page.goto(f"{ORIGIN}/receipts/shares")
        row = page.locator("[data-share-rows] tr").first
        cells = row.locator("td").all_inner_texts()
        assert cells[0].split("\n") == ["勇胜贸易有限公司", "KH00001"] and cells[1] == "r.example.test/r/AbCdEfGhIjKlMnOpQrStUv"
        assert cells[3:8] == ["签收图·回单图", "至 2026-12-31", "128 次", "生效中", "11-13 14:02"]
        assert page.locator("[data-share-count]").inner_text() == "共 1 条"
        # Check what users see, including timestamp, status pill and action buttons after cell padding.
        assert row.evaluate("""row => {
            const wrap = row.closest('.share-table-wrap');
            return wrap.scrollWidth <= wrap.clientWidth + 1 &&
                [...row.cells].slice(3).every(td => td.scrollWidth <= td.clientWidth + 1);
        }""")
        ops = row.locator(".share-ops")
        assert ops.evaluate("box => box.scrollWidth <= box.parentElement.clientWidth")

        row.get_by_role("button", name="复制").click()
        assert page.evaluate("navigator.clipboard.readText()") == SHARE["url"] + "\n访问码：Ys7#mQ2&kP"

        page.locator(".share-card-head [data-share-open-create]").click()
        dialog = page.locator("[data-share-create-dialog]")
        # 模态框有约 0.18 秒的浮出动画，量位置前等动画结束。
        page.wait_for_function("document.querySelector('[data-share-create-dialog]').getAnimations().length === 0")
        box = dialog.bounding_box()
        assert abs(box["x"] + box["width"] / 2 - 720) < 4 and abs(box["y"] + box["height"] / 2 - 450) < 4 and box["width"] == 720
        page.wait_for_function("document.querySelector('[data-share-example]').textContent === '勇胜-R00024388425-签收图.jpg'")
        kinds = dialog.locator("[data-share-kind]")
        # The boxes themselves must be visible and clickable (style.css resets inputs to appearance:none).
        for box in kinds.all() + dialog.locator('input[name="scope"]').all():
            assert box.evaluate("node => getComputedStyle(node).appearance") != "none"
            size = box.bounding_box()
            assert size and size["width"] >= 14 and size["height"] >= 14
        # A previous link of this customer pre-fills its image types.
        assert kinds.evaluate_all("boxes => boxes.map(b => [b.value, b.checked])") == [["sender_label", False], ["sign", True], ["receipt", True]]
        submit = dialog.locator("[data-share-create-submit]")
        kinds.nth(1).click(); kinds.nth(2).click()  # click the boxes directly
        assert not kinds.nth(1).is_checked() and not kinds.nth(2).is_checked()
        assert submit.is_disabled()  # at least one image type
        kinds.nth(2).click()
        dialog.locator("[data-share-template]").fill("{客户简称}.jpg")
        page.wait_for_function("document.querySelector('[data-share-create-feedback]').dataset.kind === 'error'")
        dialog.locator("[data-share-template]").fill(DEFAULTS["naming_template"])
        dialog.locator("[data-share-code-random]").click()
        page.wait_for_function("document.querySelector('[data-share-code]').value === 'Kp4$wz8Hn!'")
        code = dialog.locator("[data-share-code]").input_value()
        assert dialog.locator("[data-share-custom-days]").is_hidden() and dialog.locator("[data-share-dates]").is_hidden()
        dialog.get_by_text("按发货日期").click()
        assert dialog.locator("[data-share-dates]").is_visible()
        dialog.get_by_text("全部回单").click()
        dialog.get_by_text("自定义").click()
        page.set_viewport_size({"width": 320, "height": 640})
        assert dialog.locator("[data-share-expiry]").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        for control in ("[data-share-custom-days-input]", "#share-code", "#share-template"):
            assert dialog.locator(control).evaluate("e => e.getBoundingClientRect().height >= 44"), control
        page.set_viewport_size({"width": 1440, "height": 900})
        dialog.locator("[data-share-custom-days-input]").fill("45")
        submit.click()
        page.wait_for_function("!document.querySelector('[data-share-create-dialog]').open")
        path, body, uuid = state["posts"][-1]
        assert path == "/receipts/shares" and uuid == body["request_id"]
        assert {key: body[key] for key in ("customer_id", "scope", "image_types", "expires_days", "access_code", "naming_template")} == {
            "customer_id": 1, "scope": "all", "image_types": ["receipt"], "expires_days": 45, "access_code": code,
            "naming_template": DEFAULTS["naming_template"]}
        assert page.evaluate("navigator.clipboard.readText()") == f"https://r.example.test/r/NewLinkCodeNewLinkCode1\n访问码：{code}"
        assert page.locator("[data-share-rows] tr").count() == 2

        page.locator("[data-share-rows] tr").nth(1).get_by_role("button", name="停用").click()
        page.wait_for_function("document.querySelectorAll('.share-state--disabled').length === 1")
        assert state["posts"][-1][0] == "/receipts/shares/3/disable" and state["posts"][-1][1]["record_version"] == 2
        assert page.locator("[data-share-rows] tr").nth(1).get_by_role("button", name="启用").count() == 1

        state["shares"][-1].update(state="expired", state_label="已过期", record_version=4)
        page.evaluate("1")  # keep the page alive while the stub changes
        page.locator("[data-share-search]").fill("")
        page.locator("[data-share-rows] tr").first.evaluate("n => n")
        page.reload()
        expired = page.locator("[data-share-rows] tr").nth(1)
        expired.get_by_role("button", name="续期").click()
        renew = page.locator("[data-share-renew-dialog]")
        renew.locator("[data-share-renew-days]").fill("120")
        renew.get_by_role("button", name="确定续期").click()
        page.wait_for_function("document.querySelector('[data-share-toast]').textContent === '已续期 120 天'")
        assert state["posts"][-1][0] == "/receipts/shares/3/renew" and state["posts"][-1][1]["expires_days"] == 120
        expired.get_by_role("button", name="续期").click()
        renew.get_by_text("长期有效").click()
        renew.get_by_role("button", name="确定续期").click()
        page.wait_for_function("document.querySelector('[data-share-toast]').textContent === '已改为长期有效'")
        assert state["posts"][-1][1]["expires_days"] == 0
        state["shares"][-1].update(state="disabled", state_label="已停用")
        page.reload()
        page.locator("[data-share-state-filter]").select_option("disabled")
        assert page.locator("[data-share-rows] tr").count() == 1
        assert state["errors"] == []


def test_customer_rules_dialog_and_empty_state(app, browser):
    posts, errors = [], []
    with browser.new_context(viewport={"width": 1280, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        save_matches = [26]
        customer = dict(CUSTOMER)

        def serve(route):
            parsed, request = urlparse(route.request.url), route.request
            if parsed.netloc != "console.test":
                return route.abort()
            if parsed.path == "/receipts/shares" and request.method == "GET":
                return route.fulfill(content_type="text/html", body=app.template_env.get_template("receipt_shares.html").render(can_edit=True,
                    app_title="测试", listing={**_listing([]), "customers": []}))
            if parsed.path == "/receipts/shares/data":
                return route.fulfill(content_type="application/json", body=json.dumps(
                    {"ok": True, "data": {**_listing([]), "customers": [customer] if posts else []}}))
            if parsed.path == "/receipts/shares/senders":
                return route.fulfill(content_type="application/json", body=json.dumps(
                    {"ok": True, "data": [{"sender_name": "勇胜", "sender_phone": "07315186128", "waybills": 26}]}))
            if request.method == "POST":
                posts.append((parsed.path, request.post_data_json))
                if parsed.path.endswith("/customers"):
                    customer["match"] = request.post_data_json["match"]
                data = {"matching_waybills": 26, "capped": False, "sample": ["R00024852187"]} if parsed.path.endswith("/preview") \
                    else {"customer_id": 1, "matching_waybills": save_matches[0]}
                return route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}))
            path = CONSOLE_DIR / parsed.path.lstrip("/")
            if parsed.path.startswith("/static/") and path.is_file():
                return route.fulfill(path=str(path))
            return route.fulfill(status=404, body="")

        context.route("**/*", serve)
        page.goto(f"{ORIGIN}/receipts/shares")
        assert page.locator("[data-share-empty]").is_visible() and "还没有共享链接" in page.locator("[data-share-empty]").inner_text()
        page.locator(".share-card-head [data-share-open-customers]").click()
        dialog = page.locator("[data-share-customer-dialog]")
        assert dialog.locator("[data-share-customer-switch]").is_hidden()  # nothing to choose yet
        assert dialog.locator("[data-share-customer-mode]").inner_text() == "新建客户"
        mode_any = dialog.locator('input[name="match_mode"][value="any"]')
        assert mode_any.evaluate("node => getComputedStyle(node).appearance") != "none" and mode_any.is_checked()
        name_label = dialog.locator(".share-labelled").first
        label_box = name_label.locator("span").bounding_box()
        input_box = name_label.locator("input").bounding_box()
        assert input_box["y"] > label_box["y"] and abs(input_box["x"] - label_box["x"]) < 2  # label above its input
        dialog.locator("[data-share-customer-name]").fill("勇胜贸易有限公司")
        dialog.locator("[data-share-customer-short]").fill("勇胜")
        dialog.locator("[data-share-sender-keyword]").fill("勇胜")
        dialog.locator("[data-share-sender-search]").click()
        dialog.get_by_role("button", name="按名称加规则").click()
        dialog.locator(".share-rule").first.get_by_role("button", name="删除这条规则").click()  # the empty starter rule
        dialog.locator("[data-share-rule-preview]").click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').textContent.includes('26 张运单')")
        dialog.get_by_role("button", name="保存客户").click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').textContent.includes('已保存')")
        feedback_note = dialog.locator("[data-share-customer-feedback]")
        assert feedback_note.get_attribute("data-kind") == "success" and "26 张运单" in feedback_note.inner_text()
        save_button = dialog.locator("[data-share-customer-submit]")
        assert save_button.inner_text() == "保存客户" and save_button.is_enabled()  # busy state cleared
        # Regression (2026-11-17): a save that matched nothing looked like the button did nothing.
        save_matches[0] = 0
        save_button.click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').dataset.kind === 'warn'")
        assert "没有匹配到运单" in feedback_note.inner_text() and save_button.is_enabled()
        # After saving, the picker appears with the customer selected, plus a button to start a new one.
        assert dialog.locator("[data-share-customer-switch]").is_visible()
        assert dialog.locator("[data-share-customer-mode]").inner_text() == "正在修改：勇胜贸易有限公司"
        dialog.locator("[data-share-customer-new]").click()
        assert dialog.locator("[data-share-customer-mode]").inner_text() == "新建客户"
        assert dialog.locator("[data-share-customer-name]").input_value() == ""
        rule = dialog.locator(".share-rule").first
        field = rule.get_by_label("匹配字段")
        field.select_option(label="货物品名")
        assert rule.get_by_label("匹配方式").input_value() == "eq"
        assert rule.get_by_label("匹配内容").get_attribute("minlength") == "1"
        rule.get_by_label("匹配内容").fill("泵")
        dialog.locator("[data-share-rule-preview]").click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').textContent.includes('26 张运单')")
        assert posts[-1][1]["match"] == {"mode": "any", "conditions": [
            {"field": "goods_name_lines", "op": "eq", "value": "泵"}]}
        rule.get_by_label("匹配方式").select_option("contains")
        dialog.locator("[data-share-rule-add]").click()
        sender = dialog.locator(".share-rule").last
        assert sender.get_by_label("匹配内容").get_attribute("minlength") == "2"
        sender.get_by_label("匹配内容").fill("勇胜")
        dialog.get_by_label("同时满足全部").check()
        dialog.locator("[data-share-customer-name]").fill("勇胜贸易有限公司")
        dialog.locator("[data-share-customer-short]").fill("勇胜")
        save_matches[0] = 1
        save_button.click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').dataset.kind === 'success'")
        assert posts[-1][1]["match"] == {"mode": "all", "conditions": [
            {"field": "goods_name_lines", "op": "contains", "value": "泵"},
            {"field": "sender_name", "op": "contains", "value": "勇胜"}]}
        assert field.input_value() == "goods_name_lines" and rule.get_by_label("匹配方式").input_value() == "contains"
        assert rule.get_by_label("匹配内容").input_value() == "泵"
        path, body = next(item for item in posts if item[0] == "/receipts/shares/customers")
        assert path == "/receipts/shares/customers"
        assert {key: body[key] for key in ("customer_id", "name", "short_name", "match")} == {
            "customer_id": None, "name": "勇胜贸易有限公司", "short_name": "勇胜",
            "match": {"mode": "any", "conditions": [{"field": "sender_name", "op": "eq", "value": "勇胜"}]}}
        assert errors == []


def test_grouped_waybill_fields_and_per_rule_regex(app, browser):
    customer = dict(CUSTOMER)
    posts, errors, slow = [], [], []
    listing = _listing([])
    listing["customers"] = [customer]
    with browser.new_context(viewport={"width": 1440, "height": 960}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            parsed, request = urlparse(route.request.url), route.request
            if parsed.netloc != "console.test":
                return route.abort()
            if parsed.path == "/receipts/shares":
                return route.fulfill(content_type="text/html", body=app.template_env.get_template(
                    "receipt_shares.html").render(can_edit=True, app_title="测试", listing=listing))
            if parsed.path == "/receipts/shares/data":
                return route.fulfill(json={"ok": True, "data": listing})
            if request.method == "POST":
                match = request.post_data_json["match"]
                posts.append(match)
                if parsed.path.endswith("/customers"):
                    customer["match"] = match
                    return route.fulfill(json={"ok": True, "data": {"customer_id": 1, "matching_waybills": 2}})
                if match["conditions"][0]["value"] == "(":  # the server checks the database's actual pattern syntax
                    return route.fulfill(status=400, json={"ok": False, "message": "第 1 条正则表达式格式有误"})
                if match["conditions"][0]["value"] == "慢查询":
                    slow.append(route)
                    return
                return route.fulfill(json={"ok": True, "data": {"matching_waybills": 2, "capped": False, "sample": []}})
            path = CONSOLE_DIR / parsed.path.lstrip("/")
            if parsed.path.startswith("/static/") and path.is_file():
                return route.fulfill(path=str(path))
            return route.fulfill(status=404, body="")

        context.route("**/*", serve)
        page.goto(f"{ORIGIN}/receipts/shares")
        page.locator(".share-card-head [data-share-open-customers]").click()
        dialog = page.locator("[data-share-customer-dialog]")
        first = dialog.locator(".share-rule").first
        op = first.get_by_label("匹配方式")
        field = first.get_by_label("匹配字段")
        value = first.get_by_label("匹配内容")
        feedback = dialog.locator("[data-share-customer-feedback]")
        preview = dialog.locator("[data-share-rule-preview]")
        advanced = dialog.get_by_role("button", name="高级设置")
        advanced.focus()
        page.keyboard.press("Enter")
        assert advanced.get_attribute("aria-expanded") == "true"
        dialog.get_by_role("button", name="添加正则规则").click()
        assert dialog.locator(".share-rule").count() == 1 and op.input_value() == "regex"
        group = first.get_by_label("字段分组")
        choices = []
        for label in group.locator("option").all_text_contents():
            group.select_option(label=label)
            assert op.input_value() == "regex" and field.locator("option").count() <= 10
            choices.extend(field.locator("option").all_text_contents())
        assert sorted(choices) == sorted(option["label"] for option in match_field_options())
        group.select_option(label="常用字段")
        field.select_option(label="备注")
        value.fill("(")
        preview.click()
        dialog.get_by_text("第 1 条正则表达式格式有误").wait_for()
        assert value.input_value() == "(" and feedback.get_attribute("data-kind") == "error"
        value.fill("慢查询")
        with page.expect_request("**/receipts/shares/preview"):
            preview.click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').textContent === '正在试算…'")
        value.fill(r"1001-\d{10}$")
        assert slow
        with page.expect_response("**/receipts/shares/preview"):
            slow[0].fulfill(json={"ok": True, "data": {"matching_waybills": 99, "capped": False, "sample": []}})
        assert "重新试算" in feedback.inner_text()
        dialog.locator("[data-share-rule-add]").click()
        second = dialog.locator(".share-rule").last
        second.get_by_label("字段分组").select_option(label="收货信息")
        second.get_by_label("匹配字段").select_option(label="收货地址")
        second.get_by_label("匹配方式").select_option("regex")
        second.get_by_label("匹配内容").fill("长沙|株洲")
        dialog.get_by_label("同时满足全部").check()
        advanced.click()
        assert dialog.locator("[data-share-advanced-panel]").is_hidden()
        preview.click()
        dialog.get_by_text("当前规则匹配 2 张运单").wait_for()
        expected = {"mode": "all", "conditions": [{"field": "remark", "op": "regex", "value": r"1001-\d{10}$"},
                                                  {"field": "receiver_address", "op": "regex", "value": "长沙|株洲"}]}
        assert posts[-1] == expected
        dialog.locator("[data-share-customer-name]").fill(customer["name"])
        dialog.locator("[data-share-customer-short]").fill(customer["short_name"])
        dialog.locator("[data-share-customer-submit]").click()
        page.wait_for_function("document.querySelector('[data-share-customer-feedback]').dataset.kind === 'success'")
        assert posts[-1] == expected and value.input_value() == r"1001-\d{10}$"
        assert second.get_by_label("字段分组").input_value() == "收货信息"
        assert field.input_value() == "remark" and op.input_value() == "regex"
        for width, height in [(1440, 900), (720, 450), (667, 375), (390, 844), (320, 640)]:
            page.set_viewport_size({"width": width, "height": height})
            assert first.evaluate("""row => {
              const rects = Array.from(row.children, el => el.getBoundingClientRect());
              return row.scrollWidth <= row.clientWidth + 1 && rects.every((a, i) =>
                a.left >= 0 && a.right <= innerWidth && (innerWidth > 720 || a.height >= 44) &&
                rects.slice(i + 1).every(b => a.right <= b.left || b.right <= a.left ||
                  a.bottom <= b.top || b.bottom <= a.top));
            }"""), width
            if width <= 720:
                assert dialog.locator("#share-sender-search").evaluate("e => e.getBoundingClientRect().height >= 44")
            assert dialog.locator(".share-dialog-foot").evaluate("""foot => {
              const actions = Array.from(foot.querySelectorAll("button"), el => el.getBoundingClientRect().top);
              return Math.max(...actions) - Math.min(...actions) < 1;
            }"""), width
        page.keyboard.press("Escape")
        assert not dialog.is_visible() and not errors


def test_share_button_on_the_receipts_page_opens_its_own_tab(app, browser):
    """Regression: /receipts/shares shared the receipts tab key, so the click only re-activated the receipts tab."""
    from console.tests.test_receipts_management import _Handler, _ReceiptRepo, _build_app

    receipts_app = _build_app(_ReceiptRepo())
    handler = _Handler()
    handler.current_admin_user = {"id": 1, "username": "admin", "role": "super_admin"}
    receipts_app._render_receipts(handler, {})
    receipts_html = handler.wfile.getvalue().decode("utf-8")
    assert 'href="/receipts/shares" data-console-navigate' in receipts_html
    share_html = app.template_env.get_template("receipt_shares.html").render(can_edit=True, app_title="测试", listing=_listing([dict(SHARE)]))
    errors = []
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            parsed = urlparse(route.request.url)
            if parsed.netloc != "console.test":
                return route.abort()
            if parsed.path == "/receipts":
                return route.fulfill(content_type="text/html", body=receipts_html)
            if parsed.path == "/receipts/shares":
                return route.fulfill(content_type="text/html", body=share_html)
            path = CONSOLE_DIR / parsed.path.lstrip("/")
            if parsed.path.startswith("/static/") and path.is_file():
                return route.fulfill(path=str(path))
            return route.fulfill(status=404, body="")

        context.route("**/*", serve)
        page.goto(f"{ORIGIN}/receipts")
        page.locator('a[href="/receipts/shares"]').click()
        page.wait_for_function("location.pathname === '/receipts/shares'")
        # The page script runs after the tab is inserted; wait for its first render.
        page.locator(".main-content:not([hidden]) [data-share-rows] tr").first.wait_for()
        assert page.locator(".main-content:not([hidden]) [data-share-rows] tr").count() == 1
        # The receipts page stays open in its own tab beside it.
        assert page.locator(".main-content [data-receipts-page]").count() == 1
        assert errors == []


def test_share_viewer_can_browse_but_has_no_edit_controls(app, browser):
    with browser.new_context(viewport={"width": 1280, "height": 800}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        def serve(route):
            url = urlparse(route.request.url)
            if url.netloc != "console.test":
                return route.abort()
            if url.path == "/receipts/shares":
                html = app.template_env.get_template("receipt_shares.html").render(
                    app_title="测试", listing=_listing([dict(SHARE)]), can_edit=False,
                )
                return route.fulfill(content_type="text/html", body=html)
            if url.path.startswith("/static/"):
                file = (CONSOLE_DIR / url.path.lstrip("/")).resolve()
                if file.is_relative_to(CONSOLE_DIR / "static") and file.is_file():
                    return route.fulfill(path=str(file))
            return route.abort()

        page.route("**/*", serve)
        page.goto(ORIGIN + "/receipts/shares")
        page.locator("[data-share-rows] button").first.wait_for(state="visible")
        assert page.locator("[data-share-rows] button").all_text_contents() == ["复制"]
        assert page.locator("[data-share-open-create]:visible, [data-share-open-customers]:visible").count() == 0
        assert not errors


def test_space_empty_gallery_recheck_and_upload(app, browser):
    """The only navigation URL is internal. No visitor side effects, even on a phone."""
    import io
    from urllib.parse import unquote
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (96, 60), "#eff2f6").save(out, format="PNG")
    content = out.getvalue()
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        errors, posts, visits = [], [], []
        page.on("pageerror", lambda error: errors.append(str(error)))
        data = {"visible": 0, "hidden": 0, "matched": 0, "archived": 0, "fetchable": 0}
        restricted_dates = False
        listing = _listing([dict(SHARE, item_count=0)])
        record = {"platform": "ronghui", "waybill_no": "DEMO0003", "image_id": 13, "doc_date": "2026-12-03",
                  "kind": "receipt", "shipment_no": "1001-2600000001", "is_upload": True}

        def serve(route):
            req = route.request
            url = urlparse(req.url)
            query = parse_qs(url.query)
            if url.netloc != "console.test":
                visits.append(url.netloc)
                return route.abort()
            if url.path.startswith("/static/"):
                f = (CONSOLE_DIR / url.path.lstrip("/")).resolve()
                return route.fulfill(path=str(f)) if f.is_relative_to(CONSOLE_DIR / "static") and f.is_file() else route.abort()
            if url.path == "/receipts/shares":
                html = app.template_env.get_template("receipt_shares.html").render(can_edit=True, app_title="测试", listing=listing)
                return route.fulfill(content_type="text/html", body=html)
            if url.path == "/receipts/shares/image":
                assert query["id"] == ["3"] and query["image"] == ["13"]
                return route.fulfill(content_type="image/png", body=content)
            if url.path == "/receipts/shares/space":
                assert query["id"] == ["3"]
                if query.get("view") == ["orders"]:
                    result = {"orders": [{**record, "status": "尚未取图", "can_recheck": True}]}
                else:
                    n = data["hidden" if query["tab"] == ["removed"] else "visible"]
                    result = {"items": [record] if n else [], "stats": data, "active": True, "total": n,
                              "refresh_state": "ok", "record_version": 2 + len(posts), "scope": "all"}
                    if restricted_dates:
                        result.update(scope="by_date", date_from="2026-10-01", date_to="2026-10-31",
                                      stats=dict(data, outside_date=2))
            elif url.path == "/receipts/shares/data":
                result = listing
            elif url.path.startswith("/receipts/shares/3/") and req.method == "POST":
                action = url.path.rsplit("/", 1)[-1]
                if action == "upload":
                    meta = json.loads(unquote(req.headers["x-document-metadata"]))
                    assert meta["waybill_no"] == "DEMO0003" and meta["kind"] == "receipt"
                    assert meta["request_id"] == req.headers["x-browser-request-uuid"] and req.post_data_buffer == content
                else:
                    assert req.post_data_json["image_id"] == 13
                posts.append(action)
                data.update(visible=int(action != "hide"), hidden=int(action == "hide"), matched=1, archived=1, fetchable=1)
                result = {"record_version": 2 + len(posts)}
            else:
                return route.abort()
            route.fulfill(json={"ok": True, "data": result})

        context.route("**/*", serve)
        page.goto(f"{ORIGIN}/receipts/shares")
        page.evaluate("window.boyiAsk = async () => true")
        page.fill("[data-share-search]", "勇胜")
        link = page.locator('[data-space-link="3-link"]')
        assert link.get_attribute("href") == "/receipts/shares?space=3"
        link.click()
        page.get_by_text("当前规则没有命中运单", exact=False).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert page.is_hidden("[data-space-clear]")
        restricted_dates = True
        page.fill("[data-space-keyword]", "DEMO0003")
        page.locator("[data-space-filter] button[type=submit]").click()
        page.get_by_text("这段日期内没有匹配运单", exact=False).wait_for()
        assert "规则没有命中" not in page.inner_text("[data-space-reason]")
        restricted_dates = False
        page.click("[data-space-clear]")
        assert page.input_value("[data-space-keyword]") == ""
        page.get_by_text("当前规则没有命中运单", exact=False).wait_for()
        page.click("[data-space-rules]")
        assert page.input_value("[data-share-customer-pick]") == "1"
        page.locator("[data-share-customer-dialog] [data-share-close]").first.click()
        data.update(matched=1, fetchable=1)
        page.click("[data-space-add]")
        page.click("[data-order-rows] button")
        page.select_option("[data-order-kind]", "receipt")
        page.set_input_files("[data-order-files]", {"name": "sample.png", "mimeType": "image/png", "buffer": content})
        page.click("[data-order-upload]")
        page.click(".space-thumb")
        page.wait_for_function("document.querySelector('[data-space-full]').naturalWidth === 96")
        page.click("[data-space-preview] [data-share-close]")
        page.get_by_role("button", name="移出本链接").click()
        page.get_by_text("已移出 1", exact=True).click()
        page.get_by_role("button", name="恢复到本链接").click()
        page.get_by_text("共享中 1", exact=True).click()
        page.locator(".space-thumb").wait_for()
        for width in [320, 1440]:
            page.set_viewport_size({"width": width, "height": 850})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.click("[data-space-back]")
        assert page.input_value("[data-share-search]") == "勇胜"
        assert posts == ["upload", "hide", "restore"]
        assert "r.example.test" not in visits and not errors
