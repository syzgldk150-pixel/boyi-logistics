"""Exercise window changes on the driver's local practice data, without a station or printer."""

import unittest

from playwright.sync_api import expect

if __package__:
    from . import test_driver as base
else:
    import test_driver as base


PANE_SIZES = ((320, 640), (839, 900), (840, 479), (840, 480), (1200, 850), (390, 844))


class AdaptiveLayoutTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    setUp = base.DriverTests.setUp
    tearDown = base.DriverTests.tearDown
    tap = base.DriverTests.tap
    tab = base.DriverTests.tab
    snap = base.DriverTests.snap

    def rect(self, selector):
        return self.p.locator(selector).first.evaluate("el => el.getBoundingClientRect().toJSON()")

    def test_navigation_uses_the_window_width(self):
        self.p.evaluate("""()=>{
          Object.assign(state.rows[0], {signClass:'future',due:stationDay(1)+' 23:59'});
          render();
        }""")
        buttons = self.p.locator("nav button")
        for width in (320, 390, 599, 600, 667, 839, 840, 1200, 1600):
            with self.subTest(width=width):
                height = 375 if width == 667 else 844
                self.p.set_viewport_size({"width": width, "height": height})
                self.snap(f"navigation-{width}")
                expect(self.p.locator("#cards .pick-ticket").first).to_contain_text("未到应签日")
                expect(buttons).to_have_text(["接单", "送货", "路线", "我的"])
                expect(self.p.locator("nav [aria-current=page]")).to_have_text("接单")
                self.assertTrue(
                    buttons.evaluate_all("items => items.every(b => b.offsetHeight >= 48 && b.offsetWidth >= 48)")
                )
                first, last = self.rect("nav button"), self.rect("nav button:last-child")
                self.assertLessEqual(last["bottom"], height)
                if width < 600:
                    self.assertLessEqual(first["right"], last["left"])
                    self.assertAlmostEqual(self.rect("nav")["bottom"], height, delta=1)
                else:
                    self.assertLessEqual(first["bottom"], last["top"])
                    self.assertLessEqual(self.rect("nav")["right"], self.rect(".pool-tools")["left"])

    def check_panes(self, width, height, tools, tickets, active):
        self.p.set_viewport_size({"width": width, "height": height})
        self.snap(f"{active}-{width}x{height}")
        expect(self.p.locator("nav [aria-current=page]")).to_have_attribute("data-id", active)
        controls, content = self.rect(tools), self.rect(tickets)
        if width >= 840 and height >= 480:
            self.assertLessEqual(controls["right"], content["left"])
        else:
            self.assertLessEqual(controls["bottom"], content["top"])

    def test_pickup_keeps_filter_and_search_when_panes_change(self):
        self.p.evaluate("""()=>{
          Object.assign(state.rows[0], {signClass:'due', due:stationDay(-7)+' 23:59'});
          render();
        }""")
        self.tap("filter", 1)
        self.p.locator("#query").fill("6832")
        for width, height in PANE_SIZES:
            with self.subTest(width=width, height=height):
                self.check_panes(width, height, ".pool-tools", "#cards", "pool")
                expect(self.p.locator("#query")).to_have_value("6832")
                expect(self.p.locator(".pool-filters [aria-pressed=true]")).to_have_attribute("data-id", "today")
                expect(self.p.locator("#cards .pick-ticket")).to_have_count(1)

        self.p.set_viewport_size({"width": 320, "height": 640})
        self.assertLessEqual(self.rect(".driver-tools")["bottom"], self.rect("nav")["top"])

    def test_route_tools_and_stops_reflow_without_reordering(self):
        self.p.evaluate("state.rows.forEach(r => r.owner='me')")
        self.tab("route")
        stops = self.p.locator(".route-stop h3")
        expected = stops.all_text_contents()
        self.assertGreater(len(expected), 1)
        for width, height in ((390, 844), (840, 600), (1200, 800), (667, 375)):
            with self.subTest(width=width, height=height):
                self.check_panes(width, height, ".trip-box", ".route-stop", "route")
                expect(stops).to_have_text(expected)

    def test_delivery_keeps_selection_and_print_action_reachable(self):
        self.p.evaluate("state.rows.forEach(r => r.owner='me')")
        self.tab("home")
        self.tap("details", 2)
        self.p.locator("input[data-pick]").first.check()
        batch = self.p.locator("#printAction [data-act=batch]")
        for width, height in PANE_SIZES:
            with self.subTest(width=width, height=height):
                self.check_panes(width, height, ".overview", ".basket-card", "home")
                expect(self.p.locator("input[data-pick]:checked")).to_have_count(1)
                expect(self.p.locator(".stats [aria-pressed=true]")).to_have_attribute("data-id", "pending")
                expect(batch).to_be_in_viewport(ratio=1)
                self.assertTrue(
                    batch.evaluate("""button => {
                      const r = button.getBoundingClientRect();
                      return button.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
                    }""")
                )

    def test_open_sheet_moves_from_bottom_to_center(self):
        self.tap("login")
        for width in (390, 600, 840, 320):
            with self.subTest(width=width):
                self.p.set_viewport_size({"width": width, "height": 800})
                self.snap(f"login-sheet-{width}")
                sheet = self.rect("#sheet")
                if width < 600:
                    self.assertLessEqual(0, 800 - sheet["bottom"])
                    self.assertLessEqual(800 - sheet["bottom"], 24)
                else:
                    self.assertAlmostEqual(sheet["x"] + sheet["width"] / 2, width / 2, delta=1)
                    self.assertAlmostEqual(sheet["y"] + sheet["height"] / 2, 400, delta=1)
