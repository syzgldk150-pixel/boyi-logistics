"""Exercise the packaged assets with synthetic camera frames. No station or real printer needed."""

import functools
import os
import threading
import unittest
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from playwright.sync_api import sync_playwright, expect

BASE = Path(__file__).resolve().parents[1]
ASSETS = BASE / "app/build/intermediates/assets/debug/mergeDebugAssets"


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


class DriverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert (ASSETS / "index.html").is_file(), "Build :app:assembleDebug before testing"
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ASSETS)))
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.http.shutdown()
        cls.http.server_close()

    def setUp(self):
        self.p = self.browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True)
        self.errors = []
        self.p.on("pageerror", lambda e: self.errors.append(str(e)))
        self.p.set_default_timeout(5000)
        self.p.add_init_script("""navigator.mediaDevices.getUserMedia=async ()=>{
          const c=document.createElement('canvas'); c.width=960; c.height=720;
          const ctx=c.getContext('2d');
          window.drawCode=text=>{
            ctx.fillStyle='white'; ctx.fillRect(0,0,c.width,c.height);
            if(!text) return;
            if (text.startsWith('BOYI2|')) {
              const qr=new ZXing.QRCodeWriter().encode(text,ZXing.BarcodeFormat.QR_CODE,300,300,new Map());
              ctx.fillStyle='black';
              for(let y=0;y<300;y++)for(let x=0;x<300;x++)if(qr.get(x,y))ctx.fillRect(330+x,210+y,1,1);
              return;
            }
            // Fixed independent Code 128 fixtures generated with python-barcode.
            const bits=({
              R000000068320001:'110100100001100010111010111011110110110011001101100110011011001100100110010001011110010011001001110110110011001011110111010011100110110001011101100011101011',
              R00000006832:'11010010000110001011101011101111011011001100110110011001101100110010011001000101111001001011110111011001110010111101110101100011101011'
            })[text];
            ctx.fillStyle='black';
            for(let i=0;i<bits.length;i++)if(bits[i]==='1')ctx.fillRect(480-bits.length*2+4*i,270,4,180);
          };
          drawCode(window.currentCode);
          const stream=c.captureStream(10);
          window.testStream=stream;
          const tick=setInterval(()=>{if(!stream.active)clearInterval(tick);else ctx.fillRect(0,0,1,1)},100);
          return stream;
        }""")
        self.p.goto(f"http://127.0.0.1:{self.http.server_port}/index.html")
        self.p.locator("nav").wait_for()

    def tearDown(self):
        self.p.close()
        self.assertFalse(self.errors)

    def tap(self, action, which=0):
        self.p.locator(f'button[data-act="{action}"]').nth(which).click()

    def tab(self, name):
        self.p.locator(f'nav [data-id="{name}"]').click()

    def snap(self, label):
        self.assertTrue(self.p.evaluate("document.documentElement.scrollWidth<=innerWidth"))
        if path := os.getenv("DRIVER_SHOTS"):
            self.p.evaluate("document.fonts.ready")
            self.p.screenshot(path=Path(path) / f"{label}.png", full_page=False)

    def test_batch(self):
        self.snap("home")
        self.tab("pool")
        self.snap("pool")
        self.tap("scan")
        self.tap("examples")
        self.tap("example", 1)
        self.p.get_by_text("已加入领取区").wait_for()
        self.tap("typed")
        self.p.fill("#manual", "R000000050760001")
        self.tap("add")
        expect(self.p.locator("#notice")).to_contain_text("已在领取区")
        self.p.evaluate("document.querySelector('#notice').hidden=true")
        self.tap("examples")
        self.tap("example", 0)
        self.snap("scan")
        self.tap("tab")
        expect(self.p.locator("[data-pick]")).to_have_count(2)
        self.p.locator("[data-pick]").first.uncheck()
        expect(self.p.locator(".dock")).to_contain_text("1 票")
        self.p.locator("#all").check()
        self.snap("basket")
        self.tap("batch")
        expect(self.p.locator(".card .tag", has_text="已模拟打印")).to_have_count(2)
        self.p.reload()
        self.tab("route")
        expect(self.p.locator(".delivery")).to_have_count(1)
        self.snap("route")
        self.tab("basket")
        self.tap("release")
        self.tap("doRelease")
        expect(self.p.locator(".card")).to_have_count(1)

    def test_real_barcode_decoding(self):
        self.tap("scan")
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.p.evaluate("drawCode('R000000068320001')")
        self.p.get_by_text("已加入领取区").wait_for()
        self.tap("tab")
        self.assertEqual(self.p.evaluate("testStream.getTracks()[0].readyState"), "ended")
        self.tab("home")
        self.p.evaluate("window.currentCode='R00000006832'")
        self.tap("photo")
        self.p.get_by_text("已识别", exact=False).wait_for()
        self.tap("shoot")
        self.tap("accept")
        self.p.get_by_text("拍回单", exact=True).wait_for()
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.tap("shoot")
        self.tap("accept")
        self.p.get_by_text("我的派送").wait_for()
        self.p.reload()
        self.tab("more")
        self.tap("review")
        expect(self.p.locator(".evidence")).to_have_count(2)
        self.tap("close")
        self.tap("account")
        expect(self.p.locator(".warning")).to_contain_text("练习账单")
        expect(self.p.locator(".wallet").nth(1)).to_contain_text("¥13.00")
        expect(self.p.locator(".balance")).to_have_text("¥15.00")
        self.tab("more")
        self.tap("reset")
        self.tap("clear")
        self.p.get_by_text("我的派送").wait_for()
        self.assertEqual(self.p.evaluate("pending.length"), 0)

    def test_login_statement_issue_and_logout(self):
        self.p.add_init_script("""window.Driver={vault:s=>s,buzz(){},logout(){},
          send(id,action,body){
            const entry=demoRun().rows[0];entry.owner="me";entry.receipt=false;entry.pay="60.00";entry.cod="120.00";
            const server={name:"示例司机",profile:"driver-v2-1",rows:[entry]};
            if(action==="issue"){window.issue=JSON.parse(body).reason;entry.issue=issue;}
            if(action==="account"){
              const amounts={delivery:"10.0000",value:"3.0000",extra:"2.0000",collect:"60.0000"};
              onOffice(id,JSON.stringify({...amounts,balance:"15.0000",pending:"0.0000",missing:0,items:[
                {...amounts,state:"已确认",no:entry.no,date:"2026-12-15",payable:"15.0000"}]}));
            }else onOffice(id,JSON.stringify(server));
          }};""")
        self.p.reload()
        self.snap("welcome")
        self.p.locator("#user").fill("example")
        self.p.locator("#pass").fill("synthetic-only")
        self.snap("login")
        self.tap("enter")
        self.p.get_by_text("我的派送").wait_for()
        self.p.locator("#notice").evaluate("el=>el.hidden=true")
        expect(self.p.locator(".tag", has_text="到付运费 ¥60.00")).to_have_count(1)
        expect(self.p.locator(".tag", has_text="代收货款 ¥120.00")).to_have_count(1)
        self.snap("delivery")
        self.tap("account")
        expect(self.p.locator(".balance")).to_have_text("¥15.00")
        self.snap("statement")
        self.tab("basket")
        self.tap("issue")
        self.tap("reason")
        expect(self.p.locator(".tag", has_text="联系不上")).to_have_count(1)
        self.tab("more")
        self.tap("logout")
        self.tap("exitAccount")
        self.p.locator("#user").wait_for()
        self.assertIsNone(self.p.evaluate("localStorage.getItem('runV2')"))

    def test_pairing_code(self):
        self.p.evaluate("""() => {
            window.currentCode='BOYI2|synthetic';
            window.Driver={vault:s=>s,send(id,action,body){
              if(action==='pair' && JSON.parse(body).qr===currentCode)
                onOffice(id, JSON.stringify({rows:[],name:'联调司机',profile:'desk'}));
              else onOffice(id, JSON.stringify({error:'未连接'}));
            }};
        }""")
        self.tap("pair")
        self.p.get_by_text("联调司机", exact=True).wait_for()
        self.tab("pool")
        expect(self.p.locator(".empty")).to_contain_text("没有符合条件")

    def test_offline_photo_transfer(self):
        self.p.evaluate("""() => {
          const r=demoRun().rows[0];
          r.owner='me'; r.receipt=false;
          state={name:'试用司机', profile:'synthetic', rows:[r], updated:Date.now()};
          window.serverState=structuredClone(state);
          window.offline=true;
          window.sentCount=0;
          window.Driver={vault:s=>s,buzz(){}, send(id,action,body){
            let reply=serverState;
            if (offline) reply={error:'未连接办公室'};
            else if (action==='proof') {
              window.sentCount++;
              serverState.rows[0].proof=true;
              reply={id:JSON.parse(body).id};
            }
            onOffice(id,JSON.stringify(reply));
          }};
          persist();render();window.currentCode=r.no;
        }""")
        self.tap("photo")
        self.p.get_by_text("已识别", exact=False).wait_for()
        self.tap("shoot")
        self.tap("accept")
        self.p.locator(".sync").filter(has_text="未连接办公室").wait_for()
        self.p.evaluate("() => {offline=false; return sync()}")
        self.p.evaluate("() => sync()")
        self.assertEqual(self.p.evaluate("[pending.length, sentCount, own()[0].proof]"), [0, 1, True])

    def test_single_and_denial(self):
        self.tab("pool")
        self.tap("one", 2)
        expect(self.p.locator(".card .tag", has_text="已模拟打印")).to_have_count(1)
        self.p.evaluate("() => {navigator.mediaDevices.getUserMedia=async()=>{throw Error('denied')}}")
        self.tap("scan")
        self.p.get_by_text("重试相机").wait_for()
        self.tap("exit")
        self.tab("pool")
        self.p.fill("#query", "工业")
        expect(self.p.locator(".card")).to_have_count(1)
        for width, height in [(320, 640), (667, 375), (412, 890)]:
            self.p.set_viewport_size({"width": width, "height": height})
            self.snap(f"pool-{width}")


if __name__ == "__main__":
    unittest.main()
