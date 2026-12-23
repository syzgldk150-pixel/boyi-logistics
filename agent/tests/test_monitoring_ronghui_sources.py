"""Synthetic contracts for Ronghui notices and received work orders."""

import unittest
from unittest.mock import Mock, patch

import datetime as dt

from agent.tms_runtime import monitoring, monitoring_ronghui as source, monitoring_window
from agent.tms_runtime.errors import TMSAuthStateError


class Response:
    def __init__(self, payload=None, status_code=200, text=""):
        self.payload = payload
        self.status_code = status_code
        self.text = text
        self.headers = {}

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("synthetic-http-error")


def work_order(**kwargs):
    return {
        "WORK_ORDER_CODE": "SYNTHETIC-ORDER", "WORK_CONTENT": "<p>虚构工单正文</p>",
        "WORK_NAME": "测试工单", "WORK_STATE": "待责任方响应",
        "REGISTER_DATE": "2026-10-14 09:00:00", "FIRST_RESPONSE_END_DATE": "2026-10-15 09:00:00",
        "BILL_CODE": "SYNTHETIC-WAYBILL", "RESPONSIBLE_PARTY": "邵阳操作场", **kwargs,
    }


SITE = {"default": ("邵阳操作场", "739010002", "分拨中心"), "price_default": ("邵阳大祥站", "7390101", "一级网点"),
        "daxiang_s": ("邵阳大祥S站", "7390102", "一级网点"), "self_pickup_problem_upload": ("邵阳自提部", "7390103", "一级网点")}
ONE = (("price_default", "大祥站账号", "price_default"),)


def complaint(**kwargs):
    return {"EXCEPTION_ID": "SYNTHETIC-EXC", "BILL_CODE": "SYNTHETIC-WAYBILL", "EXCEPTION_TYPE": "货物破损",
            "STATUS": "待审核", "ARBITRATE_STATUS": None, "EXCEPTION_SITE": "虚构投诉站", "REGISTER_SITE": "虚构投诉站",
            "EXCEPTIONSITE_SIDE": "邵阳大祥站", "EXCEPTION_DATE": "2026-10-14 09:00:00", "REMARK": "虚构投诉内容", **kwargs}


def appeal(**kwargs):
    return {"EXCEPTION_ID": "SYNTHETIC-EXC", "CREATE_DATE": "2026-10-14 10:00:00", "COMPLAINT_STATUS": "待审核",
            "APPEAL_SITE": "邵阳大祥站", "CREATE_SITE": "邵阳大祥站", "APPEAL_CONTENT": "虚构申诉", "PROCESS_TYPE": "差错处理",
            "BILL_CODE": "SYNTHETIC-WAYBILL", **kwargs}


def pickup(**kwargs):
    return {"TX_LOGISTIC_ID": "SYNTHETIC-ORDER-1", "BILL_CODE": "", "STATUS": "4", "SEND_NAME": "虚构寄件人",
            "CREATE_DATE": "2026-10-14 11:00:00", **kwargs}


def problem(external_id="P-1", reply="", **raw):
    return {"external_id": external_id, "waybill_no": "SYNTHETIC-WAYBILL", "problem_type": "催查/加急件",
            "problem_text": "虚构问题件", "reply_text": reply, "registered_at": "2026-10-14 08:00:00",
            "registration_saved_at": "", "updated_at": "",
            "raw": {"REGISTER_SITE": "虚构发布站", "SEND_SITE": "邵阳大祥站", **raw}}


