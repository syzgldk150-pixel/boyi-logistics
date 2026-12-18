"""Synthetic driver account and navigation checks. No office or map request leaves the browser."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_driver as base
else:
    import test_driver as base


class AccountRouteTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    setUp = base.DriverTests.setUp
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap

    def station(self):
        self.p.evaluate("""()=>{
          state.profile='synthetic';state.name='示例司机';state.updated=Date.now();
          window.calls=[];
          window.Driver={
            vault:(s,encrypt)=>encrypt?btoa(encodeURIComponent(s)):decodeURIComponent(atob(s)),
            open:url=>{window.opened=decodeURIComponent(url);return true},
            send(id,action,text){
              const body=JSON.parse(text);
              const answer=obj=>onOffice(id,JSON.stringify(obj));
              calls.push([action,body]);
              if (action==='route'){
                const ids=body.ids;
                return answer({ids:window.bad?[ids[0],ids[0],ids[2]]:[ids[0],...ids.slice(1).reverse()]});
              }
              if (action==='monthly'){
                if (window.failRead) return answer({error:'测试网络断开'});
                const month=body.month;
                const r={kind:'delivery',state:'已确认',date:month===feeMonth()?feeDay():month+'-01',no:'R101',name:'派件',payable:'13.2175',
                  value:'3.0000',extra:'0.1000',delivery:'10.1175',collect:'60.0000',cod:'105.70'};
                const report={month,digest:'digest-'+month,claims:[],responses:[],unknownPayments:[],items:[r],
                  summary:{opening:'20.00',paid:'0.00',outstanding:'33.2175',accrued:'13.2175',closing:'33.2175'}};
                if (month===feeMonth()){
                  report.today={date:r.date,count:2,confirmedCount:1,delivery:r.delivery,value:'3.1000',
                    collect:'60.00',cod:null,missingCod:1,missingCollect:0,balance:'33.2175',balanceCount:2,
                    pendingCount:1,pending:null,pendingMissing:1,knownPending:null};
                  report.items.push({...r,no:'R102',cod:null,collect:'0',state:'待核',payable:null,
                    delivery:null,value:null,extra:null});
                  report.carry=[{...r,no:'R103',date:'2009-11-30',payable:'20.00',delivery:'16.90'}];
                }
                if (window.codComplete&&report.today) {
                  report.items[1].cod='0.0000';
                  report.today.cod=report.items[0].cod;
                  report.today.missingCod=0;
                }
                if(window.zeroFees){
                  report.items=[{...r,payable:'0',delivery:'0',value:'0',extra:'0',collect:'0',cod:'0',state:'已付款'}];
                  report.carry=[];
                  report.today={...report.today,count:1,delivery:'0',value:'0',collect:'0',cod:'0',missingCod:0,
                    pendingCount:0,pendingMissing:0,balance:'0',balanceCount:0};
                }
                if(window.badCounts)report.today.count++;
                if(window.monthlyOnly){delete report.today;delete report.carry;report.summary.outstanding='27.40';}
                if(window.delayMonth===month){window.completeQuery=()=>answer(report);return}
                return answer(report);
              }
              if (action==='reconcile'||action==='apply-fee'){
                if(window.failRefresh)window.failRead=true;
                return answer({id:71});
              }
              if (action==='list'&&window.syncedName)return answer({...state,name:window.syncedName});
              return answer(state);
            }};
          go('home');
        }""")

    def test_account_shows_earned_pending_and_collections_by_ticket(self):
        self.station()
        self.p.set_viewport_size({"width": 320, "height": 640})
        self.tab("more")
        self.tap("account")
        expect(self.p.locator(".balance")).to_have_text("¥33.2175")
        expect(self.p.locator(".fee-current").first).to_contain_text("1 票待计算")
        expect(self.p.locator(".fee-pair strong")).to_have_text(["¥10.1175", "¥3.10", "¥60.00"])
        expect(self.p.locator(".fee-current").last).not_to_contain_text("代收货款")
        expect(self.p.locator(".fee-ticket")).to_have_count(2)
        expect(self.p.locator(".fee-ticket .charge strong")).to_have_text(["¥60.00", "¥105.70", "¥0.00"])
        self.snap("account-daily-small")
        self.p.locator(".fee-current").last.evaluate("el=>el.scrollIntoView({block:'start'})")
        self.snap("account-cod-partial")
        self.p.locator('[data-id="balance"]').click()
        expect(self.p.locator(".fee-ticket h3")).to_have_text(["R101", "R103"])
        self.p.locator('[data-act="feeItems"][data-id="pending"]').click()
        expect(self.p.locator(".fee-ticket h3")).to_have_text("R102")
        self.tap("feeMonthly")
        expect(self.p.locator(".fee-ticket")).to_have_count(2)
        self.snap("account-month-small")

    def test_cod_positive_total_and_real_zero_are_distinct(self):
        self.station()
        self.p.evaluate("window.codComplete=true")
        self.tab("more")
        self.tap("account")
        expect(self.p.locator(".fee-pair strong")).to_have_text(["¥10.1175", "¥3.10", "¥60.00", "¥105.70"])
        expect(self.p.locator(".fee-ticket").first).to_contain_text("代收货款")
        expect(self.p.locator(".fee-ticket").last).not_to_contain_text("代收货款")
        expect(self.p.locator(".fee-ticket").last).to_contain_text("¥0.00")
        self.p.locator(".fee-current").last.evaluate("el=>el.scrollIntoView({block:'start'})")
        self.snap("account-cod-positive")
        self.tap("feeMonthly")
        expect(self.p.locator(".fee-ticket").last).not_to_contain_text("代收货款")

    def test_inconsistent_totals_are_not_displayed_and_old_office_explains_month_only(self):
        self.station()
        self.p.evaluate("window.badCounts=true")
        self.tab("more")
        self.tap("account")
        expect(self.p.locator(".balance")).to_have_count(0)
        expect(self.p.locator("main")).to_contain_text("账单不完整")
        self.p.evaluate("()=>{window.badCounts=false;window.monthlyOnly=true}")
        self.tap("account")
        expect(self.p.locator("main")).to_contain_text("暂未提供今日分项")
        expect(self.p.locator('[data-act="feeToday"]')).to_be_disabled()
        expect(self.p.locator(".fee-month-panel")).to_contain_text("月末应付")

    def test_input_month_never_confirms_old_statement_or_replays_after_success(self):
        self.station()
        self.tab("more")
        self.tap("account")
        self.tap("feeMonthly")
        self.p.evaluate("window.delayMonth='2018-03'")
        self.p.locator("#feeMonth").fill("2018-03")
        expect(self.p.locator("main")).to_contain_text("正在查询 2018-03")
        expect(self.p.locator('[data-act="monthConfirm"]')).to_have_count(0)
        self.p.evaluate("completeQuery()")
        expect(self.p.locator("#feeMonth")).to_have_value("2018-03")
        self.tap("account")
        expect(self.p.locator("main")).to_contain_text("正在查询 2018-03")
        self.p.evaluate("()=>{window.delayMonth=null;completeQuery()}")
        self.tap("monthConfirm")
        expect(self.p.locator("#sheet")).to_contain_text("2018-03")
        self.p.evaluate("account.digest='changed'")
        self.tap("monthSubmit")
        expect(self.p.locator("#feeError")).to_contain_text("重新核对")
        self.tap("close")
        self.tap("account")
        self.p.evaluate("window.failRefresh=true")
        self.tap("monthConfirm")
        self.tap("monthSubmit")
        expect(self.p.locator("main")).to_contain_text("已确认月账 · #71")
        expect(self.p.locator("main")).to_contain_text("无需重复提交")
        expect(self.p.locator("main")).to_contain_text("2018-03 账单刷新失败")
        self.p.evaluate("window.failRead=false")
        self.tap("account")
        expect(self.p.locator("#feeMonth")).to_have_value("2018-03")
        self.assertEqual(self.p.evaluate("calls.filter(([action])=>action==='reconcile')"), [
            ["reconcile", {"month": "2018-03", "digest": "digest-2018-03", "status": "confirmed", "reason": ""}],
        ])
        self.tap("feeToday")
        expect(self.p.locator(".fee-current")).to_have_count(2)

    def test_route_groups_shared_addresses_and_saves_order_after_delivery(self):
        self.station()
        self.p.evaluate("""()=>{
          state.rows.forEach(r=>r.owner='me');
          state.rows[3].issue='电话不通';
          state.rows[4].lat=state.rows[4].lng=null;
          go('route')
        }""")
        expect(self.p.locator(".route-stop")).to_have_count(3)
        expect(self.p.locator(".delivery")).to_have_count(4)
        expect(self.p.locator(".route-paused")).to_contain_text("电话不通")
        expect(self.p.locator(".route-paused")).to_contain_text("件数未齐")
        self.p.set_viewport_size({"width": 320, "height": 640})
        self.snap("route-group-small")
        self.p.locator('.route-stop:has-text("五金城") [data-act="first"]').click()
        expect(self.p.locator(".route-stop").first.locator(".delivery")).to_have_count(2)
        self.tap("stopDown", 1)
        self.tap("nav")
        self.assertIn("/navigation?", self.p.evaluate("opened"))
        self.assertNotIn("五金城", self.p.evaluate("opened"))
        preferred = self.p.evaluate("route().map(g=>g[0].address)")
        self.assertNotIn("五金城", self.p.evaluate("localStorage.getItem('driverRoute22')"))
        self.p.evaluate("""()=>{
          road=null;route()[0][0].proof=true;render();
        }""")
        self.assertEqual(preferred, self.p.evaluate("route().map(g=>g[0].address)"))
        self.tap("nav")
        self.assertIn("/search?", self.p.evaluate("opened"))
        self.p.evaluate("()=>{for (const r of ready())r.issue='改天送';render()}")
        expect(self.p.locator(".route-stop")).to_have_count(0)
        expect(self.p.locator(".route-paused")).to_contain_text("改天送")
        expect(self.p.locator('[data-act="map"]')).to_be_disabled()
        expect(self.p.locator("main")).not_to_contain_text("去领取货物")

    def test_road_results_and_map_keep_original_indices_and_hide_personal_information(self):
        self.station()
        self.p.evaluate("""()=>{
          state.rows=state.rows.filter((_,i)=>[0,2,3].includes(i));
          for(const r of state.rows)r.owner='me';
          go('route')
        }""")
        original = self.p.evaluate("route().map(g=>g[0].no)")
        self.p.evaluate("window.bad=true")
        self.tap("road")
        expect(self.p.locator("#notice")).to_contain_text("规划结果不完整")
        self.assertEqual(original, self.p.evaluate("route().map(g=>g[0].no)"))
        self.p.evaluate("window.bad=false")
        self.tap("road")
        self.assertEqual([original[0], original[2], original[1]], self.p.evaluate("route().map(g=>g[0].no)"))
        self.p.evaluate("""()=>{
          const first=state.rows[0];
          state.rows=Array.from({length:13},(_,i)=>({...first,no:'TEST000'+i,address:'测试街道'+i,
            lng:i===1?null:110+i/100,lat:27}));
          clearRoutePlan();go('route');
        }""")
        expect(self.p.locator('[data-act="road"]')).to_have_count(0)
        self.tap("first", 11)
        self.tap("map")
        expect(self.p.locator("#sheet")).to_contain_text("已定位 12 站 · 未定位 1 站")
        expect(self.p.locator(".map-stop")).to_have_count(13)
        expect(self.p.locator(".route-overview>circle")).to_have_count(12)
        self.snap("route-map-batches")
        self.tap("points", 1)
        url = self.p.evaluate("opened")
        self.assertIn("第12站", url)
        self.assertIn("第13站", url)
        self.assertNotIn("TEST", url)
        self.assertNotIn("测试街道", url)
        self.tap("map")
        self.p.locator(".map-stop").first.locator('[data-act="nav"]').click()
        self.assertIn("/search?keyword=测试街道1&city=邵阳", self.p.evaluate("opened"))

    def test_conflicting_coordinates_and_unknown_addresses_are_not_navigated_blindly(self):
        self.station()
        self.p.evaluate("""()=>{
          const row=state.rows[0];
          state.rows=[row,{...row,no:'other',lat:28,arrived:0},
            ...[1,2].map(i=>({...row,no:'unknown'+i,address:'地址待核',lat:null,lng:null}))];
          go('pool')
        }""")
        self.tap("poolmap")
        expect(self.p.locator(".map-stop")).to_have_count(3)
        expect(self.p.locator(".map-stop").first).to_contain_text("2 票")
        expect(self.p.locator(".map-stop").first).to_contain_text("1 票未齐或待核")
        expect(self.p.locator('.map-stop button:disabled')).to_have_count(2)
        expect(self.p.locator('[data-act="points"]')).to_have_count(0)
        self.p.locator('.map-stop button').first.click()
        self.assertIn("/search?keyword=", self.p.evaluate("opened"))
