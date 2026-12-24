"""Driver contact reports in Chromium. Uses synthetic phone masks and an in-memory office."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_driver as base
else:
    import test_driver as base


class ContactTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    setUp = base.DriverTests.setUp
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    snap = base.DriverTests.snap

    def station(self, protocol=1):
        self.p.evaluate(
            """protocol=>{
          state.profile='synthetic';state.problemReportProtocol=protocol;state.updated=Date.now();
          for(const i of [0,2])state.rows[i].owner='me';
          window.uploads=[];window.opened=[];window.ack=protocol;window.offline=false;
          window.Driver={
            vault:(s,write)=>write?'fixture:'+JSON.stringify(s):JSON.parse(s.slice(8)),
            open(url){opened.push(url);return true},
            send(id,action,body){
              const item=JSON.parse(body),respond=reply=>onOffice(id,JSON.stringify(reply));
              if(action==='list')return respond({...state,problemReportProtocol:ack});
              if(action!=='contact')return respond({error:'仅测试联系记录'});
              uploads.push(item);
              if(offline)return respond({error:'模拟断网'});
              if(window.reportBusy)return respond({error:'上次上传中',code:'PROBLEM_BUSY'});
              const confirm=()=>respond({id:item.id,active:true,problemReportProtocol:ack});
              if(window.waitDial && item.kind==='dial')window.finishDial=confirm;
              else confirm();
            }
          };
          persist();go('basket');
        }""",
            protocol,
        )

    def choose(self, reason, dial=False):
        if dial:
            self.p.evaluate("dial(own()[0].no)")
        else:
            self.p.evaluate("chooseReason(own()[0])")
        self.p.locator("#sheet").get_by_role("button", name=reason, exact=True).click()

    def attach(self):
        # The test page contains generated records only.
        self.p.locator("#contact-file").set_input_files(
            {
                "name": "synthetic.png",
                "mimeType": "image/png",
                "buffer": self.p.screenshot(clip={"x": 0, "y": 0, "width": 240, "height": 240}),
            }
        )
        expect(self.p.locator("#contact-preview")).to_be_visible()

    def test_only_unclaimed_tail_is_public(self):
        self.p.evaluate("""()=>{
          state.rows[0].phoneHint=state.rows[0].phone;
          state.rows[1].phoneHint='';
          go('pool')
        }""")
        cards = self.p.locator("#cards .pick-ticket")
        first = cards.first
        expect(first).to_contain_text("电话尾号 6832")
        button = first.get_by_role("button", name="打电话")
        expect(button).to_have_attribute("data-act", "poolCall")
        expect(button).to_have_attribute("data-id", "R00000006832")
        expect(first).not_to_contain_text("10000006832")
        expect(cards.nth(1)).to_contain_text("电话待核")
        expect(cards.nth(1).locator("[data-act=poolCall]")).to_have_count(0)
        first.locator("[data-act=cargo]").click()
        expect(self.p.locator("#sheet")).not_to_contain_text("10000006832")
        expect(self.p.locator("#sheet .sender")).to_have_count(0)
        self.tap("close")
        self.assertTrue(
            self.p.evaluate("""async()=>{
          const row=state.rows[0];window.Driver={open(){throw Error('unexpected dial')}};
          try{await dial(row.no)}catch(e){return e.message.includes('暂无可拨打') && !numbersFor(row,'sender').length}
          return false;
        }""")
        )

    def test_no_duplicate_choices_for_the_same_problem(self):
        self.station()
        self.p.evaluate("chooseReason(own()[0])")
        expect(self.p.locator("#sheet .contact-choices button")).to_have_text(
            ["电话不通", "收货人要求延迟派送", "客户拒收", "地址有误", "货物异常"]
        )
        expect(self.p.locator("#sheet .report-reasons button")).to_have_text(["电话不通", "收货人要求延迟派送"])
        expect(self.p.locator("#sheet")).to_contain_text("交办公室处理")
        self.p.set_viewport_size({"width": 320, "height": 568})
        self.assertTrue(self.p.evaluate("sheet.scrollWidth<=sheet.clientWidth"))
        self.snap("contact-options-320")

    def test_delivery_issue_advances_to_next_stop_without_opening_basket(self):
        self.station()
        self.p.evaluate("go('home')")
        self.p.locator(".next [data-act=issue]").click()
        self.p.get_by_role("button", name="客户拒收", exact=True).click()
        self.tap("saveReport")
        self.p.wait_for_function("()=>!sheet.open && !contactSend && uploads.length===1")
        expect(self.p.locator(".next .current-ticket")).to_have_attribute("data-bill", "R00000002190")
        expect(self.p.locator(".stats [data-id=check] strong")).to_have_text("1")
        self.assertEqual(self.p.evaluate("[tab,uploads[0].no]"), ["home", "R00000006832"])

    def test_claimed_issue_sends_only_the_selected_ticket_and_preserves_scope(self):
        self.station()
        self.p.evaluate("go('basket','pending')")
        card = self.p.locator('.basket-card[data-bill="R00000002190"]')
        card.locator("[data-act=issue]").click()
        expect(self.p.locator("#sheet")).to_contain_text("R00000002190")
        self.p.get_by_role("button", name="客户拒收", exact=True).click()
        expect(self.p.locator("[data-act=saveReport]")).to_have_text("提交给办公室")
        self.tap("saveReport")
        self.p.wait_for_function("()=>!sheet.open && !contactSend && uploads.length===1")
        self.assertEqual(self.p.evaluate("[tab,scope,uploads[0].no,uploads[0].reason,!!uploads[0].submitProblem]"),
                         ["basket", "pending", "R00000002190", "客户拒收", False])
        expect(self.p.locator(".basket-card")).to_have_attribute("data-bill", "R00000006832")

    def test_practice_requires_evidence_and_clear_authorization(self):
        self.p.evaluate("()=>{state.rows[0].owner='me';go('basket')}")
        for reason in ["电话不通", "收货人要求延迟派送"]:
            self.choose(reason)
            self.assertTrue(self.p.locator("#contact-description").input_value().strip())
            expect(self.p.locator("#sheet")).to_contain_text("语音输入")
            self.tap("saveReport")
            expect(self.p.locator("#contact-error")).to_contain_text("截图")
            self.assertFalse(self.p.evaluate("!!own()[0].issue"))
            self.tap("close")
        self.choose("电话不通")
        self.attach()
        self.tap("saveReport")
        expect(self.p.locator("#notice")).to_contain_text("未上传")
        self.assertTrue(self.p.evaluate("own()[0].issue==='电话不通' && !contacts.length"))
        self.assertEqual(self.p.evaluate("storeProof('getAll')"), [])

    def test_dial_links_edited_report_after_delayed_ack(self):
        self.station()
        self.p.evaluate("window.waitDial=true")
        self.choose("收货人要求延迟派送", dial=True)
        self.assertEqual(self.p.evaluate("opened"), ["tel:10000006832"])
        expect(self.p.locator(".contact-report")).to_contain_text("将把说明和截图上传融辉，提交后暂停派送")
        expect(self.p.locator("[data-act=saveReport]")).to_have_text("提交融辉问题件")
        self.p.locator("#contact-description").fill("  收货人另约明天送。  ")
        self.attach()
        self.tap("removeScreen")
        self.tap("saveReport")
        expect(self.p.locator("#contact-error")).to_contain_text("选择通话截图")
        self.attach()
        for w, h in [(320, 568), (667, 375), (390, 844)]:
            self.p.set_viewport_size({"width": w, "height": h})
            self.assertTrue(self.p.evaluate("sheet.scrollWidth<=sheet.clientWidth"))
            self.snap("contact-report-" + str(w))
        self.tap("saveReport")
        self.p.wait_for_function("()=>contacts.length===2 && !sheet.open")
        self.assertEqual(self.p.evaluate("uploads.length"), 1)
        self.p.evaluate("finishDial()")
        self.p.wait_for_function("()=>!contactSend && !contacts.length")
        self.assertEqual(self.p.evaluate("uploads.map(x=>x.kind)"), ["dial", "contact"])
        self.assertTrue(
            self.p.evaluate("""()=>{
          const [dial,report]=uploads;
          return report.submitProblem===true && report.dialId===dial.id && report.description==='收货人另约明天送。'
            && report.screen.startsWith('data:image/jpeg;base64,') && !JSON.stringify(uploads).includes('10000006832');
        }""")
        )

    def test_upgrade_holds_report_and_replays_it_once(self):
        self.station(0)
        self.choose("电话不通")
        expect(self.p.locator("#sheet")).to_contain_text("后台待升级")
        self.p.locator("#contact-description").fill("现场未能联系到收货人。")
        self.attach()
        self.tap("saveReport")
        self.p.wait_for_function("()=>!sheet.open && !contactSend")
        expect(self.p.locator("#notice")).to_contain_text("等待后台升级")
        self.assertEqual(self.p.evaluate("uploads.length"), 0)
        self.assertTrue(
            self.p.evaluate("""async()=>{
          const stored=await storeProof('getAll');
          contacts=[];await loadPending();
          return stored.length===1 && !!stored[0].encrypted && !stored[0].description &&
            contacts[0].submitProblem===true && contacts[0].description==='现场未能联系到收货人。' && !!contacts[0].screen;
        }""")
        )
        self.p.evaluate("""async()=>{
          for(const row of own())await storeProof('put',{...contactEvent(row,'dial'),target:'recipient',opened:true});
          await loadPending();await flushContacts();
        }""")
        self.assertEqual(self.p.evaluate("uploads.map(x=>x.kind)"), ["dial", "dial"])
        self.assertEqual(self.p.evaluate("contacts.length"), 1)
        self.p.evaluate("async()=>{ack=1;await sync()}")
        self.assertEqual(self.p.evaluate("uploads.length"), 3)
        self.p.evaluate("sync()")
        self.assertEqual(self.p.evaluate("uploads.map(x=>x.kind)"), ["dial", "dial", "contact"])
        self.assertTrue(self.p.evaluate("!contacts.length && uploads[2].description==='现场未能联系到收货人。'"))

    def test_legacy_report_cannot_gain_consent_on_replay(self):
        self.station(0)
        self.choose("电话不通")
        self.attach()
        self.p.evaluate("""async()=>{
          const original={...contactDraft,description:'仅供办公室核实。'};
          sheet.close();
          await storeProof('put',original);await loadPending();await flushContacts();
        }""")
        self.assertEqual(self.p.evaluate("uploads.length"), 0)
        self.p.evaluate("async()=>{ack=state.problemReportProtocol=1;await flushContacts()}")
        self.assertTrue(self.p.evaluate("!contacts.length && uploads.length===1 && !('submitProblem' in uploads[0])"))
        self.assertEqual(self.p.evaluate("uploads[0].description"), "仅供办公室核实。")

    def test_in_progress_upload_keeps_new_screenshot_retryable(self):
        self.station()
        self.choose("电话不通")
        self.attach()
        self.p.evaluate("window.reportBusy=true")
        self.tap("saveReport")
        self.p.wait_for_function("()=>!sheet.open&&!contactSend&&uploads.length===1")
        self.assertTrue(self.p.evaluate("!!contacts[0].screen&&!contacts[0].blocked"))
        self.p.evaluate("async()=>{reportBusy=false;await flushContacts()}")
        self.assertTrue(self.p.evaluate("!contacts.length&&uploads[0].id===uploads[1].id"))

    def test_old_ack_or_network_error_cannot_discard_report(self):
        self.station()
        self.p.evaluate("window.offline=true")
        self.choose("收货人要求延迟派送")
        self.attach()
        self.tap("saveReport")
        self.p.wait_for_function("()=>!sheet.open && !contactSend && contacts.length===1")
        card = self.p.locator('.basket-card[data-bill="R00000006832"]')
        expect(card).to_contain_text("异常待传")
        expect(card.locator("[data-act=issue],[data-act=photo],[data-act=release]")).to_have_count(0)
        self.assertTrue(
            self.p.evaluate("""async()=>{
          offline=false;ack=0;
          try{await flushContacts()}catch(e){return /尚未确认/.test(e.message) && !!contacts[0].screen}
          return false;
        }""")
        )
        self.p.evaluate("async()=>{ack=1;await loadPending();await flushContacts()}")
        self.assertTrue(
            self.p.evaluate("!contacts.length && uploads.length===3 && new Set(uploads.map(x=>x.id)).size===1")
        )

    def test_description_length_and_failed_image_replacement(self):
        self.station()
        self.choose("电话不通")
        self.attach()
        description = self.p.locator("#contact-description")
        description.fill("  ")
        self.tap("saveReport")
        expect(self.p.locator("#contact-error")).to_contain_text("填写问题说明")
        description.fill("电话\x01不通")
        self.tap("saveReport")
        expect(self.p.locator("#contact-error")).to_contain_text("无效字符")
        description.fill("𠮷" * 201)
        self.tap("saveReport")
        expect(self.p.locator("#contact-error")).to_contain_text("200 字")
        description.fill("𠮷" * 200)
        self.p.locator("#contact-file").set_input_files(
            {"name": "bad.png", "mimeType": "image/png", "buffer": b"broken"}
        )
        expect(self.p.locator("#contact-error")).to_contain_text("无法使用")
        expect(self.p.locator("#contact-preview")).to_be_hidden()
        self.tap("saveReport")
        expect(self.p.locator("#contact-error")).to_contain_text("选择通话截图")
        self.assertEqual(self.p.evaluate("uploads.length"), 0)
        self.attach()
        self.tap("saveReport")
        self.p.wait_for_function("()=>uploads.length===1 && !contactSend")
        self.assertEqual(self.p.evaluate("[...uploads[0].description].length"), 200)

    def test_other_reasons_and_sender_stay_contact_only(self):
        self.station(0)
        self.choose("地址有误")
        expect(self.p.locator("#contact-description")).to_have_count(0)
        self.tap("saveReport")
        self.p.wait_for_function("()=>!contactSend && uploads.length===1")
        self.p.evaluate("dial(own()[1].no+'|senderSite|0')")
        self.p.locator("#sheet [data-act=reason]").click()
        expect(self.p.locator("#contact-description")).to_have_count(0)
        self.tap("saveReport")
        self.p.wait_for_function("()=>!contactSend && uploads.length===3")
        self.assertEqual(self.p.evaluate("uploads.map(x=>x.target)"), ["recipient", "senderSite", "senderSite"])
        self.assertTrue(
            self.p.evaluate(
                "uploads.every(x=>!x.description&&!x.screen&&!x.submitProblem) && uploads[2].dialId===uploads[1].id"
            )
        )


if __name__ == "__main__":
    unittest.main()
