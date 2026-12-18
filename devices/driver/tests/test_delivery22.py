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
          Object.assign(b,{owner:'me',address:a.address,lng:a.lng,lat:a.lat,cod:null,officePhones:['10000002345']});
          render();
        }""")
        expect(self.p.locator(".stop-ticket")).to_have_count(2)
        expect(self.p.locator(".stop-ticket").first).to_contain_text("¥120.00")
        expect(self.p.locator(".stop-ticket").last).to_contain_text("待核")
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
        self.tab("basket")
        expect(self.p.locator(".card").first).to_contain_text("签名不清晰")
        expect(self.p.get_by_text("重新拍照", exact=True)).to_be_in_viewport()
        self.snap("retake")
        self.p.evaluate("""async()=>{
          await saveCapture({id:randomId(),profile:state.profile,no:own()[0].no,version:1,sign:'new'});
          await loadPending();
        }""")
        self.assertEqual(self.p.evaluate("pending.map(p=>p.sign)"), ["new"])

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
