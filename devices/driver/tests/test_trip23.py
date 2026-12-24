"""Drive the source WebView through a synthetic Android bridge. No map or office traffic."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_account_route22 as account
    from . import test_driver as base
else:
    import test_account_route22 as account
    import test_driver as base


BRIDGE = """()=>{
  const mock=window.mock={calls:[],opens:[],locations:[],cancelled:[]};
  window.Driver={
    vault:(s,encrypt)=>encrypt?btoa(encodeURIComponent(s)):decodeURIComponent(atob(s)),
    hasSession:()=>true,
    locate(id){
      mock.locations.push(id);
      mock.fix=()=>onDriverLocation(id,mock.geo||{coordsys:'gps',lng:111.25,lat:27.2,ageMs:100,accuracy:5});
      if(!mock.waitFix)mock.fix();
    },
    cancelLocation(id){mock.cancelled.push(id);},
    openRoute(text){
      if(mock.failOpen)return '模拟高德未安装';
      mock.opens.push(JSON.parse(text));
      return '';
    },
    send(id,action,text){
      const body=JSON.parse(text);
      const answer=reply=>onOffice(id,JSON.stringify(reply));
      if(action==='list')return answer(state);
      if(action==='proof'&&mock.allowProof) {
        mock.proofs.push({no:body.no,source:body.source,jpeg:body.sign.startsWith('data:image/jpeg;base64,')});
        return answer({id:body.id,state:'review'});
      }
      if(action!=='route')throw Error('unexpected office action: '+action);
      mock.calls.push(body);
      const n=body.stops.length, size=n+1+Number(body.returnToStation);
      const value=(from,to,unit)=>from===to?0:(unit===1000?1000+500*Math.abs(from-to):60+60*Math.abs(from-to));
      const respond=()=>{
        if(mock.disconnect)return answer({error:'模拟网络中断'});
        if(body.step==='check')return answer({ok:true,routeSettings:mock.settings||state.routeSettings});
        if(body.step==='column'){
          const dest=body.dest;
          const values=unit=>Array.from({length:size},(_,i)=>
            ((i>n&&i!==dest)||(!i&&dest>n))?null:value(i,dest,unit));
          const durations=values(60);
          if(mock.badColumn===dest)durations[0]=null;
          return answer({dest,distances:values(1000),durations,ticket:'mock-route-ticket'});
        }
        if(body.step!=='plan')throw Error('unexpected route step');
        const order=Array.from({length:n},(_,i)=>n-i);
        const path=[0,...order];
        if(body.returnToStation)path.push(n+1);
        const total=unit=>path.slice(1).reduce((sum,j,i)=>sum+value(path[i],j,unit),0);
        if(mock.duplicate)order[0]=order[1];
        answer({order,distance:total(1000)+Number(!!mock.badTotal),duration:total(60)});
      };
      if(mock.hold===body.step){mock.reply=respond;return;}
      respond();
    }
  };
}"""


class TripTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap

    def setUp(self):
        base.DriverTests.setUp(self)
        account.AccountRouteTests.station(self)
        self.p.evaluate(BRIDGE)
        self.p.add_init_script(f"({BRIDGE})();")

    def load(self, count=3, capacity=3):
        self.p.evaluate(
            """([count,capacity])=>{
          clearRoutePlan();
          const sample=state.rows[0];
          state.routeProtocol=1;
          state.routeSettings={capacity,station:{lat:27.1,lng:111.9}};
          state.rows=Array.from({length:count},(_,i)=>({...sample,
            no:'T'+String(i+1).padStart(4,'0'),owner:'me',address:'模拟街 '+(i+1)+' 号',version:1,
            lng:111.3+(i+1)/1000,lat:27,total:2,arrived:2,problems:[],issue:'',print:'sent'}));
          persist();go('route');
        }""",
            [count, capacity],
        )
        expect(self.p.locator(".route-stop")).to_have_count(count)

    def restart(self):
        self.p.evaluate("persist()")
        self.p.reload()
        self.p.locator("nav").wait_for()
        self.tab("route")

    def order(self):
        return self.p.locator(".route-stop").evaluate_all("els=>els.map(el=>Number(el.dataset.stop.slice(1)))")

    def act(self, action, no=None):
        selector = f'[data-act="{action}"]'
        if no is not None:
            selector += f'[data-id="T{no:04}"]'
        self.p.locator(selector).first.click()

    def navigate(self):
        count = self.p.evaluate("mock.opens.length")
        self.act("navigateTrip")
        self.assertEqual(self.p.evaluate("mock.opens.length"), count + 1)
        return self.p.evaluate("mock.opens.at(-1)")

    def signed(self, count):
        self.p.evaluate(
            """count=>{
          for(const r of route().slice(0,count).flat())r.signed=true;
          render();
        }""",
            count,
        )

    def test_long_trip_plans_every_stop_then_navigates_in_order_with_return(self):
        self.load(35, 12)
        self.act("toggleBack")
        self.act("smart")
        expect(self.p.locator("#notice")).to_contain_text("已排好")
        self.assertEqual(self.order(), list(range(35, 0, -1)))
        self.assertEqual(self.p.evaluate("mock.locations.length"), 1)
        self.assertEqual(self.p.evaluate("mock.calls.map(x=>x.dest||x.step)"), [*range(1, 37), "plan"])
        self.assertTrue(
            self.p.evaluate("""mock.calls.every(c=>c.returnToStation&&c.stops.length===35&&
          c.origin.coordsys==='gps'&&c.stops.every(s=>Object.keys(s).sort().join()==='lat,lng,orders'&&
          s.orders.length===1&&s.orders[0].version===1))""")
        )
        self.assertEqual(self.p.evaluate("mock.calls.at(-1).distances[0][36]"), None)
        self.assertEqual(self.p.evaluate("mock.calls.at(-1).durations[35][36]"), 120)
        self.snap("trip-long")
        first = self.navigate()
        self.assertEqual([p["stopNumber"] for p in first], list(range(1, 13)))
        self.assertAlmostEqual(first[0]["lng"], 111.335)
        self.assertEqual(self.navigate(), first)
        self.assertEqual(len(self.order()), 35)
        self.signed(12)
        expect(self.p.locator('[data-act="navigateTrip"]')).to_contain_text("继续下一段")
        second = self.navigate()
        self.assertEqual([p["stopNumber"] for p in second], list(range(13, 25)))
        self.signed(12)
        last = self.navigate()
        self.assertEqual([p["stopNumber"] for p in last[:-1]], list(range(25, 36)))
        self.assertEqual(last[-1], {"lng": 111.9, "lat": 27.1, "depot": True})
        self.assertTrue(all(set(p) == {"lng", "lat", "stopNumber"} for p in first + second + last[:-1]))
        self.assertEqual(self.p.evaluate("mock.locations.length"), 1)

    def test_full_last_segment_retains_a_separate_depot_after_all_proofs_and_reload(self):
        self.load(3, 3)
        self.act("toggleBack")
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [1, 2, 3])
        self.signed(3)
        self.restart()
        self.assertEqual(self.order(), [])
        expect(self.p.locator('[data-act="navigateTrip"]')).to_contain_text("返回网点")
        self.assertEqual(self.navigate(), [{"lng": 111.9, "lat": 27.1, "depot": True}])
        self.assertEqual(self.p.evaluate("mock.calls.at(-1).stops"), [])

    def test_postponed_stop_clears_only_after_confirming_a_real_canvas_photo(self):
        self.load(1)
        self.p.evaluate("""()=>{
          window.currentCode='R00000006832';
          state.proofProtocol=2;mock.allowProof=true;mock.proofs=[];
          Object.assign(state.rows[0],{no:currentCode,receipt:false});
          render();
        }""")
        self.act("later")
        self.assertFalse(self.p.evaluate("own().some(delivered)"))
        self.tab("home")
        later = self.p.locator('.stats [data-id="check"] strong')
        expect(later).to_have_text("1")
        later.click()
        expect(self.p.locator(".basket-card [data-act=photo]")).to_have_text("补拍签收单")
        expect(self.p.locator(".basket-card [data-act=printOne],.basket-card [data-act=issue]")).to_have_count(0)
        self.p.locator(".basket-card [data-act=photo]").click()
        expect(self.p.locator("video")).to_have_js_property("readyState", 4)
        expect(self.p.locator("#cameraMsg")).to_contain_text("已识别")
        self.tap("shoot")
        expect(self.p.locator(".proof-summary")).to_contain_text("尾号 6832")
        self.assertTrue(self.p.evaluate("laterPhoto(own()[0])&&!mock.proofs.length"))
        self.tap("accept")
        self.p.wait_for_function("()=>!pending.length && own()[0].hasProof")
        self.assertEqual(self.p.evaluate("[tab,scope]"), ["home", "check"])
        expect(self.p.locator(".basket-card")).to_have_count(0)
        self.tab("home")
        expect(self.p.locator(".basket-card .print-state")).to_contain_text("照片")
        self.assertTrue(self.p.evaluate("!pending.length&&own()[0].hasProof"))
        self.assertEqual(self.p.evaluate("mock.proofs"), [{"no": "R00000006832", "source": "barcode", "jpeg": True}])
        self.assertFalse(self.p.evaluate("!!own()[0].signed"))
        expect(later).to_have_text("0")
        self.restart()
        self.tab("home")
        expect(later).to_have_text("0")
        self.assertEqual(self.order(), [])

    def test_manual_moves_reuse_estimate_and_restart_preserves_order(self):
        self.load()
        self.act("smart")
        expect(self.p.locator("#notice")).to_contain_text("已排好")
        self.assertEqual(self.order(), [3, 2, 1])
        self.assertEqual(self.p.evaluate("travelTotals(route(),trip().estimate)"), {"distance": 5500, "duration": 480})
        expect(self.p.locator(".trip-totals")).to_contain_text("5.5 公里")
        expect(self.p.locator(".trip-totals")).to_contain_text("约 8 分钟")
        self.act("first", 1)
        expect(self.p.locator(".trip-totals")).to_contain_text("5.0 公里")
        expect(self.p.locator(".trip-totals")).to_contain_text("约 7 分钟")
        self.assertEqual(self.order(), [1, 3, 2])
        self.assertEqual(self.p.evaluate("travelTotals(route(),trip().estimate)"), {"distance": 5000, "duration": 420})
        self.assertEqual(self.p.evaluate("mock.calls.length"), 4)
        self.assertNotIn("模拟街", self.p.evaluate("localStorage.getItem('driverTrip23')"))
        self.restart()
        self.assertEqual(self.order(), [1, 3, 2])
        self.assertEqual(self.p.evaluate("travelTotals(route(),trip().estimate)"), {"distance": 5000, "duration": 420})
        self.p.evaluate("()=>{find('T0003').lng=111.35;render()}")
        self.assertIsNone(self.p.evaluate("travelTotals(route(),trip().estimate)"))
        expect(self.p.locator(".trip-totals")).to_have_count(0)
        self.assertEqual(self.order(), [1, 3, 2])

    def test_group_selection_only_keeps_chosen_ticket_and_exact_assignment(self):
        self.load()
        self.p.evaluate("""()=>{
          state.rows.push({...find('T0001'),no:'T0004',address:'  模拟街  1 号 '});
          render();
        }""")
        self.act("chooseTrip")
        expect(self.p.locator("#pickedCount")).to_contain_text("3 站 · 4 票")
        self.p.locator("#tripAll").uncheck()
        expect(self.p.locator('[data-act="pickTrip"]')).to_be_disabled()
        self.p.locator('[data-ticket="T0004"]').check()
        self.p.locator('[data-group="1"]').check()
        expect(self.p.locator("#pickedCount")).to_contain_text("2 站 · 2 票")
        self.act("pickTrip")
        chosen = self.order()
        self.assertEqual(sorted(chosen), [2, 4])
        self.restart()
        self.assertEqual(self.order(), chosen)
        self.p.evaluate("""()=>{
          find('T0004').version++;
          state.rows.push({...find('T0003'),no:'T0005',address:'模拟新增街'});
          render();
        }""")
        self.assertEqual(self.order(), [2])
        self.navigate()
        self.assertEqual(
            self.p.evaluate("mock.calls.at(-1).stops.flatMap(s=>s.orders)"), [{"no": "T0002", "version": 1}]
        )
        self.p.evaluate("()=>{state.profile='other-test';render()}")
        self.assertIsNone(self.p.evaluate("trip().pick"))

    def test_shared_stop_postpone_one_does_not_mark_proof_or_remove_other_ticket(self):
        self.load(2)
        self.p.evaluate("()=>{state.rows.push({...find('T0001'),no:'T0003'});render()}")
        self.act("later", 1)
        self.p.locator('[data-later="T0003"]').uncheck()
        self.act("markLater")
        self.assertEqual(self.order(), [3, 2])
        self.assertEqual(self.p.evaluate("own().filter(laterPhoto).map(r=>r.no)"), ["T0001"])
        self.assertFalse(self.p.evaluate("own().some(delivered)"))
        self.assertEqual(self.p.evaluate("[mock.calls.length,pending.length]"), [0, 0])
        self.restart()
        self.assertEqual(self.order(), [3, 2])
        self.p.locator('[data-act="details"][data-id="check"]').click()
        self.act("undoLater", 1)
        self.assertEqual(self.p.evaluate("[tab,scope]"), ["home", "check"])
        self.tab("route")
        self.assertEqual(self.order(), [1, 2])
        expect(self.p.locator(".route-stop").first.locator(".delivery")).to_have_count(2)
        self.assertFalse(self.p.evaluate("own().some(laterPhoto)"))

    def test_missing_stop_requires_explicit_skip_and_remains_recoverable(self):
        self.load()
        self.p.evaluate("()=>{find('T0002').lng=find('T0002').lat=null;render()}")
        self.act("smart")
        expect(self.p.locator("#sheet")).to_contain_text("需要定位")
        self.assertEqual(self.p.evaluate("[mock.calls.length,mock.locations.length,trip().held.length]"), [0, 0, 0])
        self.tap("close")
        self.assertEqual(len(self.order()), 3)
        self.act("navigateTrip")
        self.act("skipMissing")
        self.assertEqual(self.p.evaluate("mock.opens.length"), 1)
        self.assertEqual(self.order(), [1, 3])
        expect(self.p.locator(".trip-held")).to_contain_text("模拟街 2 号")
        self.assertEqual(self.p.evaluate("mock.opens[0].length"), 2)
        self.restart()
        expect(self.p.locator(".trip-held")).to_contain_text("模拟街 2 号")
        self.p.evaluate("()=>{Object.assign(find('T0002'),{lat:27,lng:111.302});render()}")
        self.act("restoreStops")
        self.assertEqual(sorted(self.order()), [1, 2, 3])

    def test_change_during_choice_or_navigation_blocks_stale_launch(self):
        self.load()
        self.act("chooseTrip")
        self.p.evaluate("find('T0002').version++")
        self.act("pickTrip")
        expect(self.p.locator("#notice")).to_contain_text("变更")
        self.p.evaluate("mock.hold='check'")
        self.act("navigateTrip")
        self.assertTrue(self.p.evaluate("typeof mock.reply==='function'"))
        self.p.evaluate("()=>{find('T0002').owner='';mock.reply()}")
        expect(self.p.locator("#notice")).to_contain_text("更新")
        self.assertEqual(self.p.evaluate("mock.opens.length"), 0)
        self.assertIsNone(self.p.evaluate("trip().run"))
        self.assertNotIn(2, self.order())

    def test_late_location_and_changed_versions_cannot_replace_a_route(self):
        self.load()
        self.p.evaluate("mock.waitFix=true")
        self.act("smart")
        expect(self.p.locator("#tripProgress")).to_contain_text("当前位置")
        self.act("cancelPlan")
        self.p.evaluate("()=>{mock.fix();mock.waitFix=false;mock.hold='plan'}")
        self.assertTrue(self.p.evaluate("mock.cancelled[0]===mock.locations[0]&&!mock.calls.length"))
        self.act("smart")
        self.assertTrue(self.p.evaluate("typeof mock.reply==='function'"))
        self.p.evaluate("()=>{find('T0001').version++;mock.reply()}")
        expect(self.p.locator("#notice")).to_contain_text("更新")
        self.assertEqual(self.order(), [1, 2, 3])
        self.assertIsNone(self.p.evaluate("trip().estimate"))

    def test_malformed_network_results_keep_previous_order_and_offer_retry(self):
        self.load()
        self.act("first", 2)
        for flag in ("disconnect", "badColumn", "badTotal", "duplicate"):
            with self.subTest(failure=flag):
                self.p.evaluate("flag=>mock[flag]=flag==='badColumn'?2:true", flag)
                self.act("smart")
                expect(self.p.locator("#sheet")).not_to_be_visible()
                expect(self.p.locator("#notice")).to_have_class("error")
                self.assertEqual(self.order(), [2, 1, 3])
                self.assertIsNone(self.p.evaluate("trip().estimate"))
                self.p.evaluate("flag=>delete mock[flag]", flag)
        self.act("smart")
        expect(self.p.locator("#notice")).to_contain_text("已排好")
        self.assertEqual(self.order(), [3, 1, 2])

    def test_failed_open_and_changed_capacity_never_advance_and_can_reduce_segment(self):
        self.load(5, 4)
        self.p.evaluate("mock.settings={capacity:2}")
        self.act("navigateTrip")
        expect(self.p.locator("#notice")).to_contain_text("已变化")
        self.p.evaluate("()=>{mock.settings=null;mock.failOpen=true}")
        self.act("navigateTrip")
        expect(self.p.locator("#notice")).to_contain_text("模拟高德未安装")
        self.assertEqual(self.p.evaluate("mock.opens.length"), 0)
        self.assertIsNone(self.p.evaluate("trip().run"))
        self.p.evaluate("mock.failOpen=false")
        self.act("reduceTrip")
        self.p.locator('[data-act="setLimit"][data-id="2"]').click()
        segment = self.navigate()
        self.assertEqual(len(segment), 2)
        self.assertEqual(segment[0]["stopNumber"], 1)
        self.assertEqual(self.order(), [1, 2, 3, 4, 5])
        self.signed(2)
        expect(self.p.locator(".route-stop h2").first).to_contain_text("第 3 站")
        expect(self.p.locator(".trip-part")).to_contain_text("第 3–4 站")
        expect(self.p.locator(".route-stop h2").last).to_contain_text("第 5 站")
        expect(self.p.locator('[data-act="map"], [data-act="points"]')).to_have_count(0)
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [3, 4])

    def test_no_gps_can_use_manual_order_without_an_estimate_or_another_fix(self):
        self.load(2)
        self.act("first", 2)
        self.p.evaluate("mock.geo={error:'未开启位置权限'}")
        self.act("smart")
        expect(self.p.locator("#notice")).to_contain_text("未开启位置权限")
        expect(self.p.locator(".trip-totals")).to_have_count(0)
        expect(self.p.locator(".trip-box")).to_contain_text("待计算")
        self.assertEqual(self.order(), [2, 1])
        actual = self.navigate()
        self.assertAlmostEqual(actual[0]["lng"], 111.302)
        self.assertEqual(self.p.evaluate("mock.locations.length"), 1)
        self.assertEqual(self.p.evaluate("mock.calls.map(r=>r.step)"), ["check"])

    def test_missing_depot_or_changed_entrance_blocks_return_before_map_launch(self):
        self.load(1)
        self.p.evaluate("()=>{state.routeSettings.station=null;render()}")
        self.act("toggleBack")
        expect(self.p.locator("#notice")).to_contain_text("标定回站入口")
        self.assertFalse(self.p.evaluate("trip().back"))
        self.p.evaluate("()=>{state.routeSettings.station={lng:111.9,lat:27.1};render()}")
        self.act("toggleBack")
        self.p.evaluate("mock.settings={capacity:3,station:{lng:111.91,lat:27.1}}")
        self.act("navigateTrip")
        expect(self.p.locator("#notice")).to_contain_text("已变化")
        self.assertEqual(self.p.evaluate("mock.opens.length"), 0)
        self.assertIsNone(self.p.evaluate("trip().run"))

    def test_mid_segment_reload_keeps_numbers_and_excludes_signed_issue_and_retake(self):
        self.load(6, 3)
        self.navigate()
        self.p.evaluate("""()=>{
          find('T0001').signed=true;
          find('T0003').issue='电话不通';
          find('T0005').proofState='retake';
          find('T0006').owner='';
          render();
        }""")
        self.restart()
        self.assertEqual(self.order(), [2, 4])
        expect(self.p.locator('[data-act="navigateTrip"]')).to_contain_text("继续本段")
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [2])
        self.act("later", 2)
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [4])
        self.assertFalse(self.p.evaluate("delivered(find('T0002'))"))
        self.assertEqual(self.p.evaluate("mock.calls.at(-1).stops.flatMap(s=>s.orders.map(r=>r.no))"), ["T0004"])

    def test_cancel_during_road_lookup_drops_late_column_without_populating_estimate(self):
        self.load(4)
        self.p.evaluate("mock.hold='column'")
        self.act("smart")
        expect(self.p.locator("#tripProgress")).to_contain_text("1 / 4")
        self.act("cancelPlan")
        self.p.evaluate("()=>{mock.hold='';mock.reply()}")
        self.assertEqual(self.p.evaluate("mock.calls.length"), 1)
        self.assertIsNone(self.p.evaluate("trip().estimate"))
        self.assertEqual(self.order(), [1, 2, 3, 4])

    def test_conflicting_address_stays_unlocated_when_only_one_ticket_selected(self):
        self.load(2)
        self.p.evaluate("()=>{state.rows.push({...find('T0001'),no:'T0003',lng:111.71});render()}")
        self.act("chooseTrip")
        self.p.locator('[data-ticket="T0003"]').uncheck()
        self.act("pickTrip")
        self.act("navigateTrip")
        expect(self.p.locator("#sheet")).to_contain_text("需要定位")
        self.assertEqual(self.p.evaluate("mock.calls.length"), 0)
        self.act("skipMissing")
        expect(self.p.locator(".trip-held")).to_contain_text("模拟街 1 号")
        self.assertEqual(self.p.evaluate("mock.opens[0].length"), 1)
        self.assertEqual(self.order(), [2])

    def test_previous_console_refreshes_entire_list_before_manual_navigation(self):
        self.load(3)
        self.p.evaluate("""()=>{
          delete state.routeProtocol; delete state.routeSettings;
          Driver.send=(id,action)=>{
            if(action!=='list')throw Error(action);
            mock.calls.push(action);
            const rows=state.rows.map(x=>mock.remove&&x.no==='T0003'?{...x,owner:''}:x);
            onOffice(id,JSON.stringify({...state,rows}));
          };
          render();
        }""")
        expect(self.p.locator("[data-act=smart]")).to_have_count(0)
        expect(self.p.locator(".trip-box")).to_contain_text("需升级后台")
        self.act("first", 2)
        self.assertEqual([round(p["lng"], 4) for p in self.navigate()], [111.302, 111.301, 111.303])
        self.p.evaluate("mock.remove=true")
        self.act("navigateTrip")
        expect(self.p.locator("#notice")).to_contain_text("已更新")
        self.assertEqual(self.p.evaluate("[mock.calls,mock.opens.length]"), [["list", "list"], 1])

    def test_separate_buildings_at_same_gate_hold_back_return_until_resolved(self):
        self.load(4, 6)
        self.act("toggleBack")
        self.p.evaluate("()=>{find('T0003').lng=find('T0001').lng;render()}")
        self.act("smart")
        expect(self.p.locator("#sheet")).to_contain_text("不同地址定位重合")
        self.act("skipMissing")
        expect(self.p.locator(".trip-held")).to_contain_text("2 票")
        self.assertTrue(self.p.evaluate("mock.calls.every(body=>!body.returnToStation)"))
        self.assertEqual(len(self.navigate()), 2)
        self.signed(2)
        expect(self.p.locator("[data-act=navigateTrip]")).to_have_count(0)
        self.p.evaluate("()=>{find('T0003').lng=111.311;render()}")
        self.act("restoreStops")
        actual = self.navigate()
        self.assertEqual(len(actual), 3)
        self.assertTrue(actual[-1]["depot"])

    def test_capacity_change_preserves_numbers_and_remaining_tickets(self):
        self.load(8, 3)
        self.navigate()
        self.signed(3)
        self.p.evaluate("()=>{state.routeSettings.capacity=2;render()}")
        expect(self.p.locator(".route-stop h2").first).to_contain_text("第 4 站")
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [4, 5])
        self.signed(2)
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [6, 7])
        self.assertEqual(self.order(), [6, 7, 8])

    def test_temporary_route_failure_retries_only_one_column_once(self):
        self.load(4)
        self.p.evaluate("""()=>{
          const send=Driver.send;
          Driver.send=(id,action,text)=>{
            const body=JSON.parse(text);
            if(body.dest===3&&!mock.interrupted){
              mock.interrupted=true;
              mock.calls.push(body);
              return onOffice(id,JSON.stringify({error:'暂时断网',code:'ROUTE_TRANSIENT'}));
            }
            send(id,action,text);
          };
        }""")
        self.act("smart")
        expect(self.p.locator("#tripProgress")).to_contain_text("重试第 3 个点")
        expect(self.p.locator(".trip-totals")).to_be_visible()
        self.assertEqual(self.p.evaluate("mock.calls.map(x=>x.dest||x.step)"), [1, 2, 3, 3, 4, "plan"])
        self.assertEqual(self.p.evaluate("mock.locations.length"), 1)

    def test_confirm_same_selection_keeps_progress_and_original_order(self):
        self.load(6, 3)
        self.act("smart")
        expect(self.p.locator(".trip-totals")).to_be_visible()
        self.navigate()
        self.act("chooseTrip")
        self.act("pickTrip")
        expect(self.p.locator(".trip-totals")).to_be_visible()
        self.signed(2)
        self.act("chooseTrip")
        self.act("pickTrip")
        self.assertEqual([p["stopNumber"] for p in self.navigate()], [3])
        self.assertEqual(self.order(), [4, 3, 2, 1])
