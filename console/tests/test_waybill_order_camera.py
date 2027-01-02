"""Two browser pages, an in-memory broker and actual RTCPeerConnection still transfers."""

from base64 import b64decode
from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image

from console.line_camera import CameraBroker, CameraError
from console.tests.test_waybill_order_page import ROOT, browser_page, image_bytes

# A controlled live camera track. No physical camera, external server or real order is used.
PHONE = """
const canvas = document.createElement('canvas');
canvas.width = 1440; canvas.height = 1080;
const ctx = canvas.getContext('2d');
let state = 'empty', frames = 0;
window.place = value => state = value;
window.wakes = 0;
Object.defineProperty(navigator, 'wakeLock', {configurable: true, value: {
  request: async type => {
    if (type !== 'screen') throw Error('unexpected request');
    if (window.rejectLock) throw Error('disabled');
    const lock = new EventTarget();
    window.wakes++;
    lock.release = async () => {
      window.wakes--;
      lock.dispatchEvent(new Event('release'));
    };
    return lock;
  }
}});
function draw() {
  const dx = state === "moving" ? Math.round(Math.sin(frames++ / 2) * 105) : 0;
  ctx.fillStyle = '#444';
  ctx.fillRect(0, 0, 1440, 1080);
  if (state !== "empty") {
    ctx.fillStyle = 'white';
    ctx.fillRect(155 + dx, 18, 1130, 1044);
    ctx.fillStyle = 'black';
    ctx.font = 'bold 48px sans-serif';
    ctx.fillText(state === 'next' ? 'SECOND WAYBILL' : 'TEST WAYBILL', 230 + dx, 110);
    ctx.font = '39px monospace';
    for (let i = 0; i < 10; i++) {
      ctx.fillText(state === 'next' ? 'CHANGE  8521  LABEL  XYZ' : 'DEMO  SAMPLE  ABCD  1234  EFG',
                   250 + dx, (state === 'next' ? 180 : 205) + i * 78);
    }
  }
}
draw();
setInterval(draw, 80);
navigator.mediaDevices.getUserMedia = async options => {
  if (options.audio !== false) throw Error("Unexpected microphone");
  window.testTrack = canvas.captureStream(12);
  return window.testTrack;
};
"""


class Camera:
    def __init__(self):
        self.invitation = ""
        self.context = None
        self.broker = CameraBroker()
        self.errors = []

    def serve(self, route):
        path = urlsplit(route.request.url).path
        if path == "/line-camera":
            route.fulfill(body=(ROOT / "templates/line_camera.html").read_text(encoding="utf-8"), content_type="text/html")
            return True
        if path not in ("/waybills/order-camera", "/line-camera/signal"):
            return False
        data = route.request.post_data_json
        owner = "order:1" if path == "/waybills/order-camera" else ""
        try:
            result = self.broker.signal(data, owner=owner)
        except CameraError as exc:
            route.fulfill(status=400, json={"ok": False, "message": str(exc)})
            return True
        if "invite" in result:
            self.invitation = result["pair"] + "." + result.pop("invite")
            result["qr"] = "data:,"
        route.fulfill(json={"ok": True, **result})
        return True

    def connect(self, page, script=PHONE):
        page.locator('[data-order-command="camera"]').click()
        page.locator("[data-scan-qr]:not([hidden])").wait_for(state="attached")
        mobile = self.context.new_page()
        mobile.on("pageerror", lambda e: self.errors.append(str(e)))
        mobile.add_init_script(script)
        mobile.goto("https://console.test/line-camera#" + self.invitation)
        assert not mobile.evaluate("location.hash")
        mobile.locator("#phone-open").click()
        approve = page.locator("[data-scan-approve]")
        approve.wait_for(timeout=12000)
        assert approve.inner_text().split()[-1] in mobile.locator("#phone-status").inner_text()
        assert page.locator("[data-scan-shoot]").is_disabled()
        approve.click()
        page.wait_for_function("!document.querySelector('[data-scan-shoot]').disabled", timeout=25000)
        return mobile


def photos(provider):
    return [p for p in provider.calls if p["action"] == "recognize"]


