"""Continuous scanning uses a read-only decision card until the driver opts in."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_delivery22 as delivery
else:
    import test_delivery22 as delivery


class ScanTests(unittest.TestCase):
    setUpClass = classmethod(delivery.DeliveryTests.setUpClass.__func__)
    tearDownClass = classmethod(delivery.DeliveryTests.tearDownClass.__func__)
    setUp = delivery.DeliveryTests.setUp
    tearDown = delivery.DeliveryTests.tearDown
    tap = delivery.DeliveryTests.tap
    snap = delivery.DeliveryTests.snap
    station = delivery.DeliveryTests.station

    def scan_with_office(self, *, future=False):
        delivery.DeliveryTests.pool_phone(self)
        if future:
            self.p.evaluate("""()=>{
              for (const data of [state,demoOffice]) {
                Object.assign(data.rows.find(r=>r.no==='R00000002190'),
                  {signClass:'future',due:stationDay(1)+' 23:59'});
              }
              render();
            }""")
        self.p.evaluate("""()=>{
          const send=Driver.send;
          Driver.send=(id,action,body)=>{
            if(!['claim','release'].includes(action))return send(id,action,body);
            const req=JSON.parse(body),[order]=req.orders;
            calls.push([action,req]);
            const row=demoOffice.rows.find(r=>r.no===order.no);
            if(!row||row.version!==order.version)return onOffice(id,JSON.stringify({error:'运单已更新'}));
            row.owner=action==='claim'?'me':'';
            row.version++;
            onOffice(id,JSON.stringify(demoOffice));
          };
        }""")
        self.tap("scan")
        self.type_code("R000000021900002")

    def type_code(self, code):
        self.tap("typed")
        self.p.fill("#manual", code)
        self.tap("add")

    def test_future_phone_before_claim_resume_same_candidate_and_undo_once(self):
        self.scan_with_office(future=True)
        card = self.p.locator("#cameraMsg")
        expect(card).to_contain_text("R000000021900002")
        expect(card).to_contain_text("黄女士")
        expect(card.locator("[data-act=poolCall]")).to_have_text("打电话")
        expect(card.locator("[data-act=scanClaim]")).to_have_text("接单")
        expect(self.p.locator("#scanBtns")).not_to_be_visible()
        self.assertEqual(self.p.evaluate("calls"), [])
        self.tap("poolCall")
        self.p.wait_for_function("()=>!contactSend&&!busy&&calls.length===2")
        self.assertEqual(self.p.evaluate("opened"), ["tel:10000112190"])
        self.assertTrue(
            self.p.evaluate("""async()=>{
          const [first,second]=calls.map(c=>c[1]);
          return calls.every(c=>c[0]==='contact')&&first.no==='R00000002190'&&first.poolDial&&
            first.id===second.id&&second.opened&&!find(first.no).owner&&
            !JSON.stringify([localStorage,await storeProof('getAll'),calls]).includes('10000112190');
        }""")
        )
        # Android pauses the camera on the way to the dialer. A different code may
        # already be in front of the lens when the driver switches back.
        self.p.evaluate("()=>{stopLive();window.currentCode='R00000006832';resumeDriver()}")
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.p.evaluate("readFrame()")
        expect(card).to_contain_text("R000000021900002")
        expect(card).not_to_contain_text("10000112190")
        self.assertEqual(self.p.evaluate("calls.length"), 2)
        self.p.evaluate("()=>{window.currentCode='';decode=()=>''}")
        self.tap("scanClaim")
        expect(card).to_contain_text("接单成功")
        self.assertEqual(self.p.evaluate("calls[2][1].orders"), [{"no": "R00000002190", "version": 1}])
        self.tap("release")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        expect(card).to_contain_text("已取消接单")
        self.assertEqual(self.p.evaluate("calls.map(c=>c[0])"), ["contact", "contact", "claim", "release"])
        self.assertEqual(self.p.evaluate("calls[3][1].orders"), [{"no": "R00000002190", "version": 2, "print": ""}])

    def test_colleague_warning_and_skip_do_not_claim(self):
        self.scan_with_office()
        self.p.evaluate("()=>{window.mode='changed';window.recent='12'}")
        self.tap("poolCall")
        expect(self.p.locator("#sheetTitle")).to_have_text("同事刚点过拨号")
        self.p.get_by_role("button", name="暂不拨打").click()
        expect(self.p.locator("#cameraMsg")).to_contain_text("示例乙")
        expect(self.p.locator("#cameraMsg")).to_contain_text("R000000021900002")
        for w, h in [(320, 568), (390, 844), (667, 375)]:
            self.p.set_viewport_size({"width": w, "height": h})
            self.snap(f"scan-decision-{w}")
            self.assertTrue(
                self.p.locator("#cameraMsg button").evaluate_all(
                    "buttons=>buttons.every(b=>b.offsetWidth>=44&&b.offsetHeight>=44)"
                )
            )
        self.tap("skipScan")
        expect(self.p.locator("#scanBtns")).to_be_visible()
        expect(self.p.locator("[data-act=scanClaim]")).to_have_count(0)
        self.assertEqual(
            self.p.evaluate("[opened,calls.map(c=>c[0]),find('R00000002190').owner]"), [[], ["contact"], ""]
        )

    def test_preview_blocks_other_frames_and_skip_suppresses_same_main(self):
        self.tap("scan")
        self.type_code("R000000068320002")
        expect(self.p.locator("[data-act=examples]")).not_to_be_visible()
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.p.evaluate("async()=>{decode=()=>'R000000050760001';await readFrame()}")
        expect(self.p.locator("#cameraMsg")).to_contain_text("R000000068320002")
        self.tap("skipScan")
        self.p.evaluate("async()=>{decode=()=>'R000000068320001';await readFrame()}")
        expect(self.p.locator("[data-act=scanClaim]")).to_have_count(0)
        self.p.evaluate("async()=>{decode=()=>'R000000050760001';await readFrame()}")
        expect(self.p.locator("#cameraMsg")).to_contain_text("R000000050760001")
        self.assertEqual(self.p.evaluate("own().length"), 0)

    def test_no_actions_on_a_signed_ticket(self):
        self.p.evaluate("state.rows[0].signed=true")
        self.tap("scan")
        self.type_code("R000000068320001")
        expect(self.p.locator("#notice")).to_contain_text("已签收")
        expect(self.p.locator("#cameraMsg button")).to_have_count(0)
        self.assertEqual(self.p.evaluate("own().length"), 0)

    def test_lost_write_reply_requires_sync_before_further_scans(self):
        self.scan_with_office()
        self.p.evaluate("""()=>{
          const send=Driver.send;
          Driver.send=(id,action,body)=>{
            if(!['claim','release'].includes(action))return send(id,action,body);
            calls.push([action,JSON.parse(body)]);
            const r=demoOffice.rows[2];
            r.owner=action==='claim'?'me':'';
            r.version++;
            onOffice(id,JSON.stringify({error:'模拟回包丢失'}));
          };
        }""")
        self.tap("scanClaim")
        card = self.p.locator("#cameraMsg")
        expect(card).to_contain_text("接单未确认")
        self.p.evaluate("takeCode('R00000005076')")
        expect(card).to_contain_text("模拟回包丢失")
        expect(card.locator("[data-act=skipScan],[data-act=scanClaim]")).to_have_count(0)
        self.snap("scan-unconfirmed")
        card.get_by_role("button", name="返回同步清单").click()
        self.p.wait_for_function("()=>!syncing&&find('R00000002190').owner==='me'")
        self.assertEqual(self.p.evaluate("calls.map(c=>c[0])"), ["claim", "list"])

    def test_unconfirmed_release_does_not_report_success_or_resubmit(self):
        self.scan_with_office()
        self.tap("scanClaim")
        self.p.evaluate("""()=>{
          const send=Driver.send;
          Driver.send=(id,action,body)=>{
            if(action!=='release')return send(id,action,body);
            calls.push([action,JSON.parse(body)]);
            onOffice(id,JSON.stringify(demoOffice));
          };
        }""")
        self.tap("release")
        expect(self.p.locator("#cameraMsg")).to_contain_text("撤销未确认")
        expect(self.p.locator("#cameraMsg")).not_to_contain_text("已取消接单")
        expect(self.p.locator("[data-act=release]")).to_have_count(0)
        self.assertEqual(self.p.evaluate("calls.map(c=>c[0])"), ["claim", "release"])

    def test_scan_rejects_pickups_and_removed_rows_in_an_old_list(self):
        self.tap("scan")
        self.p.evaluate("""()=>{
          state.rows[0].r13=false;
          state.rows[1].signClass='pickup';
        }""")
        for code in ("R000000068320001", "R000000050760001"):
            self.type_code(code)
            expect(self.p.locator("#notice")).to_contain_text("不在当前应签派送清单")
            expect(self.p.locator("[data-act=scanClaim],[data-act=poolCall]")).to_have_count(0)
            self.assertEqual(self.p.evaluate("own().length"), 0)

    def test_no_guess_on_ambiguous_unknown_or_receipt_code(self):
        self.tap("scan")
        self.p.evaluate("state.rows.push({...state.rows[0],no:'R000000068320001'})")
        for code in ("R000000068320001", "R000000099990001", "H00000006832"):
            self.type_code(code)
            expect(self.p.locator("#notice")).to_contain_text("未匹配到唯一运单")
            expect(self.p.locator("[data-act=scanClaim],[data-act=poolCall],[data-act=release]")).to_have_count(0)
            expect(self.p.locator("#scanBtns")).to_be_visible()
            self.assertEqual(self.p.evaluate("own().length"), 0)

    def test_preview_and_undo_require_current_revision_and_print_state(self):
        self.scan_with_office()
        self.p.evaluate("find('R00000002190').version++")
        for action in ("poolCall", "scanClaim"):
            self.tap(action)
            expect(self.p.locator("#notice")).to_contain_text("运单已变化")
            self.assertEqual(self.p.evaluate("calls"), [])
        self.tap("skipScan")
        self.p.evaluate("demoOffice.rows=structuredClone(state.rows)")
        self.type_code("R00000002190")
        self.tap("scanClaim")
        expect(self.p.locator("#cameraMsg")).to_contain_text("接单成功")
        for change in ("r.print='sending'", "r.print='queued'", "r.print='';r.version++"):
            self.p.evaluate("()=>{const r=find('R00000002190');" + change + "}")
            self.tap("release")
            expect(self.p.locator("#sheet")).not_to_be_visible()
            self.assertEqual(self.p.evaluate("calls.map(c=>c[0])"), ["claim"])
            self.assertEqual(self.p.evaluate("find('R00000002190').owner"), "me")
