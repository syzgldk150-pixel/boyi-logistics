"""Real canvas camera, bundled ZXing, test-only driver and local IndexedDB. No office connection."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_driver as base
else:
    import test_driver as base


class CameraTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    snap = base.DriverTests.snap

    def setUp(self):
        base.DriverTests.setUp(self)
        self.p.evaluate("""()=>{
          window.firstNo='R00000006832';window.secondNo='R00000002190';
          for (const no of [firstNo,secondNo]) Object.assign(find(no),{owner:'me',receipt:false});
          window.voice=[];window.vibes=0;window.queries=0;
          window.Driver={buzz:()=>vibes++,speak:event=>voice.push(event),vault:value=>value,
            send(id,action,body){
              if (action==='recognize') {
                queries++;window.ocrCrop=JSON.parse(body).crop;
                return onOffice(id,JSON.stringify(window.answer||{error:'未连到办公室'}));
              }
              onOffice(id,JSON.stringify({error:'离线测试'}));
            }};
          navigator.mediaDevices.getUserMedia=async()=>{
            const c=document.createElement('canvas'); c.width=960;c.height=720;
            const ctx=c.getContext('2d');
            // Render Code 128-B data and checksum. TestDriver also supplies independent Code 128 fixtures.
            window.paint=({values,side})=>{
              ctx.fillStyle='white';ctx.fillRect(0,0,960,720);
              values.forEach((value,i)=>{
                const seq=[104,...[...value].map(ch=>ch.charCodeAt(0)-32)];
                seq.push(seq.reduce((sum,v,j)=>sum+v*Math.max(1,j),0)%103,106);
                const scale=side?2:4;
                let x=side?40+480*i:100;
                seq.forEach(v=>ZXing.Code128Reader.CODE_PATTERNS[v].forEach((w,j)=>{
                  ctx.fillStyle=j%2?'white':'black';
                  ctx.fillRect(x,side?200:110+i*270,w*scale,145);x+=w*scale;
                }));
              });
            };
            paint({values:[]});
            const stream=c.captureStream(15);
            const tick=setInterval(()=>{if(!stream.active)clearInterval(tick);else ctx.fillRect(0,0,1,1)},80);
            return stream;
          };
          go('home');
        }""")

    def start(self):
        self.tap("photo")
        self.wait_camera()

    def wait_camera(self):
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)

    def frame(self, *values, side=False):
        self.p.evaluate(
            """data=>new Promise((resolve,reject)=>{
              const video=$('video');
              paint(data);
              const timer=setTimeout(()=>reject(Error('camera did not advance')),1800);
              video.requestVideoFrameCallback(()=>video.requestVideoFrameCallback(()=>{clearTimeout(timer);resolve(1)}));
            })""",
            {"values": values, "side": side},
        )

    def office(self, answer):
        self.p.evaluate(
            """reply=>{
          state.profile='synthetic';state.updated=Date.now();window.answer=reply;persist();
        }""",
            answer,
        )

    def test_live_feedback_confirmation_and_continuous_reset(self):
        self.p.evaluate("localStorage.setItem('continuous','1')")
        self.start()
        self.frame("R000000068320001")
        expect(self.p.locator("#cameraMsg")).to_contain_text("已识别")
        for label in ["王师傅", "五金配件", "5 件", "示例建材市场"]:
            expect(self.p.locator("#cameraMsg")).to_contain_text(label)
        self.p.set_viewport_size({"width": 320, "height": 568})
        expect(self.p.locator("[data-act=shoot]")).to_be_in_viewport(ratio=1)
        self.snap("camera-live")
        self.p.set_viewport_size({"width": 390, "height": 844})
        self.p.evaluate("readFrame()")
        self.assertEqual(self.p.evaluate("[voice,vibes]"), [["recognized"], 1])
        self.frame()
        expect(self.p.locator("#cameraMsg")).not_to_contain_text("已识别")
        self.frame("R00000006832")
        self.tap("shoot")
        for label in [
            "王师傅",
            "尾号 6832",
            "示例建材市场",
            "五金配件",
            "共 5 件",
            "无需回单",
            "到付运费",
            "¥60.00",
            "代收货款",
            "¥120.00",
        ]:
            expect(self.p.locator(".proof-summary")).to_contain_text(label)
        self.assertEqual(self.p.evaluate("queries"), 0)
        self.snap("camera-sign-confirm")
        for width, height in [(320, 640), (667, 375), (390, 844)]:
            self.p.set_viewport_size({"width": width, "height": height})
            self.snap(f"camera-confirm-{width}")
            self.assertTrue(
                self.p.evaluate("[...document.querySelectorAll('.proof-camera button')].every(b=>b.offsetHeight>=44)")
            )
        self.tap("accept")
        self.wait_camera()
        self.assertEqual(self.p.evaluate("[target,preview,signImage,liveCode,!!shot.receipt]"), ["", "", "", "", False])
        self.frame("R00000006832")
        expect(self.p.locator("#cameraMsg")).to_contain_text("已经拍过")
        self.frame("R00000002190")
        expect(self.p.locator("#cameraMsg")).to_contain_text("2190")
        self.tap("shoot")
        self.tap("otherHandover")
        self.tap("reviewHandover")
        self.p.locator("nav").wait_for()
        self.assertEqual(
            self.p.evaluate("pending.map(p=>[p.no,p.handover,p.manual]).sort()"),
            [["R00000002190", "线下核实", True], ["R00000006832", "本人入户", False]],
        )

    def test_card_photo_stays_on_ticket_and_returns_to_delivery_even_with_continuous_enabled(self):
        self.p.evaluate("""()=>{
          localStorage.setItem('continuous','1');
          const first=find(firstNo),second=find(secondNo);
          Object.assign(second,{address:first.address,lat:first.lat,lng:first.lng});
          render();
        }""")
        card = self.p.locator('.basket-card[data-bill="R00000002190"]')
        expect(card.locator(".contact-number").first).to_contain_text("2190")
        card.locator("[data-act=photo]").click()
        self.wait_camera()
        expect(self.p.locator(".proof-focus")).to_contain_text("2190")
        self.frame("R00000006832")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("拍错运单")
        expect(self.p.locator("[data-act=accept]")).to_have_count(0)
        self.tap("retake")
        self.wait_camera()
        self.frame("R00000002190")
        self.tap("shoot")
        expect(self.p.locator(".proof-summary")).to_contain_text("尾号 2190")
        self.tap("accept")
        expect(self.p.locator("nav [aria-current]")).to_have_text("送货")
        expect(self.p.locator(".basket-card").first).to_have_attribute("data-bill", "R00000006832")
        self.assertEqual(self.p.evaluate("pending.map(p=>p.no)"), ["R00000002190"])
        self.assertEqual(self.p.evaluate("localStorage.getItem('continuous')"), "1")

    def test_midnight_keeps_confirmed_photo_for_office_without_starting_other_tickets(self):
        self.office({})
        self.p.evaluate("""()=>{
          window.mockTime=Date.parse('2026-12-31T15:59:59Z');
          Date.now=()=>mockTime;
          state.businessDay=stationDay();
          Object.assign(find(firstNo),{receipt:true,receiptCode:'H010101'});
          render();
        }""")
        self.start()
        self.frame("R00000006832")
        self.tap("shoot")
        self.wait_camera()
        self.p.evaluate("mockTime+=2000")
        self.assertIn("跨日", self.p.evaluate("blockedReason(find(secondNo))"))
        self.frame("H010101")
        self.tap("shoot")
        self.tap("accept")
        expect(self.p.locator("nav [aria-current]")).to_have_text("送货")
        self.assertEqual(self.p.evaluate(
            "pending.map(p=>[p.no,p.version,p.manual,!!p.sign,!!p.receipt])"),
            [["R00000006832", 1, True, True, True]])
        expect(self.p.locator(".basket-card")).to_have_count(0)

    def test_stale_delivery_card_cannot_start_camera_or_report(self):
        for action in ["photo", "issue"]:
            self.p.evaluate("()=>{render();find($('.basket-card').dataset.bill).version++}")
            self.p.locator(f".basket-card [data-act={action}]").first.click()
            expect(self.p.locator("#notice")).to_contain_text("派送状态已变化")
            self.assertTrue(self.p.evaluate("!cameraMode&&!sheet.open&&!pending.length&&!contacts.length"))

    def test_claimed_camera_checks_the_selected_order_and_returns_to_filtered_list(self):
        self.p.evaluate("""()=>{
          localStorage.setItem('continuous','1');
          go('home','pending');
        }""")
        card = self.p.locator('.basket-card[data-bill="R00000006832"]')
        expect(card.locator("[data-act=photo]")).to_have_text("拍照签收")
        card.locator("[data-act=photo]").click()
        self.wait_camera()
        expect(self.p.locator(".proof-focus")).to_contain_text("6832")
        expect(self.p.locator(".proof-focus")).to_contain_text("王师傅")
        self.frame("R00000002190")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("拍错运单")
        expect(self.p.locator("[data-act=accept]")).to_have_count(0)
        self.assertEqual(self.p.evaluate("pending.length"), 0)
        self.tap("retake")
        self.wait_camera()
        self.frame("R000000068320001")
        self.tap("shoot")
        expect(self.p.locator(".proof-summary")).to_contain_text("尾号 6832")
        self.tap("accept")
        expect(self.p.locator("nav [aria-current]")).to_have_text("送货")
        self.assertEqual(self.p.evaluate("[scope,cameraMode,pending.map(p=>[p.no,p.source,p.manual])]"),
                         ["pending", "", [["R00000006832", "barcode", False]]])
        expect(self.p.locator(".basket-card")).to_have_attribute("data-bill", "R00000002190")
        self.assertEqual(self.p.evaluate("localStorage.getItem('continuous')"), "1")

    def test_claimed_camera_rejects_new_assignment_before_first_shot(self):
        self.p.evaluate("go('home')")
        self.p.locator('.basket-card[data-bill="R00000006832"] [data-act=photo]').click()
        self.wait_camera()
        self.p.evaluate("find(firstNo).version++")
        self.frame("R00000006832")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("同步")
        expect(self.p.locator("[data-act=accept]")).to_have_count(0)
        self.assertEqual(self.p.evaluate("pending.length"), 0)

    def test_multi_and_ownership(self):
        self.start()
        for side in [True, False]:
            self.frame("R00000006832", "R00000002190", side=side)
            self.tap("shoot")
            expect(self.p.locator(".warning")).to_contain_text("多票")
            expect(self.p.locator("[data-act=accept],[data-act=askDesk]")).to_have_count(0)
            self.tap("retake")
            self.wait_camera()
        self.frame("R00000006832", "R000000068320001")
        self.tap("shoot")
        expect(self.p.locator(".proof-summary")).to_contain_text("6832")
        self.tap("retake")
        self.wait_camera()
        self.frame("R00000002190")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("拍错运单")
        self.p.evaluate("find(secondNo).owner='other'")
        self.tap("retake")
        self.wait_camera()
        self.frame("R00000002190")
        expect(self.p.locator("#cameraMsg")).to_contain_text("其他司机")
        self.p.evaluate("find(secondNo).signed=true")
        expect(self.p.locator("#cameraMsg")).to_contain_text("已经签收")
        self.tap("shoot")
        self.assertEqual(self.p.evaluate("pending.length"), 0)

    def test_two_photos_and_matching_receipt_then_retake_either(self):
        self.p.evaluate("Object.assign(find(firstNo),{receipt:true,receiptCode:'H10000006832'})")
        self.start()
        self.frame("R00000006832")
        self.tap("shoot")
        self.wait_camera()
        expect(self.p.locator("h2")).to_have_text("拍回单")
        expect(self.p.locator("[data-act=accept]")).to_have_count(0)
        self.frame("H10000002190")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("回单与本票不符")
        self.assertTrue(self.p.evaluate("!!signImage && !pending.length"))
        self.tap("retake")
        self.wait_camera()
        self.frame("H10000006832")
        self.tap("shoot")
        expect(self.p.locator(".proof-photos img")).to_have_count(2)
        self.snap("camera-pair-confirm")
        self.p.evaluate("window.original=[signImage,shot.receipt]")
        self.tap("retake", 0)
        self.wait_camera()
        self.frame("R000000068320001")
        self.tap("shoot")
        self.assertTrue(self.p.evaluate("signImage!==original[0] && shot.receipt===original[1]"))
        self.tap("retake", 1)
        self.wait_camera()
        self.frame("H10000006832", "R00000006832")
        self.tap("shoot")
        self.assertTrue(self.p.evaluate("shot.receipt!==original[1]"))
        self.tap("accept")
        self.p.locator("nav").wait_for()
        self.assertEqual(
            self.p.evaluate("pending.map(p=>[p.no,p.manual,!!p.receipt,p.source])"),
            [["R00000006832", False, True, "barcode"]],
        )

    def test_unverifiable_receipt_goes_to_review(self):
        self.p.evaluate("find(firstNo).receipt=true")
        self.start()
        self.frame("R00000006832")
        self.tap("shoot")
        self.wait_camera()
        self.frame("R00000006832")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("两张照片相同")
        self.tap("retake")
        self.wait_camera()
        self.frame("H12345678901")
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("回单归属无法确认")
        self.tap("accept")
        self.p.locator("nav").wait_for()
        self.assertTrue(self.p.evaluate("pending[0].manual && !!pending[0].receipt"))

    def test_ocr_only_is_never_automatic(self):
        self.office({"no": "R00000006832"})
        self.start()
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("仅识别到文字")
        self.assertTrue(self.p.evaluate('queries===1 && ocrCrop.startsWith("data:image/jpeg;base64,")'))
        self.tap("accept")
        self.p.locator("nav").wait_for()
        self.assertEqual(self.p.evaluate("pending.map(p=>[p.no,p.manual,p.source])"), [["R00000006832", True, "ocr"]])
        self.assertTrue(self.p.evaluate("async()=>!!(await storeProof('getAll'))[0].encrypted"))

    def test_ocr_or_photo_conflicts_with_fresh_preview(self):
        self.office({"no": "R00000002190"})
        self.start()
        for visible in [True, False]:
            self.frame("R00000006832")
            expect(self.p.locator("#cameraMsg")).to_contain_text("已识别")
            # Freeze live sampling while replacing the camera image just before shutter.
            self.p.evaluate("clearInterval(timer)")
            self.frame(*(["R00000002190"] if visible else []))
            self.tap("shoot")
            expect(self.p.locator(".warning")).to_contain_text("单号不一致")
            expect(self.p.locator("[data-act=accept]")).to_have_count(0)
            self.assertEqual(self.p.evaluate("pending.length"), 0)
            if visible:
                self.tap("retake")
                self.wait_camera()
        self.tap("askDesk")
        self.p.locator("nav").wait_for()
        self.assertEqual(self.p.evaluate("pending.map(p=>[p.no,p.version,p.manual])"), [["", 0, True]])

    def test_server_conflict_never_reuses_preview_candidate(self):
        self.office({"code": "OCR_CONFLICT", "error": "单号冲突，请核对"})
        self.start()
        self.frame("R00000006832")
        expect(self.p.locator("#cameraMsg")).to_contain_text("已识别")
        self.p.evaluate("clearInterval(timer)")
        self.frame()
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("单号冲突")
        expect(self.p.locator("[data-act=accept]")).to_have_count(0)
        expect(self.p.locator("[data-act=askDesk]")).to_be_visible()

    def test_offline_without_barcode_keeps_image(self):
        self.office(None)
        self.p.context.set_offline(True)
        self.start()
        self.tap("shoot")
        expect(self.p.locator(".warning")).to_contain_text("手机离线")
        self.assertTrue(self.p.evaluate("!!preview && !media && queries===0"))
        self.tap("exit")
        self.tap("close")
        expect(self.p.locator('[alt="待核照片"]')).to_be_visible()
        self.tap("askDesk")
        self.p.locator("nav").wait_for()
        self.assertTrue(self.p.evaluate("pending[0].no==='' && pending[0].sign.startsWith('data:image/')"))

    def test_expired_ocr_saves_draft_and_locks(self):
        self.office({"error": "请重新登录", "expired": True})
        self.start()
        self.tap("shoot")
        expect(self.p.locator("main")).to_contain_text("登录已失效")
        self.p.wait_for_function("pending.length===1")
        self.assertTrue(self.p.evaluate("locked && pending[0].blocked==='DRAFT' && !cameraMode && !media"))
        self.assertTrue(self.p.evaluate("async()=>!!(await storeProof('getAll'))[0].encrypted"))

    def test_camera_hides_absent_cod_and_keeps_unknown_freight_actionable(self):
        self.p.evaluate("Object.assign(find(firstNo),{cod:null,pay:null,officePhones:['10000002345']})")
        self.start()
        self.frame("R00000006832")
        self.tap("shoot")
        detail=self.p.locator(".proof-summary")
        expect(detail).not_to_contain_text("代收货款")
        expect(detail.locator(".charge")).to_have_count(1)
        expect(detail.locator(".charge")).to_contain_text("待核")
        expect(detail.locator("[data-act=office]")).to_be_visible()
        self.tap("retake")
        self.wait_camera()
        self.p.evaluate("Object.assign(find(firstNo),{cod:'0.000',pay:'0.00'})")
        self.frame("R00000006832")
        self.tap("shoot")
        expect(detail.locator(".charge")).to_have_count(1)
        expect(detail.locator(".charge")).to_contain_text("¥0.00")
        expect(detail).not_to_contain_text("代收货款")
        expect(detail.locator("[data-act=office]")).to_have_count(0)

    def test_same_code_types_and_version_change_before_approval(self):
        self.assertEqual(
            self.p.evaluate("""documentCodes(['R00000006832','R000000068320002',
                    'RC00000022220004','20012345670003','H00110011220'])"""),
            {"mains": ["R00000006832", "RC0000002222", "2001234567"], "receipts": ["H00110011220"]},
        )
        self.start()
        self.frame("R00000006832")
        self.tap("shoot")
        self.p.evaluate("find(firstNo).version++")
        self.tap("accept")
        expect(self.p.locator("#notice")).to_contain_text("运单或照片发生变化")
        self.assertTrue(self.p.evaluate("!!preview && !pending.length"))


if __name__ == "__main__":
    unittest.main()