def test_phone_scan_autofill_stable_only_once_and_manual_retake():
    camera = Camera()
    with browser_page(camera=camera) as (page, provider):
        name = page.locator("#field_receiver_name")
        name.fill("已核实姓名")
        mobile = camera.connect(page)
        assert not page.locator("[data-scan-auto]").is_checked()
        mobile.wait_for_function("window.wakes === 1")
        mobile.locator("#phone-awake").uncheck()
        mobile.wait_for_function("window.wakes === 0")
        mobile.locator("#phone-awake").check()
        mobile.wait_for_function("window.wakes === 1")
        page.locator("[data-scan-auto]").check()
        page.wait_for_timeout(1900)
        assert not photos(provider)
        mobile.evaluate("place('moving')")
        page.wait_for_timeout(2300)
        assert not photos(provider)
        mobile.evaluate("place('stable')")
        page.locator('[data-carrier="yunda"]').wait_for(timeout=14000)
        page.wait_for_timeout(2600)
        assert len(photos(provider)) == 1
        raw = b64decode(photos(provider)[0]["image"], validate=True)
        with Image.open(BytesIO(raw)) as photo:
            assert photo.size == (1440, 1080) and photo.format == "JPEG" and not photo.getexif()
        assert name.input_value() == "已核实姓名"
        assert page.locator("#field_goods_name_lines").input_value() == "配件"
        assert not page.locator("#field_freight_fee").input_value()
        assert not name.get_attribute("data-order-ocr")
        assert page.locator("#field_goods_name_lines").get_attribute("data-order-ocr") == "suggested"
        page.locator("[data-order-review-next]").click()
        assert page.locator("#field_destination_site:focus").count() == 1
        assert all(c["action"] not in ("select", "confirm") for c in provider.calls)
        page.evaluate("window.boyiAsk = async () => true")
        page.locator('[data-order-command="next"]').click()
        page.wait_for_timeout(2450)
        assert len(photos(provider)) == 1 and not name.input_value()
        mobile.evaluate("place('empty')")
        page.locator("[data-scan-guide]").filter(has_text="等待单据").wait_for(timeout=6000)
        mobile.evaluate("place('next')")
        page.locator('[data-carrier="yunda"]').wait_for(timeout=14000)
        assert len(photos(provider)) == 2 and name.input_value() != "已核实姓名"
        assert photos(provider)[0]["image"] != photos(provider)[1]["image"]
        assert len([p for p in provider.calls if p["action"] == "start"]) == 2
        name.fill("手工修正第二票")
        # Changing a name now keeps the current price visible. Wait for
        # the actual retake, not an already visible provider.
        with page.expect_request(lambda r: r.url.endswith("/waybills/order")
                                 and r.post_data_json["action"] == "recognize", timeout=9000):
            page.locator("[data-scan-shoot]").click()
        page.locator('[data-carrier="yunda"]').wait_for(timeout=9000)
        assert len(photos(provider)) == 3 and name.input_value() == "手工修正第二票"
        assert all(p["action"] not in {"select", "confirm"} for p in provider.calls)
        page.locator("[data-scan-close]").click()
        mobile.wait_for_function("testTrack.getVideoTracks()[0].readyState === 'ended'", timeout=10000)
        assert mobile.evaluate("window.wakes") == 0
        assert page.locator("#order-scanner").is_hidden()
        assert not camera.errors


def test_changed_ticket_and_disconnect_drop_stale_phone_photos():
    camera = Camera()
    with browser_page(camera=camera) as (page, provider):
        mobile = camera.connect(page, PHONE + "window.rejectLock = true;")
        mobile.locator("#phone-status").filter(has_text="未允许保持亮屏").wait_for()
        assert mobile.evaluate("window.wakes") == 0 and not mobile.locator("#phone-awake").is_checked()
        mobile.evaluate("place('stable')")
        page.evaluate("""() => {
          const make = window.createImageBitmap;
          window.createImageBitmap = (...args) => new Promise(resolve => {
            window.releasePhoto = () => resolve(make(...args));
          });
        }""")
        page.locator("[data-scan-shoot]").click()
        page.wait_for_function("!!window.releasePhoto")
        page.locator("#field_sender_name").fill("拍照后改动")
        page.evaluate("releasePhoto()")
        page.locator("[data-scan-status]").filter(has_text="照片未使用").wait_for()
        assert not photos(provider)
        page.locator("[data-scan-auto]").check()
        page.evaluate("delete window.releasePhoto")
        page.locator("[data-scan-shoot]").click()
        page.wait_for_function("!!window.releasePhoto")
        mobile.locator("#phone-stop").click()
        page.locator("[data-scan-live]").wait_for(state="hidden", timeout=9000)
        page.evaluate("releasePhoto()")
        page.locator("[data-scan-status]").filter(has_text="照片未使用").wait_for()
        assert not page.locator("[data-scan-auto]").is_checked()
        assert not photos(provider) and not camera.errors


