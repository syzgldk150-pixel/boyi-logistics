"""Exercise the in-app upgrade flow with an isolated office and installer bridge."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_account_route22 as account
    from . import test_driver as base
else:
    import test_account_route22 as account
    import test_driver as base


class UpdateTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    setUp = base.DriverTests.setUp
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap
    station = account.AccountRouteTests.station

    def office(self):
        self.station()
        self.p.evaluate("""()=>{
          const send=Driver.send;
          window.release={packageName:'cn.boyi.driver',versionCode:18,versionName:'2.3.8',
            sha256:'a'.repeat(64),size:10171187,notes:'优化拍照签收和单票打印。'};
          window.installs=[];
          window.cancellations=0;
          Driver.cancelUpdate=()=>cancellations++;
          window.checks=0;
          Driver.versionCode=()=>17;
          Driver.versionName=()=>'2.3.7';
          Driver.hasSession=profile=>profile===state.profile;
          Driver.installUpdate=raw=>installs.push(JSON.parse(raw));
          Driver.send=(id,action,data)=>{
            if(action!=='app-update')return send(id,action,data);
            checks++;
            const reply=()=>onOffice(id,JSON.stringify(window.outage?{error:'更新服务暂不可用'}:{release}));
            if(window.hold)window.answer=reply;else reply();
          };
        }""")

    def test_launch_later_manual_install_and_progress(self):
        self.office()
        self.p.set_viewport_size({"width": 320, "height": 568})
        self.p.evaluate("sync()")
        expect(self.p.locator("#appUpdate")).to_contain_text("2.3.8 · 9.7 MB")
        expect(self.p.locator("#appUpdate")).to_contain_text("优化拍照签收和单票打印")
        expect(self.p.get_by_role("button", name="立即更新")).to_be_in_viewport()
        self.assertEqual(self.p.evaluate("installs.length"), 0)
        self.snap("update-offer-small")
        self.p.get_by_role("button", name="稍后").click()
        self.p.evaluate("sync()")
        self.assertEqual(self.p.evaluate("checks"), 1)
        self.p.evaluate("()=>{const later=Date.now()+3600000;Date.now=()=>later;return sync()}")
        self.assertEqual(self.p.evaluate("checks"), 2)
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.tab("more")
        self.tap("checkUpdate")
        expect(self.p.locator("#appUpdate")).to_be_visible()
        self.tap("installUpdate")
        self.assertTrue(self.p.evaluate("installs.length===1&&installs[0].sha256===release.sha256"))
        self.p.evaluate("onDriverUpdate('downloading',62,'')")
        expect(self.p.locator("#appUpdateStatus")).to_have_text("已下载 62%")
        self.snap("update-downloading")
        self.p.evaluate("onDriverUpdate('downloading',100,'')")
        expect(self.p.get_by_role("button", name="取消下载")).to_have_count(0)
        self.p.evaluate("window.driverBack()")
        expect(self.p.locator("#appUpdate")).to_be_visible()
        self.p.evaluate("onDriverUpdate('permission',100,'')")
        expect(self.p.locator("#appUpdate")).to_contain_text("允许来自此来源")
        self.p.evaluate("onDriverUpdate('installing',100,'')")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.assertEqual(self.p.evaluate("tab"), "more")
        self.assertEqual(self.p.evaluate("cancellations"), 0)

    def test_cancel_download_by_button_and_android_back(self):
        self.office()
        self.p.evaluate("sync()")
        self.tap("installUpdate")
        self.tap("cancelUpdate")
        self.p.evaluate("window.driverBack()")
        self.assertEqual(self.p.evaluate("cancellations"), 1)
        self.p.evaluate("onDriverUpdate('cancelled',0,'已取消下载')")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.tab("more")
        self.tap("checkUpdate")
        self.tap("installUpdate")
        self.assertTrue(self.p.evaluate("window.driverBack()"))
        self.assertEqual(self.p.evaluate("cancellations"), 2)
        self.p.evaluate("onDriverUpdate('cancelled',0,'已取消下载')")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.assertEqual(self.p.evaluate("tab"), "more")

    def test_no_downgrade_malformed_manifest_or_unsafe_html(self):
        self.office()
        self.tab("more")
        self.p.evaluate("Driver.versionName=()=>'2.3.9';render()")
        expect(self.p.locator(".profile-version")).to_contain_text("2.3.9")
        self.p.evaluate("window.good={...release}")
        for variant in [
            {"versionCode": 17}, {"versionCode": 16}, {"versionCode": "18"},
            {"packageName": "other.example"}, {"sha256": "wrong"}, {"size": 0},
            {"versionName": "<i>1</i>"}, {"size": 67108865}, {"notes": "长" * 301},
        ]:
            self.p.evaluate("value=>{release={...good,...value}}", variant)
            self.tap("checkUpdate")
            expect(self.p.locator("#notice")).to_contain_text(
                "已是最新版本" if variant.get("versionCode") in (16, 17)
                else "暂时无法检查更新"
            )
            expect(self.p.locator("#sheet")).not_to_be_visible()
        self.p.evaluate("release=null")
        self.tap("checkUpdate")
        expect(self.p.locator("#notice")).to_contain_text("暂未发布更新")
        self.p.evaluate("""()=>{release={...good,notes:'<b>演示内容</b>',url:'https://invalid.example'}}""")
        self.tap("checkUpdate")
        expect(self.p.locator("#appUpdate")).to_contain_text("<b>演示内容</b>")
        expect(self.p.locator("#appUpdate b")).to_have_count(0)
        self.tap("installUpdate")
        self.assertTrue(self.p.evaluate("installs.length===1 && !('url' in installs[0])"))

    def test_no_modal_over_driver_work_or_stale_session(self):
        self.office()
        self.p.evaluate("window.hold=true")
        self.p.evaluate("sync()")
        self.p.evaluate("()=>{modal('核对派送','<input value=已填写>');answer()}")
        expect(self.p.locator("#sheetTitle")).to_have_text("核对派送")
        self.tap("close")
        self.p.evaluate("sync()")
        self.p.evaluate("()=>{cameraMode='sign';answer()}")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.p.evaluate("()=>{cameraMode='';return sync()}")
        self.p.evaluate("()=>{loginGeneration++;answer()}")
        self.assertEqual(self.p.evaluate("checks"), 3)
        expect(self.p.locator("#sheet")).not_to_be_visible()
        self.p.evaluate("()=>{window.hold=false;Driver.hasSession=()=>false;return sync()}")
        self.assertEqual(self.p.evaluate("checks"), 3)
        self.assertEqual(self.p.evaluate("installs.length"), 0)

    def test_pickup_only_offers_updates_when_idle(self):
        self.office()
        self.tab("pool")
        self.p.fill("#query", "配件")
        self.p.evaluate("sync()")
        self.p.fill("#query", "")
        self.p.evaluate("sync()")
        self.tap("filter", 1)
        self.p.evaluate("sync()")
        self.assertEqual(self.p.evaluate("checks"), 0)
        self.tap("filter")
        self.p.evaluate("()=>{window.hold=true;return sync()}")
        self.p.fill("#query", "示例")
        self.p.evaluate("answer()")
        expect(self.p.locator("#sheet")).not_to_be_visible()
        expect(self.p.locator("#query")).to_have_value("示例")
        self.assertEqual(self.p.evaluate("checks"), 1)
        self.p.fill("#query", "")
        self.p.evaluate("()=>{$('#query').blur();window.hold=false;window.scrollTo(0,0);return sync()}")
        expect(self.p.locator("#appUpdate")).to_be_visible()
        self.assertEqual(self.p.evaluate("checks"), 2)

    def test_update_failure_is_silent_until_manual_check(self):
        self.office()
        self.p.evaluate("()=>{window.outage=true;return sync()}")
        self.assertEqual(self.p.evaluate("[checks,networkError,locked]"), [1, "", False])
        expect(self.p.locator("#notice:visible,#sheet:visible")).to_have_count(0)
        self.tab("more")
        self.tap("checkUpdate")
        expect(self.p.locator("#notice")).to_contain_text("无法检查更新")
        self.assertEqual(self.p.evaluate("checks"), 2)

    def test_retry_after_permission_denied_and_version_change(self):
        self.office()
        self.p.evaluate("sync()")
        self.tap("installUpdate")
        self.p.evaluate("onDriverUpdate('permission',100,'')")
        self.p.evaluate("onDriverUpdate('error',0,'未允许安装')")
        expect(self.p.locator("#appUpdate")).to_contain_text("未允许安装")
        self.tap("retryUpdate")
        self.assertEqual(self.p.evaluate("installs.length"), 2)
        self.p.evaluate("""()=>{
          onDriverUpdate('error',0,'版本已变化');
          Object.assign(release,{versionCode:19,versionName:'2.3.9',sha256:'b'.repeat(64)});
        }""")
        self.tap("retryUpdate")
        expect(self.p.locator("#appUpdate")).to_contain_text("2.3.9")
        self.assertEqual(self.p.evaluate("installs.length"), 2)
        self.tap("installUpdate")
        self.assertEqual(self.p.evaluate("installs[2].versionCode"), 19)

    def test_after_signin_check_practice_and_revocation_are_excluded(self):
        self.office()
        self.p.evaluate("""async()=>{
          const profile=state.profile;
          state.profile='demo';
          await appUpdates.check();
          await signedIn({...state,profile});
        }""")
        expect(self.p.locator("#appUpdate")).to_be_visible()
        self.assertEqual(self.p.evaluate("checks"), 1)
        self.p.evaluate("loginGeneration++")
        self.tap("installUpdate")
        expect(self.p.locator("#notice")).to_contain_text("请重新登录")
        self.assertEqual(self.p.evaluate("installs.length"), 0)