class RonghuiSourcesTests(unittest.TestCase):
    """Synthetic Ronghui accounts: each profile has its own Mock session and login site."""

    def setUp(self):
        self.sessions = {profile: Mock(name=profile) for profile in SITE}
        self.data = {profile: {} for profile in SITE}
        for profile, current in self.sessions.items():
            current.post.side_effect = self._poster(profile)
        self.context = {"url": source.HOME, "authentication_key": "synthetic-key", "page_id": "synthetic-page"}
        self.missing_menus = {}
        self.resolver = self.patch(source, "_context", side_effect=self._resolve)
        self.patch(source, "_read_user_info_cookie", side_effect=self._user_info)
        self.problems = self.patch(source, "_ronghui_query", side_effect=self._problems)
        self.patch(monitoring_window, "today", return_value=dt.date(2026, 10, 15))
        self.failing_open = {}
        self.current = self.sessions["price_default"]

    def patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def open(self, profile):
        if profile in self.failing_open:
            raise self.failing_open[profile]
        return self.sessions[profile]

    def _user_info(self, current):
        profile = next(name for name, value in self.sessions.items() if value is current)
        site, code, kind = SITE[profile]
        return {"loginSiteName": site, "loginSiteCode": code, "loginSiteType": kind}

    def _resolve(self, current, menu):
        profile = next(name for name, value in self.sessions.items() if value is current)
        if menu in self.missing_menus.get(profile, ()):
            raise source.MenuMissing(f"账号菜单里没有融辉“{menu}”页面。")
        return self.context

    def _problems(self, current, params):
        profile = next(name for name, value in self.sessions.items() if value is current)
        rows = self.data[profile].get("problems", [])
        # The real _ronghui_query drops the operations yard's subordinate-site problems (shared rule).
        from shared.customer_problem_policy import operation_center_problem_included

        login_site = "邵阳操作场" if profile == "default" else ""
        kept = [row for row in rows if operation_center_problem_included(row.get("raw") or {}, login_site=login_site)]
        return {"ok": True, "rows": kept, "stats": {"total": len(rows), "returned": len(kept)}}

    def _poster(self, profile):
        def post(url, params, data, **kwargs):
            table = self.data[profile]
            call_id = params["id"]
            if "post" in table:
                return table["post"](url, params, data, **kwargs)
            if call_id == "FIND_TAB_NOTICE_NOT_SEE":
                return Response(table.get("notices", []))
            if call_id == "FIND_TAB_WORK_ORDER":
                rows = table.get("work", {}).get(data["WORK_STATE"], [])
                start = data["pageIndex"] * data["pageSize"]
                return Response({"data": rows[start:start + data["pageSize"]], "total": len(rows)})
            if call_id == "FIND_TAB_WORK_ORDER_DETAILS":
                if data["WORK_ORDER_CODE"] in table.get("failing_history", ()):
                    return Response(status_code=500)
                entries = table.get("history", {}).get(data["WORK_ORDER_CODE"], [])
                return Response({"data": entries, "total": len(entries)})
            key = {"FIND_TAB_EXCEPTION_SIDE": "against", "FIND_TAB_EXCEPTION_REGISTER_CS": "filed",
                   "FIND_TAB_EXCEPTION_APPEAL": "appeals", "FIND_TAB_UNITE_ORDERS_DQJ": "pickups",
                   "FIND_TAB_UNITE_ORDERS": "orders"}.get(call_id)
            if key:
                rows = table.get(key, [])
                start = data["pageIndex"] * data["pageSize"]
                return Response({"data": rows[start:start + data["pageSize"]], "total": len(rows)})
            raise AssertionError(call_id)
        return post

    def route(self, work=None, notices=None, history=None, failing_history=(), profile="price_default"):
        self.data[profile].update(work=work or {}, notices=notices or [], history=history or {},
                                  failing_history=set(failing_history))

    def calls(self, call_id, profile="price_default"):
        return [call for call in self.sessions[profile].post.call_args_list if call.kwargs["params"]["id"] == call_id]

    def categories(self, accounts=ONE):
        return {item["category_id"]: item for item in source.collect_categories(self.open, accounts=accounts)}

    def items(self, category_id, page=1, size=20, accounts=ONE):
        return source.collect_items(self.open, category_id, page, size, accounts=accounts)

    # -- 收到工单 --------------------------------------------------------------------------

    def test_categories_cover_dashboard_sources_and_query_received_states(self):
        self.route(work={
            "2": [work_order(WORK_ORDER_CODE=f"R-{index}", RESPONSIBLE_PARTY="邵阳大祥站") for index in range(2)],
            "3": [work_order(WORK_STATE="待责任方处理", WORK_ORDER_CODE="R-3")],
        })
        result = self.categories()
        self.assertEqual([key for key in source.SOURCES if key not in {"ronghui:complaints_filed", "ronghui:appeals"}], list(result))
        self.assertEqual(2, result["ronghui:work_response"]["count"])
        self.assertEqual(1, result["ronghui:work_processing"]["count"])
        self.assertIn("最近3天", result["ronghui:work_response"]["message"])
        for call, state in zip(self.calls("FIND_TAB_WORK_ORDER"), ("2", "3")):
            self.assertEqual({
                "ZRF": 1, "IS_DEL1": 1, "WORK_STATE": state,
                "ORDER_BY_CREATE_DATE": "ORDER_BY_DATE", "pageIndex": 0, "pageSize": source.WORK_FETCH_PAGE_SIZE,
            }, call.kwargs["data"])
            self.assertFalse(call.kwargs["allow_redirects"])
        self.sessions["price_default"].close.assert_called_once()

    def test_only_recent_activity_is_shown(self):
        old = "2026-10-01 09:00:00"
        self.route(work={"2": [
            work_order(WORK_ORDER_CODE="OLD", REGISTER_DATE=old),
            work_order(WORK_ORDER_CODE="OLD-URGED", REGISTER_DATE=old),
            work_order(WORK_ORDER_CODE="NEW", REGISTER_DATE="2026-10-13 00:00:00"),
            work_order(WORK_ORDER_CODE="OLD-UNKNOWN", REGISTER_DATE=old),
        ]}, history={
            "OLD": [{"WORK_ORDER_CODE": "OLD", "HANDLE_DATE": "2026-10-02 10:00:00", "HANDLE_CONTENT": "旧回复"}],
            "OLD-URGED": [{"WORK_ORDER_CODE": "OLD-URGED", "HANDLE_DATE": "2026-10-15 08:00:00",
                           "HANDLE_STATE": "催工单", "HANDLE_CONTENT": "再次催单"}],
        }, failing_history={"OLD-UNKNOWN"})
        result = self.items("ronghui:work_response")
        self.assertEqual(["OLD-URGED", "NEW", "OLD-UNKNOWN"], [item["id"] for item in result["items"]])
        self.assertEqual("2026-10-15 08:00:00", result["items"][0]["occurred_at"])
        self.assertEqual("partial", result["status"])
        self.assertIn("暂时读取失败", result["items"][2]["content"])
        self.assertNotIn("partial", result["items"][0])

    def test_finished_orders_are_hidden_but_unknown_state_is_failure(self):
        self.route(work={"2": [work_order(WORK_STATE="已完结")],
                         "3": [work_order(WORK_STATE="待受理", WORK_ORDER_CODE="X")]})
        result = self.categories()
        self.assertEqual(0, result["ronghui:work_response"]["count"])
        self.assertEqual("error", result["ronghui:work_processing"]["status"])
        self.assertIsNone(result["ronghui:work_processing"]["count"])

    def test_case_search_uses_the_chosen_range_states_and_keyword(self):
        """投诉/仲裁页（用户 2026-12-02）：与消息中心同一读取，按所选日期、状态和单号查。"""
        self.data["default"]["against"] = [
            complaint(EXCEPTION_ID="C-open", EXCEPTION_DATE="2026-09-20 09:00:00"),
            complaint(EXCEPTION_ID="C-done", STATUS="已审核", BILL_CODE="SYN-DONE", EXCEPTION_DATE="2026-09-21 09:00:00"),
            complaint(EXCEPTION_ID="C-old", STATUS="已审核", EXCEPTION_DATE="2026-08-01 09:00:00"),
            complaint(EXCEPTION_ID="C-other", EXCEPTIONSITE_SIDE="邵阳隆回站", EXCEPTION_SITE="邵阳操作场",
                      BILL_CODE="SYN-DONE", EXCEPTION_DATE="2026-09-21 09:00:00"),
        ]
        self.data["price_default"]["appeals"] = [
            appeal(EXCEPTION_ID="A-done", COMPLAINT_STATUS="已处理", CREATE_DATE="2026-09-22 10:00:00")]
        query = monitoring_window.CaseQuery(dt.date(2026, 9, 15), dt.date(2026, 9, 30), open_only=False)
        result = source.search_cases(self.open, ["ronghui:complaints_against", "ronghui:appeals"], query)
        self.assertEqual([], result["failures"])
        self.assertEqual({"C-open", "C-done", "A-done:2026-09-22 10:00:00"}, {item["id"] for item in result["items"]})
        self.assertEqual({"ronghui"}, {item["system"] for item in result["items"]})
        call = self.calls("FIND_TAB_EXCEPTION_SIDE", "default")[-1]
        self.assertIn("2026/09/15 00:00:00", call.kwargs["data"]["EXCEPTION_DATE"])
        open_only = monitoring_window.CaseQuery(dt.date(2026, 9, 15), dt.date(2026, 9, 30), keyword="syn-done")
        self.assertEqual([], source.search_cases(self.open, ["ronghui:complaints_against"], open_only)["items"])
        keyword = monitoring_window.CaseQuery(dt.date(2026, 9, 15), dt.date(2026, 9, 30), keyword="syn-done", open_only=False)
        self.assertEqual(["C-done"], [item["id"] for item in
                                      source.search_cases(self.open, ["ronghui:complaints_against"], keyword)["items"]])
        with self.assertRaises(ValueError):
            monitoring_window.CaseQuery(dt.date(2026, 9, 1), dt.date(2026, 10, 2))

    def test_center_account_keeps_only_operations_yard_records(self):
        """操作场工单、申诉沿用原范围，问题件只留其他网点发给操作场的。"""
        center = (("default", "操作场账号", "ronghui_default"),)
        parties = [("邵阳操作场", "虚构发起站"), ("邵阳大祥站", "邵阳操作场"), ("邵阳隆回站", "虚构发起站")]
        self.route(work={"2": [work_order(WORK_ORDER_CODE=f"W-{index}", RESPONSIBLE_PARTY=party, REGISTER_SITE=sponsor)
                               for index, (party, sponsor) in enumerate(parties)]}, profile="default")
        self.data["default"].update(
            problems=[problem("P-own", SEND_SITE="邵阳操作场"), problem("P-other", SEND_SITE="邵阳隆回站"),
                      problem("P-sent", REGISTER_SITE="邵阳操作场", SEND_SITE="虚构站")],
            against=[complaint(EXCEPTION_ID="C-own", EXCEPTIONSITE_SIDE="邵阳操作场"),
                     complaint(EXCEPTION_ID="C-other", EXCEPTIONSITE_SIDE="邵阳隆回站")],
            appeals=[appeal(EXCEPTION_ID="A-own", APPEAL_SITE="邵阳操作场", CREATE_SITE="邵阳操作场"),
                     appeal(EXCEPTION_ID="A-other", APPEAL_SITE="邵阳武冈站", CREATE_SITE="邵阳武冈站")])
        result = self.categories(center)
        self.assertEqual(2, result["ronghui:work_response"]["count"])
        self.assertEqual(1, result["ronghui:problems"]["count"])
        self.assertEqual(["P-own"], [row["id"] for row in self.items("ronghui:problems", accounts=center)["items"]])
        self.assertEqual(1, result["ronghui:complaints_against"]["count"])
        cases = source.search_cases(self.open, ["ronghui:appeals"], monitoring_window.CaseQuery.recent(), accounts=center)
        self.assertEqual(["A-own:2026-10-14 10:00:00"], [row["id"] for row in cases["items"]])
        self.assertIn("操作场", result["ronghui:problems"]["message"])
        self.assertEqual({"W-0", "W-1"}, {item["id"] for item in self.items("ronghui:work_response", accounts=center)["items"]})

    def test_site_accounts_keep_the_original_page_results(self):
        self.route(work={"2": [work_order(WORK_ORDER_CODE="W-1", RESPONSIBLE_PARTY="邵阳武冈站")]})
        self.assertEqual(1, self.categories()["ronghui:work_response"]["count"])

    def test_missing_responsible_party_field_fails_closed(self):
        row = work_order()
        row.pop("RESPONSIBLE_PARTY")
        self.route(work={"2": [row]})
        with self.assertRaises(source.RonghuiMonitoringError):
            self.items("ronghui:work_response")

    def test_all_pages_are_read_before_filtering(self):
        size = source.WORK_FETCH_PAGE_SIZE
        rows = [work_order(WORK_ORDER_CODE=f"P1-{index}", RESPONSIBLE_PARTY="邵阳洞口站") for index in range(size)]
        rows.append(work_order(WORK_ORDER_CODE="P2"))
        self.route(work={"2": rows}, profile="default")
        account = source.Account("default", "操作场账号", self.sessions["default"], site="邵阳操作场")
        result = source._own_work_orders(account, self.context, "2")
        self.assertEqual(["P2"], [row["WORK_ORDER_CODE"] for row in result])
        self.assertEqual(1, self.calls("FIND_TAB_WORK_ORDER", "default")[1].kwargs["data"]["pageIndex"])

    def test_work_order_body_and_history_are_text_only_read_queries(self):
        self.route(work={"2": [work_order()]}, history={"SYNTHETIC-ORDER": [{
            "GUID": "synthetic-reply", "WORK_ORDER_CODE": "SYNTHETIC-ORDER",
            "HANDLE_DATE": "2026-10-14 12:00:00", "HANDLE_STATE": "测试处理",
            "HANDLE_CONTENT": "<script>bad()</script><p>虚构回复内容 &amp; 提醒</p>",
        }]})
        result = self.items("ronghui:work_response")
        self.assertEqual("ok", result["status"])
        item = result["items"][0]
        self.assertEqual("2026-10-14 12:00:00", item["occurred_at"])
        self.assertEqual("融辉 · 收到工单 · 待响应 · 邵阳大祥站", item["source_label"])
        for text in ("虚构工单正文", "虚构回复内容 & 提醒", "原系统未提供未读标识", "响应截止"):
            self.assertIn(text, item["content"])
        self.assertNotIn("bad()", item["content"])
        for call in self.current.post.call_args_list:
            self.assertIn("/dataQuery/findPageByCallId", call.args[0])
        self.assertEqual(1, len(self.calls("FIND_TAB_WORK_ORDER_DETAILS")))

    def test_missing_body_and_changed_state_stop_list_projection(self):
        for row in (work_order(WORK_STATE="待受理"), {"WORK_ORDER_CODE": "SYNTHETIC-ORDER", "WORK_STATE": "待责任方响应"}):
            with self.subTest(row=row):
                self.route(work={"2": [row]})
                with self.assertRaises(source.RonghuiMonitoringError):
                    self.items("ronghui:work_response")

    def test_duplicate_ids_within_one_account_fail_instead_of_double_counting(self):
        self.route(work={"2": [work_order(), work_order()]})
        with self.assertRaises(source.RonghuiMonitoringError):
            self.items("ronghui:work_response")

    def test_history_failure_keeps_verified_main_body_with_partial_status(self):
        self.route(work={"2": [work_order()]}, failing_history={"SYNTHETIC-ORDER"})
        result = self.items("ronghui:work_response")
        self.assertEqual("partial", result["status"])
        self.assertIn("虚构工单正文", result["items"][0]["content"])
        self.assertIn("暂时读取失败", result["items"][0]["content"])

    def test_history_from_other_work_order_is_not_displayed(self):
        self.route(work={"2": [work_order()]}, history={"SYNTHETIC-ORDER": [{
            "GUID": "synthetic-foreign", "WORK_ORDER_CODE": "OTHER-SYNTHETIC-ORDER",
            "HANDLE_DATE": "2026-10-14 12:00:00", "HANDLE_CONTENT": "不属于当前工单的虚构内容",
        }]})
        result = self.items("ronghui:work_response")
        self.assertEqual("partial", result["status"])
        self.assertNotIn("不属于当前工单", str(result))

    def test_empty_and_out_of_range_pages_remain_empty(self):
        for total, page in ((0, 1), (2, 2)):
            with self.subTest(total=total, page=page):
                self.route(work={"2": [work_order(WORK_ORDER_CODE=f"R-{index}") for index in range(total)]})
                result = self.items("ronghui:work_response", page)
                self.assertEqual("ok", result["status"])
                self.assertEqual([], result["items"])
                self.assertFalse(result["has_more"])

    def test_redirect_and_login_html_are_auth_failures(self):
        for response in (Response(status_code=302),
                         Response(ValueError(), text='<html><title>用户登录</title><form action="/system/login">')):
            with self.subTest(status=response.status_code):
                self.data["price_default"]["post"] = lambda *args, response=response, **kwargs: response
                with self.assertRaises(TMSAuthStateError):
                    self.items("ronghui:work_response")

    def test_pagination_inputs_are_bounded_before_queries(self):
        for page, size in ((0, 20), (1, 21), (1, 0)):
            with self.subTest(page=page, size=size):
                self.current.post.reset_mock()
                with self.assertRaises((ValueError, source.RonghuiMonitoringError)):
                    self.items("ronghui:work_response", page, size)
                self.current.post.assert_not_called()

    def test_source_ignoring_page_size_or_total_is_rejected(self):
        oversize = [work_order(WORK_ORDER_CODE=f"S-{index}") for index in range(source.WORK_FETCH_PAGE_SIZE + 1)]
        for payload in ({"data": oversize, "total": len(oversize)}, {"data": [], "total": 5}):
            with self.subTest(total=payload["total"]):
                self.data["price_default"]["post"] = lambda *args, payload=payload, **kwargs: Response(payload)
                with self.assertRaises(source.RonghuiMonitoringError):
                    self.items("ronghui:work_response")

    # -- 公告 --------------------------------------------------------------------------------

    def test_announcements_sort_then_paginate_and_include_all_content_columns(self):
        self.route(notices=[
            {"GUID": "older", "TITLE": "旧公告", "CONTENT": "一", "NOTICE_DATETIME": "2026-10-13 08:00:00"},
            {"GUID": "newer", "TITLE": "新公告", "CONTENT": "<p>正文</p>", "CONTENT1": "补充一", "CONTENT2": "补充二",
             "NOTICE_DATETIME": "2026-10-14 08:00:00"},
        ])
        first = self.items("ronghui:announcements", 1, 1)
        self.assertEqual(2, first["total"])
        self.assertTrue(first["has_more"])
        self.assertEqual("newer", first["items"][0]["id"])
        self.assertEqual("正文\n补充一\n补充二", first["items"][0]["content"])
        self.assertEqual("older", self.items("ronghui:announcements", 2, 1)["items"][0]["id"])

    def test_problem_notice_without_content_column_shows_summary(self):
        self.route(notices=[{
            "GUID": "notice-1", "TITLE": "问题件:SYNTHETIC-WAYBILL", "NOTICE_DATETIME": "2026-10-15 08:00:00",
            "NOTICE_NAME_TEXT": "问题件", "SEND_SITE": "虚构网点", "PERSON": "虚构网点(管理员)", "BILL_CODE": "SYNTHETIC-WAYBILL",
        }])
        result = self.items("ronghui:announcements")
        self.assertEqual("类型：问题件\n发送网点：虚构网点\n发送人：虚构网点(管理员)\n运单号：SYNTHETIC-WAYBILL",
                         result["items"][0]["content"])
        self.route(notices=[{"TITLE": "缺编号", "NOTICE_DATETIME": "2026-10-15 08:00:00"}])
        with self.assertRaises(source.RonghuiMonitoringError):
            self.items("ronghui:announcements")

    def test_old_announcements_are_hidden(self):
        self.route(notices=[
            {"GUID": "old", "TITLE": "旧公告", "CONTENT": "一", "NOTICE_DATETIME": "2026-10-12 23:59:59"},
            {"GUID": "new", "TITLE": "新公告", "CONTENT": "二", "NOTICE_DATETIME": "2026-10-13 00:00:00"},
        ])
        self.assertEqual(["new"], [item["id"] for item in self.items("ronghui:announcements")["items"]])
        self.assertEqual(1, self.categories()["ronghui:announcements"]["count"])

    # -- 收到问题件 ----------------------------------------------------------------------------

    def test_overview_excludes_center_published_problems_across_accounts_before_paging(self):
        category = "ronghui:problems"
        sent = problem("P-sent", REGISTER_SITE=" 邵阳操作场 ", SEND_SITE="邵阳洞口站")
        self.data["default"]["problems"] = [
            sent, problem("P-self", REGISTER_SITE="邵阳操作场", SEND_SITE="邵阳操作场"),
            problem("P-incoming", SEND_SITE="邵阳操作场"),
        ]
        self.data["price_default"]["problems"] = [
            sent, problem("P-similar", REGISTER_SITE="邵阳操作场分部"),
        ]
        self.data["daxiang_s"]["problems"] = [problem("P-branch", REGISTER_SITE="邵阳操作场", SEND_SITE="邵阳大祥S站")]
        first_pages = {}
        categories = {row["category_id"]: row for row in source.collect_categories(self.open, first_pages=first_pages)}
        self.assertEqual(2, categories[category]["count"])
        self.assertEqual(2, first_pages[category]["total"])
        self.assertEqual({"P-incoming", "P-similar"}, {item["id"] for item in first_pages[category]["items"]})
        pages = [self.items(category, page=i, size=1, accounts=source.ACCOUNTS) for i in (1, 2)]
        self.assertEqual([True, False], [p["has_more"] for p in pages])
        self.assertEqual({"P-incoming", "P-similar"}, {p["items"][0]["id"] for p in pages})
        self.data["price_default"]["problems"] = [sent]
        self.assertEqual(0, self.categories()[category]["count"])

    def test_missing_problem_publisher_is_unknown(self):
        self.data["price_default"]["problems"] = [problem(REGISTER_SITE=" ")]
        result = self.categories()["ronghui:problems"]
        self.assertIsNone(result["count"])
        self.assertIn("缺少发布网点", result["message"])

    def test_received_problems_keep_recent_rules_and_reply_form(self):
        self.data["price_default"]["problems"] = [
            problem("P-open"), problem("P-replied", reply="已联系"),
            problem("P-old") | {"registered_at": "2026-10-01 08:00:00"},
        ]
        result = self.items("ronghui:problems")
        self.assertEqual(["P-open"], [item["id"] for item in result["items"]])
        self.assertEqual("未回复", result["items"][0]["status_label"])
        self.assertIn("通知网点：邵阳大祥站", result["items"][0]["content"])
        reply = dict(result["items"][0]["reply"])
        form = reply.pop("form")
        self.assertEqual({"platform": "ronghui", "account_id": "price_default", "external_id": "P-open",
                          "source_direction": "received", "waybill_no": "SYNTHETIC-WAYBILL", "status": "",
                          "registered_at": "2026-10-14 08:00:00"}, reply)
        # The reply form the original page would show, from shared/problem_reply_rules.py (通知网点 = this account).
        self.assertEqual(("ronghui", "", False, []), (form["platform"], form["blocked"], form["self_pick"], form["return_opinions"]))
        self.assertEqual(["2026-10-15", "2026-10-16"], form["pickup_days"])
        params = self.problems.call_args.args[1]
        self.assertEqual({"direction": "received", "date_from": "2026-09-16", "date_to": "2026-10-15", "page": 1,
                          "page_size": source.FETCH_PAGE_SIZE, "LOGIN_SITE_CODE": "7390101"}, params["filters"])

    def test_problem_backlog_uses_reply_status_and_deduplicates_before_counting_and_paging(self):
        category = "ronghui:problems"
        waiting = {"registered_at": "2026-09-16 00:00:00", "status": "待回复"}
        oldest = problem("P-day30", SEND_SITE="邵阳操作场") | waiting
        self.data["default"]["problems"] = [oldest]
        self.data["price_default"]["problems"] = [
            oldest, problem("P-recent") | {"status": "未回复"},
            problem("P-day31") | {**waiting, "registered_at": "2026-09-15 23:59:59"},
            problem("P-done") | {**waiting, "status": "已处理"},
            problem("P-replied", reply="已联系") | waiting,
            problem("P-count", REPLY_COUNT=1) | waiting,
            problem("P-center", REGISTER_SITE="邵阳操作场") | waiting,
        ]
        first_pages = {}
        counts = {row["category_id"]: row for row in source.collect_categories(self.open, first_pages=first_pages)}
        self.assertEqual(2, counts[category]["count"])
        self.assertIn("30天", counts[category]["message"])
        self.assertEqual(["P-recent", "P-day30"], [item["id"] for item in first_pages[category]["items"]])
        second = self.items(category, page=2, size=1, accounts=source.ACCOUNTS)
        self.assertEqual((2, False), (second["total"], second["has_more"]))
        self.assertEqual("P-day30", second["items"][0]["reply"]["external_id"])
        self.assertEqual("ronghui_default", second["items"][0]["reply"]["account_id"])

    # -- 投诉、申诉、代取件 --------------------------------------------------------------------

    def test_complaints_follow_the_open_status_rule_and_page_parameters(self):
        """用户 2026-11-27：投诉状态“待审核”，或仲裁状态“待审核/待复审”才算未完结。"""
        self.data["default"]["against"] = [
            complaint(EXCEPTION_ID="C-1"), complaint(EXCEPTION_ID="C-2", STATUS="审核通过", ARBITRATE_STATUS="待复审"),
            complaint(EXCEPTION_ID="C-3", STATUS="审核通过", ARBITRATE_STATUS="待审核"),
            complaint(EXCEPTION_ID="C-4", STATUS="已理赔", ARBITRATE_STATUS="待理赔"),
            complaint(EXCEPTION_ID="C-5", STATUS="取消投诉"),
            complaint(EXCEPTION_ID="C-6", EXCEPTION_DATE="2026-10-01 00:00:00"),
        ]
        result = self.items("ronghui:complaints_against", accounts=source.ACCOUNTS)
        self.assertEqual({"C-1", "C-2", "C-3"}, {item["id"] for item in result["items"]})
        self.assertIn("被投诉方：邵阳大祥站", result["items"][0]["content"])
        data = self.calls("FIND_TAB_EXCEPTION_SIDE", "default")[0].kwargs["data"]
        self.assertEqual(SITE["default"][1], data["CURRENT_LOGIN_SITE"])
        self.assertEqual(SITE["default"][1], data["LOGIN_SITE_CODE"])
        self.assertEqual("EXCEPTION_DATE", data["searchDateType"])
        self.assertEqual('{"start":"2026/09/15 00:00:00","end":"2026/10/15 23:59:59"}', data["EXCEPTION_DATE"])

    def test_filed_complaints_and_appeals_are_only_read_on_the_cases_page(self):
        keys = ["ronghui:complaints_filed", "ronghui:appeals"]
        self.data["price_default"]["filed"] = [
            complaint(EXCEPTION_ID="F-1", EXCEPTION_SITE="邵阳大祥站", EXCEPTIONSITE_SIDE="邵阳隆回站",
                      ARBITRATE_STATUS="待复审", STATUS=None)]
        self.data["daxiang_s"]["appeals"] = [appeal(EXCEPTION_ID="A-1", APPEAL_SITE="邵阳大祥S站", CREATE_SITE="邵阳大祥S站")]
        pages = {}
        summary = source.collect_categories(self.open, first_pages=pages)
        self.assertTrue(set(keys).isdisjoint(row["category_id"] for row in summary))
        self.assertTrue(set(keys).isdisjoint(pages))
        against = next(row for row in summary if row["category_id"] == "ronghui:complaints_against")
        specs = against["actions"]["specs"]
        self.assertCountEqual([("complaint_filed", "create"), ("appeal", "create")],
                              [(spec["kind"], spec["operation"]) for spec in specs])
        for spec in specs:
            self.assertEqual([[account_id, label] for _, label, account_id in source.ACCOUNTS], spec["account_options"])
        for profile in SITE:
            self.assertFalse(self.calls("FIND_TAB_EXCEPTION_REGISTER_CS", profile))
            self.assertFalse(self.calls("FIND_TAB_EXCEPTION_APPEAL", profile))
        opened = Mock(side_effect=self.open)
        for key in keys:
            with self.assertRaises(source.RonghuiMonitoringError):
                source.collect_items(opened, key, 1)
        opened.assert_not_called()
        result = source.search_cases(self.open, keys, monitoring_window.CaseQuery.recent())
        self.assertFalse(result["failures"])
        self.assertEqual({"F-1", "A-1:2026-10-14 10:00:00"}, {item["id"] for item in result["items"]})
        for profile in SITE:
            self.assertEqual(1, len(self.calls("FIND_TAB_EXCEPTION_REGISTER_CS", profile)))
            self.assertEqual(1, len(self.calls("FIND_TAB_EXCEPTION_APPEAL", profile)))

    def test_against_only_reads_center_and_routes_actions_to_the_accused_site(self):
        key = "ronghui:complaints_against"
        expected = {profile: account_id for profile, _, account_id in source.ACCOUNTS}
        self.data["default"]["against"] = [
            complaint(EXCEPTION_ID=profile, EXCEPTIONSITE_SIDE=site,
                      EXCEPTION_SITE="邵阳自提部" if profile == "price_default" else "虚构投诉站")
            for profile, (site, _, _) in SITE.items()
        ] + [
            complaint(EXCEPTION_ID="other", EXCEPTIONSITE_SIDE="邵阳隆回站", EXCEPTION_SITE="邵阳操作场", REGISTER_SITE="邵阳操作场"),
            complaint(EXCEPTION_ID="similar", EXCEPTIONSITE_SIDE="邵阳大祥站分部"),
        ]
        self.data["price_default"]["against"] = [complaint(EXCEPTION_ID="branch")]
        pages = {}
        summary = {row["category_id"]: row for row in source.collect_categories(self.open, first_pages=pages)}
        self.assertEqual(("ok", 4), (summary[key]["status"], summary[key]["count"]))
        self.assertEqual(1, len(self.calls("FIND_TAB_EXCEPTION_SIDE", "default")))
        for profile in SITE.keys() - {"default"}:
            self.assertFalse(self.calls("FIND_TAB_EXCEPTION_SIDE", profile))
        opened = Mock(side_effect=self.open)
        page = source.collect_items(opened, key, 1)
        opened.assert_called_once_with("default")
        self.assertEqual(pages[key], page)
        self.assertEqual(set(expected), {row["id"] for row in page["items"]})
        for row in page["items"]:
            actions = row["actions"]
            self.assertEqual(expected[row["id"]], actions["account_id"])
            self.assertTrue(row["source_label"].endswith(SITE[row["id"]][0]))
            reply = next(spec for spec in actions["specs"] if spec["operation"] == "reply")
            fields = {field["name"]: field["value"] for field in reply["fields"]}
            self.assertEqual(SITE[row["id"]][0], fields["REPLY_SITE"])
        opened.reset_mock()
        result = source.search_cases(opened, [key], monitoring_window.CaseQuery.recent())
        opened.assert_called_once_with("default")
        self.assertFalse(result["failures"])
        self.assertEqual(set(expected), {row["id"] for row in result["items"]})

    def test_against_filters_every_source_page_before_display_pagination(self):
        self.data["default"]["against"] = [
            complaint(EXCEPTION_ID=f"other-{i}", EXCEPTIONSITE_SIDE="邵阳隆回站") for i in range(source.FETCH_PAGE_SIZE)
        ] + [complaint(EXCEPTION_ID="older"), complaint(EXCEPTION_ID="newer", MODIFY_DATE="2026-10-15 09:00:00")]
        page = source.collect_items(self.open, "ronghui:complaints_against", 2, 1)
        self.assertEqual([0, 1], [call.kwargs["data"]["pageIndex"] for call in self.calls("FIND_TAB_EXCEPTION_SIDE", "default")])
        self.assertEqual(2, page["total"])
        self.assertFalse(page["has_more"])
        self.assertEqual(["older"], [item["id"] for item in page["items"]])

    def test_against_auth_failure_is_unknown_and_never_uses_branch_results(self):
        key = "ronghui:complaints_against"
        self.failing_open["default"] = TMSAuthStateError("AUTH_REQUIRED", "融辉登录态已失效，请重新登录。")
        self.data["price_default"]["against"] = [complaint()]
        pages = {}
        result = {row["category_id"]: row for row in source.collect_categories(self.open, first_pages=pages)}
        self.assertEqual(("auth_required", None), (result[key]["status"], result[key]["count"]))
        self.assertNotIn(key, pages)
        with self.assertRaises(TMSAuthStateError):
            source.collect_items(self.open, key, 1)
        cases = source.search_cases(self.open, [key], monitoring_window.CaseQuery.recent())
        self.assertTrue(cases["failures"])
        self.assertEqual([], cases["items"])
        for profile in SITE:
            self.assertFalse(self.calls("FIND_TAB_EXCEPTION_SIDE", profile))

    def test_against_requires_center_profile_login_and_accused_site(self):
        key = "ronghui:complaints_against"
        self.data["price_default"]["against"] = [complaint()]
        summary = self.categories(ONE)
        self.assertIsNone(summary[key]["count"])
        self.assertEqual("ok", summary["ronghui:work_response"]["status"])
        duplicate = (source.ACCOUNTS[0],) * 2
        with self.assertRaises(source.RonghuiMonitoringError):
            source.collect_items(self.open, key, 1, accounts=duplicate)
        self.assertFalse(self.calls("FIND_TAB_EXCEPTION_SIDE", "default"))
        self.assertFalse(self.calls("FIND_TAB_EXCEPTION_SIDE", "price_default"))
        with self.assertRaises((TMSAuthStateError, source.RonghuiMonitoringError)):
            source.collect_items(lambda _: self.sessions["price_default"], key, 1)
        self.assertFalse(self.calls("FIND_TAB_EXCEPTION_SIDE", "price_default"))
        row = complaint(EXCEPTION_SITE="邵阳操作场")
        row.pop("EXCEPTIONSITE_SIDE")
        self.data["default"]["against"] = [row]
        with self.assertRaises(source.RonghuiMonitoringError):
            source.collect_items(self.open, key, 1)

    def test_appeals_waiting_review_or_handling_are_open(self):
        self.data["price_default"]["appeals"] = [
            appeal(), appeal(CREATE_DATE="2026-10-14 11:00:00", COMPLAINT_STATUS="待处理"),
            appeal(CREATE_DATE="2026-10-14 12:00:00", COMPLAINT_STATUS="申诉驳回"),
            appeal(CREATE_DATE="2026-10-14 13:00:00", COMPLAINT_STATUS="处理通过"),
        ]
        result = source.search_cases(self.open, ["ronghui:appeals"], monitoring_window.CaseQuery.recent(), accounts=ONE)
        self.assertEqual(["SYNTHETIC-EXC:2026-10-14 11:00:00", "SYNTHETIC-EXC:2026-10-14 10:00:00"],
                         [item["id"] for item in result["items"]])
        self.data["price_default"]["appeals"] = [appeal(CREATE_DATE="")]
        result = source.search_cases(self.open, ["ronghui:appeals"], monitoring_window.CaseQuery.recent(), accounts=ONE)
        self.assertEqual([], result["items"])
        self.assertTrue(result["failures"])

    def test_pickups_not_yet_collected_are_open_and_unknown_status_fails(self):
        self.data["price_default"]["pickups"] = [
            pickup(TX_LOGISTIC_ID="O-0", STATUS="0"), pickup(TX_LOGISTIC_ID="O-4"), pickup(TX_LOGISTIC_ID="O-1", STATUS="待揽收"),
            pickup(TX_LOGISTIC_ID="O-2", STATUS="2"), pickup(TX_LOGISTIC_ID="O-3", STATUS="已取消"),
        ]
        result = self.items("ronghui:pickups")
        self.assertEqual({"O-0", "O-4", "O-1"}, {item["id"] for item in result["items"]})
        self.assertEqual({"待分配", "待接单", "待揽收"}, {item["status_label"] for item in result["items"]})
        self.data["price_default"]["pickups"] = [pickup(STATUS="9")]
        with self.assertRaises(source.RonghuiMonitoringError):
            self.items("ronghui:pickups")

    def test_orders_waiting_for_us_are_listed_with_accept_and_manual_types_blocked(self):
        self.data["price_default"]["orders"] = [
            pickup(TX_LOGISTIC_ID="D-1", PREPARE_SITE="邵阳大祥站", ORDER_TYPE="小程序", CREATE_DATE="2026-10-15 08:00:00"),
            pickup(TX_LOGISTIC_ID="D-2", PREPARE_SITE="邵阳大祥站", ORDER_TYPE="风火递", CREATE_DATE="2026-10-15 08:00:00"),
            pickup(TX_LOGISTIC_ID="D-3", PREPARE_SITE="虚构别的网点", ORDER_TYPE="小程序", CREATE_DATE="2026-10-15 08:00:00"),
        ]
        result = self.items("ronghui:orders")
        self.assertEqual({"D-1", "D-2"}, {item["id"] for item in result["items"]})
        specs = {item["id"]: item["actions"]["specs"][0] for item in result["items"]}
        self.assertEqual(("order", "accept", ""), (specs["D-1"]["kind"], specs["D-1"]["operation"], specs["D-1"]["blocked"]))
        self.assertIn("风火递", specs["D-2"]["blocked"])
        sent = self.calls("FIND_TAB_UNITE_ORDERS")[0].kwargs["data"]
        self.assertEqual(("4", "7390101"), (sent["STATUS"], sent["LOGIN_SITE_CODE"]))
        self.data["price_default"]["orders"] = [pickup(STATUS="1", PREPARE_SITE="邵阳大祥站")]
        with self.assertRaises(source.RonghuiMonitoringError):
            self.items("ronghui:orders")

    def test_pending_order_items_for_account_reads_only_that_account(self):
        self.data["daxiang_s"]["orders"] = [pickup(TX_LOGISTIC_ID="S-1", PREPARE_SITE="邵阳大祥S站",
                                                   CREATE_DATE="2026-10-15 08:00:00")]
        items = source.pending_order_items_for_account(self.open, "daxiang_s", "ronghui_daxiang_s")
        self.assertEqual(["S-1"], [item["id"] for item in items])
        self.assertEqual("ronghui_daxiang_s", items[0]["actions"]["account_id"])
        self.assertFalse(self.sessions["price_default"].post.called or self.sessions["default"].post.called)
        self.failing_open["price_default"] = TMSAuthStateError("AUTH_REQUIRED", "融辉登录态已失效，请重新登录。")
        with self.assertRaises(TMSAuthStateError):
            source.pending_order_items_for_account(self.open, "price_default", "price_default")

    def test_pending_work_response_items_for_account_reads_only_waiting_for_response(self):
        # 工单自动响应插件（2026-12-04）：只读“待响应”（WORK_STATE 2），条目带“响应”按钮和重新读取用的运单号/类型/类别
        self.route(work={"2": [work_order(WORK_ORDER_CODE="R-1", RESPONSIBLE_PARTY="邵阳大祥站")],
                         "3": [work_order(WORK_STATE="待责任方处理", WORK_ORDER_CODE="R-3")]})
        items = source.pending_work_response_items_for_account(self.open, "price_default", "price_default")
        self.assertEqual(["R-1"], [item["id"] for item in items])
        actions = items[0]["actions"]
        self.assertEqual("price_default", actions["account_id"])
        self.assertIn(("work_order", "respond", ""), [(s["kind"], s["operation"], s["blocked"]) for s in actions["specs"]])
        self.assertTrue({"BILL_CODE", "WORK_TYPE", "WORK_NAME"} <= set(actions["item"]))
        self.assertEqual(["2"], [call.kwargs["data"]["WORK_STATE"] for call in self.calls("FIND_TAB_WORK_ORDER")])
        self.sessions["price_default"].close.assert_called_once()

    # -- 四个账号合并 ----------------------------------------------------------------------------

    def test_accounts_are_merged_and_a_shared_record_counts_once(self):
        accounts = source.ACCOUNTS
        self.route(work={"2": [work_order(WORK_ORDER_CODE="W-shared")]})
        self.route(profile="daxiang_s", work={"2": [work_order(WORK_ORDER_CODE="W-shared"), work_order(WORK_ORDER_CODE="W-s")]})
        result = self.categories(accounts)
        self.assertEqual(2, result["ronghui:work_response"]["count"])
        items = self.items("ronghui:work_response", accounts=accounts)["items"]
        self.assertEqual({"W-shared", "W-s"}, {item["id"] for item in items})
        for current in self.sessions.values():
            self.assertGreaterEqual(current.close.call_count, 2)

    def test_one_failing_account_gives_a_partial_count_that_names_it(self):
        accounts = source.ACCOUNTS
        self.failing_open["daxiang_s"] = TMSAuthStateError("AUTH_REQUIRED", "融辉登录态已失效，请重新登录。")
        self.route(work={"2": [work_order()]})
        summary = self.categories(accounts)
        self.assertEqual("ok", summary["ronghui:complaints_against"]["status"])
        result = summary["ronghui:work_response"]
        self.assertEqual((1, "partial", "部分账号读取失败"), (result["count"], result["status"], result["status_label"]))
        self.assertIn("大祥S站账号", result["message"])
        page = self.items("ronghui:work_response", accounts=accounts)
        self.assertEqual("partial", page["status"])
        self.assertIn("大祥S站账号", page["message"])

    def test_every_account_failing_leaves_the_count_unknown(self):
        for profile in SITE:
            self.failing_open[profile] = TMSAuthStateError("AUTH_REQUIRED", "融辉登录态已失效，请重新登录。")
        result = self.categories(source.ACCOUNTS)["ronghui:work_response"]
        self.assertEqual((None, "auth_required"), (result["count"], result["status"]))
        with self.assertRaises(TMSAuthStateError):
            self.items("ronghui:work_response", accounts=source.ACCOUNTS)

    def test_accounts_without_the_pickup_page_are_skipped_not_failed(self):
        self.missing_menus = {"default": {"网点代取件业务"}, "self_pickup_problem_upload": {"网点代取件业务"}}
        self.data["price_default"]["pickups"] = [pickup()]
        result = self.categories(source.ACCOUNTS)["ronghui:pickups"]
        self.assertEqual((1, "ok"), (result["count"], result["status"]))
        self.missing_menus["price_default"] = {source.WORK_MENU, "被投诉方查询"}
        result = self.categories(source.ACCOUNTS)
        self.assertEqual("partial", result["ronghui:work_response"]["status"])
        self.assertEqual("ok", result["ronghui:complaints_against"]["status"])


