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
          persist();go('home');
        }""")

    def test_delivery_uses_publication_even_for_old_due_dates_and_expires_at_midnight(self):
        self.station("""if(action==='list')return answer({error:'网络中断'});""")
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2026-12-31T15:59:59Z');state.businessDay=stationDay();
          state.signPublication.day=stationDay();
          for(const r of state.rows)Object.assign(r,{
            owner:'me',r13:true,signClass:'due',due:'2026-12-18 23:59',dueSoon:true,overdue:true});
          const [first,prior,missing,other,outside,signed]=state.rows;
          Object.assign(prior,{signClass:'exempt',issue:'收货人要求延迟派送'});
          missing.due='';
          other.due='2026-12-31 23:59';
          outside.r13=false;
          signed.signed=true;
          first.proof=false;
          persist();render();
        }""")
        expect(self.p.locator(".basket-card")).to_have_count(5)
        expect(self.p.locator(".tag", has_text="今日应签")).to_have_count(3)
        expect(self.p.locator(".tag", has_text="今日免责")).to_have_count(1)
        expect(self.p.locator("main")).not_to_contain_text("逾期")
        expect(self.p.locator(".basket-card", has_text="收货人要求延迟派送")).to_have_count(1)
        self.snap("day-home")
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2026-12-31T16:00:00Z');
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        expect(self.p.locator(".sync.warning")).to_contain_text("网络中断")
        expect(self.p.locator(".basket-card")).to_have_count(0)
        expect(self.p.locator(".stats strong")).to_have_text(["0", "0", "0", "0"])
        self.assertEqual(self.p.evaluate("state.rows.length"), 6)
        self.p.evaluate("()=>{state.businessDay=stationDay();render()}")
        expect(self.p.locator(".basket-card")).to_have_count(5)
        expect(self.p.locator(".tag", has_text="今日免责")).to_have_count(0)
        expect(self.p.locator(".tag", has_text="今日应签")).to_have_count(0)
        self.snap("day-basket")

    def test_day_rollover_refreshes_without_waiting_for_an_office_response(self):
        self.station("""if(action==='list')return;""")
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2027-03-01T15:59:59Z');state.businessDay=stationDay();
          state.signPublication.day=stationDay();
          for(const row of state.rows)Object.assign(row,{signClass:'due',due:'2027-03-01 23:59'});
          go('pool');
        }""")
        expect(self.p.locator("#poolFooter button")).to_have_count(1)
        expect(self.p.locator(".pool-filters button")).to_have_text(["全部 5", "今日应签 5", "今日免责 0"])
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2027-03-01T16:00:00Z');
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        expect(self.p.locator("#poolFooter button")).to_have_count(0)
        expect(self.p.locator(".pool-filters button")).to_have_text(["全部 —", "今日应签 —", "今日免责 —"])
        expect(self.p.locator("#cards")).to_contain_text("今日应签明细尚未同步")
        expect(self.p.locator("[data-act=scan]")).to_be_disabled()
        self.assertTrue(self.p.evaluate("syncing"))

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
        expect(self.p.locator(".basket-card")).to_have_count(2)
        expect(self.p.locator(".basket-card").first).to_contain_text("¥120.00")
        expect(self.p.locator(".basket-card").last).to_contain_text("待核")
        expect(self.p.locator(".basket-card").last).not_to_contain_text("代收货款")
        expect(self.p.locator(".basket-card [data-act=nav]").first).to_be_in_viewport()
        self.assertTrue(self.p.evaluate("""()=>
          $('.basket-card .tags').getBoundingClientRect().bottom <= $('nav').getBoundingClientRect().top"""))
        for width in (320, 360, 390, 412):
            self.p.set_viewport_size(dict(width=width, height=844))
            self.snap(f"delivery-{width}")
        self.tap("office")
        self.assertEqual(self.p.evaluate("lastURL"), "tel:10000002345")
        self.p.locator(".sender summary").first.click()
        expect(self.p.locator(".sender").first).to_contain_text("示例东城站")
        self.tap("history")
        expect(self.p.locator("#sheet")).to_contain_text("已附截图")
        expect(self.p.locator("#sheet")).to_contain_text("核对出纸")
        self.snap("my-history")

    def pool_phone(self):
        self.station("""
          if(action==='contact'){
            if('opened' in req)return answer(window.offline?{error:'断网'}:{id:req.id});
            const ticket={id:req.id,no:req.no,version:req.version};
            if(window.mode==='claimed')return answer({error:'其他司机已经接单'});
            if(window.mode==='stale')ticket.version++;
            if(window.mode==='changed' && req.seenOther!==window.recent)return answer({
              ...ticket,changed:true,recipientDials:[
                {mine:false,lastId:window.recent,name:'示例乙',at:'12-21 09:12',state:'opened',count:2},
                {mine:true,lastId:'11',name:'示例甲',at:'12-21 09:05',state:'failed',count:1}]
            });
            return answer({...ticket,phone:window.mode==='wrong'?'10000112345':'10000112190'});
          }
        """)
        self.p.evaluate("""()=>{
          state.rows[2].phone=demoOffice.rows[2].phone='';
          state.poolDialProtocol=demoOffice.poolDialProtocol=1;
          window.opened=[];Driver.open=url=>{opened.push(url);return !window.failOpen};
          persist();go('pool');
        }""")
        return self.p.locator('[data-act=poolCall][data-id="R00000002190"]').first

    def test_pool_phone_is_one_tap_and_never_claims_prints_or_saves_number(self):
        target = self.pool_phone()
        expect(target).to_have_text("打电话")
        expect(self.p.locator(".pick-ticket").filter(has=target)).to_contain_text("电话尾号 2190")
        expect(self.p.locator("#cards .dial-summary")).to_have_count(0)
        self.p.evaluate("state.poolDialProtocol=undefined")
        target.click()
        expect(self.p.locator("#notice")).to_contain_text("更新后台")
        self.assertEqual(self.p.evaluate("calls.length"), 0)
        self.p.evaluate("state.poolDialProtocol=1")
        for mode, message in [("claimed", "其他司机"), ("stale", "清单已变化"), ("wrong", "电话已变化")]:
            self.p.evaluate("mode=>window.mode=mode", mode)
            target.click()
            expect(self.p.locator("#notice")).to_contain_text(message)
            self.assertEqual(self.p.evaluate("opened.length"), 0)
        self.p.evaluate("()=>{window.mode='ok';window.offline=true}")
        target.click()
        self.p.wait_for_function("()=>calls.length===5&&!contactSend&&!busy")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.assertEqual(self.p.evaluate("opened"), ["tel:10000112190"])
        self.assertTrue(self.p.evaluate("""async()=>{
          const req=calls[3][1],ack=calls[4][1], row=find(req.no);
          return tab==='pool'&&!row.owner&&!row.print&&row.version===1&&req.poolDial&&req.kind==='dial'&&
            req.target==='recipient'&&req.id===ack.id&&ack.opened&&contacts.length===1&&
            !JSON.stringify([calls,localStorage,await storeProof('getAll')]).includes('10000112190');
        }"""))
        self.p.evaluate("async()=>{window.offline=false;await flushContacts()}")
        self.assertTrue(self.p.evaluate("calls.every(c=>c[0]==='contact')&&calls[5][1].id===calls[3][1].id"))
        self.p.evaluate("window.failOpen=true")
        target.click()
        expect(self.p.locator("#notice")).to_contain_text("未能打开拨号")
        self.p.wait_for_function("()=>calls.length===8&&!contactSend")
        self.assertFalse(self.p.evaluate("calls[7][1].opened"))

    def test_fresh_colleague_tap_warns_and_refreshes_only_the_matching_card(self):
        target = self.pool_phone()
        self.p.evaluate("()=>{window.mode='changed';window.recent='12'}")
        target.click()
        expect(self.p.locator("#sheetTitle")).to_have_text("同事刚点过拨号")
        self.p.get_by_role("button", name="暂不拨打").click()
        self.assertEqual(self.p.evaluate("opened.length"), 0)
        card = self.p.locator("#cards .dial-summary")
        expect(card).to_have_count(1)
        expect(card.locator("summary")).to_contain_text("示例乙")
        expect(card.locator("summary")).to_contain_text("09:12")
        expect(card.locator("summary")).to_contain_text("已打开拨号")
        card.locator("summary").click()
        expect(card.locator(".dial-line").last).to_contain_text("未打开拨号")
        for w in (320, 390):
            self.p.set_viewport_size(dict(width=w, height=844))
            self.snap(f"pool-dial-summary-{w}")
        self.p.evaluate("window.recent='13'")
        target.click()
        expect(self.p.locator("#sheet")).to_be_visible()
        self.p.get_by_role("button", name="仍要拨打").click()
        self.p.wait_for_function("()=>opened.length===1&&calls.length===4&&!contactSend")
        self.assertEqual(self.p.evaluate("calls.slice(0,3).map(c=>c[1].seenOther)"), ["", "12", "13"])
        self.assertEqual(self.p.evaluate("opened"), ["tel:10000112190"])
        self.assertTrue(self.p.evaluate("tab==='pool'&&calls.every(c=>c[0]==='contact')"))
        self.p.evaluate("""()=>{
          state.rows[2].owner='me';state.rows[2].phone='10000112190';go('home');
        }""")
        expect(self.p.locator(".dial-summary")).to_contain_text("示例乙")
        self.p.locator(".sender summary").last.click()
        expect(self.p.locator(".sender .dial-summary")).to_have_count(0)

    def test_cod_only_for_positive_amounts_and_failed_problem_read(self):
        self.station()
        self.p.evaluate("""()=>{
          Object.assign(own()[0],{pay:'0.0000',cod:null,problems:[],problemError:false});
          go('home');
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
          demoOffice=structuredClone(state);go('home');
        }""")
        self.p.locator("#all").check()
        expect(self.p.locator(".dock")).to_contain_text("55 票")
        self.tap("batch")
        self.p.wait_for_function("()=>!syncing&&state.printChecks?.[0]?.retry")
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='print').map(c=>c[1].orders.length)"), [50, 5])
        expect(self.p.locator(".dock,[data-act=printOne]")).to_have_count(0)
        expect(self.p.locator("[data-act=retryPrint]").first).to_contain_text("5 票")
        self.tap("retryPrint")
        self.assertEqual(self.p.evaluate("state.printChecks.length"), 0)
        self.assertTrue(self.p.evaluate("""()=>{
            const attempts=calls.filter(c=>c[0]==='print').map(c=>c[1]);
            return attempts.length===3 && attempts[1].requestId===attempts[2].requestId &&
              state.rows.every(r=>r.print==='waiting');
        }"""))

    def reprint_station(self, overrides):
        self.station("""
          if(action==='print'){
            for(const o of req.orders)demoOffice.rows.find(r=>r.no===o.no).print='waiting';
          }
        """)
        self.p.evaluate("""changes=>{
          state.rows=changes.map((change,i)=>({
            ...state.rows[i%state.rows.length],no:'R'+String(101+i).padStart(11,'0'),
            owner:'me',print:'queued',...change
          }));
          demoOffice=structuredClone(state);go('home');
        }""", overrides)

    def test_mixed_all_ten_tickets_including_two_reprints_no_dialog(self):
        self.reprint_station([{"print": ""}] * 8 + [{}, {}, {"owner": "other"}])
        picked = self.p.locator("input[data-pick]:checked")
        expect(picked).to_have_count(0)
        expect(self.p.locator("[data-act=printOne], .dock, [data-reprint]")).to_have_count(0)
        self.p.locator("#all").check()
        expect(picked).to_have_count(10)
        expect(self.p.locator(".dock")).to_contain_text("打印已选 10 票 · 含补打 2 票")
        self.p.locator("[data-act=batch]").evaluate("b=>{b.click();b.click()}")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.p.wait_for_function("()=>!busy")
        self.assertEqual(self.p.evaluate("""calls.filter(c=>c[0]==='print').map(
          ([,req])=>[req.reprint,req.orders.map(o=>o.no)])"""),
            [[False, [f"R{i:011d}" for i in range(101, 109)]],
             [True, [f"R{i:011d}" for i in (109, 110)]]])
        expect(picked).to_have_count(0)

    def test_unknown_excluded_until_confirmed_and_confirmation_is_single_use(self):
        self.reprint_station([{"print": ""}, {}, {"print": "unknown"}])
        unknown = self.p.locator('.basket-card[data-bill="R00000000103"]')
        self.p.locator("#all").check()
        expect(self.p.locator("[data-pick]:checked")).to_have_count(2)
        expect(unknown.locator("[data-pick]")).to_have_count(0)
        self.tap("noPaper")
        expect(unknown.locator("[data-pick]")).not_to_be_checked()
        self.p.locator("#all").check()
        self.p.evaluate("async()=>{await sync()}")
        expect(unknown.locator("[data-pick]")).to_have_count(0)
        expect(self.p.locator("[data-pick]:checked")).to_have_count(2)
        self.tap("noPaper")
        unknown.locator("[data-pick]").check()
        self.tap("batch")
        self.assertEqual(self.p.evaluate("""calls.filter(c=>c[0]==='print').map(
            ([,req])=>[req.reprint,req.orders.map(o=>[o.no,o.confirmedNoPaper??null])])"""),
            [[False, [["R00000000101", None]]],
             [True, [["R00000000102", None], ["R00000000103", True]]]])
        self.p.evaluate("()=>{state.rows[2].print='unknown';render()}")
        expect(unknown.locator("[data-pick]")).to_have_count(0)
        expect(unknown.locator("[data-act=noPaper]")).to_have_count(1)

    def test_unknown_timeout_original_request_only_and_exact_partial_counts(self):
        self.station("""
          if(action==='print') {
            if(req.reprint&&!window.lost){window.lost=true;return answer({error:'网络中断'});}
            for(const o of req.orders)demoOffice.rows.find(r=>r.no===o.no).print='waiting';
          }
          if(action==='print-status')return answer({...req,rows:req.orders.map(o=>({...o,found:false}))});
        """)
        self.p.evaluate("""()=>{
          state.rows=Array.from({length:53},(_,i)=>({...state.rows[0],no:'R'+String(101+i).padStart(11,'0'),
            print:i===0?'':i===1?'unknown':'queued'}));
          demoOffice=structuredClone(state);go('home');
        }""")
        self.tap("noPaper")
        self.p.locator("#all").check()
        self.tap("batch")
        self.p.wait_for_function("()=>!syncing&&state.printChecks?.[0]?.retry")
        expect(self.p.locator("#notice")).to_contain_text("已提交 1 票，待核对 50 票，未提交 2 票")
        expect(self.p.locator("[data-act=noPaper]")).to_have_count(0)
        expect(self.p.locator("[data-pick]:checked")).to_have_count(2)
        self.tap("retryPrint")
        printed=self.p.evaluate("calls.filter(c=>c[0]==='print').map(c=>c[1])")
        self.assertEqual(len(printed), 3)
        self.assertTrue(printed[1]["orders"][0]["confirmedNoPaper"])
        self.assertEqual(printed[1], printed[2])

    def test_unknown_rejected_request_drops_confirmation(self):
        self.station("""if(action==='print')return answer({code:'CHANGED',error:'打印记录已更新'});""")
        self.p.evaluate("()=>{own()[0].print='unknown';go('home')}")
        self.tap("noPaper")
        self.p.locator("#all").check()
        self.tap("batch")
        expect(self.p.locator("#notice")).to_contain_text("已提交 0 票，未提交 1 票")
        expect(self.p.locator("[data-pick]")).to_have_count(0)
        expect(self.p.locator("[data-act=noPaper]")).to_have_count(1)

    def test_second_batch_revalidates_after_first_print_refresh(self):
        self.reprint_station([{"print": ""}, {}])
        self.p.locator("#all").check()
        self.p.evaluate("demoOffice.rows[1].version++")
        self.tap("batch")
        expect(self.p.locator("#notice")).to_contain_text("已提交 1 票，未提交 1 票")
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='print').length"), 1)
        expect(self.p.locator("input[data-pick]:checked")).to_have_count(0)

    def test_single_print_rejects_stale_card_before_transmitting(self):
        for changed in ({"version": 2}, {"owner": "other"}, {"print": "queued"}, {"proof": True}):
            with self.subTest(changed=changed):
                self.reprint_station([{"print": ""}])
                self.p.locator("input[data-pick]").check()
                self.p.evaluate("patch=>Object.assign(own()[0],patch)", changed)
                self.tap("batch")
                expect(self.p.locator("#notice")).to_be_visible()
                self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='print')"))

    def test_single_print_rechecks_the_ticket_shown_in_the_dock(self):
        self.reprint_station([{"print": ""}, {"print": ""}])
        self.p.locator('input[data-pick="R00000000102"]').check()
        expect(self.p.locator("[data-act=batch]")).to_contain_text("尾号 0102")
        self.p.evaluate("()=>{printPicks.clear();printPicks.set(own()[0].no,printStamp(own()[0]))}")
        self.tap("batch")
        expect(self.p.locator("#notice")).to_contain_text("所选运单已变化")
        self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='print')"))

    def test_inline_reprint_excludes_ineligible_orders_and_allows_partial_selection(self):
        self.reprint_station([
            {}, {"print": "demo"}, {"print": "failed"}, {"print": "unknown"},
            {"print": ""}, {"owner": ""}, {"owner": "other"}, {"print": "sending"}, {"print": "waiting"},
            {"signed": True}, {"proof": True}, {"hasProof": True}, {"issue": "电话不通"},
            {"proofState": "retake"}, {"retakeReason": "需要重拍"}, {"print": ""},
        ])
        choices = self.p.locator("input[data-pick]")
        picked = self.p.locator("input[data-pick]:checked")
        expect(choices).to_have_count(5)
        self.assertEqual(
            sorted(choices.evaluate_all("els=>els.map(el=>el.dataset.pick)")),
            [f"R{i:011d}" for i in (101, 102, 103, 105, 116)],
        )
        expect(picked).to_have_count(0)
        self.p.locator("#all").check()
        expect(picked).to_have_count(5)
        self.p.locator("#all").uncheck()
        expect(picked).to_have_count(0)
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='print')"))
        for code in (101, 103):
            self.p.locator(f'input[data-pick="R{code:011d}"]').check()
        expect(picked).to_have_count(2)
        expect(self.p.locator("#all")).not_to_be_checked()
        self.assertTrue(self.p.locator("#all").evaluate("input=>input.indeterminate"))
        expect(self.p.locator("[data-act=batch]")).to_contain_text("含补打 2 票")
        for width in (390, 320):
            self.p.set_viewport_size(dict(width=width, height=844))
            self.p.evaluate("window.scrollTo(0,0)")
            expect(self.p.locator("#sheet")).not_to_be_visible()
            expect(self.p.locator("[data-act=batch]")).to_be_in_viewport()
            self.snap(f"inline-reprint-{width}")
        self.tap("batch")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        requests = self.p.evaluate("calls.filter(c=>c[0]==='print').map(c=>c[1])")
        self.assertEqual(len(requests), 1)
        self.assertIs(requests[0]["reprint"], True)
        self.assertEqual(sorted((r["no"], r["version"]) for r in requests[0]["orders"]),
                         [(f"R{i:011d}", 1) for i in (101, 103)])
        expect(self.p.locator("input[data-pick]:checked")).to_have_count(0)

    def test_reprint_confirm_revalidates_version_and_processing_status(self):
        for change in ({"version": 2}, {"print": "failed"}, {"print": "sending"}, {"owner": ""}):
            with self.subTest(change=change):
                self.reprint_station([{}, {}])
                self.p.locator("#all").check()
                expect(self.p.locator("#sheet")).not_to_be_visible()
                self.p.evaluate("change=>Object.assign(state.rows[1],change)", change)
                self.tap("batch")
                expect(self.p.locator("#sheet")).not_to_be_visible()
                expect(self.p.locator("#notice")).to_contain_text("所选运单已变化")
                self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='print')"))

    def test_batch_reprint_splits_at_fifty_and_submits_each_ticket_once(self):
        self.reprint_station([{}] * 55)
        self.p.locator("#all").check()
        expect(self.p.locator("input[data-pick]:checked")).to_have_count(55)
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.tap("batch")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.p.wait_for_function("()=>!busy&&state.rows.every(r=>r.print==='waiting')")
        requests = self.p.evaluate("calls.filter(c=>c[0]==='print').map(c=>c[1])")
        self.assertEqual([len(req["orders"]) for req in requests], [50, 5])
        self.assertTrue(all(req["reprint"] is True for req in requests))
        self.assertEqual(len({req["requestId"] for req in requests}), 2)
        self.assertEqual(sorted(o["no"] for req in requests for o in req["orders"]),
                         [f"R{i:011d}" for i in range(101, 156)])
        expect(self.p.locator("input[data-pick]")).to_have_count(0)

    def test_retry_does_not_resubmit_a_delivered_stop_from_the_same_batch(self):
        self.station("""
          if(action==='print-status')return answer({...req,rows:req.orders.map(o=>({...o,found:false}))});
        """)
        self.p.evaluate("""()=>{
          const pair=[state.rows[0],state.rows[2]];
          pair.forEach(r=>Object.assign(r,{owner:'me',print:'queued'}));
          state.printChecks=[{requestId:'check-pair',reprint:true,retry:true,
            orders:pair.map(({no,version})=>({no,version}))}];
          changeTrip({later:[routeMember(pair[1])]});
          go('home');
        }""")
        self.tap("retryPrint")
        expect(self.p.locator("#notice")).to_contain_text("原批次运单已变化")
        self.assertFalse(self.p.evaluate("calls.some(c=>c[0]==='print')"))

    def test_lost_reprint_success_no_duplicate(self):
        self.station("""
          if(action==='print')return answer({error:'网络中断'});
          if(action==='print-status')return answer({...req,rows:req.orders.map(o=>({...o,print:'queued',found:true}))});
        """)
        self.p.evaluate("""()=>{demoOffice.rows[0].print=own()[0].print='failed';go('home')}""")
        self.p.locator("input[data-pick]").check()
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.tap("batch")
        expect(self.p.locator("#sheet")).not_to_be_visible()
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
        self.p.locator(".stats [data-id=check]").click()
        expect(self.p.locator(".basket-card").first).to_contain_text("签名不清晰")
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
        self.p.get_by_role("button", name="需处理 1 票").click()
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
        expect(self.p.locator(".basket-card")).to_contain_text("请联系办公室核实地址")
        expect(self.p.locator(".basket-card [data-act=nav]")).to_have_count(0)
        self.snap("route-address-missing")
        self.p.evaluate("()=>{own()[0].address='示例路 3 号';render()}")
        expect(self.p.locator(".basket-card [data-act=nav]")).to_have_text("查地址")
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
        expect(self.p.locator("[data-act=filter][data-id=all]")).to_have_text("全部 4")
        self.p.evaluate("""async()=>{demoOffice.rows=[];await sync()}""")
        expect(self.p.locator("#query")).to_have_value("李经理")
        expect(self.p.locator("[data-act=filter][data-id=all]")).to_have_text("全部 0")
        expect(self.p.locator("[data-act=sortPool]")).to_have_count(0)
        expect(self.p.locator(".pool-tools button")).to_have_text("扫码接单")

    def test_pool_refresh_on_entry_and_search_sync_failure(self):
        self.station("if(window.disconnected)return answer({error:'网络中断'});")
        self.p.evaluate("""()=>{
          state.updated=Date.now()-60000;
          demoOffice.rows.splice(1,1);
        }""")
        self.tab("pool")
        expect(self.p.locator("#cards .cargo")).to_have_count(4)
        self.p.fill("#query", "配件")
        self.p.evaluate("async()=>{window.disconnected=true;await sync()}")
        expect(self.p.locator(".sync.warning")).to_contain_text("网络中断")
        expect(self.p.locator("#query")).to_be_focused()
        self.p.evaluate("async()=>{window.disconnected=false;await sync()}")
        expect(self.p.locator(".sync.warning")).to_have_count(0)
        expect(self.p.locator(".sync")).to_contain_text("同步")
        expect(self.p.locator("#query")).to_have_value("配件")


if __name__ == "__main__":
    unittest.main()
