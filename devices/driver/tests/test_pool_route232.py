"""Exercise public road ordering using a synthetic Android bridge, GPS and office."""
import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_trip23 as trips
else:
    import test_trip23 as trips


class PoolRouteTests(unittest.TestCase):
    setUpClass = classmethod(trips.TripTests.setUpClass.__func__)
    tearDownClass = classmethod(trips.TripTests.tearDownClass.__func__)
    setUp = trips.TripTests.setUp
    tearDown = trips.TripTests.tearDown
    tap = trips.TripTests.tap
    tab = trips.TripTests.tab
    snap = trips.TripTests.snap

    def load(self, count=4, located=2, recover=1):
        trips.TripTests.load(self, count)
        self.p.evaluate("""([located,recover])=>{
          state.poolRouteProtocol=state.poolDialProtocol=1;
          for (const [i,r] of state.rows.entries()){
            r.owner=''; r.print='';r.phone=''; r.phoneHint='尾号 '+r.no.slice(1);
            r.address='测试街道 '+(i+1)+' 号'; r.recipient='示例收货人'; r.goods='配件';
            if(i>=located)r.lat=r.lng=null;
          }
          state.rows[0].arrived=1;
          mock.lookups=[];mock.search=[];mock.remaining=recover; mock.locationsByNo={};
          Driver.open=url=>{mock.search.push(decodeURIComponent(url));return true};
          const send=Driver.send;
          Driver.send=(id,action,text)=>{
            const data=JSON.parse(text);
            const answer=reply=>onOffice(id,JSON.stringify(reply));
            if(action==='list')return answer({...state,rows:state.rows
              .filter(r=>r.no!==mock.removed).map(r=>({...r,...mock.locationsByNo[r.no]}))});
            if(action==='route'&&data.step==='locate'){
              mock.lookups.push(data);
              const done=()=>{
                const n=mock.badCount?data.orders.length+1:Math.min(data.orders.length,mock.remaining);
                if(mock.badCount)return answer({located:n,unresolved:0,failed:0});
                mock.remaining-=n;
                for(const {no} of data.orders.slice(0,n)){
                  mock.locationsByNo[no]={lng:111.45+(+no.slice(1))/1000,lat:27.22};
                }
                const failed=mock.failed?1:0;
                answer({located:n,failed,unresolved:data.orders.length-n-failed});
              };
              if(mock.stall){mock.resume=done;return;}
              done();return;
            }
            if(action==='route'&&data.step==='plan'&&mock.stale) {
              mock.removed='T0001';
              return answer({error:'另一位司机已接单',code:'ROUTE_CHANGED'});
            }
            send(id,action,text);
          };
          go('pool');
        }""", [located, recover])

    def planned(self, count):
        expect(self.p.locator(".pool-overview strong")).to_contain_text(f"驾车推荐 · {count} 站")
        expect(self.p.locator("#sheet")).not_to_be_visible()

    def test_due_order_and_return_from_route_preserve_the_pool(self):
        self.load(8, 8)
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2026-12-31T15:59:30Z');
          const times=['2027-01-01 16:00','2026-12-31 23:59','2026-12-30 18:00','2026-12-29 18:00',
                       '2026-12-31 12:00','2027-01-02 10:00','2027-01-01 08:00',''];
          state.rows.forEach((r,i)=>Object.assign(r,{r13:i!==3,due:times[i]}));
          render();
        }""")
        cards = self.p.locator("#cards [data-act=claim]")
        labels = self.p.locator(".pool-day")
        expected = ["T0003", "T0005", "T0002", "T0007", "T0001", "T0006", "T0008", "T0004"]
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected)
        expect(labels).to_have_text(["往日未签 · 1 票", "今日应签 · 2 票", "明日应签 · 2 票",
                                     "后续应签 · 1 票", "应签时间待核 · 1 票", "未列入本次应签 · 1 票"])
        self.snap("pool-by-due")
        self.p.set_viewport_size({"width": 320, "height": 660})
        self.snap("pool-by-due-narrow")
        filters = self.p.locator("[data-act=filter]")
        expect(filters).to_have_text(["全部 8", "今日应签 2", "往日未签 1"])
        self.tap("filter", 1)
        expect(labels).to_have_count(0)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected[1:3])
        self.tap("filter", 2)
        expect(labels).to_have_count(0)
        expect(cards).to_have_attribute("data-id", "T0003")
        self.tap("filter", 0)
        self.tap("sortPool")
        self.planned(8)
        self.assertEqual(cards.first.get_attribute("data-id"), "T0008")
        expect(self.p.locator(".pool-tools [data-act=sortDue]")).to_be_visible()
        expect(self.p.locator("[data-act=sortPool]")).to_have_count(0)
        self.snap("pool-road-back")
        self.tap("filter", 1)
        self.planned(2)
        expect(labels).to_have_count(0)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), ["T0005", "T0002"])
        self.tap("filter", 2)
        self.planned(1)
        expect(cards).to_have_attribute("data-id", "T0003")
        self.tap("filter", 0)
        self.planned(8)
        self.tap("sortDue")
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected)
        self.assertTrue(self.p.evaluate("!state.poolOrder&&!own().length&&!trip().pick"))
        self.tap("sortPool")
        self.planned(8)
        self.tap("filter", 2)
        self.p.locator("#query").fill("测试街道")
        self.p.evaluate("""async()=>{
          Date.now=()=>Date.parse('2026-12-31T16:00:00Z');
          await sync();
        }""")
        expect(self.p.locator("[data-act=sortDue]")).to_have_count(0)
        expect(filters).to_have_text(["全部 8", "今日应签 2", "往日未签 3"])
        expect(self.p.locator(".filters .active")).to_have_attribute("data-id", "late")
        expect(self.p.locator("#query")).to_be_focused()
        expect(labels).to_have_count(0)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected[:3])
        self.tap("filter", 1)
        expect(labels).to_have_count(0)
        self.assertEqual(cards.evaluate_all("els=>els.map(e=>e.dataset.id)"), expected[3:5])
        self.tab("home")
        expect(self.p.locator(".pool-summary button")).to_have_text(["全部 8", "今日应签 2", "往日未签 3"])

    def test_yesterday_delay_problem_only_in_late_and_all_with_route_and_search(self):
        self.load(7, 7)
        self.p.evaluate("""()=>{
          Date.now=()=>Date.parse('2027-01-01T00:15:00+08:00');
          const [delayed,claimed,missing,invalid,removed,future,signed]=state.rows;
          for(const r of state.rows)Object.assign(r,{r13:true,due:'2026-12-31 23:59'});
          delayed.problems=[{type:'客户要求延迟派送',registered:'2026-12-31 16:20',
            reason:'收货人约定次日上午配送',reply:'请送到东门'}];
          claimed.owner='me';
          signed.signed=true;
          missing.due='';
          invalid.due='2026-02-30 23:59';
          removed.r13=false;
          future.due='2027-01-02 18:00';
          go('home');
        }""")
        expect(self.p.locator(".pool-summary button")).to_have_text(["全部 5", "今日应签 0", "往日未签 1"])
        self.tap("openPool", 2)
        expect(self.p.locator(".filters .active")).to_have_attribute("data-id", "late")
        expect(self.p.locator(".pool-day")).to_have_count(0)
        claim = self.p.locator("#cards [data-act=claim]")
        expect(claim).to_have_attribute("data-id", "T0001")
        self.p.locator("#query").fill("T0006")
        expect(claim).to_have_count(0)
        self.p.locator("#query").fill("T0001")
        self.tap("sortPool")
        self.planned(1)
        self.assertEqual(self.p.evaluate("mock.calls.at(-1).stops[0].orders.map(r=>r.no)"), ["T0001"])
        self.tap("sortDue")
        expect(self.p.locator("#query")).to_have_value("T0001")
        expect(self.p.locator(".filters .active")).to_have_attribute("data-id", "late")
        expect(self.p.locator(".pool-day")).to_have_count(0)
        expect(claim).to_have_attribute("data-id", "T0001")
        self.p.locator("#query").fill("")
        problem = self.p.locator('#cards details.problems[data-bill="T0001"]')
        problem.locator("summary").click()
        expect(problem.locator("article")).to_be_visible()
        expect(problem).to_contain_text("客户要求延迟派送")
        expect(problem).to_contain_text("收货人约定次日上午配送")
        expect(problem).to_contain_text("请送到东门")
        self.snap("pool-yesterday-delay")
        self.tap("filter", 1)
        expect(claim).to_have_count(0)
        expect(self.p.locator("#cards .empty")).to_be_visible()
        self.tap("filter", 0)
        expect(self.p.locator(".pool-day").first).to_have_text("往日未签 · 1 票")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(5)

    def test_46_stops_supplement_and_sort_without_assignment(self):
        self.load(46, 12, 28)
        expect(self.p.locator('[data-act="map"],[data-act="poolmap"],.route-overview')).to_have_count(0)
        self.tap("sortPool")
        self.planned(40)
        expect(self.p.locator(".pool-stop")).to_have_count(46)
        expect(self.p.locator(".pool-unlocated")).to_have_count(6)
        expect(self.p.locator("#cards .cargo")).to_have_count(46)
        self.assertEqual(self.p.evaluate("mock.lookups.map(c=>c.orders.length)"), [8, 8, 8, 8, 2])
        self.assertTrue(self.p.evaluate("""mock.lookups.every(c=>c.scope==='pool'&&c.orders.every(
          item=>Object.keys(item).sort().join()==='no,version'))"""))
        self.assertTrue(self.p.evaluate("""mock.calls.length===41&&mock.calls.every(c=>
          c.scope==='pool'&&!c.returnToStation&&!c.station&&c.stops.length===40&&
          c.stops.every(s=>s.address&&s.orders.length===1)&&c.origin.coordsys==='gps')"""))
        self.assertTrue(self.p.evaluate("mock.locations.length===1&&!mock.opens.length&&!own().length&&!trip().pick"))
        self.assertEqual(self.p.locator("#cards bdi").first.inner_text(), "T0040")
        expect(self.p.locator("#cards [data-act=claim]")).to_have_count(46)
        expect(self.p.locator("#cards button", has_text="打印")).to_have_count(0)
        expect(self.p.locator("#cards button", has_text="补打")).to_have_count(0)
        self.assertEqual(self.p.locator('[data-act=poolCall]').count(), 46)
        self.snap("pool-46")
        self.tap("poolMissing")
        expect(self.p.locator("#poolMissing")).to_be_focused()
        self.assertGreaterEqual(self.p.locator("#poolMissing").bounding_box()["y"], 59)
        self.snap("pool-unlocated")
        self.p.locator(".pool-unlocated [data-act=poolSearch]").first.click()
        self.assertIn("/search?keyword=测试街道 41 号", self.p.evaluate("mock.search[0]"))
        self.p.evaluate("find('T0041').owner='me'")
        self.p.locator(".pool-unlocated [data-act=poolSearch]").first.click()
        self.assertEqual(self.p.evaluate("mock.search.length"), 1)
        self.assertNotIn("测试街道", self.p.evaluate("localStorage.getItem('runV2')"))

    def test_same_address_stays_together_and_filtered_partial_is_not_omitted(self):
        self.load(3, 3)
        self.p.evaluate("""()=>{
          const [a,b,c]=state.rows;
          Object.assign(a,{r13:true,due:stationDay()+' 23:59'});
          for(const r of [b,c])Object.assign(r,{r13:true,due:stationDay(1)+' 23:59'});
          Object.assign(b,{address:a.address,lng:a.lng,lat:a.lat});
          state.rows.push({...a,no:'OWN01',owner:'me',arrived:2,address:'已接单地址'});
          changeTrip({back:true,limit:2,pick:[routeMember(find('OWN01'))]});
          go('pool');
        }""")
        self.tap("filter", 1)
        expect(self.p.locator("#cards")).to_contain_text("未到齐")
        expect(self.p.locator("#cards")).to_contain_text("共 2 件 · 已到 1 件")
        self.tap("sortPool")
        self.planned(1)
        self.assertEqual(self.p.evaluate("mock.calls.at(-1).stops[0].orders.length"), 2)
        expect(self.p.locator("#cards .cargo")).to_have_count(1)
        expect(self.p.locator("#cards [data-act=claim]")).to_have_attribute("data-id", "T0001")
        self.tap("filter", 0)
        expect(self.p.locator(".pool-stop").first.locator(".cargo")).to_have_count(2)
        expect(self.p.locator(".pool-stop").first.locator("h3")).to_have_count(1)
        expect(self.p.locator("#cards .cargo")).to_have_count(3)
        self.p.evaluate("()=>{find('T0001').owner='me';render()}")
        self.planned(1)
        self.p.locator("#query").fill("0002")
        expect(self.p.locator("#cards .cargo")).to_have_count(1)
        self.p.locator("#query").fill("")
        self.assertTrue(self.p.evaluate("trip().back&&trip().limit===2&&route()[0][0].no==='OWN01'"))
        self.tab("route")
        expect(self.p.locator(".route-stop")).to_have_count(1)
        expect(self.p.locator('[data-act="map"]')).to_have_count(0)
        self.tab("pool")
        self.planned(1)

    def test_pool_address_opens_marker_or_search_without_claim_or_navigation(self):
        self.load(3, 1, 0)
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
          !mock.calls.length&&!mock.locations.length&&!mock.lookups.length&&!trip().pick"""))
        self.p.evaluate("state.rows[0].address='示例地址已更新'")
        addresses.first.click()
        expect(self.p.locator("#notice")).to_contain_text("待派清单已变化")
        self.assertEqual(self.p.evaluate("mock.search.length"), 2)
        self.p.evaluate("Driver.open=()=>false")
        addresses.first.click()
        expect(self.p.locator("#notice")).to_contain_text("无法查看地址")

    def test_address_conflict_under_filter_searches_instead_of_opening_a_wrong_pin(self):
        self.load(3, 3, 0)
        self.p.evaluate("()=>{state.rows[1].lng=state.rows[0].lng;render()}")
        self.p.fill("#query", "T0002")
        self.tap("poolSearch")
        self.assertIn("/search?keyword=测试街道 2 号", self.p.evaluate("mock.search[0]"))
        self.p.fill("#query", "")
        self.tap("sortPool")
        self.planned(1)
        self.p.locator(".pool-stop:not(.pool-unlocated) .pool-search").click()
        self.assertIn("/marker?position=", self.p.evaluate("mock.search[1]"))
        self.assertTrue(self.p.evaluate("!own().length&&!mock.opens.length"))

    def test_unresolved_and_conflicting_pins_never_enter_the_matrix(self):
        self.load(6, 5, 0)
        self.p.evaluate("""()=>{
          const [a,b,c,d,e,f]=state.rows;
          b.address=a.address;d.lng=c.lng;e.address='地址待核';f.address='';
          render();
        }""")
        self.tap("sortPool")
        expect(self.p.locator(".pool-unlocated")).to_have_count(5)
        expect(self.p.locator("#cards .cargo")).to_have_count(6)
        expect(self.p.locator('[data-act="poolSearch"]')).to_have_count(3)
        expect(self.p.locator("#cards")).to_contain_text("同址坐标不一致")
        expect(self.p.locator("#cards")).to_contain_text("不同地址定位重合")
        self.assertFalse(self.p.evaluate("mock.calls.length||mock.lookups.length"))
        self.tap("poolSearch")
        self.assertIn("/search?", self.p.evaluate("mock.search[0]"))

    def test_cancel_ignores_late_fix_and_late_location_batch(self):
        self.load()
        self.p.evaluate("mock.waitFix=true")
        self.tap("sortPool")
        self.tap("cancelPlan")
        self.p.evaluate("()=>{mock.fix(); mock.waitFix=false; mock.stall=true}")
        self.tap("sortPool")
        expect(self.p.locator("#tripProgress")).to_contain_text("正在定位")
        self.snap("pool-progress")
        self.tap("cancelPlan")
        self.p.evaluate("mock.resume()")
        self.assertTrue(self.p.evaluate("!state.poolOrder&&!mock.calls.length&&mock.cancelled.length===1&&!tripJob"))

    def test_plan_rejects_bad_totals_stale_ownership_and_failed_lookup(self):
        self.load()
        self.p.evaluate("mock.badCount=true")
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("定位结果不完整")
        self.p.evaluate("mock.badCount=false;mock.badTotal=true")
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("核对失败")
        self.p.evaluate("mock.badTotal=false;mock.stale=true")
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("另一位司机")
        expect(self.p.locator('#cards [data-id="T0001"]')).to_have_count(0)
        self.assertFalse(self.p.evaluate("!!state.poolOrder"))

    def test_latest_location_or_version_wins_over_delayed_plan(self):
        self.load(3, 3)
        for change in ("find('T0002').version++", "find('T0002').lng+=.01", "find('T0002').owner='me'"):
            self.p.evaluate("mock.hold='plan';delete mock.reply")
            self.tap("sortPool")
            self.p.wait_for_function("typeof mock.reply==='function'")
            self.p.evaluate(f"()=>{{{change};mock.reply()}}")
            expect(self.p.locator("#notice")).to_contain_text("已变化")
            self.assertFalse(self.p.evaluate("!!state.poolOrder"))

    def test_failed_lookup_and_narrow_layout(self):
        self.load(4, 2, 1)
        self.p.evaluate("mock.failed=true")
        self.tap("sortPool")
        self.planned(3)
        expect(self.p.locator("#notice")).to_contain_text("1 票定位查询失败")
        self.p.evaluate("document.getElementById('notice').hidden=true")
        for width, height in [(320, 680), (390, 844), (667, 375), (1440, 900)]:
            self.p.set_viewport_size(dict(width=width, height=height))
            self.snap(f"pool-{width}")
            self.assertTrue(self.p.evaluate("""[...document.querySelectorAll('.pool-tools button,.pool-search')]
              .every(el=>el.offsetHeight>=44&&el.offsetWidth>=44)"""))
        self.p.evaluate("()=>{find('T0003').version++;render()}")
        self.planned(2)
        self.assertEqual(self.p.locator("#cards .cargo").count(), 4)

    def test_last_refresh_drops_the_claimed_unlocated_ticket_and_keeps_all_others(self):
        self.load(4, 2, 0)
        self.p.evaluate("mock.hold='plan'")
        self.tap("sortPool")
        self.p.wait_for_function("typeof mock.reply==='function'")
        self.p.evaluate("()=>{mock.removed='T0004'; mock.reply()}")
        self.planned(2)
        expect(self.p.locator("#cards .cargo")).to_have_count(3)
        expect(self.p.locator(".pool-unlocated")).to_have_count(1)
        expect(self.p.locator("#cards")).not_to_contain_text("T0004")
        self.p.evaluate("()=>{mock.hold=null;mock.disconnect=true}")
        before = self.p.locator("#cards bdi").all_text_contents()
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("网络中断")
        self.assertEqual(self.p.locator("#cards bdi").all_text_contents(), before)

    def test_over_100_stops_can_be_filtered_without_dropping_the_rest(self):
        self.load(101, 101)
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("100 个地址")
        self.assertFalse(self.p.evaluate("mock.calls.length||mock.lookups.length"))
        self.p.locator("#query").fill("测试街道 101 号")
        self.tap("sortPool")
        self.planned(1)
        self.p.locator("#query").fill("")
        expect(self.p.locator("#cards .cargo")).to_have_count(101)
        expect(self.p.locator(".pool-overview")).to_contain_text("未排序 100 站")

    def test_old_server_and_denied_gps_do_not_sort_or_navigate(self):
        self.load(2, 2)
        self.p.evaluate("delete state.poolRouteProtocol")
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("更新后台")
        self.assertFalse(self.p.evaluate("mock.locations.length"))
        self.p.evaluate("state.poolRouteProtocol=1; mock.geo={error:'未获定位权限'}")
        self.tap("sortPool")
        expect(self.p.locator("#notice")).to_contain_text("定位权限")
        self.assertTrue(self.p.evaluate("!state.poolOrder&&!mock.opens.length&&!mock.calls.length"))