class RonghuiContextTests(unittest.TestCase):
    def test_existing_context_resolver_supports_exact_work_order_menu(self):
        current = Mock()
        current.request.return_value = Response([
            {"text": "其他菜单", "url": "/widget/home?pageId=unrelated&authenticationKey=unused"},
            {"text": source.WORK_MENU, "url": "/widget/home?pageId=synthetic-page&authenticationKey=synthetic-key"},
        ])
        current.get.return_value = Response(text="<html>synthetic source page</html>")
        result = source._context(current, source.WORK_MENU)
        self.assertEqual("synthetic-page", result["page_id"])
        self.assertEqual("synthetic-key", result["authentication_key"])
        self.assertEqual(1, current.get.call_count)

    def test_ambiguous_menu_is_not_arbitrarily_selected(self):
        current = Mock()
        current.request.return_value = Response([
            {"text": source.WORK_MENU, "url": "/widget/home?pageId=first&authenticationKey=synthetic-key"},
            {"text": source.WORK_MENU, "url": "/widget/home?pageId=second&authenticationKey=synthetic-key"},
        ])
        with self.assertRaises(source.RonghuiMonitoringError):
            source._context(current, source.WORK_MENU)
        current.get.assert_not_called()


    def test_empty_menu_with_login_home_reports_expired_login(self):
        current = Mock()
        current.request.return_value = Response(ValueError("empty"), text="")
        login = Response(status_code=302)
        login.headers = {"Location": "/system/login"}
        current.get.return_value = login
        with self.assertRaises(TMSAuthStateError):
            source._context(current, source.WORK_MENU)

    def test_empty_menu_with_live_home_keeps_menu_error(self):
        current = Mock()
        current.request.return_value = Response(ValueError("empty"), text="")
        current.get.return_value = Response(text="<html>synthetic home</html>")
        with self.assertRaises(source.RonghuiMonitoringError):
            source._context(current, source.WORK_MENU)


