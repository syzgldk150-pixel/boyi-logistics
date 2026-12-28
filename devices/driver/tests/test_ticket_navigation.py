"""Ticket lookup and long-list navigation on synthetic driver data."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_delivery22 as delivery
else:
    import test_delivery22 as delivery


class TicketNavigationTests(unittest.TestCase):
    setUpClass = classmethod(delivery.DeliveryTests.setUpClass.__func__)
    tearDownClass = classmethod(delivery.DeliveryTests.tearDownClass.__func__)
    setUp = delivery.DeliveryTests.setUp
    tearDown = delivery.DeliveryTests.tearDown
    station = delivery.DeliveryTests.station
    reprint_station = delivery.DeliveryTests.reprint_station
    tap = delivery.DeliveryTests.tap
    tab = delivery.DeliveryTests.tab
    snap = delivery.DeliveryTests.snap

    def delivery_list(self):
        rows = [{"print": "", "total": 2, "arrived": 2} for _ in range(55)]
        rows[40].update(
            recipient="示例同名", address="示例西库", goods="纸托盘", phone="10000007416", phoneHint="尾号 7416"
        )
        rows[41].update(recipient="示例同名", address="示例东库")
        rows[42].update(recipient="示例同名", arrived=1)
        rows[43].update(recipient="示例同名", owner="other")
        self.reprint_station(rows)
        self.tap("details", 2)

    def test_find_in_current_scope_and_jump_without_changing_print_selection(self):
        self.p.set_viewport_size({"width": 320, "height": 640})
        self.delivery_list()
        selected = self.p.locator("input[data-pick]").first
        selected.check()
        expect(self.p.locator("[data-act=locateTicket]")).to_contain_text("找运单")
        self.tap("locateTicket")
        query = self.p.locator("#ticketQuery")
        results = self.p.locator("#ticketMatches [data-act=jumpTicket]")
        top = query.bounding_box()["y"]
        query.fill("没有这票")
        expect(results).to_have_count(0)
        expect(self.p.locator("#sheet")).to_be_visible()
        self.assertAlmostEqual(query.bounding_box()["y"], top, delta=1)
        for text in ("R00000000141", "西库", "7416", "纸托盘"):
            query.fill(text)
            expect(results).to_have_attribute("data-id", "R00000000141")
        query.fill("示例同名")
        expect(results).to_have_count(2)
        self.assertEqual(
            set(results.evaluate_all("items => items.map(b => b.dataset.id)")), {"R00000000141", "R00000000142"}
        )
        self.assertEqual(len(set(results.all_inner_texts())), 2)
        expect(results.first).not_to_contain_text("10000007416")
        self.snap("ticket-lookup-narrow")
        self.p.locator('#ticketMatches [data-id="R00000000141"]').click()
        expect(self.p.locator("#sheet")).to_be_hidden()
        card = self.p.locator('.basket-card[data-bill="R00000000141"]')
        expect(card).to_be_focused()
        self.assertTrue(
            card.evaluate("""el => {
          const top = el.getBoundingClientRect().top;
          return top >= document.querySelector('.app-bar').getBoundingClientRect().bottom - 1 && top < innerHeight / 3;
        }""")
        )
        expect(selected).to_be_checked()
        expect(self.p.locator(".stats [aria-pressed=true]")).to_have_attribute("data-id", "pending")
        expect(self.p.locator("#printAction")).to_contain_text("已选 1 票")
        self.assertEqual(self.p.evaluate("calls"), [])
        self.snap("ticket-located-narrow")

    def test_located_ticket_stays_below_header_after_keyboard_closes(self):
        for width, height in ((390, 844), (860, 640)):
            with self.subTest(width=width):
                self.p.set_viewport_size({"width": width, "height": height})
                self.delivery_list()
                self.tap("locateTicket")
                self.p.set_viewport_size({"width": width, "height": 350})
                self.p.locator("#ticketQuery").fill("纸托盘")
                self.tap("jumpTicket")
                self.p.set_viewport_size({"width": width, "height": height})
                self.p.wait_for_function("""()=>{
                  const top=document.querySelector('.basket-card:focus')?.getBoundingClientRect().top;
                  return top>=document.querySelector('.app-bar').getBoundingClientRect().bottom && top<innerHeight/3;
                }""", timeout=1500)

    def test_changed_assignment_or_version_cannot_jump_to_stale_card(self):
        for change in ({"owner": "other"}, {"version": 9}):
            with self.subTest(change=change):
                self.delivery_list()
                self.tap("locateTicket")
                self.p.locator("#ticketQuery").fill("纸托盘")
                result = self.p.locator('#ticketMatches [data-id="R00000000141"]')
                expect(result).to_be_visible()
                self.p.evaluate("change => Object.assign(find('R00000000141'), change)", change)
                result.click()
                self.assertEqual(self.p.evaluate("window.scrollY"), 0)
                expect(self.p.locator('.basket-card[data-bill="R00000000141"]:focus')).to_have_count(0)
                self.assertEqual(self.p.evaluate("calls"), [])
                if self.p.locator("#sheet").is_visible():
                    self.tap("close")

    def test_reselecting_current_page_or_filter_keeps_checked_tickets(self):
        self.delivery_list()
        selected = self.p.locator("input[data-pick]").first
        selected.check()
        for button in ("nav [data-id=home]", ".stats [data-id=pending]"):
            self.p.evaluate("window.scrollTo(0, 1800)")
            self.p.locator(button).click()
            self.assertEqual(self.p.evaluate("window.scrollY"), 0)
            expect(selected).to_be_checked()
            expect(self.p.locator(".stats [aria-pressed=true]")).to_have_attribute("data-id", "pending")
        self.tap("details", 0)
        expect(self.p.locator("input[data-pick]:checked, [data-act=batch]")).to_have_count(0)
        self.tap("details", 1)
        expect(self.p.locator("[data-act=locateTicket]")).to_have_count(0)

    def test_sync_warning_is_visible_at_the_top_and_status_stays_in_header(self):
        self.delivery_list()
        self.p.evaluate("()=>{networkError='网络中断';render()}")
        warning = self.p.locator(".sync.warning")
        expect(warning).to_contain_text("网络中断")
        self.assertEqual(self.p.evaluate("window.scrollY"), 0)
        self.assertGreaterEqual(warning.bounding_box()["y"], self.p.locator(".app-bar").bounding_box()["height"])
        self.snap("delivery-offline")
        self.p.evaluate("window.scrollTo(0,1800)")
        expect(self.p.locator(".sync-error")).to_be_in_viewport()
        self.p.evaluate("()=>{networkError='';render()}")
        expect(self.p.locator(".sync.warning,.sync-error")).to_have_count(0)
        expect(self.p.locator(".sync-now .sync")).to_contain_text("同步")

    def test_empty_pickup_can_clear_search_without_changing_sign_filter(self):
        self.p.evaluate("""()=>{
          state.rows.forEach((r,i)=>r.signClass=i?'exempt':'due');
          go('pool');
        }""")
        self.tap("filter", 1)
        search = self.p.locator("#query")
        search.fill("没有这票")
        self.tap("clearQuery")
        expect(search).to_have_value("")
        expect(search).to_be_focused()
        expect(self.p.locator(".pool-filters [aria-pressed=true]")).to_have_attribute("data-id", "today")
        expect(self.p.locator(".pick-ticket")).to_have_count(1)

    def test_pickup_refresh_keeps_visible_ticket_when_earlier_rows_change(self):
        self.p.evaluate("""()=>{
          const row=demoRun().rows[0];
          state.rows=Array.from({length:46}, (_,i) => ({...row,no:'T'+(1001+i)}));
          Object.assign(state.rows[23], {signClass:'future',due:stationDay(2)+' 23:59'});
          go('pool');
        }""")
        self.p.evaluate("document.fonts.ready")
        card = self.p.locator('.pick-ticket[data-bill="T1024"]')
        card.evaluate("el => el.scrollIntoView({block:'start'})")
        top = card.bounding_box()["y"]
        for change in ("state.rows.unshift({...state.rows[0],no:'T1000'})", "state.rows.splice(0,3)"):
            self.p.evaluate("()=>{" + change + ";render()}")
            expect(card).to_contain_text("未到应签日")
            self.assertAlmostEqual(card.bounding_box()["y"], top, delta=2)
        self.snap("pickup-keep-visible-ticket")
