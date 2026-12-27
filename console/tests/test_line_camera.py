"""The camera has a narrow capability, never an administrator session."""

import json
from urllib.parse import urlsplit

import pytest

from console.line_camera import CameraBroker, CameraError
from console.tests.test_manual_saved_print_flow import CONSOLE_DIR, ORIGIN, app as app


def test_invitation_is_single_use_approved_by_owner_and_expires():
    clock = [0]
    broker = CameraBroker(lambda: clock[0])
    data = broker.signal({"op": "create"}, owner="desk")
    with pytest.raises(CameraError):
        broker.signal(dict(data, op="state"), owner="another")
    auth = broker.signal(dict(data, op="claim"))
    with pytest.raises(CameraError):
        broker.signal(dict(data, op="claim"))
    with pytest.raises(CameraError):
        broker.signal(dict(data, op="approve", **auth))
    with pytest.raises(CameraError):
        broker.signal(dict(data, op="offer", sdp="v=0", **auth))
    clock[0] = 121
    with pytest.raises(CameraError):
        broker.signal(dict(data, op="approve"), owner="desk")


def test_lan_photo_transfer(app):
    from playwright.sync_api import sync_playwright

    broker = CameraBroker()
    invites = []
    errors = []

    def serve(route):
        request = route.request
        path = urlsplit(request.url).path
        if path.startswith("/static/"):
            resource = CONSOLE_DIR / path[1:]
            if resource.is_file():
                return route.fulfill(path=resource)
            return route.fulfill(status=404)
        if request.method == "POST":
            body = json.loads(request.post_data)
            try:
                result = broker.signal(body, owner="desk" if path == "/line-waybills/camera" else "")
            except CameraError as exc:
                return route.fulfill(status=400, json={"ok": False, "message": str(exc)})
            if body["op"] == "create":
                invites.append(result["pair"] + "." + result.pop("invite"))
                result["qr"] = "data:,"
            return route.fulfill(json=dict(result, ok=True))
        if path == "/line-camera":
            return route.fulfill(
                content_type="text/html", body=app.template_env.get_template("line_camera.html").render()
            )
        return route.fulfill(
            content_type="text/html",
            body="""<!doctype html><html lang="zh-CN">
            <title>取景测试</title><main><h1>测试</h1><video muted autoplay playsinline></video>
            <img hidden alt="连接"><button hidden>确认</button><p></p></main>
            <script src="/static/line_camera.js"></script></html>""",
        )

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"])
        with browser.new_context(permissions=["camera"]) as ctx:
            ctx.route("**/*", serve)
            desk = ctx.new_page()
            mobile = ctx.new_page()
            for page in (desk, mobile):
                page.on("pageerror", lambda e: errors.append(str(e)))
            desk.goto(ORIGIN + "/test")
            desk.evaluate("""() => {
              const q = s => document.querySelector(s);
              window.cam = LineCamera({video:q('video'),qr:q('img'),approve:q('button'),
                say:t=>q('p').textContent=t,ready:v=>window.connected=v,
                receive:async b=>{const image=await createImageBitmap(b);window.size=[image.width,image.height,b.size]}});
            }""")
            desk.wait_for_function("document.querySelector('img').src !== ''")
            denied = ctx.new_page()
            denied.add_init_script("""navigator.mediaDevices.getUserMedia = async () => {
                throw new DOMException('permission denied', 'NotAllowedError');
            };""")
            denied.goto(ORIGIN + "/line-camera#" + invites[0])
            denied.locator("#phone-open").click()
            denied.get_by_text("请允许相机权限并重新扫码。").wait_for(timeout=4000)
            assert not denied.evaluate("document.querySelector('video').srcObject")
            denied.close()
            mobile.goto(ORIGIN + "/line-camera#" + invites[0])
            mobile.locator("#phone-open").click()
            desk.locator("button").click(timeout=8000)
            desk.wait_for_function("window.connected && document.querySelector('video').videoWidth>0", timeout=18000)
            desk.evaluate("cam.shoot()")
            desk.wait_for_function("!!window.size", timeout=12000)
            width, height, size = desk.evaluate("window.size")
            assert max(width, height) >= 1280 and size > 1000
            mobile.evaluate("window.dispatchEvent(new Event('offline'))")
            desk.wait_for_function("!window.connected", timeout=6000)
            mobile.evaluate("window.dispatchEvent(new Event('online'))")
            desk.wait_for_function("window.connected && document.querySelector('video').videoWidth>0", timeout=26000)
            desk.evaluate("window.size=null;cam.shoot()")
            desk.wait_for_function("!!window.size", timeout=12000)
            mobile.evaluate("""() => {
              window.track = document.querySelector('video').srcObject.getVideoTracks()[0];
              window.hidePhone = hidden => {
                Object.defineProperty(document, "hidden", {configurable: true, value: hidden});
                document.dispatchEvent(new Event("visibilitychange"));
              };
              hidePhone(true);
            }""")
            desk.wait_for_function("!window.connected", timeout=6000)
            assert not desk.evaluate("cam.shoot()")
            mobile.evaluate("hidePhone(false)")
            desk.wait_for_function("window.connected && document.querySelector('video').videoWidth>0", timeout=26000)
            mobile.locator("#phone-stop").click()
            desk.wait_for_function("!window.connected", timeout=6000)
            assert mobile.evaluate("track.readyState === 'ended' && !document.querySelector('video').srcObject")
            assert not errors
        browser.close()