class MonitoringAdapterIntegrationTests(unittest.TestCase):
    def tearDown(self):
        monitoring._ITEM_CACHE.clear()
        monitoring._ITEM_LOCKS.clear()

    def test_yunda_error_result_is_not_successful_monitoring_payload(self):
        current = Mock()
        broker = Mock()
        broker.build_requests_session.return_value = current
        with patch.object(monitoring, "get_session_broker", return_value=broker), patch(
            "agent.tms_runtime.monitoring_yunda.collect_items",
            return_value={"status": "auth_required", "items": [], "total": None, "message": "登录失效"},
        ):
            result = monitoring.build_monitoring_items(system="yunda", category_id="yunda:problems", force=True)
        self.assertFalse(result["ok"])
        self.assertEqual("auth_required", result["status"])
        self.assertEqual("AUTH_REQUIRED", result["error_code"])
        current.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class ComplaintCasesAggregationTests(unittest.TestCase):
    """投诉/仲裁页（用户 2026-12-02）：两平台合并、按时间倒序，读不到的来源写明原因。"""

    def test_merges_platforms_and_reports_failures(self):
        ronghui = {"items": [{"id": "R1", "system": "ronghui", "category_id": "ronghui:appeals", "occurred_at": "2026-11-01"}],
                   "failures": ["申诉：大祥站账号：登录失效"]}
        yunda = {"items": [{"id": "Y1", "system": "yunda", "category_id": "yunda:arbitrations", "occurred_at": "2026-11-02"}],
                 "failures": []}
        session = Mock()
        with patch.object(source, "search_cases", return_value=ronghui) as rh, \
                patch("agent.tms_runtime.monitoring_yunda.search_cases", return_value=yunda), \
                patch.object(monitoring, "_open_session", return_value=session):
            result = monitoring.build_complaint_cases(categories=[], date_from="2026-11-01", date_to="2026-11-07",
                                                      keyword="SYN", open_only=False)
        self.assertEqual(["Y1", "R1"], [item["id"] for item in result["items"]])
        self.assertEqual(["仲裁", "申诉"], [item["category_label"] for item in result["items"]])
        self.assertEqual(["融辉申诉：大祥站账号：登录失效"], result["failures"])
        self.assertFalse(result["complete"])
        self.assertEqual(2, len(result["create_actions"]))  # 投诉方登记与申诉的“新增”
        query = rh.call_args.args[2]
        self.assertEqual(("SYN", False), (query.keyword, query.open_only))
        session.close.assert_called_once()

    def test_rejects_ranges_over_the_platform_limit(self):
        result = monitoring.build_complaint_cases(categories=["yunda:arbitrations"], date_from="2026-09-01",
                                                  date_to="2026-10-15")
        self.assertFalse(result["ok"])
        self.assertIn("31 天", result["message"])
