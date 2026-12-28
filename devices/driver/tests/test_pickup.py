"""Check the pickup list and the boundary between looking up addresses and planning a trip."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_trip23 as trips
else:
    import test_trip23 as trips


class PickupTests(unittest.TestCase):
    setUpClass = classmethod(trips.TripTests.setUpClass.__func__)
    tearDownClass = classmethod(trips.TripTests.tearDownClass.__func__)
    setUp = trips.TripTests.setUp
    tearDown = trips.TripTests.tearDown
    tap = trips.TripTests.tap
    tab = trips.TripTests.tab
    snap = trips.TripTests.snap

    def load(self, count=4, located=2):
        trips.TripTests.load(self, count)
        self.p.evaluate("""located=>{
          state.poolRouteProtocol=state.poolDialProtocol=1;
          for (const [i,r] of state.rows.entries()){
            r.owner=''; r.print='';r.phone=''; r.phoneHint='尾号 '+r.no.slice(1);
            r.address='测试街道 '+(i+1)+' 号'; r.recipient='示例收货人'; r.goods='配件';
            if(i>=located)r.lat=r.lng=null;
          }
          state.rows[0].arrived=1;
          mock.search=[];
          Driver.open=url=>{mock.search.push(decodeURIComponent(url));return true};
          go('pool');
        }""", located)

    def test_publication_order_exemptions_and_rollover(self):
        self.load(15, 15)
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2026-12-31T15:59:30Z');
          state.signPublication.day=stationDay();
          state.rows.forEach((r,i)=>Object.assign(r,{r13:true,signClass:[0,2].includes(i)?'exempt':'due',
            due:stationDay(i<3?-i-1:0)+' 23:59'}));
          render();
        }""")
        cards = self.p.locator("#cards [data-act=claim]")
        filters = self.p.locator("[data-act=filter]")
        expected = self.p.evaluate("state.rows.map(r=>r.no)")
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected)
        expect(filters).to_have_text(["全部 15", "今日应签 13", "今日免责 2"])
        expect(self.p.locator("#cards")).not_to_contain_text("逾期")
        expect(self.p.locator(".pick-ticket").nth(1)).to_contain_text("今日应签")
        self.snap("pool-by-sign")
        self.p.set_viewport_size({"width": 320, "height": 660})
        self.snap("pool-by-sign-narrow")
        self.tap("filter", 1)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), [expected[1], *expected[3:]])
        self.tap("filter", 2)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), [expected[0], expected[2]])
        self.p.locator("#query").fill("测试街道")
        self.p.evaluate("""async()=>{
          Date.now=()=>Date.parse('2026-12-31T16:00:00Z');
          await sync();
        }""")
        expect(filters).to_have_text(["全部 —", "今日应签 —", "今日免责 —"])
        expect(self.p.locator("#query")).to_be_focused()
        expect(self.p.locator("#cards")).to_contain_text("今日应签明细尚未同步")
        expect(self.p.locator("[data-act=scan]")).to_be_disabled()
        expect(cards).to_have_count(0)
        self.p.evaluate("""async()=>{
          state.signPublication.day=stationDay();
          state.rows.forEach(r=>r.signClass='due');
          await sync();
        }""")
        expect(filters).to_have_text(["全部 15", "今日应签 15", "今日免责 0"])
        expect(self.p.locator(".filters .active")).to_have_attribute("data-id", "exempt")
        expect(self.p.locator("[data-act=scan]")).to_be_enabled()
        self.tap("filter", 1)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected)

    def test_future_arrivals_keep_sheet_order_and_only_count_in_all(self):
        self.load(28, 28)
        expected = self.p.evaluate("""()=>{
          state.rows.forEach((r,i)=>Object.assign(r,{r13:true,signClass:i%3===1?'exempt':'future',
            due:stationDay(i%3===1?0:1)+' 23:59'}));
          render();
          return state.rows.map(r=>r.no);
        }""")
        cards = self.p.locator("#cards [data-act=claim]")
        filters = self.p.locator("[data-act=filter]")
        expect(filters).to_have_text(["全部 28", "今日应签 0", "今日免责 9"])
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected)
        expect(self.p.locator("#cards").get_by_text("未到应签日", exact=True)).to_have_count(19)
        expect(cards.first).to_be_enabled()
        self.snap("pool-future")
        self.p.set_viewport_size({"width": 320, "height": 660})
        self.snap("pool-future-narrow")
        self.tap("filter", 1)
        expect(cards).to_have_count(0)
        self.tap("filter", 2)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected[1::3])
        self.tap("filter", 0)
        self.p.locator("#query").fill(expected[0])
        expect(cards).to_have_count(1)
        expect(cards).to_have_attribute("data-id", expected[0])
        self.p.evaluate("""()=>{
          const send=Driver.send;
          Driver.buzz=()=>{};
          Driver.send=(id,action,text)=>{
            if(action!=='claim')return send(id,action,text);
            const [order]=JSON.parse(text).orders;
            mock.claim=order;
            Object.assign(find(order.no),{owner:'me',version:order.version+1});
            onOffice(id,JSON.stringify(state));
          };
        }""")
        self.tap("claim")
        expect(filters).to_have_text(["全部 27", "今日应签 0", "今日免责 9"])
        self.assertEqual(self.p.evaluate("mock.claim"), {"no": expected[0], "version": 1})
        expect(cards).to_have_count(0)

    def test_only_published_delivery_tickets_can_be_claimed_or_scanned(self):
        self.load(6, 6)
        self.p.evaluate("""()=>{
          const [delayed,claimed,pickup,removed,signed,exempt]=state.rows;
          delayed.due=stationDay(-3)+' 23:59';
          delayed.problems=[{type:'客户要求延迟派送',registered:stationDay(-1)+' 16:20',
            reason:'收货人约定次日上午配送',reply:'请送到东门'}];
          claimed.owner='me';signed.signed=true;
          removed.r13=false;removed.signClass='';
          pickup.method='自提';pickup.signClass='';
          exempt.signClass='exempt';
          render();
        }""")
        expect(self.p.locator(".filters button")).to_have_text(["全部 2", "今日应签 1", "今日免责 1"])
        self.tap("filter", 1)
        claim = self.p.locator("#cards [data-act=claim]")
        expect(claim).to_have_attribute("data-id", "T0001")
        self.p.locator("#query").fill("T0006")
        expect(claim).to_have_count(0)
        self.p.locator("#query").fill("T0001")
        expect(self.p.locator(".filters .active")).to_have_attribute("data-id", "today")
        problem = self.p.locator('#cards details.problems[data-bill="T0001"]')
        problem.locator("summary").click()
        expect(problem).to_contain_text("收货人约定次日上午配送")
        expect(problem).to_contain_text("请送到东门")
        self.snap("pool-yesterday-delay")
        for no in ("T0003", "T0004"):
            self.assertTrue(self.p.evaluate("""no=>{
              try {checkClaimable(find(no));return false;}
              catch(e){return e.message.includes('不在当前应签派送清单');}
            }""", no))
        self.tap("filter", 2)
        expect(claim).to_have_count(0)
        self.tap("clearQuery")
        expect(claim).to_have_attribute("data-id", "T0006")

    def test_publication_errors_do_not_count_or_block_owned_tickets(self):
        self.load(5)
        self.p.evaluate("state.rows[0].owner='me'")
        for publication, message in [
            (None, "缺少应签信息"),
            ({"state": "syncing"}, "同步中"),
            ({"state": "unavailable", "message": "飞书回读失败"}, "飞书回读失败"),
        ]:
            self.p.evaluate("v=>{state.signPublication=v;render()}", publication)
            expect(self.p.locator("#cards")).to_contain_text(message)
            expect(self.p.locator(".filters button")).to_have_text(["全部 —", "今日应签 —", "今日免责 —"])
            expect(self.p.locator("[data-act=scan]")).to_be_disabled()
            expect(self.p.locator(".pick-ticket")).to_have_count(0)
            expect(self.p.locator("#poolFooter")).to_contain_text("查看已接单 1 票")
        self.p.evaluate("""()=>{
          state.signPublication={state:'ready',day:stationDay()};
          delete state.rows[1].signClass;render();
        }""")
        expect(self.p.locator("#cards")).to_contain_text("待派单缺少应签判断")
        self.tab("home")
        expect(self.p.locator(".basket-card")).to_have_count(1)

    def test_full_problem_phone_in_encrypted_cache_survives_offline_restart(self):
        self.load(2)
        self.p.evaluate("""async()=>{
          state.rows[0].problems=[{type:'示例通知',reason:'请联系 10000000001',reply:'备用 10000000002',
            remark:'示例备注 10000000003'}];
          await sync();
        }""")
        self.assertNotIn("10000000001", self.p.evaluate("localStorage.getItem('runV2')"))
        self.p.add_init_script("""addEventListener('DOMContentLoaded',()=>{
          Driver.send=id=>onOffice(id,JSON.stringify({error:'模拟离线'}));
        },{capture:true})""")
        self.p.reload()
        expect(self.p.locator(".sync.warning")).to_contain_text("模拟离线")
        problem = self.p.locator('#cards details.problems[data-bill="T0001"]')
        problem.locator("summary").click()
        for number in ("10000000001", "10000000002", "10000000003"):
            expect(problem.locator("article")).to_contain_text(number)
        expect(self.p.locator(".pick-ticket").first).to_contain_text("电话尾号")

    def test_scan_is_full_width_and_public_list_never_plans_or_requests_gps(self):
        self.load(46, 12)
        self.p.evaluate("""()=>{
          state.poolOrder={day:stationDay(),groups:[]};
          persist();
        }""")
        self.p.reload()
        expect(self.p.locator("nav [aria-current]")).to_have_text("接单")
        expect(self.p.locator(".pool-tools button")).to_have_text("扫码接单")
        expect(self.p.locator('[data-act="sortPool"],[data-act="sortDue"],[data-act="smart"],.pool-overview')).to_have_count(0)
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(46)
        expect(self.p.locator("#cards [data-act=poolCall]")).to_have_count(46)
        expect(self.p.locator("#cards button", has_text="打单")).to_have_count(0)
        expect(self.p.locator("#cards button", has_text="打印")).to_have_count(0)
        expect(self.p.locator("#cards button", has_text="补打")).to_have_count(0)
        for width, height in [(320, 680), (390, 844), (667, 375), (1440, 900)]:
            self.p.set_viewport_size(dict(width=width, height=height))
            self.snap(f"pickup-{width}")
            self.assertTrue(self.p.evaluate("""()=>{
              const scan=$('.pool-tools button');
              return scan.offsetWidth>=$('.pool-tools').clientWidth-1 && scan.offsetHeight>=56 &&
                [...document.querySelectorAll('.pool-search,.driver-tools button')]
                  .every(el=>el.offsetHeight>=44&&el.offsetWidth>=44);
            }"""))
        self.p.fill("#query", "测试街道 41 号")
        self.assertEqual(self.p.locator("#cards [data-act=claim]").count(), 1)
        self.p.fill("#query", "")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(46)
        self.tab("route")
        expect(self.p.locator(".route-stop,[data-act=smart],[data-act=navigateTrip]")).to_have_count(0)
        self.assertTrue(self.p.evaluate("!mock.calls.length&&!mock.locations.length&&!mock.opens.length&&!own().length"))
        self.assertNotIn("测试街道", self.p.evaluate("localStorage.getItem('runV2')"))

    def test_public_address_filter_never_changes_my_selected_delivery(self):
        self.load(3, 3)
        self.p.evaluate("""()=>{
          const [a,b,c]=state.rows;
          a.signClass='due';
          for(const r of [b,c])r.signClass='exempt';
          Object.assign(b,{address:a.address,lng:a.lng,lat:a.lat});
          state.rows.push({...a,no:'OWN01',owner:'me',arrived:2,address:'已接单地址'});
          changeTrip({back:true,limit:2,pick:[routeMember(find('OWN01'))]});
          go('pool');
        }""")
        self.tap("filter", 1)
        expect(self.p.locator("#cards")).to_contain_text("未到齐")
        expect(self.p.locator("#cards")).to_contain_text("共 2 件 · 已到 1 件")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_attribute("data-id", "T0001")
        self.tap("filter", 0)
        expect(self.p.locator("#cards .cargo")).to_have_count(3)
        self.p.locator("#query").fill("0002")
        expect(self.p.locator("#cards .cargo")).to_have_count(1)
        self.p.locator("#query").fill("")
        self.assertTrue(self.p.evaluate("trip().back&&trip().limit===2&&route()[0][0].no==='OWN01'"))
        self.tab("route")
        expect(self.p.locator(".route-stop")).to_have_attribute("data-stop", "OWN01")
        self.assertTrue(self.p.evaluate("!mock.calls.length&&!mock.locations.length&&!mock.opens.length"))

    def test_pool_address_opens_marker_or_search_without_claim_or_navigation(self):
        self.load(3, 1)
        self.p.evaluate("""()=>{
          state.rows[1].address='示例路 A+B & 支路 #12 号';
          state.rows[2].address='地址待核';
          Driver.open=url=>{mock.search.push(url);return true};
          render();
        }""")
        addresses = self.p.locator("#cards h3 .pool-search")
        expect(addresses).to_have_count(2)
        self.snap("pool-address")
        addresses.first.click()
        self.assertTrue(self.p.evaluate("""()=>{
          const r=state.rows[0],url=new URL(mock.search[0]);
          return url.origin==='https://uri.amap.com' && url.pathname==='/marker' &&
            url.searchParams.get('position')===[r.lng,r.lat].join(',') &&
            [...url.searchParams.keys()].join()==='position,src,callnative';
        }"""))
        addresses.last.click()
        self.assertTrue(self.p.evaluate("""()=>{
          const url=new URL(mock.search[1]);
          return url.pathname==='/search' && url.searchParams.get('keyword')===state.rows[1].address &&
            [...url.searchParams.keys()].join()==='keyword,city,src,callnative';
        }"""))
        self.assertTrue(self.p.evaluate("""tab==='pool'&&!own().length&&!mock.opens.length&&
          !mock.calls.length&&!mock.locations.length&&!trip().pick"""))
        self.p.evaluate("state.rows[0].address='示例地址已更新'")
        addresses.first.click()
        expect(self.p.locator("#notice")).to_contain_text("清单已变化")
        self.assertEqual(self.p.evaluate("mock.search.length"), 2)
        self.p.evaluate("Driver.open=()=>false")
        addresses.first.click()
        expect(self.p.locator("#notice")).to_contain_text("无法查看地址")

    def test_address_conflict_under_filter_searches_instead_of_opening_a_wrong_pin(self):
        self.load(3, 3)
        self.p.evaluate("()=>{state.rows[1].lng=state.rows[0].lng;render()}")
        self.p.fill("#query", "T0002")
        self.tap("poolSearch")
        self.assertIn("/search?keyword=测试街道 2 号", self.p.evaluate("mock.search[0]"))
        self.p.fill("#query", "")
        self.p.locator('.pool-search[data-id="T0003"]').click()
        self.assertIn("/marker?position=", self.p.evaluate("mock.search[1]"))
        self.assertTrue(self.p.evaluate("!own().length&&!mock.opens.length"))

    def test_unresolved_and_conflicting_pins_use_search_only(self):
        self.load(6, 5)
        self.p.evaluate("""()=>{
          const [a,b,c,d,e,f]=state.rows;
          b.address=a.address;d.lng=c.lng;e.address='地址待核';f.address='';
          render();
        }""")
        expect(self.p.locator("#cards .cargo")).to_have_count(6)
        addresses = self.p.locator("#cards .pool-search")
        expect(addresses).to_have_count(4)
        for button in addresses.all():
            button.click()
        self.assertTrue(self.p.evaluate("""mock.search.length===4&&mock.search.every(url=>url.includes('/search?'))
          &&!mock.calls.length&&!mock.locations.length"""))

    def test_over_100_stops_can_be_filtered_without_losing_tickets(self):
        self.load(101, 101)
        self.p.locator("#query").fill("测试街道 101 号")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_attribute("data-id", "T0101")
        self.p.locator("#query").fill("")
        expect(self.p.locator("#cards .cargo")).to_have_count(101)
        self.assertFalse(self.p.evaluate("mock.calls.length||mock.locations.length"))

    def test_only_my_ready_deliveries_are_selectable_and_sent_to_the_planner(self):
        trips.TripTests.load(self, 11)
        self.p.evaluate("""()=>{
          const [ready1,ready2,free,other,incomplete,invalid,paused,signed,proof,retake,later]=state.rows;
          free.owner='';
          other.owner='other';
          incomplete.arrived=1;
          invalid.total=null;
          paused.issue='电话不通';
          signed.signed=true;
          proof.hasProof=true;
          retake.retakeReason='模糊';
          changeTrip({later:[routeMember(later)]});
          render();
        }""")
        expect(self.p.locator(".route-stop")).to_have_count(2)
        self.tap("chooseTrip")
        expect(self.p.locator("#pickedCount")).to_have_text("2 站 · 2 票")
        self.tap("pickTrip")
        self.tap("smart")
        expect(self.p.locator("#notice")).to_contain_text("已排好")
        self.assertTrue(self.p.evaluate("""mock.locations.length===1&&mock.calls.length===3&&
          mock.calls.every(req=>req.scope!=='pool'&&req.stops.flatMap(s=>s.orders.map(r=>r.no))
            .sort().join(',')==='T0001,T0002')"""))