def test_real_console_invitation_is_not_a_business_session(app):
    from base64 import b64decode
    from http.client import HTTPConnection
    from threading import Thread

    import cv2
    import numpy as np

    from console.app import ConsoleHTTPServer
    from console.routes import ConsoleRouteDispatcher
    from console.services.http_io import ConsoleHTTPIO

    app.routes = ConsoleRouteDispatcher()
    app._send_html = ConsoleHTTPIO._send_html.__get__(app)
    app._handle_isolated_original_page_request = lambda *a, **k: False
    app._active_original_page_proxy_disabled = lambda *a: False

    def login(handler):
        role = handler.headers.get("X-Fixture-Role")
        if not role:
            return None
        user = {"id": 1, "role": "admin", "username": "test-camera", "access_permissions": (
            "line_waybills:view", "line_waybills:" + role, "waybill.write:view", "waybill.write:" + role,
        )}
        app._set_current_admin_user(handler, user)
        return user

    app._authenticated_user_from_request = login
    server = ConsoleHTTPServer(("127.0.0.1", 0), app._build_handler())
    t = Thread(target=server.serve_forever, daemon=True)
    t.start()
    origin = f"http://127.0.0.1:{server.server_port}"

    def call(path, body=None, role="", source=origin):
        con = HTTPConnection("127.0.0.1", server.server_port, timeout=4)
        try:
            con.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body),
                {
                    "Content-Type": "application/json",
                    "X-Fixture-Role": role,
                    "Origin": source,
                    "X-Requested-With": "XMLHttpRequest",
                },
            )
            res = con.getresponse()
            raw = res.read()
            return res.status, json.loads(raw) if "application/json" in res.getheader("Content-Type", "") else raw
        finally:
            con.close()

    try:
        assert call("/line-waybills/list")[0] == 401
        assert call("/line-camera")[0] == 200
        assert call("/line-waybills/camera", {"op": "create"}, "view")[0] == 403
        assert call("/line-waybills/camera", {"op": "create"}, "operate", "https://foreign.invalid")[0] == 403
        status, data = call("/line-waybills/camera", {"op": "create"}, "operate")
        assert status == 200
        image = cv2.imdecode(np.frombuffer(b64decode(data["qr"].partition(",")[2]), np.uint8), cv2.IMREAD_GRAYSCALE)
        # This is the original, axis-aligned PNG. With random invitations OpenCV
        # occasionally mislocates the corners. Decode the actual pixels using
        # the black module bounds, retaining the full HTTP claim and replay checks.
        x, y, w, h = cv2.boundingRect(cv2.bitwise_not(image))
        assert w == h and w > 0 and x > 0 and y > 0
        right, bottom = x + w - 1, y + h - 1
        corners = np.array([[[x, y], [right, y], [right, bottom], [x, bottom]]], dtype=np.float32)
        uri = cv2.QRCodeDetector().decode(image, corners)[0]
        assert uri.startswith(origin + "/line-camera#")
        pair, invite = urlsplit(uri).fragment.split(".")
        assert pair == data["pair"] and invite
        claim = {"pair": pair, "invite": invite, "op": "claim"}
        status, phone = call("/line-camera/signal", claim)
        assert status == 200 and phone["phone"]
        assert call("/line-camera/signal", claim)[0] == 400
        assert call("/line-waybills/archive", phone)[0] == 401
        assert call("/waybills/order", phone)[0] == 401
        assert call("/waybills/order-camera", phone)[0] == 401
        assert call("/waybills/order-camera", {"op": "create"}, "view")[0] == 403
        assert call("/waybills/order-camera", {"op": "create"}, "operate", "https://foreign.invalid")[0] == 403
        assert call("/waybills/order-camera", dict(pair=pair, op="approve"), "operate")[0] == 400
        order_status, order = call("/waybills/order-camera", {"op": "create"}, "operate")
        assert order_status == 200 and order["qr"].startswith("data:image/png;base64,")
        assert call("/line-waybills/camera", dict(pair=order["pair"], op="state"), "operate")[0] == 400
        assert call("/waybills/order-camera", dict(pair=order["pair"], op="end"), "operate")[0] == 200
        assert call("/line-waybills/camera", dict(pair=pair, op="approve"), "operate")[1]["approved"]
        assert call("/line-camera/signal", dict(pair=pair, phone=phone["phone"], op="end"))[0] == 200
    finally:
        server.shutdown()
        t.join()
        server.server_close()
