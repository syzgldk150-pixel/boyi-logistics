"""Profile page tests, including slow, outdated and legacy office responses. All data is synthetic."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_account_route22 as account
    from . import test_driver as base
else:
    import test_account_route22 as account
    import test_driver as base


class ProfileTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    setUp = base.DriverTests.setUp
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap
    station = account.AccountRouteTests.station

    def test_profile_balance_and_settings(self):
        self.station()
        self.tab("more")
        expect(self.p.locator("main h1")).to_have_text("我的")
        expect(self.p.locator("main .sync, header [data-act=refresh]")).to_have_count(0)
        expect(self.p.locator("[data-act=account]")).to_have_count(1)
        expect(self.p.locator(".profile-total")).to_have_text("¥33.2175")
        expect(self.p.locator(".profile-pair strong")).to_have_text(["待计算", "¥10.1175"])
        expect(self.p.locator("#transfers")).to_contain_text("无待传记录")
        expect(self.p.locator(".profile-version")).to_contain_text("2.4.2")
        self.snap("profile-current")
        expect(self.p.locator("[data-act=logout]")).to_be_hidden()
        self.p.locator(".profile-account summary").click()
        expect(self.p.locator("[data-act=logout]")).to_be_visible()
        self.p.locator(".profile-account summary").click()
        self.tap("voice")
        self.tap("continuous")
        expect(self.p.get_by_role("switch", name="语音提示")).to_have_attribute("aria-checked", "false")
        expect(self.p.get_by_role("switch", name="连续拍单")).to_have_attribute("aria-checked", "true")
        self.assertEqual(self.p.evaluate("calls.filter(c=>c[0]==='monthly').length"), 1)
        self.p.locator(".profile-pair").click()
        expect(self.p.locator(".fee-current")).to_have_count(2)
        expect(self.p.locator("[data-act=account]")).to_have_count(1)
        self.assertTrue(self.p.evaluate("window.driverBack()"))
        expect(self.p.locator(".profile-total")).to_have_text("¥33.2175")
        expect(self.p.locator("[data-act=pair], [data-act=logout]")).to_have_count(2)

    def test_large_type_defaults_on_and_survives_restarting_the_app(self):
        self.p.set_viewport_size({"width": 320, "height": 640})
        address = self.p.locator(".pick-ticket h3").first
        large = address.evaluate("el=>parseFloat(getComputedStyle(el).fontSize)")
        self.tab("more")
        switch = self.p.get_by_role("switch", name="大字模式")
        expect(switch).to_have_attribute("aria-checked", "true")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "false")
        self.p.reload()
        normal = address.evaluate("el=>parseFloat(getComputedStyle(el).fontSize)")
        self.assertGreater(large, normal)
        self.tab("more")
        expect(switch).to_have_attribute("aria-checked", "false")
        switch.click()
        self.tab("pool")
        self.assertEqual(address.evaluate("el=>parseFloat(getComputedStyle(el).fontSize)"), large)
        self.snap("pickup-large-type")

    def test_previous_query_never_overwrites_account_after_returning(self):
        self.station()
        self.p.evaluate("window.delayMonth=feeMonth()")
        self.tab("more")
        expect(self.p.locator(".profile-balance")).to_contain_text("正在读取")
        self.tap("continuous")
        expect(self.p.get_by_role("switch", name="连续拍单")).to_have_attribute("aria-checked", "true")
        self.tab("home")
        self.p.evaluate("()=>{window.delayMonth=null;window.monthlyOnly=true;}")
        self.tab("more")
        self.p.evaluate("completeQuery()")
        expect(self.p.locator(".profile-total")).to_have_text("¥27.40")
        expect(self.p.locator(".profile-balance")).to_contain_text("截至本月发生、目前未付")
        expect(self.p.locator(".profile-balance")).to_contain_text("查看月账")
        expect(self.p.locator(".profile-balance")).not_to_contain_text("可结算余额")
        expect(self.p.locator(".profile-balance")).not_to_contain_text("今日派费")
        self.snap("profile-monthly-only")
        self.tap("account")
        expect(self.p.locator(".fee-month-panel .balance")).to_have_text("¥33.2175")

    def test_profile_does_not_disclose_previous_driver_or_mask_failure_as_zero(self):
        self.station()
        self.p.evaluate("window.delayMonth=feeMonth()")
        self.tab("more")
        self.p.evaluate("""()=>{
          state.profile='second';state.name='另一司机';window.delayMonth=null;window.failRead=true;
          render();refreshProfile();completeQuery();
        }""")
        expect(self.p.locator(".profile-balance")).to_contain_text("测试网络断开")
        expect(self.p.locator(".profile-balance")).not_to_contain_text("¥")
        self.p.evaluate("()=>{window.failRead=false;window.syncedName='同步测试司机'}")
        self.tap("refresh")
        expect(self.p.locator(".profile-total")).to_have_text("¥33.2175")
        expect(self.p.locator(".profile-heading")).to_contain_text("同步测试司机")

    def test_profile_preserves_zero_and_absent_fees(self):
        self.station()
        self.p.evaluate("window.zeroFees=true")
        self.tab("more")
        expect(self.p.locator(".profile-total")).to_have_text("¥0.00")
        expect(self.p.locator(".profile-pair strong")).to_have_text(["无数据", "¥0.00"])
        self.tap("account")
        expect(self.p.locator(".fee-current").last).not_to_contain_text("代收货款")
        expect(self.p.locator(".fee-ticket .charge strong")).to_have_text("¥0.00")

    def test_upload_list_and_offline_practice_remain_available(self):
        self.p.set_viewport_size({"width": 320, "height": 640})
        self.p.evaluate("""()=>{
          window.Driver={send(){throw Error('练习不应访问办公室')}};
          pending=[{no:state.rows[0].no,id:'sample',sign:'demo',profile:state.profile,
            blocked:'DRAFT',error:'照片未上传，请先核对'}];
        }""")
        self.tab("more")
        expect(self.p.locator(".profile-balance")).to_contain_text("虚构金额")
        expect(self.p.locator("#transfers")).to_contain_text("照片未上传，请先核对")
        expect(self.p.locator("#transfers [data-act=review]")).to_have_text("核对照片")
        expect(self.p.locator("main [data-act=reset], main [data-act=pair], main [data-act=login]")).to_have_count(3)
        self.snap("profile-practice-small")
        self.tap("account")
        expect(self.p.locator("main")).to_contain_text("练习账单")
