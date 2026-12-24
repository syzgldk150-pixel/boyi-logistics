"""Synthetic trips only. The fake Android bridge captures map URLs without opening them."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_account_route22 as account
    from . import test_driver as base
else:
    import test_account_route22 as account
    import test_driver as base


class RouteStabilityTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap

    def setUp(self):
        base.DriverTests.setUp(self)
        account.AccountRouteTests.station(self)
        self.p.evaluate("""()=>{
          clearRoutePlan();
          const sample=state.rows[0];
          state.rows=[111.4,111.5,111.41,111.6].map((lng,i)=>{
            const no='ABCD'[i];
            return {...sample,no,owner:'me',address:'示例路 '+no,lng,lat:27,problems:[]};
          });
          window.opened='';
          go('route');
        }""")

    def order(self):
        return self.p.locator('.route-stop').evaluate_all("els=>els.map(el=>el.dataset.stop).join('')")

    def assert_stale(self):
        expect(self.p.locator("#notice")).to_contain_text("站点已更新")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.assertEqual(self.p.evaluate("opened"), "")

    def test_add_while_loading_then_preserve_the_next_stop_after_offline_photo(self):
        self.p.evaluate("""()=>{
          clearRoutePlan();
          window.parcels=state.rows;
          state.rows=parcels.slice(0,1);render();
          state.rows=parcels.slice(0,2);render();
          state.rows=parcels;render();
        }""")
        self.assertEqual(self.order(), "ACBD")
        self.p.evaluate("""()=>{
          pending=[{id:'local',no:'A',version:find('A').version}];
          road=null;render();
        }""")
        self.assertEqual(self.order(), "CBD")
        self.tab("home")
        expect(self.p.locator(".basket-card h3").first).to_have_text("示例路 C")
        self.p.evaluate("""()=>{
          pending=[];find('A').signed=true;find('C').lng=111.7;road=null;render();
        }""")
        self.tap("nav")
        self.assertIn("to=111.7,27,", self.p.evaluate("opened"))

    def test_default_trip_survives_a_removed_first_stop_and_a_partial_shared_stop(self):
        self.p.evaluate("""()=>{
          state.rows.push({...find('A'),no:'E',address:'  示例路   A ',lng:null,lat:null});
          render();
        }""")
        self.assertEqual(self.order(), "ACBD")
        expect(self.p.locator(".route-stop").first.locator(".delivery")).to_have_count(2)
        self.p.evaluate("()=>{state.rows.shift();road=null;render()}")
        self.assertEqual(self.order(), "ECBD")
        self.p.evaluate("()=>{find('E').proof=true;render()}")
        self.assertEqual(self.order(), "CBD")

    def test_manual_order_matches_the_assignment_and_address_not_the_point(self):
        self.p.evaluate("()=>{Object.assign(find('B'),{lng:null,lat:null});render()}")
        self.p.locator('[data-act=first][data-id=B]').click()
        self.assertEqual(self.order(), "BACD")
        self.p.evaluate("""()=>{
          Object.assign(find('B'),{lng:111.55,lat:27,address:' 示例路   B '});
          road=null; render();
        }""")
        self.assertEqual(self.order(), "BACD")
        self.tap("nav")
        self.assertIn("to=111.55,27,", self.p.evaluate("opened"))
        self.p.evaluate("()=>{find('B').version++;render()}")
        self.assertEqual(self.order(), "ACDB")
        self.p.locator('[data-act=first][data-id=B]').click()
        self.p.evaluate("()=>{find('B').address='另一条示例路';render()}")
        self.assertEqual(self.order(), "ACDB")

    def test_road_order_and_shared_stop_survive_corrections_and_signing(self):
        self.tap("road")
        self.assertEqual(self.order(), "ADBC")
        self.p.evaluate("""()=>{
          state.rows.push({...find('D'),no:'E',lng:null,lat:null});
          find('A').proof=true;find('D').lng=111.43;road=null;render();
        }""")
        self.assertEqual(self.order(), "DBC")
        self.p.evaluate("()=>{find('D').proof=true;road=null;render()}")
        self.assertEqual(self.order(), "EBC")
        self.p.evaluate("()=>{Object.assign(find('E'),{lng:111.42,lat:27});render()}")
        self.assertEqual(self.order(), "EBC")
        self.tap("nav")
        self.assertIn("to=111.42,27,", self.p.evaluate("opened"))

    def test_previous_encrypted_format_and_different_driver(self):
        self.p.evaluate("""()=>{
          const keys=[...'BDAC'].map(no=>JSON.stringify([no,1,find(no).address,110,28]));
          const old={profile:state.profile,kind:'manual',keys};
          localStorage.setItem('driverRoute22',Driver.vault(JSON.stringify(old),true));
          road=null;render();
        }""")
        self.assertEqual(self.order(), "BDAC")
        self.p.evaluate("state.profile='different-driver'")
        self.tap("nav")
        self.assert_stale()
        self.assertEqual(self.order(), "ACBD")
        self.assertNotIn("示例路", self.p.evaluate("localStorage.getItem('driverRoute22')"))

    def test_inflight_sync_removes_stop_before_opening_navigation(self):
        self.p.evaluate("""()=>{
          Driver.send=id=>{window.answerList=()=>onOffice(id,JSON.stringify({...state,rows:
            state.rows.map(r=>r.no==='C'?{...r,signed:true}:r)}))};
          window.inflight=sync();
        }""")
        self.p.wait_for_function("typeof answerList==='function'")
        # A busy screen suppresses sync's render, so C is still visible even after the reply.
        self.p.evaluate("async()=>{busy=true;try{answerList();await inflight}finally{busy=false}}")
        self.p.locator('.route-stop [data-act=nav][data-id=C]').click()
        self.assert_stale()
        self.assertNotIn("C", self.order())
        self.snap("route-stale")

    def test_current_trip_rechecks_issue_ownership_and_version_before_navigation(self):
        self.p.evaluate("find('B').issue='电话不通'")
        self.p.locator('[data-act=nav][data-id=B]').click()
        self.assert_stale()
        self.assertEqual(self.order(), "ACD")
        self.p.evaluate("find('A').owner=''")
        self.tap("nav")
        self.assert_stale()
        self.assertEqual(self.order(), "CD")
        self.p.evaluate("find('C').version++")
        self.tap("nav")
        self.assert_stale()
        self.tap("nav")
        self.assertIn("to=111.41,27,", self.p.evaluate("opened"))

    def test_delivery_list_keeps_unselected_stops_and_handles_conflicting_tickets(self):
        self.p.evaluate("""()=>{
          state.rows.push({...find('B'),no:'E',lat:27.9});
          changeTrip({pick:[routeMember(find('A'))]});go('home');
        }""")
        expect(self.p.locator(".basket-card")).to_have_count(5)
        expect(self.p.locator("input[data-pick]")).to_have_count(5)
        expect(self.p.locator('[data-act=nav][data-id=B]')).to_have_text("查地址")
        self.p.locator('[data-act=nav][data-id=E]').click()
        self.assertIn("search?keyword=示例路 B",self.p.evaluate("decodeURIComponent(opened)"))
        self.assertEqual(self.p.evaluate("selectedTickets().map(r=>r.no)"), ["A"])
        self.p.evaluate("()=>{window.opened='';find('B').address='示例路 B 新址'}")
        self.p.locator('[data-act=nav][data-id=B]').click()
        self.assert_stale()
        self.p.locator('[data-act=nav][data-id=B]').click()
        self.assertIn("navigation?to=",self.p.evaluate("decodeURIComponent(opened)"))

    def test_stale_home_and_list_require_review_and_do_not_export_old_coordinates(self):
        self.tab("home")
        self.p.evaluate("find('A').lng=111.405")
        self.tap("nav")
        self.assert_stale()
        self.tap("nav")
        self.assertIn("to=111.405,27,", self.p.evaluate("opened"))
        self.tab("route")
        self.p.evaluate("()=>{window.opened='';find('A').owner=''}")
        self.tap("nav")
        self.assert_stale()
        self.p.evaluate("find('C').lng=111.49")
        self.p.locator('[data-act=nav][data-id=C]').click()
        self.assert_stale()
        self.p.locator('[data-act=nav][data-id=C]').click()
        self.assertIn("to=111.49,27,", self.p.evaluate("opened"))

    def test_missing_points_and_unsuccessful_map_launch_do_not_lock_the_preview(self):
        self.p.evaluate("""()=>{
          for(const r of state.rows)r.lng=r.lat=null;
          render();
        }""")
        expect(self.p.locator("main")).to_contain_text("目前按清单顺序")
        self.assertEqual(self.order(), "ABCD")
        self.tap("nav")
        self.assertIn("/search?", self.p.evaluate("opened"))
        self.p.evaluate("""()=>{
          window.bridgeOpen=Driver.open;Driver.open=()=>false;
          Object.assign(find('C'),{lng:111.41,lat:27});render();
        }""")
        self.assertEqual(self.order(), "CABD")
        expect(self.p.locator("main")).to_contain_text("未定位站点排在后面")
        self.tap("nav")
        expect(self.p.locator("#notice")).to_contain_text("检查地图")
        self.p.evaluate("""()=>{
          Driver.open=bridgeOpen;
          Object.assign(find('A'),{lng:111.4,lat:27});render();
        }""")
        self.assertEqual(self.order(), "ACBD")
        self.tap("nav")
        self.p.evaluate("""()=>{
          Object.assign(find('B'),{lng:111.401,lat:27});
          road=null;render();
        }""")
        self.assertEqual(self.order(), "ACBD")
        expect(self.p.locator("main")).to_contain_text("保留出发时的建议顺序")
        expect(self.p.locator("main")).not_to_contain_text("未定位站点排在后面")

    def test_inflight_road_result_cannot_overwrite_changed_points(self):
        self.p.evaluate("""()=>{
          Driver.send=(id,action,text)=>{
            const [a,b,c,d]=JSON.parse(text).ids;
            find('D').lng=111.402;
            onOffice(id,JSON.stringify({ids:[a,d,c,b]}));
          };
        }""")
        self.tap("road")
        expect(self.p.locator("#notice")).to_contain_text("货物已变更")
        self.assertEqual(self.order(), "ADCB")
        self.assertEqual(self.p.evaluate("road.kind"), "preview")

    def test_replacing_the_whole_trip_starts_a_fresh_suggestion(self):
        self.tap("first")
        self.p.evaluate("""()=>{
          state.rows=state.rows.map(r=>({...r,no:r.no.toLowerCase()}));
          render();
        }""")
        self.assertEqual(self.order(), "acbd")
        self.assertEqual(self.p.evaluate("road.kind"), "preview")
