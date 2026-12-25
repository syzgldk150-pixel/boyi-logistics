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
    def translate_path(self, path):
        translated = Path(super().translate_path(path))
        if os.getenv("DRIVER_ASSETS") == "source":
            source = BASE / "app/src/main/assets" / translated.relative_to(ASSETS)
            if source.is_file():
                return str(source)
        return str(translated)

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

    def test_start_on_pickup_then_delivery_without_moving_during_claim(self):
        expect(self.p.locator("nav button")).to_have_text(["接单", "送货", "路线", "我的"])
        active = self.p.locator('nav [aria-current="page"]')
        expect(active).to_have_text("接单")
        expect(self.p.locator("[data-act=scan]")).to_be_in_viewport()
        self.tap("claim")
        expect(active).to_have_text("接单")
        expect(self.p.locator("#poolFooter [data-id=home]")).to_be_visible()
        self.p.reload()
        expect(active).to_have_text("送货")
        expect(self.p.locator(".basket-card [data-act=photo]")).to_be_in_viewport()
        expect(self.p.locator(".basket-card [data-act=release]")).to_be_visible()
        expect(self.p.locator("[data-act=parent],.next, .shift")).to_have_count(0)
        self.tap("details", 2)
        self.assertTrue(self.p.evaluate("driverBack()"))
        expect(self.p.locator(".stats [aria-pressed=true]")).to_have_attribute("data-id", "all")
        self.p.evaluate("()=>{own()[0].signed=true;persist()}")
        self.p.reload()
        expect(active).to_have_text("接单")

    def test_pickup_card_rejects_reassigned_or_new_version_before_claim(self):
        for change in ["version++", "owner='other'", "signed=true"]:
            self.p.evaluate("()=>{state=demoRun();go('pool')}")
            first = self.p.locator(".pick-ticket [data-act=claim]").first
            self.p.evaluate("state.rows[0]." + change)
            first.click()
            expect(self.p.locator("#notice")).to_contain_text("已变化")
            self.assertEqual(self.p.evaluate("own().length"), 0)

    def test_pickup_and_paused_route_open_one_delivery_list(self):
        self.tap("claim")
        self.p.locator("#query").fill("示例")
        self.p.evaluate("window.scrollTo(0,330)")
        # Interact at the sticky button's current position without auto-scrolling the document.
        dock = self.p.locator("#poolFooter button").bounding_box()
        self.p.touchscreen.tap(dock["x"] + dock["width"]/2, dock["y"] + dock["height"]/2)
        expect(self.p.locator('nav [aria-current]')).to_have_text("送货")
        expect(self.p.locator("[data-act=parent]")).to_have_count(0)
        self.tab("pool")
        expect(self.p.locator("#query")).to_have_value("示例")
        self.p.evaluate("()=>{state.rows[1].owner='me';go('route')}")
        self.p.locator(".route-paused [data-act=details]").click()
        expect(self.p.locator("nav [aria-current]")).to_have_text("送货")
        expect(self.p.locator(".basket-card")).to_have_count(2)

    def test_completed_delivery_does_not_offer_printing_for_old_failure(self):
        self.p.evaluate("()=>{Object.assign(state.rows[0],{owner:'me',signed:true,print:'failed'});render()}")
        expect(self.p.locator("#poolFooter button")).to_have_count(0)
        self.tab("home")
        expect(self.p.locator("main")).not_to_contain_text("请核对打印")
        expect(self.p.locator(".stats [data-id=check] strong")).to_have_text("0")

    def test_today_filters_follow_current_account_claim_and_real_signature(self):
        self.p.evaluate("""()=>{
          const [a,b,c,d,e,f]=state.rows;
          Object.assign(state,{profile:'example',businessDay:stationDay()});
          window.Driver={vault:s=>s};
          Object.assign(a,{owner:'me',claimedDay:stationDay(),proof:true,proofState:'review'});
          Object.assign(b,{owner:'me',claimedDay:stationDay(-1)});
          Object.assign(c,{owner:'me',signed:true,signedDay:stationDay(-1)});
          Object.assign(d,{owner:'other',signed:true,signedDay:stationDay()});
          Object.assign(e,{owner:'me',claimedDay:stationDay()});
          Object.assign(f,{owner:'me',signed:true,claimedDay:stationDay(-2),signedDay:stationDay()});
          go('home');
        }""")
        counts=self.p.locator(".stats strong")
        expect(counts).to_have_text(["2", "1", "1", "0"])
        expect(self.p.locator(".basket-card")).to_have_count(2)
        self.p.locator("#all").check()
        expect(self.p.locator(".dock")).to_contain_text("尾号 3891")
        self.tap("details", 1)
        expect(self.p.locator(".basket-card")).to_have_attribute("data-bill", "R00000005012")
        expect(self.p.locator(".dock,#all,[data-act=photo],[data-act=release]")).to_have_count(0)
        self.p.evaluate("()=>{Object.assign(state.rows[0],{signed:true,signedDay:stationDay()});render()}")
        expect(counts).to_have_text(["1", "2", "1", "0"])
        self.tap("details", 0)
        expect(self.p.locator("input[data-pick]")).not_to_be_checked()
        expect(self.p.locator(".basket-card")).to_have_attribute("data-bill", "R00000003891")

    def test_mixed_picks_survive_sync_only_for_unchanged_visible_assignments(self):
        self.p.evaluate("""()=>{
          state.rows.forEach(r=>r.owner='me');
          state.rows[0].print='queued';go('home')
        }""")
        self.p.locator("#all").check()
        self.p.evaluate("""()=>{
          state.rows[0].print='failed';state.rows[1].version++;
          state.rows[2].hasProof=true;state.rows[3].owner='other';render();
        }""")
        self.assertEqual(sorted(self.p.locator("input[data-pick]:checked").evaluate_all(
            "els=>els.map(el=>el.dataset.pick)")), ["R00000003891","R00000005012"])
        expect(self.p.locator(".dock")).to_contain_text("打印已选 2 票")
        self.p.set_viewport_size({"width":667,"height":375})
        self.p.evaluate("window.scrollTo(0,0)")
        expect(self.p.locator(".dock [data-act=batch]")).to_be_in_viewport()
        self.snap("delivery-selected-landscape")

    def test_stats_and_safe_scroll(self):
        self.p.evaluate("""()=>{
          state.rows.forEach(r=>r.owner="me"); state.rows[1].proof=true; state.rows[1].signed=true;
          state.rows[2].issue="电话不通";go('home')
        }""")
        expect(self.p.locator(".stats strong")).to_have_text(["5", "1", "4", "0"])
        self.snap("counts")
        self.p.locator(".stats strong").first.click()
        expect(self.p.locator(".cargo")).to_have_count(5)
        self.p.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
        self.assertEqual(self.p.evaluate("document.querySelector('header').getBoundingClientRect().top"), 0)
        self.p.evaluate("window.scrollTo(0,0)")
        self.assertEqual(self.p.evaluate("scrollY"), 0)
        self.tab("home")
        self.tap("details", 1)
        expect(self.p.locator(".cargo")).to_have_count(1)
        expect(self.p.locator(".cargo")).to_contain_text("5076")
        expect(self.p.locator(".dock")).to_have_count(0)
        self.tab("home")
        self.tap("details", 2)
        expect(self.p.locator(".cargo")).to_have_count(4)
        expect(self.p.locator("[data-pick]")).to_have_count(4)
        self.p.locator("#all").uncheck()
        expect(self.p.locator("[data-act=batch]")).to_have_count(0)
        expect(self.p.locator(".dock")).to_have_count(0)
        self.p.locator("#all").check()
        expect(self.p.locator(".dock")).to_contain_text("4 票")
        self.tap("details", 0)
        expect(self.p.locator(".cargo")).to_have_count(5)
        self.p.evaluate("()=>{state=demoRun();go('home')}")
        self.tap("details", 1)
        expect(self.p.locator("main")).to_contain_text("暂无已签收的运单")

    def test_claimed_actions_are_grouped_above_details_and_clear_of_the_dock(self):
        self.p.evaluate("""()=>{
          Object.assign(state.rows[0],{owner:'me',r13:true,due:stationDay()+' 23:59'});
          go('home');
        }""")
        card = self.p.locator(".basket-card")
        expect(card).to_have_attribute("data-bill", "R00000006832")
        expect(card.locator(".charge")).to_have_count(2)
        expect(card).to_contain_text("需要回单")
        expect(card.locator("[data-act=printOne]")).to_have_count(0)
        expect(card.locator("input[data-pick]")).not_to_be_checked()
        expect(card.locator("[data-act=issue]")).to_have_text("送不了")
        expect(card.locator("[data-act=photo]")).to_have_text("拍照签收")
        expect(card.locator("[data-act=release]")).to_have_count(1)
        expect(card.locator(".print-state [data-act=release]")).to_have_text("撤销接单")
        expect(card.locator("[data-act=history]")).to_be_visible()
        expect(card.locator("[data-act=poolSearch]")).to_have_count(0)
        for width in (390, 360, 320):
            self.p.set_viewport_size(dict(width=width, height=844))
            self.p.evaluate("window.scrollTo(0,0)")
            self.snap(f"claimed-actions-{width}")
            self.assertTrue(card.evaluate("""card=>{
              const rect=s=>card.querySelector(s).getBoundingClientRect();
              const navigate=rect('[data-act=nav]'),issue=rect('[data-act=issue]'),photo=rect('[data-act=photo]');
              const cancel=rect('[data-act=release]'),pick=rect('.check'),later=rect('[data-act=later]');
              return [navigate,issue,photo,cancel,pick,later].every(b=>b.height>=44 && b.width>=44)
                && cancel.top>=rect('.print-state').top && cancel.bottom<=rect('h3').top
                && cancel.bottom<=innerHeight && (cancel.left>=pick.right||cancel.top>=pick.bottom)
                && navigate.right<=photo.left && Math.abs(navigate.top-photo.top)<2
                && issue.top>=Math.max(navigate.bottom,photo.bottom) && issue.right<=later.left
                && photo.width>navigate.width && issue.bottom<=rect('details').top;
            }"""))
        card.locator("input[data-pick]").check()
        expect(card.locator("input[data-pick]")).to_be_checked()
        card.locator("button,summary").evaluate_all("nodes=>nodes.forEach(b=>b.style.fontSize='21px')")
        self.snap("claimed-actions-320-large")
        card.locator("details.sender summary").click()
        self.p.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
        self.assertTrue(card.evaluate("""card=>Array.from(card.querySelectorAll('button'))
          .filter(b=>b.offsetHeight).every(b=>b.getBoundingClientRect().bottom<=$('.dock').getBoundingClientRect().top)
        """))
        card.locator("[data-act=history]").click()
        expect(self.p.locator("#sheetTitle")).to_contain_text("接单记录")

    def test_cancel_is_independent_of_print_selection_and_requires_confirmation(self):
        self.p.evaluate("""()=>{
          state.rows.slice(0,2).forEach(r=>r.owner='me');
          go('home');
        }""")
        first = self.p.locator('.basket-card[data-bill="R00000006832"]')
        self.p.locator("#all").check()
        first.locator("input[data-pick]").uncheck()
        first.locator("[data-act=release]").click()
        expect(self.p.locator("#sheet")).to_contain_text("R00000006832")
        expect(self.p.locator("#sheet")).to_contain_text("示例建材市场")
        expect(first.locator("input[data-pick]")).not_to_be_checked()
        self.snap("claimed-release-confirm")
        self.p.get_by_role("button", name="保留接单").click()
        self.assertEqual(self.p.evaluate("own().length"), 2)
        first.locator("[data-act=release]").click()
        self.tap("doRelease")
        self.assertEqual(self.p.evaluate("own().map(r=>r.no)"), ["R00000005076"])
        expect(self.p.locator(".basket-card input[data-pick]")).to_be_checked()
        self.tab("pool")
        expect(self.p.locator('[data-act=claim][data-id=R00000006832]')).to_be_visible()

    def test_claimed_actions_reflect_arrival_proof_and_issue_state(self):
        self.p.evaluate("""()=>{
          state.rows.forEach(r=>r.owner='me');
          state.rows[2].issue='电话不通';
          state.rows[3].retakeReason='签名模糊';
          state.rows[4].signed=true;
          Object.assign(state.rows[5],{hasProof:true,proof:true,proofState:'review'});
          go('home');
        }""")

        def card(tail):
            return self.p.locator(f'.basket-card[data-bill="R0000000{tail}"]')

        expect(card(5076)).to_contain_text("未到齐")
        expect(card(5076).locator("[data-pick]")).to_be_enabled()
        expect(card(5076).locator("[data-act=photo]")).to_have_count(0)
        expect(card(3147)).to_contain_text("签名模糊")
        expect(card(3147).locator("[data-act=photo]")).to_have_text("重新拍照")
        expect(card(3147).locator("[data-act=release],[data-pick]")).to_have_count(0)
        expect(card(3891)).to_have_count(0)
        self.tap("details", 1)
        expect(card(3891)).to_contain_text("已签收")
        expect(card(3891).locator("[data-pick],[data-act=photo],[data-act=release],[data-act=issue]")).to_have_count(0)
        self.tap("details", 0)
        expect(card(5012)).to_contain_text("体验已拍照")
        expect(card(5012).locator("[data-act=photo],[data-pick],[data-act=issue]")).to_have_count(0)
        paused = card(2190)
        expect(paused.locator("[data-act=photo],[data-pick]")).to_have_count(0)
        expect(paused.locator("[data-act=issue]")).to_have_text("恢复派送")
        paused.locator("[data-act=issue]").click()
        expect(paused.locator("[data-act=photo]")).to_have_text("拍照签收")
        expect(paused.locator("[data-act=issue]")).to_have_text("送不了")
        self.p.evaluate("()=>{state.profile='synthetic';render()}")
        expect(card(5012)).to_contain_text("照片待核对")
        expect(card(5012)).not_to_contain_text("已签收")

    def test_stale_card_cannot_resume_photograph_or_cancel_another_assignment(self):
        self.p.evaluate("()=>{state.rows[0].owner='me';go('home')}")
        self.p.evaluate("own()[0].issue='电话不通'")
        self.tap("issue")
        self.assertEqual(self.p.evaluate("own()[0].issue"), "电话不通")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.p.evaluate("()=>{own()[0].issue='';render();own()[0].version++}")
        self.p.locator(".basket-card [data-act=photo]").click()
        self.assertEqual(self.p.evaluate("cameraMode"), "")
        expect(self.p.locator("#notice")).to_contain_text("派送状态已变化")
        self.tap("release")
        self.p.evaluate("own()[0].version++")
        self.tap("doRelease")
        self.assertEqual(self.p.evaluate("own().length"), 1)
        expect(self.p.locator("#notice")).to_contain_text("货物状态已变")

    def test_awaiting_print_status_does_not_hide_photo_progress(self):
        self.p.evaluate("""()=>{
          const row=state.rows[0];
          row.owner='me';
          state.printChecks=[{orders:[{no:row.no,version:row.version}],retry:true}];
          pending=[{no:row.no,version:row.version}];go('home');
        }""")
        card = self.p.locator(".basket-card")
        expect(card.locator(".print-state")).to_contain_text("体验已拍照")
        expect(card).to_contain_text("打印结果待核")
        self.p.evaluate("()=>{pending=[];own()[0].signed=true;render()}")
        self.tap("details", 1)
        expect(card.locator(".print-state")).to_contain_text("融辉已签收")
        expect(card.locator("[data-act=retryPrint],[data-act=photo],[data-pick]")).to_have_count(0)

    def test_failed_print_recovery_and_unknown(self):
        self.p.evaluate("""()=>{
          const r=state.rows[0];r.owner="me";r.print="failed";r.printReason="门店打印服务未配置";go('home')
        }""")
        self.p.locator('.stats [data-act=details][data-id=check]').click()
        expect(self.p.locator(".print-state .warn")).to_have_text("打印失败")
        expect(self.p.locator(".print-feedback")).to_contain_text("门店打印服务未配置")
        expect(self.p.locator(".dock")).to_have_count(0)
        choice = self.p.locator("input[data-pick]")
        expect(choice).to_be_in_viewport()
        self.snap("print-failed")
        choice.check()
        expect(self.p.locator("#sheet")).not_to_be_visible()
        choice.uncheck()
        expect(self.p.locator("[data-act=batch]")).to_have_count(0)
        self.assertEqual(self.p.evaluate("own()[0].print"), "failed")
        choice.check()
        self.tap("batch")
        self.assertEqual(self.p.evaluate("scope"), "check")
        expect(self.p.locator(".basket-card")).to_have_count(0)
        self.tab("home")
        expect(self.p.locator(".print-state")).to_contain_text("已模拟打印")
        self.p.evaluate("""()=>{const r=own()[0];r.print="unknown";r.printReason="";render()}""")
        expect(self.p.locator(".print-feedback")).to_contain_text("避免重复打印")
        expect(choice).to_have_count(0)
        expect(self.p.locator("#all")).to_have_count(0)
        self.tap("noPaper")
        expect(choice).not_to_be_checked()
        expect(self.p.locator(".print-feedback")).to_contain_text("已确认未出纸")
        self.p.evaluate("""()=>{own()[0].print="sending";render()}""")
        expect(self.p.locator("[data-pick],[data-act=batch],[data-act=release]")).to_have_count(0)
        expect(self.p.locator(".print-state")).to_contain_text("打印结束后可取消")
        self.p.evaluate("""()=>{own()[0].print="failed";own()[0].issue="电话不通";render()}""")
        expect(choice).to_have_count(0)

    def test_problem_list_states_and_multiple_replies(self):
        self.tab("pool")
        self.p.set_viewport_size({"width": 390, "height": 844})
        info = self.p.locator("details.problems").first
        expect(info.locator("summary")).to_contain_text("有问题件 · 2 条")
        expect(self.p.locator("details.problems")).to_have_count(1)
        expect(self.p.locator("#cards .cargo").nth(1)).not_to_contain_text("问题件")
        expect(self.p.locator("#cards .cargo").last).to_contain_text("问题件同步失败")
        expect(self.p.locator("#cards .cargo").last.locator("details")).to_have_count(0)
        self.snap("problem-closed")
        info.locator("summary").click()
        expect(info.locator("article")).to_have_count(2)
        expect(info).to_contain_text("已确认从市场东门进入")
        self.p.evaluate("render()")
        expect(info.locator("article").first).to_be_visible()
        self.p.evaluate("document.querySelector('.problems').scrollIntoView()")
        self.snap("problem-expanded")
        self.p.evaluate("""()=>{state.rows[0].problems[0].reason='<b>仅文本</b>';render()}""")
        expect(info).to_contain_text("<b>仅文本</b>")
        info.locator("summary").click()
        expect(info.locator("article").first).not_to_be_visible()
        self.tap("claim")
        self.tab("home")
        expect(self.p.locator("details.problems:not(.sender) summary")).to_contain_text("有问题件 · 2 条")

    def test_only_pool_offers_scan_and_home_stats_are_actions(self):
        self.p.evaluate("""()=>{state.rows[0].owner='me';go('home')}""")
        expect(self.p.locator(".stats [data-act=details] span")).to_have_text(["已接单", "已签收", "待送达", "需处理"])
        expect(self.p.locator(".batch-camera")).to_have_text("集中拍单签收")
        expect(self.p.locator("main [data-act=account]")).to_have_count(0)
        expect(self.p.locator("main")).not_to_contain_text("全部已接")
        expect(self.p.locator(".basket-card [data-act=photo]")).to_have_text("拍照签收")
        expect(self.p.locator(".basket-card [data-act=issue]")).to_have_text("送不了")
        for section in ["home","route","more","pool"]:
            self.tab(section)
            expect(self.p.locator("[data-act=scan]")).to_have_count(int(section=="pool"))
            expect(self.p.locator("[data-act=account]")).to_have_count(int(section=="more"))
        expect(self.p.locator("[data-act=scan]")).to_have_text("扫码接单")
        expect(self.p.locator("#cards [data-act=call]")).to_have_count(0)
        self.tap("scan")
        expect(self.p.locator("#scanBtns [data-id=home]")).to_have_text("已接单（1 票）")
        self.tap("exit")
        self.p.evaluate("()=>{state.rows[0].print='queued';render()}")
        self.tap("scan")
        expect(self.p.locator("#scanBtns [data-id=home]")).to_have_text("已接单（1 票）")
        self.tap("exit")
        self.p.evaluate("()=>{state.rows[0].owner='';go('home')}")
        expect(self.p.locator("[data-act=scan]")).to_have_count(0)

    def test_batch(self):
        self.snap("pickup-start")
        self.tab("pool")
        self.snap("pool")
        self.tap("scan")
        self.tap("examples")
        self.tap("example", 1)
        expect(self.p.locator("#cameraMsg")).to_contain_text("R00000005076")
        self.assertEqual(self.p.evaluate("own().length"), 0)
        self.tap("scanClaim")
        self.p.get_by_text("接单成功").wait_for()
        self.tap("typed")
        self.p.fill("#manual", "R000000050760001")
        self.tap("add")
        expect(self.p.locator("#notice")).to_contain_text("这票已接单")
        self.p.evaluate("document.querySelector('#notice').hidden=true")
        self.tap("examples")
        self.tap("example", 0)
        self.tap("scanClaim")
        expect(self.p.locator("#scanBtns [data-id=home]")).to_have_text("已接单（2 票）")
        expect(self.p.locator("#scanBtns")).not_to_contain_text("打印")
        self.assertTrue(self.p.evaluate("own().every(r=>!r.print)"))
        self.snap("scan")
        self.tap("tab")
        expect(self.p.locator("[data-pick]")).to_have_count(2)
        self.p.locator("[data-pick]").first.check()
        expect(self.p.locator(".dock")).to_contain_text("1 票")
        self.p.locator("#all").check()
        self.snap("basket")
        self.tap("batch")
        expect(self.p.locator(".card .tag", has_text="已模拟打印")).to_have_count(2)
        self.p.reload()
        self.tab("route")
        expect(self.p.locator(".delivery")).to_have_count(1)
        self.snap("route")
        self.tab("home")
        self.tap("release")
        self.tap("doRelease")
        expect(self.p.locator(".basket-card")).to_have_count(1)

    def test_real_barcode_decoding(self):
        self.tab("pool")
        self.tap("scan")
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.p.evaluate("drawCode('R000000068320001')")
        expect(self.p.locator("#cameraMsg")).to_contain_text("子单")
        expect(self.p.locator("#cameraMsg")).to_contain_text("R000000068320001")
        expect(self.p.locator("#cameraMsg [data-act=scanClaim]")).to_have_attribute("data-id", "R00000006832")
        self.assertEqual(self.p.evaluate("own().length"), 0)
        self.tap("scanClaim")
        self.p.get_by_text("接单成功").wait_for()
        self.tap("tab")
        self.assertEqual(self.p.evaluate("testStream.getTracks()[0].readyState"), "ended")
        self.tab("home")
        self.p.evaluate("window.currentCode='R00000006832'")
        self.tap("photo")
        self.p.get_by_text("已识别", exact=False).wait_for()
        self.tap("shoot")
        self.p.get_by_text("拍回单", exact=True).wait_for()
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.p.evaluate("drawCode('R000000068320001')")
        self.p.wait_for_timeout(250)
        self.tap("shoot")
        self.tap("accept")
        self.p.get_by_text("今日送货").wait_for()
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
        self.p.locator(".profile-account summary").click()
        self.tap("reset")
        self.tap("clear")
        expect(self.p.locator("nav [aria-current]")).to_have_text("接单")
        self.assertEqual(self.p.evaluate("pending.length"), 0)

    def test_login_statement_issue_and_logout(self):
        self.p.add_init_script("""window.Driver={vault:s=>s,buzz(){},logout(){},
          send(id,action,body){
            const entry=demoRun().rows[0];entry.owner="me";entry.receipt=false;entry.pay="60.00";entry.cod="120.00";
            const server={name:"示例司机",profile:"driver-v2-1",proofProtocol:2,problemReportProtocol:1,rows:[entry]};
            if(action==="contact"){const item=JSON.parse(body);window.issue=item.reason;
              return onOffice(id,JSON.stringify({id:item.id,active:true,problemReportProtocol:1}));}
            if(window.issue)entry.issue=window.issue;
            if(action==="issue"){window.issue=JSON.parse(body).reason;entry.issue=issue;}
            if(action==="apply-fee" || action==="reconcile"){
              const item=JSON.parse(body);
              if(action==="apply-fee") window.fee=item;
              else window.response=item;
              return onOffice(id,JSON.stringify({id:42}));
            }
            if(action==="monthly"){
              const {month}=JSON.parse(body);
              const amounts={delivery:"10.0000",value:"3.0000",extra:"2.0000",collect:"60.0000"};
              onOffice(id,JSON.stringify({month,digest:"example",summary:{opening:"0.0000",accrued:"15.0000",
                paid:"0.0000",closing:"15.0000",outstanding:"15.0000"},unknownPayments:[],
                claims:window.fee?[{...window.fee,state:"待审核",date:"2026-12-15"}]:[],
                responses:window.response?[{...window.response,current:true,date:"2026-12-16"}]:[],items:[
                {...amounts,kind:"delivery",name:"派件",state:"已确认",no:entry.no,date:"2026-12-15",payable:"15.0000"}]}));
            }else onOffice(id,JSON.stringify(server));
          }};""")
        self.p.reload()
        self.snap("welcome")
        self.p.locator("#user").fill("example")
        self.p.locator("#pass").fill("synthetic-only")
        self.snap("login")
        self.tap("enter")
        self.p.get_by_text("今日送货").wait_for()
        self.p.locator("#notice").evaluate("el=>el.hidden=true")
        expect(self.p.locator(".charge").nth(0)).to_contain_text("¥60.00")
        expect(self.p.locator(".charge").nth(1)).to_contain_text("¥120.00")
        self.snap("delivery")
        self.tab("more")
        self.tap("account")
        expect(self.p.locator(".balance")).to_have_text("¥15.00")
        self.snap("statement")
        self.tap("feeForm")
        self.tap("feeSubmit")
        expect(self.p.locator("#feeError")).to_contain_text("申请原因")
        self.p.locator("#feeName").fill("上楼费")
        self.p.locator("#feeAmount").fill("18")
        self.p.locator("#feeReason").fill("送到三楼")
        photo = {"name":"fee.png", "mimeType":"image/png", "buffer":self.p.screenshot()}
        self.p.locator("#feePhoto").set_input_files(photo)
        expect(self.p.locator("#feePreview")).to_be_visible()
        self.tap("feeRemove")
        expect(self.p.locator("#feePreview")).to_be_hidden()
        self.p.locator("#feePhoto").set_input_files(photo)
        expect(self.p.locator("#feePreview")).to_be_visible()
        self.snap("fee-form")
        self.tap("feeSubmit")
        expect(self.p.locator(".wallet").last).to_contain_text("待审核")
        self.assertNotIn("driver_id", self.p.evaluate("Object.keys(window.fee)"))
        self.assertTrue(self.p.evaluate("window.fee.photo.startsWith('data:image/jpeg;base64,')"))
        self.tap("monthDispute")
        self.p.locator("#feeReason").fill("请核对本月增值费")
        self.tap("monthSubmit")
        expect(self.p.locator(".wallet").first).to_contain_text("异议待回复")
        self.snap("month-dispute")
        self.assertEqual(self.p.evaluate("window.response.digest"), "example")
        expect(self.p.locator('[data-act="monthConfirm"]')).to_be_disabled()
        self.tab("home")
        self.tap("issue")
        self.p.locator("#sheet").get_by_role("button", name="电话不通", exact=True).click()
        self.tap("saveReport")
        expect(self.p.locator("#contact-error")).to_contain_text("通话截图")
        self.p.locator("#contact-file").set_input_files(photo)
        expect(self.p.locator("#contact-preview")).to_be_visible()
        self.tap("saveReport")
        self.p.wait_for_function("()=>!contactSend&&contacts.length===0")
        expect(self.p.locator(".tag", has_text="电话不通")).to_have_count(1)
        self.tab("more")
        self.p.locator(".profile-account summary").click()
        self.tap("logout")
        self.tap("exitAccount")
        self.p.locator("#user").wait_for()
        self.assertIsNone(self.p.evaluate("localStorage.getItem('runV2')"))

    def test_pairing_code(self):
        self.p.evaluate("""() => {
            window.currentCode='BOYI2|synthetic';
            window.Driver={vault:s=>s,send(id,action,body){
              if(action==='pair' && JSON.parse(body).qr===currentCode)
                onOffice(id, JSON.stringify({rows:[],name:'联调司机',profile:'desk',
                  signPublication:{state:'ready',day:stationDay()}}));
              else onOffice(id, JSON.stringify({error:'未连接'}));
            }};
        }""")
        self.tab("more")
        self.p.locator(".profile-account summary").click()
        self.tap("pair")
        expect(self.p.locator("nav [aria-current]")).to_have_text("接单")
        self.assertEqual(self.p.evaluate("state.name"), "联调司机")
        self.tab("pool")
        expect(self.p.locator(".empty")).to_contain_text("没有符合条件")

    def test_offline_photo_transfer(self):
        self.p.evaluate("""() => {
          const r=demoRun().rows[0];
          r.owner='me'; r.receipt=false;
          state={name:'试用司机', profile:'synthetic', proofProtocol:2, rows:[r], updated:Date.now()};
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
          persist();go('home');window.currentCode=r.no;
        }""")
        self.tap("photo")
        self.p.get_by_text("已识别", exact=False).wait_for()
        self.tap("shoot")
        self.tap("accept")
        self.p.locator(".sync").filter(has_text="未连接办公室").wait_for()
        self.p.evaluate("() => {offline=false; return sync()}")
        self.p.evaluate("() => sync()")
        self.assertEqual(self.p.evaluate("[pending.length, sentCount, own()[0].proof]"), [0, 1, True])

    def test_claim_keeps_driver_in_filtered_pool_to_pick_the_next_order(self):
        self.p.evaluate("""()=>{
          state.rows.forEach((r,i)=>Object.assign(r,{signClass:[2,4].includes(i)?'due':'exempt'}));
          go('home');
        }""")
        self.tab("pool")
        expect(self.p.locator(".filters button")).to_have_text(["全部 6", "今日应签 2", "今日免责 4"])
        self.snap("home-pool-counts")
        self.tap("filter", 1)
        expect(self.p.locator("#cards .cargo")).to_have_count(2)
        self.p.fill("#query", "五金城")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(2)
        self.tap("poolCall")
        expect(self.p.locator("nav [aria-current]")).to_have_text("接单")
        self.assertEqual(self.p.evaluate("own().length"), 0)
        for remaining in (1, 0):
            self.tap("claim")
            expect(self.p.locator("nav [aria-current]")).to_have_text("接单")
            expect(self.p.locator("#query")).to_have_value("五金城")
            expect(self.p.locator(".filters .active")).to_have_text(f"今日应签 {remaining}")
            expect(self.p.locator("#cards [data-act=claim]")).to_have_count(remaining)
        self.assertTrue(self.p.evaluate("own().length===2&&own().every(r=>!r.print)"))
        self.tab("home")
        self.tab("pool")
        expect(self.p.locator(".filters button")).to_have_text(["全部 4", "今日应签 0", "今日免责 4"])
        self.tap("filter", 0)
        self.p.fill("#query", "")
        expect(self.p.locator("#cards .cargo")).to_have_count(4)
        expect(self.p.locator("#query")).to_have_value("")
        self.tab("home")
        expect(self.p.locator("[data-pick]:checked")).to_have_count(0)

    def test_exempt_claim_preserves_filter_search_and_problem_history(self):
        self.p.evaluate("""()=>{
          state.rows.forEach((r,i)=>Object.assign(r,{signClass:i<2?'exempt':'due'}));
          go('home');
        }""")
        self.tab("pool")
        expect(self.p.locator(".filters button")).to_have_text(["全部 6", "今日应签 4", "今日免责 2"])
        self.tap("filter", 2)
        self.p.fill("#query", "配件")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(2)
        self.tap("claim")
        expect(self.p.locator("nav [aria-current]")).to_have_text("接单")
        expect(self.p.locator("#query")).to_have_value("配件")
        expect(self.p.locator(".filters button")).to_have_text(["全部 5", "今日应签 4", "今日免责 1"])
        expect(self.p.locator(".filters [aria-pressed=true]")).to_have_attribute("data-id", "exempt")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_attribute("data-id", "R00000005076")
        expect(self.p.locator(".pool-day")).to_have_count(0)
        self.tab("home")
        problem = self.p.locator('details.problems:not(.sender)[data-bill="R00000006832"]')
        problem.locator("summary").click()
        expect(problem.locator("article")).to_have_count(2)
        expect(problem).to_contain_text("已确认从市场东门进入")
        self.tab("home")
        self.tab("pool")
        expect(self.p.locator(".filters button")).to_have_text(["全部 5", "今日应签 4", "今日免责 1"])

    def test_pool_filters_fit_one_row_on_small_screens(self):
        self.p.evaluate("""()=>{
          const example=state.rows[1];
          state.rows=Array.from({length:126},(_,i)=>({...example,no:'TEST'+i,r13:true,
            signClass:i<100?'due':'exempt'}));
          render();
        }""")
        self.tab("pool")
        buttons = self.p.locator(".filters button")
        expect(buttons).to_have_text(["全部 126", "今日应签 100", "今日免责 26"])
        self.assertEqual(buttons.evaluate_all("els=>els.map(e=>e.dataset.id)"), ["all", "today", "exempt"])
        for width in (320, 390):
            self.p.set_viewport_size({"width": width, "height": 680})
            self.assertTrue(buttons.evaluate_all("""els=>els.every(el=>
              el.offsetTop===els[0].offsetTop&&el.offsetWidth>=44&&el.offsetHeight>=44&&
              el.scrollWidth<=el.clientWidth&&el.scrollHeight<=el.clientHeight)"""))
            self.snap(f"pool-due-tabs-{width}")

    def test_single_and_denial(self):
        self.tab("pool")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_text(["接单"] * 6)
        expect(self.p.locator("#cards button", has_text="打印")).to_have_count(0)
        self.tap("claim", 2)
        expect(self.p.locator("#notice")).to_contain_text("可继续接单")
        expect(self.p.locator("#poolFooter [data-id=home]")).to_contain_text("1 票")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(5)
        self.assertTrue(self.p.evaluate("own().length===1&&!own()[0].print"))
        self.tab("home")
        expect(self.p.locator("[data-pick]")).not_to_be_checked()
        self.p.locator("[data-pick]").check()
        self.tap("batch")
        expect(self.p.locator(".card .tag", has_text="已模拟打印")).to_have_count(1)
        self.p.evaluate("() => {navigator.mediaDevices.getUserMedia=async()=>{throw Error('denied')}}")
        self.tab("pool")
        self.tap("scan")
        self.p.get_by_text("重试相机").wait_for()
        self.tap("exit")
        self.tab("pool")
        self.p.fill("#query", "工业")
        expect(self.p.locator(".pick-ticket")).to_have_count(1)
        for width, height in [(320, 640), (667, 375), (412, 890)]:
            self.p.set_viewport_size({"width": width, "height": height})
            self.snap(f"pool-{width}")

    def test_cancel_scan_and_keep_signed_paper(self):
        self.tab("pool")
        self.tap("scan")
        self.p.evaluate("drawCode('R000000068320001')")
        self.tap("scanClaim")
        self.p.get_by_text("接单成功").wait_for()
        self.tap("cargo")
        expect(self.p.locator("#sheet")).to_contain_text("45.5 kg")
        expect(self.p.locator("#sheet")).to_contain_text("10000006832")
        self.tap("close")
        expect(self.p.locator("#cameraMsg [data-act=release]")).to_have_text("撤销本次接单")
        self.tap("release")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        expect(self.p.locator("#cameraMsg")).to_contain_text("已取消接单")
        self.snap("cancel")
        expect(self.p.locator("#scanBtns [data-id=home]")).to_have_text("查看已接单")
        self.p.evaluate("async()=>{lastTime=0;await readFrame();await readFrame()}")
        self.assertEqual(self.p.evaluate("own().length"), 0)
        self.tap("exit")
        self.tab("pool")
        self.p.fill("#query", "王师傅")
        expect(self.p.locator(".cargo")).to_have_count(1)
        expect(self.p.locator("#cards")).not_to_contain_text("10000006832")
        self.tap("claim")
        self.tab("home")
        self.p.locator("[data-pick]").check()
        self.tap("batch")
        self.tap("release")
        self.tap("doRelease")
        self.tab("pool")
        expect(self.p.locator("#cards button", has_text="补打")).to_have_count(0)
        self.tap("claim")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        expect(self.p.locator("#notice")).to_contain_text("查看打印状态")
        self.tab("home")
        expect(self.p.locator("[data-act=batch]")).to_have_count(0)
        self.p.locator("input[data-pick]").check()
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.tap("batch")
        expect(self.p.locator(".card .tag", has_text="已模拟打印")).to_have_count(1)
        self.p.evaluate("()=>{own()[0].proof=true;render()}")
        expect(self.p.locator('button[data-act="release"]')).to_have_count(0)

    def test_delivery_contacts_and_offline_screenshot(self):
        import io
        from PIL import Image, ImageDraw

        screenshot = Image.new("RGB", (600, 900), "white")
        ink = ImageDraw.Draw(screenshot)
        ink.rectangle((20, 120, 580, 350), outline="#aaaaaa", width=2)
        ink.text((65, 165), "100 0000 6832", fill="black", font_size=40)
        ink.text((65, 245), "EXAMPLE    09:11    Outgoing", fill="black", font_size=30)
        buf = io.BytesIO()
        screenshot.save(buf, "PNG")
        file = {"name": "example.png", "mimeType": "image/png", "buffer": buf.getvalue()}
        self.p.add_init_script("""window.onlineForTest=false;window.uploads=[];window.opened=[];
          const records={};
          window.Driver={vault:s=>s,buzz(){},open(url){opened.push(url);return true},
            send(id,action,body){
              const item=JSON.parse(body);
              if(action==="contact"){uploads.push(item);if(onlineForTest)records[item.id]=item;}
              if(!onlineForTest&&action!=='login')return onOffice(id,JSON.stringify({error:'模拟断网'}));
              if(action==='contact')return onOffice(id,JSON.stringify({id:item.id,active:true,problemReportProtocol:1}));
              const r=demoRun().rows[0];r.owner='me';
              r.issue=Object.values(records).find(x=>x.kind==='contact')?.reason??'';
              onOffice(id,JSON.stringify({name:'示例司机',profile:'synthetic',problemReportProtocol:1,rows:[r]}));
            }};""")
        self.p.reload()
        self.p.locator("#user").fill("example")
        self.p.locator("#pass").fill("synthetic-only")
        self.tap("enter")
        self.p.wait_for_function("()=> !syncing && !!document.querySelector('.contact-number')")
        self.tab("home")
        self.tap("call")
        expect(self.p.locator("#sheet .report-reasons button")).to_have_count(2)
        self.snap("contact")
        self.assertEqual(self.p.evaluate("opened"), ["tel:10000006832"])
        self.p.get_by_text("收货人要求延迟派送", exact=True).click()
        self.p.locator("#contact-description").fill("收货人要求延迟派送，明日再联系。")
        self.p.locator("#contact-file").set_input_files(file)
        self.p.locator("#contact-preview").wait_for()
        self.tap("removeScreen")
        expect(self.p.locator("#contact-preview")).to_be_hidden()
        self.p.locator("#contact-file").set_input_files(file)
        self.p.locator("#contact-preview").wait_for()
        self.snap("screen")
        self.tap("saveReport")
        self.p.wait_for_function("()=>contacts.length===2&&!contactSend")
        expect(self.p.locator(".tag", has_text="收货人要求延迟派送")).to_have_count(1)
        self.assertEqual(self.p.evaluate("pending.length"), 0)
        self.p.reload()
        self.p.wait_for_function("()=>initialized&&!syncing&&contacts.length===2")
        self.p.evaluate("async()=>{onlineForTest=true;uploads=[];await sync();await sync()}")
        self.assertEqual(self.p.evaluate("uploads.map(x=>x.kind)"), ["dial", "contact"])
        self.assertTrue(
            self.p.evaluate(
                "uploads[1].screen.startsWith('data:image/jpeg;base64,')&&uploads[1].dialId===uploads[0].id"
            )
        )
        self.assertTrue(self.p.evaluate("uploads[1].submitProblem===true"))
        self.assertEqual(self.p.evaluate("uploads[1].description"), "收货人要求延迟派送，明日再联系。")
        self.assertTrue(self.p.evaluate("uploads[0].opened && !JSON.stringify(uploads).includes('10000006832')"))
        self.assertEqual(self.p.evaluate("contacts.length"), 0)
        self.tab("home")
        expect(self.p.locator(".tag", has_text="收货人要求延迟派送")).to_have_count(1)
        self.snap("reported")

    def test_origin_phones_and_audit_targets(self):
        self.tab("pool")
        expect(self.p.locator(".cargo").first).not_to_contain_text("发货网点")
        self.tap("claim")
        self.tab("home")
        self.p.evaluate("document.querySelector('#notice').hidden=true")
        expect(self.p.locator(".contact").nth(1)).to_be_hidden()
        self.p.locator(".sender summary").click()
        expect(self.p.locator(".contact")).to_have_count(3)
        expect(self.p.locator(".contact").nth(1)).to_contain_text("示例陈师傅")
        expect(self.p.locator(".contact").nth(2)).to_contain_text("示例东城站")
        self.snap("origin-contacts")
        self.tab("home")
        self.p.locator(".basket-card .contact-number").first.click()
        expect(self.p.locator("#sheetTitle")).to_have_text("联系收货人")
        self.tap("close")
        self.tab("home")
        self.p.locator(".sender summary").click()
        self.tap("call", 1)
        expect(self.p.locator("#sheet")).to_contain_text("练习模式不会拨出电话")
        self.tap("close")
        self.p.evaluate("""()=>{
          window.opened=[]; window.uploads=[];
          window.Driver={vault:s=>s,open(url){opened.push(url);return true},send(id,action,body){
            if(action!=='contact')return onOffice(id,JSON.stringify({error:'模拟断网'}));
            const item=JSON.parse(body);uploads.push(item);
            onOffice(id,JSON.stringify({id:item.id,active:true}));
          }};
          state.profile="synthetic";state.updated=Date.now();
          own()[0].senderSitePhones.push("00000026833");
          render();
        }""")
        self.tap("call", 1)
        expect(self.p.locator("#sheetTitle")).to_have_text("联系发货人")
        expect(self.p.locator("#sheet")).not_to_contain_text("收货人要求延迟派送")
        self.tap("close")
        self.tap("call", 3)
        expect(self.p.locator("#sheetTitle")).to_have_text("联系发货网点")
        expect(self.p.locator("#sheet")).to_contain_text("00000026833")
        self.snap("site-call")
        self.tap("reason")
        expect(self.p.locator("#sheetTitle")).to_have_text("发货网点 · 电话不通")
        self.tap("saveReport")
        self.p.wait_for_function("()=>!contactSend&&contacts.length===0&&uploads.length===3")
        self.assertEqual(self.p.evaluate("opened"), ["tel:10000016832", "tel:00000026833"])
        self.assertEqual(self.p.evaluate("uploads.map(x=>x.target)"), ["sender", "senderSite", "senderSite"])
        self.assertTrue(self.p.evaluate("uploads[2].dialId===uploads[1].id"))
        self.assertFalse(self.p.evaluate("uploads.some(x=>opened.some(url=>JSON.stringify(x).includes(url.slice(4))))"))
        expect(self.p.locator(".tag", has_text="发货网点 · 电话不通")).to_have_count(1)

    def test_long_names_zero_and_unknown(self):
        self.p.evaluate("""()=>{const r=state.rows[0];r.address="示例地址".repeat(12);r.goods="超长品名".repeat(7);
          r.recipient="示例收货人".repeat(8);r.weight="0.00";r.pay="0.0000";r.cod=null;r.owner="me";
          r.sender="示例超长发货单位".repeat(4);r.senderSite="示例超长发货网点".repeat(4);
          r.senderPhones=["+8610000016832"];r.senderSitePhones=[];
          r.phone="+8610000006832";go('home')}""")
        expect(self.p.locator(".contact").last).to_contain_text("电话待核")
        expect(self.p.locator(".contact").last.locator("button")).to_have_count(0)
        expect(self.p.locator(".charge").first).to_contain_text("¥0.00")
        expect(self.p.locator(".charge")).to_have_count(1)
        expect(self.p.locator(".cargo")).not_to_contain_text("代收货款")
        expect(self.p.locator(".cargo")).to_contain_text("0 kg")
        self.p.evaluate("()=>{own()[0].pay=null;render()}")
        expect(self.p.locator(".charge")).to_contain_text("待核")
        expect(self.p.locator(".collection-hint")).to_contain_text("联系办公室")
        for width, height in [(320, 640), (390, 844), (667, 375), (720, 450)]:
            self.p.set_viewport_size(dict(width=width, height=height))
            self.snap("cargo-" + str(width))


if __name__ == "__main__":
    unittest.main()