def test_new_ticket_requires_removing_the_sheet_while_the_first_capture_is_in_flight():
    camera = Camera()
    with browser_page(camera=camera) as (page, provider):
        mobile = camera.connect(page)
        page.locator("#field_sender_name").fill("第一票")
        page.locator('[data-order-command="save"]').click()
        page.locator('[data-order-command="next"]').wait_for()
        page.evaluate("window.boyiAsk = async () => true")
        # Hold the first capture on the phone until the operator has changed tickets.
        mobile.evaluate("""() => {
          const send = RTCDataChannel.prototype.send;
          const held = [];
          RTCDataChannel.prototype.send = function (data) {
            held.push(() => send.call(this, data));
            if (typeof data !== 'string') window.photoReady = true;
          };
          window.flushPhoto = () => {
            RTCDataChannel.prototype.send = send;
            held.forEach(fn => fn());
          };
          place('stable');
        }""")
        page.locator("[data-scan-auto]").check()
        mobile.wait_for_function("window.photoReady", timeout=15000)
        page.locator('[data-order-command="next"]').click()
        mobile.evaluate("flushPhoto()")
        page.wait_for_timeout(3200)
        assert not photos(provider)
        assert not page.locator("#field_sender_name").input_value()
        mobile.evaluate("place('empty')")
        page.locator("[data-scan-guide]").filter(has_text="等待单据").wait_for(timeout=7000)
        mobile.evaluate("place('next')")
        page.locator('[data-carrier="yunda"]').wait_for(timeout=14000)
        assert len(photos(provider)) == 1
        assert not camera.errors


def test_explicit_local_file_when_direct_camera_is_unavailable():
    with browser_page(320, 740) as (page, provider):
        page.evaluate("window.RTCPeerConnection = undefined")
        page.locator("#field_sender_name").fill("已确认发件人")
        page.locator('[data-order-command="camera"]').press("Enter")
        page.locator("[data-scan-status]").filter(has_text="此页无法直连手机").wait_for()
        assert page.locator("[data-scan-retry]").is_hidden() and not provider.calls
        assert page.locator("[data-scan-instructions]").is_hidden()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        with page.expect_file_chooser() as picker:
            page.locator("[data-scan-upload]").press("Enter")
        picker.value.set_files({"name": "sample.png", "mimeType": "image/png", "buffer": image_bytes()})
        page.locator('[data-carrier="yunda"]').wait_for()
        assert page.locator("#order-scanner").is_hidden()
        assert page.locator("#field_sender_name").input_value() == "已确认发件人"
        assert [call["action"] for call in provider.calls] == ["start", "recognize", "quote"]


def test_late_photo_chunks_cannot_be_used_by_the_next_capture():
    camera = Camera()
    with browser_page(camera=camera) as (page, provider):
        mobile = camera.connect(page)
        page.locator("#field_sender_name").fill("第一票")
        page.locator('[data-order-command="save"]').click()
        page.locator('[data-order-command="next"]').wait_for()
        # Keep the first photo's body until the second request has been received on the phone.
        mobile.evaluate("""() => {
          const send = RTCDataChannel.prototype.send;
          const old = [];
          let first = true, remaining = 0;
          RTCDataChannel.prototype.send = function (data) {
            if (typeof data === "string" && JSON.parse(data).size) {
              if (first) remaining = JSON.parse(data).size;
              else old.splice(0).forEach(chunk => send.call(this, chunk));
            } else if (remaining) {
              old.push(data);
              remaining -= data.byteLength;
              if (!remaining) { first = false; window.held = true; }
              return;
            }
            send.call(this, data);
          };
        }""")
        page.evaluate("""() => {
          const schedule = window.setTimeout;
          window.setTimeout = (fn, ms, ...rest) => {
            if (ms !== 25000) return schedule(fn, ms, ...rest);
            window.expirePhoto = fn;
            return 0;
          };
          window.boyiAsk = async () => true;
        }""")
        page.locator("[data-scan-shoot]").click()
        mobile.wait_for_function("window.held")
        page.evaluate("expirePhoto()")
        page.locator("[data-scan-status]").filter(has_text="超时").wait_for()
        assert not photos(provider)
        page.locator('[data-order-command="next"]').click()
        mobile.evaluate("place('next')")
        mobile.wait_for_function("""() => {
          const c = document.createElement("canvas").getContext("2d");
          c.drawImage(document.querySelector("video"), -190, -300);
          return c.getImageData(0, 0, 1, 1).data[0] > 240;
        }""")
        page.locator("[data-scan-shoot]").click()
        page.locator('[data-carrier="yunda"]').wait_for(timeout=12000)
        assert len(photos(provider)) == 1
        with Image.open(BytesIO(b64decode(photos(provider)[0]["image"], validate=True))) as photo:
            assert photo.getpixel((190, 300))[0] > 240  # New sheet, never the old grey desk.
        assert not camera.errors
