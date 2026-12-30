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

    def warehouse(self, arrived=None):
        self.station("""
          if(action==='scan-lookup') {
            if(window.failure)return answer({error:'融辉查询失败'});
            const owned=demoOffice.rows[0];
            return answer({profile:demoOffice.profile,row:{
              ...parcel,scanCode:req.scanCode,scanStamp:'observed-'+parcel.arrived,
              version:owned?.version||1,owner:owned?'me':''}});
          }
          if(action==='contact') {
            if('opened' in req)return answer({id:req.id});
            return answer({id:req.id,no:req.no,version:req.version,phone:'10000992190'});
          }
          if(action==='scan-claim'){
            if(window.unknown)return answer({error:'网络异常'});
            if(req.scanStamp!=='observed-'+parcel.arrived)return answer({code:'CONFLICT',error:'件数已变化'});
            const confirmed=req.mode==='confirm';
            demoOffice.rows=[{...parcel,owner:'me',version:2,scanClaim:true,scanCode:req.scanCode,
              physicalConfirmed:confirmed,arrivalReview:confirmed,claimedDay:stationDay(),print:''}];
            return answer(demoOffice);
          }
        """)
        self.p.evaluate("""arrived=>{
          window.parcel={no:'R00000006832',address:'示例大道 23 号东门',goods:'办公桌配件',
            total:5,arrived,weight:'27.50',pay:'30',cod:'125.60',recipient:'示例李师傅',
            phoneHint:'尾号 2190',r13:false,method:'派送',receipt:false};
          for (const data of [state,demoOffice]) Object.assign(data,{rows:[],scanProtocol:1,
            poolDialProtocol:1,signPublication:{state:'syncing',message:'正在同步应签明细'}});
          persist();go('pool');
        }""", arrived)
        expect(self.p.locator("[data-act=scan]")).to_be_enabled()
        self.tap("scan")

    def test_no_sheet_camera_scan_dial_then_confirm_physical_count(self):
        self.warehouse()
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        self.p.evaluate("()=>drawCode('R000000068320001')")
        card = self.p.locator("#cameraMsg")
        expect(card).to_contain_text("融辉到货无数据")
        expect(card).to_contain_text("R000000068320001")
        expect(card).to_contain_text("27.5 kg")
        expect(card).to_contain_text("¥125.60")
        self.assertEqual(self.p.evaluate("state.rows.length"), 0)
        self.tap("cargo")
        expect(self.p.locator("#sheet")).to_contain_text("示例大道")
        self.tap("close")
        self.tap("poolCall")
        self.p.wait_for_function("()=>!busy&&!contactSend&&calls.filter(([a])=>a==='contact').length===2")
        self.assertEqual(self.p.evaluate("lastURL"), "tel:10000992190")
        self.assertTrue(self.p.evaluate("""()=>{
          const [dial,result]=calls.filter(([a])=>a==='contact').map(c=>c[1]);
          return dial.scanCode==='R000000068320001'&&dial.scanStamp==='observed-null'&&
           result.opened&&!result.scanCode&&!state.rows.length&&!localStorage.runV2.includes(parcel.no)&&
           !JSON.stringify([localStorage,calls]).includes('10000992190');
        }"""))
        self.p.evaluate("()=>{resumeDriver();parcel.arrived=0}")
        self.tap("refreshScan")
        expect(card).to_contain_text("已到 0 件，还差 5 件")
        self.p.evaluate("parcel.arrived=3")
        self.tap("refreshScan")
        expect(card).to_contain_text("已到 3 件，还差 2 件")
        for width, height in [(320, 568), (667, 375), (390, 844)]:
            self.p.set_viewport_size({"width": width, "height": height})
            self.snap(f"warehouse-{width}")
            self.assertTrue(self.p.locator("#cameraMsg button").evaluate_all(
                "buttons=>buttons.every(b=>b.offsetWidth>=44&&b.offsetHeight>=44)"))
        self.tap("askArrival")
        expect(self.p.locator("#sheet")).to_contain_text("已点齐全部 5 件")
        self.snap("warehouse-confirm")
        self.p.get_by_text("还没点齐").click()
        self.assertFalse(self.p.evaluate("calls.some(([a])=>a==='scan-claim')"))
        self.tap("askArrival")
        self.tap("confirmArrival")
        expect(card).to_contain_text("已上报办公室，可派送")
        self.assertEqual(self.p.evaluate("calls.filter(([a])=>a==='scan-claim').map(c=>c[1])"), [
            dict(no="R00000006832", version=1, scanCode="R000000068320001", scanStamp="observed-3",
                 mode="confirm", confirmedTotal=5)
        ])
        self.tap("exit")
        self.p.locator("nav [data-id=home]").click()
        expect(self.p.locator(".basket-card")).to_contain_text("已点齐 · 已上报")
        expect(self.p.locator(".basket-card")).to_contain_text("融辉已到 3 件")
        expect(self.p.locator(".basket-card")).not_to_contain_text("还差 2 件")
        expect(self.p.locator(".basket-card [data-act=photo]")).to_be_visible()
        self.snap("warehouse-delivery")

    def test_wait_then_report_from_delivery_without_reclaim(self):
        self.warehouse(2)
        self.type_code("R000000068320003")
        self.tap("scanWait")
        expect(self.p.locator("#cameraMsg")).to_contain_text("等待到齐")
        self.p.locator("#scanBtns [data-id=home]").click()
        expect(self.p.locator("[data-act=photo]")).to_have_count(0)
        self.tap("checkArrival")
        expect(self.p.locator("[data-act=poolCall]")).to_have_count(0)
        self.tap("askArrival")
        self.tap("confirmArrival")
        expect(self.p.locator(".basket-card [data-act=photo]")).to_be_visible()
        self.assertEqual(self.p.evaluate("calls.filter(([a])=>a==='scan-claim').map(c=>[c[1].version,c[1].mode])"),
                         [[1, "wait"], [2, "confirm"]])

    def test_skip_or_error_does_not_import_preview_and_changed_count_needs_a_new_choice(self):
        self.warehouse(4)
        self.p.evaluate("window.failure=true")
        self.type_code("R000000068320002")
        expect(self.p.locator("#cameraMsg")).to_contain_text("融辉查询失败")
        expect(self.p.locator("[data-act=scanWait]")).to_have_count(0)
        self.p.evaluate("window.failure=false")
        self.tap("refreshScan")
        self.tap("skipScan")
        self.assertEqual(self.p.evaluate("state.rows"), [])
        self.type_code("R000000068320002")
        self.tap("askArrival")
        self.p.evaluate("parcel.arrived=5")
        self.tap("confirmArrival")
        expect(self.p.locator("#cameraMsg")).to_contain_text("件数已变化")
        self.tap("refreshScan")
        expect(self.p.locator("[data-act=askArrival],[data-act=scanWait]")).to_have_count(0)
        self.tap("scanClaim")
        expect(self.p.locator("#cameraMsg")).to_contain_text("接单成功")
        self.assertEqual(self.p.evaluate("calls.at(-1)[1].mode"), "claim")

    def test_lost_report_result_is_not_retried(self):
        self.warehouse(3)
        self.p.evaluate("window.unknown=true")
        self.type_code("R000000068320002")
        self.tap("askArrival")
        self.tap("confirmArrival")
        expect(self.p.locator("#cameraMsg")).to_contain_text("接单未确认")
        self.p.evaluate("async()=>{await takeCode('R000000068320002');resumeDriver()}")
        expect(self.p.locator("[data-act=refreshScan],[data-act=askArrival]")).to_have_count(0)
        self.assertEqual(self.p.evaluate("calls.map(c=>c[0])"), ["scan-lookup", "scan-claim"])
