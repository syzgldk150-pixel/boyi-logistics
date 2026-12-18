"""Driver 2.2 flow checks with synthetic shipments and an in-memory office bridge."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_driver as base
else:
    import test_driver as base


class DeliveryTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    setUp = base.DriverTests.setUp
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap

    def station(self, handler=""):
        self.p.evaluate("""()=>{
          state.profile='simulated';state.proofProtocol=2;state.name='示例司机';state.updated=Date.now();
          state.rows[0].owner='me';
          window.calls=[];window.demoOffice=structuredClone(state);
          window.Driver={vault:data=>data,buzz(){},open(url){window.lastURL=url;return true},
            send(id,action,text){
              const req=JSON.parse(text);
              calls.push([action,req]);
              const answer=obj=>onOffice(id,JSON.stringify(obj));
              """ + handler + """
              return answer(demoOffice);
            }};
          persist();render();
        }""")

    def test_same_address_payment_and_contacts(self):
        self.station("""if(action==='history')return answer({events:[
          {at:'12-18 09:20',action:'dial',detail:'发货网点 · 已打开拨号'},
          {at:'12-18 09:21',action:'contact',detail:'电话不通',hasImage:true},
          {at:'12-18 09:22',action:'print',detail:'打印机已接收，请核对出纸'}]});""")
        self.p.evaluate("""()=>{
          const a=state.rows[0],b=state.rows[2];
          Object.assign(a,{address:'示例高新产业园北门研发中心三号楼二层收货区',r13:true,due:'2026-12-18 21:30'});
          Object.assign(b,{owner:'me',address:a.address,lng:a.lng,lat:a.lat,pay:null,cod:null,officePhones:['10000002345']});
          render();
        }""")
        expect(self.p.locator(".stop-ticket")).to_have_count(2)
        expect(self.p.locator(".stop-ticket").first).to_contain_text("¥120.00")
        expect(self.p.locator(".stop-ticket").last).to_contain_text("待核")
        expect(self.p.locator(".stop-ticket").last).not_to_contain_text("代收货款")
        expect(self.p.locator(".next [data-act=nav]")).to_be_in_viewport()
        self.assertTrue(self.p.evaluate("""()=>
          $('.stop-ticket .tags').getBoundingClientRect().bottom <= $('nav').getBoundingClientRect().top"""))
        for width in (320, 360, 390, 412):
            self.p.set_viewport_size(dict(width=width, height=844))
            self.snap(f"next-{width}")
        self.tap("office")
        self.assertEqual(self.p.evaluate("lastURL"), "tel:10000002345")
        self.tap("cargo")
        self.p.locator(".sender summary").click()
        expect(self.p.locator(".sender")).to_contain_text("示例东城站")
        self.tap("history")
        expect(self.p.locator("#sheet")).to_contain_text("已附截图")
        expect(self.p.locator("#sheet")).to_contain_text("核对出纸")
        self.snap("my-history")

    def test_claim_call_requires_confirmation_and_current_assignment(self):
        self.station("""
          if(action==='claim') {
            if(window.claimMode==='conflict')return answer({error:'其他司机已经接单'});
            const row=demoOffice.rows[2];
            if(window.claimMode==='ok') {
              row.owner='me';row.version++;row.phone='10000112190';
            }
            return answer(demoOffice);
          }
          if(action==='contact')return answer({id:req.id});
        """)
        self.p.evaluate("""()=>{
          state.rows[2].phone=demoOffice.rows[2].phone=null;
          window.opened=[];Driver.open=url=>{opened.push(url);return true};go('pool');
        }""")
        target=self.p.locator('[data-act=claimCall][data-id="R00000002190"]')
        expect(target).to_have_text("尾号 2190 · 接单后拨打")
        expect(self.p.locator("#cards [data-act=call]")).to_have_count(0)
        expect(self.p.locator("#cards")).not_to_contain_text("10000112190")
        target.click()
        expect(self.p.locator("#sheet")).to_contain_text("不会打印")
        self.tap("close")
        self.assertEqual(self.p.evaluate("[calls.length,opened.length]"), [0,0])
        for mode,message in [("conflict","其他司机已经接单"),("stale","接单未确认")]:
            self.p.evaluate("mode=>window.claimMode=mode",mode)
            target.click()
            self.tap("confirmCall")
            expect(self.p.locator("#notice")).to_contain_text(message)
            self.assertEqual(self.p.evaluate("opened.length"),0)
            self.assertTrue(self.p.evaluate("calls.every(c=>c[0]==='claim')"))
        self.p.evaluate("window.claimMode='ok'")
        target.click()
        self.tap("confirmCall")
        expect(self.p.locator("#sheetTitle")).to_have_text("联系收货人")
        self.p.wait_for_function("()=>!contactSend")
        self.assertEqual(self.p.evaluate("opened"),["tel:10000112190"])
        self.assertEqual(self.p.evaluate("calls.map(c=>c[0])"),["claim","claim","claim","contact"])
        self.assertTrue(self.p.evaluate("""()=>{
          const item=calls[3][1];
          return item.kind==='dial' && item.version===2 && item.no==='R00000002190' &&
            item.opened && !JSON.stringify(calls).includes('10000112190');
        }"""))

    def test_cod_only_for_positive_amounts_and_failed_problem_read(self):
        self.station()
        self.p.evaluate("""()=>{
          Object.assign(own()[0],{pay:'0.0000',cod:null,problems:[],problemError:false});
          go('basket');
        }""")
        cargo=self.p.locator(".cargo").first
        for cod in [None,"","0","0.0000"]:
            self.p.evaluate("value=>{own()[0].cod=value;render()}",cod)
            expect(cargo.locator(".charge")).to_have_count(1)
            expect(cargo.locator(".charge")).to_contain_text("¥0.00")
            expect(cargo).not_to_contain_text("代收货款")
            expect(cargo).not_to_contain_text("问题件")
        self.p.evaluate("()=>{Object.assign(own()[0],{cod:'0.0100',problemError:true,problems:null});render()}")
        expect(cargo.locator(".charge")).to_have_count(2)
        expect(cargo.locator(".charge").last).to_contain_text("¥0.01")
        expect(cargo).to_contain_text("问题件同步失败")
        self.p.evaluate("()=>{own()[0].cod='异常';render()}")
        expect(cargo).not_to_contain_text("代收货款")
        expect(cargo.locator(".collection-hint")).to_contain_text("联系办公室")

    def test_one_transfer_reminder_opens_profile_records(self):
        self.station()
        expect(self.p.locator("[data-act=transfers]")).to_have_count(0)
        self.p.evaluate("""()=>{
          pending=[{id:"synthetic",no:"",blocked:"DRAFT",error:"待核照片"}];
          contacts=[contactEvent(own()[0],'dial')];
          state.unmatched=[{id:"waiting",at:"演示时间"}];
          render();
        }""")
        notice=self.p.locator("[data-act=transfers]")
        expect(notice).to_have_count(1)
        for text in ["本机待上传 1 条","上传未成功 1 条","待办公室认单 1 张"]:
            expect(notice).to_contain_text(text)
        self.p.set_viewport_size({"width":320,"height":568})
        self.tap("transfers")
        expect(self.p.locator("#transfers h2")).to_be_in_viewport()
        expect(self.p.locator("nav [aria-current]")).to_have_text("我的")
        for text in ["待核照片","拨号记录","演示时间"]:
            expect(self.p.locator("#transfers")).to_contain_text(text)
        self.snap("transfers-small")

    def test_print_split_lost_response_and_original_request(self):
        self.station("""
          if(action==='print') {
            if(req.orders.length===5&&!window.lost){window.lost=true;return answer({error:'网络中断'});}
            for(const o of req.orders) demoOffice.rows.find(r=>r.no===o.no).print='waiting';
          }
          if(action==='print-status')return answer({...req,rows:req.orders.map(o=>({...o,found:false}))});
        """)
        self.p.evaluate("""()=>{
          state.rows=Array.from({length:55},(_,n)=>({...state.rows[0],no:'R'+String(n).padStart(11,'0')}));
          demoOffice=structuredClone(state);go('basket');
        }""")
        expect(self.p.locator(".dock")).to_contain_text("分 2 批")
        self.tap("batch")
        self.p.wait_for_function("()=>!syncing&&state.printChecks?.[0]?.retry")
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='print').map(c=>c[1].orders.length)"), [50, 5])
        expect(self.p.locator(".dock")).to_have_count(0)
        self.tap("retryPrint")
        self.assertEqual(self.p.evaluate("state.printChecks.length"), 0)
        self.assertTrue(self.p.evaluate("""()=>{
            const attempts=calls.filter(c=>c[0]==='print').map(c=>c[1]);
            return attempts.length===3 && attempts[1].requestId===attempts[2].requestId &&
              state.rows.every(r=>r.print==='waiting');
        }"""))

    def test_lost_reprint_success_no_duplicate(self):
        self.station("""
          if(action==='print')return answer({error:'网络中断'});
          if(action==='print-status')return answer({...req,rows:req.orders.map(o=>({...o,print:'queued',found:true}))});
        """)
        self.p.evaluate("""()=>{demoOffice.rows[0].print=own()[0].print='failed';go('basket')}""")
        self.tap("again")
        self.tap("reprint")
        self.p.wait_for_function("()=>!syncing&&own()[0].print==='queued'")
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='print').length"), 1)
        expect(self.p.locator(".print-state")).to_contain_text("打印机已接收")

    def test_unauthorized_session_cannot_render_old_data(self):
        self.station("""if(action==='list')return answer({expired:true,error:'登录已失效'});""")
        self.p.evaluate("""async()=>{
          await saveCapture({id:randomId(),profile:state.profile,no:own()[0].no,version:1,sign:'demo'});
          await loadPending();await sync();
        }""")
        expect(self.p.locator("nav")).to_have_count(0)
        self.p.add_init_script("window.Driver={vault:s=>s,hasSession:()=>false}")
        self.p.reload()
        expect(self.p.locator("body")).to_contain_text("重新登录")
        expect(self.p.locator("body")).not_to_contain_text("王师傅")
        self.assertEqual(self.p.evaluate("pending.length"), 1)

    def test_isolate_contacts_and_allow_retake(self):
        self.station("""
          if(action==='contact')return answer(req.no===demoOffice.rows[0].no?
            {code:'CONFLICT',error:'接单记录已变化'}:{id:req.id});
          if(action==='proof')return answer({error:'签名不清晰',code:'RETAKE'});
        """)
        self.p.evaluate("""async()=>{
          demoOffice.rows[2].owner='me';
          for(const i of [0,2])await storeProof('put',contactEvent(demoOffice.rows[i],'dial'));
          await saveCapture({id:randomId(),profile:state.profile,no:own()[0].no,version:1,sign:'old'});
          await loadPending();await sync();await sync();
        }""")
        self.assertEqual(self.p.evaluate("[contacts.length, pending.length, calls.filter(c=>c[0]==='contact').length]"),
                         [1, 1, 2])
        self.assertTrue(self.p.evaluate("ready().includes(own()[0])"))
        self.assertFalse(self.p.evaluate("routeReady().includes(own()[0])"))
        self.assertEqual(self.p.evaluate("route().flat().map(r=>r.no)"), ["R00000002190"])
        self.tab("basket")
        expect(self.p.locator(".card").first).to_contain_text("签名不清晰")
        expect(self.p.get_by_text("重新拍照", exact=True)).to_be_in_viewport()
        self.snap("retake")
        self.p.evaluate("""async()=>{
          await saveCapture({id:randomId(),profile:state.profile,no:own()[0].no,version:1,sign:'new'});
          await loadPending();
        }""")
        self.assertEqual(self.p.evaluate("pending.map(p=>p.sign)"), ["new"])

    def test_retake_alert_does_not_send_driver_back_to_customer(self):
        self.station()
        self.p.evaluate('''()=>{
          state.rows[0].retakeReason='请拍全签字栏';
          state.rows[0].proofState='retake';
          go('home')
        }''')
        expect(self.p.locator(".stats strong")).to_have_text(["1", "0", "0", "1"])
        expect(self.p.locator(".next")).to_have_count(0)
        expect(self.p.locator("[data-act=nav]")).to_have_count(0)
        self.snap("route-retake-home")
        self.tab("route")
        expect(self.p.locator(".route-stop,.route-paused")).to_have_count(0)
        self.tab("home")
        self.p.get_by_role("button", name="需重拍 1 票").click()
        expect(self.p.locator("main")).to_contain_text("请拍全签字栏")
        expect(self.p.get_by_role("button", name="重新拍照")).to_be_enabled()
        self.p.evaluate('''async()=>{
          await saveCapture({id:randomId(),profile:state.profile,no:own()[0].no,version:own()[0].version,sign:'new'});
          await loadPending();go('home');
        }''')
        expect(self.p.locator('[data-act=details][data-id=retake],.next')).to_have_count(0)

    def test_no_navigation_until_an_address_or_location_is_available(self):
        self.station()
        self.p.set_viewport_size({"width": 320, "height": 568})
        self.p.evaluate('''()=>{
          Object.assign(own()[0], {address:'地址待核',lng:null,lat:null});
          go('home');
        }''')
        expect(self.p.locator(".next")).to_contain_text("请联系办公室核实地址")
        expect(self.p.locator(".next [data-act=nav]")).to_have_count(0)
        self.snap("route-address-missing")
        self.p.evaluate("()=>{own()[0].address='示例路 3 号';render()}")
        expect(self.p.locator(".next [data-act=nav]")).to_have_text("查地址")
        self.tap("nav")
        self.assertIn("/search?keyword=示例路 3 号", self.p.evaluate("decodeURIComponent(lastURL)"))

    def test_session_loss_during_second_photo_keeps_draft(self):
        self.station("""if(action==='list'&&calls.length===1)return answer({expired:true,error:'登录已失效'});""")
        self.p.evaluate("""async()=>{
          cameraMode='receipt'; target=own()[0].no; signImage='first-photo'; shot={version:1};
          await request('list').catch(()=>{});
        }""")
        self.assertTrue(self.p.evaluate("locked&&pending.length===1&&pending[0].blocked==='DRAFT'"))
        self.p.evaluate("""async()=>{await signedIn(structuredClone(demoOffice));await sync()}""")
        self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='proof')"))
        self.tab("more")
        self.tap("review")
        self.tap("continueDraft")
        expect(self.p.get_by_text("拍回单", exact=True)).to_be_visible()
        self.assertEqual(self.p.evaluate("signImage"), "first-photo")

    def test_legacy_office_cannot_receive_unverified_photos(self):
        self.station("""if(action==='proof')return answer({id:req.id,state:'review'});""")
        self.p.evaluate("""async()=>{
          delete demoOffice.proofProtocol;
          await saveCapture({id:randomId(),profile:state.profile,no:own()[0].no,version:1,sign:'test'});
          await loadPending();await sync();
        }""")
        expect(self.p.locator(".sync")).to_contain_text("尚未上传")
        self.assertEqual(self.p.evaluate("pending.length"), 1)
        self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='proof')"))
        self.p.evaluate("async()=>{demoOffice.proofProtocol=2;await sync()}")
        self.assertEqual(self.p.evaluate("pending.length"), 0)
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='proof').length"), 1)

    def test_rejected_unmatched_photo_is_held(self):
        self.station("""if(action==='proof')return answer({error:'没有可核对的待送单',code:'TASK_BLOCKED'});""")
        self.p.evaluate("""async()=>{
          await saveCapture({id:randomId(),profile:state.profile,no:'',version:0,sign:'image'});
          await loadPending();await sync();await sync();
        }""")
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='proof').length"), 1)
        self.tab("more")
        expect(self.p.locator(".upload-item")).to_contain_text("没有可核对的待送单")

    def test_unmatched_and_changed_pool(self):
        self.station("""if(action==='proof')return answer({id:req.id,state:'unmatched'});""")
        self.p.evaluate("""async()=>{
          await saveCapture({id:randomId(),profile:state.profile,no:'',version:0,sign:'image'});
          await loadPending();await sync();
        }""")
        expect(self.p.locator("main")).to_contain_text("待办公室认单 1 张")
        self.assertEqual(self.p.evaluate("pending.length"), 0)
        self.tab("pool")
        self.p.fill("#query", "李经理")
        expect(self.p.locator("#cards .cargo")).to_have_count(1)
        self.p.evaluate("""async()=>{demoOffice.rows.splice(1,1);await sync();}""")
        expect(self.p.locator("#query")).to_be_focused()
        expect(self.p.locator("#cards .cargo")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
