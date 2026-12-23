"""Synthetic source contracts for read-only Yunda monitoring."""

import datetime as dt
import unittest
from unittest.mock import Mock, patch

import requests

from agent.tms_runtime import monitoring_window, monitoring_yunda as source


class Response:
    def __init__(self, payload=None, status_code=200, text="", url=""):
        self.payload = payload
        self.status_code = status_code
        self.text = text
        self.url = url

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def session():
    result = Mock()
    result.cookies = requests.cookies.RequestsCookieJar()
    return result


TODAY = dt.date(2026, 11, 18)
RECENT = "2026-11-17 09:00:00"
OLD = "2026-11-15 23:59:59"
ARB_LANDING = Response(status_code=200, text="<title>快运仲裁查询</title>",
                       url=source.ARBITRATION_PAGE + "?sso=sso")


def problem_row(**kwargs):
    return {"prob_main_id": "1001", "ship_no": "SYNTHETIC-WAYBILL", "prob_type_nm": "催派送",
            "prob_text": "<p>请尽快派送虚构件</p>", "prob_status": "处理中", "site_id": "虚构发布网点",
            "created_time": "2026-11-18 09:00:00", "reply_text": "", "reply_time": "", **kwargs}


def arbitration_row(**kwargs):
    return {"declId": "ARB-1", "waybillCode": "SYNTHETIC-WAYBILL", "declType": "时效类", "declCategory": "超时",
            "disposeState": "已接单,处理中", "declareDept": "虚构申报网点", "money": "50",
            "createDate": "2026-11-10 10:00:00", "assignmentUpdateTime": "2026-11-11 10:00:00", **kwargs}


def transfer_row(**kwargs):
    return {"Replace_Id": "TR-1", "Logistics_Id": "SYNTHETIC-WAYBILL", "Replace_Status": "待接单",
            "Replace_Status_Code": "0", "Apply_Site_Name": "虚构发布网点", "Create_Time": "2026-11-17 08:00:00", **kwargs}


def empty_page():
    return Response({"total": 0, "rows": []})


class FixedToday(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(monitoring_window, "today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 按钮权限（/cssp/sys/menu/newTree）单独测试；这里固定为读不到，不占用排好的假响应。
        permissions = patch.object(source, "_cssp_permissions", return_value=None)
        permissions.start()
        self.addCleanup(permissions.stop)


class CsspPermissionTests(unittest.TestCase):
    def test_buttons_follow_account_permissions(self):
        from shared.original_page_actions import cssp_permissions, cssp_receive_specs, cssp_specs

        tree = [{"text": "工单", "attributes": {"type": "1"}, "children": [
            {"text": "接单", "attributes": {"type": "3", "perms": "comp:sysCompDeal:receive"}},
            {"text": "转人员", "attributes": {"type": 2, "perms": "comp:sysCompDeal:receiveAppointUser"}},
            {"text": "结单", "attributes": {"type": "3", "perms": "comp:sysCompDeal:statement"}},
            {"text": "菜单", "attributes": {"type": "1", "perms": "comp:sysCompDeal:promptResp"}}]}]
        permissions = cssp_permissions(tree)
        self.assertEqual({"comp:sysCompDeal:receive", "comp:sysCompDeal:receiveAppointUser", "comp:sysCompDeal:statement"}, set(permissions))
        self.assertEqual(["接单"], [spec["label"] for spec in cssp_receive_specs(permissions)])
        detail = {"complaintId": "C1", "compStatus": 3}
        self.assertEqual(["结单", "转人员"], [spec["label"] for spec in cssp_specs(detail, permissions)])
        self.assertEqual((2, 8), (len(cssp_receive_specs(None)), len(cssp_specs(detail, None))))  # 读不到权限时全部显示


class WindowedSourceTests(FixedToday):
    def test_recent_range_is_today_and_previous_two_days(self):
        self.assertEqual((dt.date(2026, 11, 16), TODAY), source._recent_range())
        self.assertTrue(monitoring_window.is_recent(["2026-11-16 00:00:00"]))
        self.assertFalse(monitoring_window.is_recent([OLD]))
        self.assertTrue(monitoring_window.is_recent([OLD, RECENT]))
        self.assertTrue(monitoring_window.is_recent(["", None]))

    def test_problems_read_only_open_statuses_published_to_me(self):
        current = session()
        current.post.side_effect = [Response({"total": 1, "rows": [problem_row()]})] + [empty_page()] * 5
        result = source.collect_items(current, "yunda:problems", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual(1, result["total"])
        item = result["items"][0]
        self.assertIn("请尽快派送虚构件", item["content"])
        self.assertIn("本网点尚未回复", item["content"])
        self.assertEqual("处理中", item["status_label"])
        # 2026-11-27：消息中心可直接回复，条目只带客服回复接口需要的标识。
        reply = dict(item["reply"])
        form = reply.pop("form")
        self.assertEqual({"platform": "yunda", "account_id": "yunda_default", "external_id": item["id"],
                          "source_direction": "query", "waybill_no": item["waybill_no"], "status": "处理中",
                          "registered_at": "2026-11-18 09:00:00"}, reply)
        self.assertEqual(([{"value": "1", "label": "处理中"}, {"value": "2", "label": "已处理"}], "2", False),
                         (form["statuses"], form["default_status"], form["review_entry"]))
        self.assertEqual(4, current.post.call_count)
        queries = set()
        for call in current.post.call_args_list:
            self.assertEqual(source.PROBLEM_LIST, call.args[0])
            data = call.kwargs["data"]
            self.assertEqual("1", data["issuer_site"])
            start = "2026-10-20" if data["time"] == "1" else "2026-11-16"
            self.assertEqual((start, "2026-11-18"), (data["start_date"], data["end_date"]))
            queries.add((data["time"], data["prob_status"]))
            self.assertFalse(call.kwargs["allow_redirects"])
        self.assertEqual({(time, status) for time in "12" for status in "01"}, queries)
        current.get.assert_not_called()

    def test_backlog_merges_with_recent_processing_once_and_keeps_reply_actions(self):
        recent = problem_row(prob_main_id="new", prob_status="未处理")
        waiting = problem_row(prob_main_id="day30", prob_status="未处理", created_time="2026-10-20 00:00:00")
        published = [
            recent, waiting, dict(waiting, prob_main_id="day31", created_time="2026-10-19 23:59:59"),
            dict(waiting, prob_main_id="answered", reply_text="已联系"),
        ]
        old = problem_row(prob_main_id="old", created_time=OLD, reply_text="已联系")
        processed = dict(old, prob_main_id="updated", created_time="2026-09-01", reply_time=RECENT)
        current = session()
        current.post.side_effect = [
            Response({"total": len(batch), "rows": batch}) for batch in (published, [old], [recent], [processed])
        ]
        first_pages = {}
        with patch.dict(source._SOURCES, {"yunda:problems": source._SOURCES["yunda:problems"]}, clear=True):
            category, = source.collect_categories(current, first_pages=first_pages)
        self.assertEqual(3, category["count"])
        self.assertIn("30天", category["message"])
        page = first_pages["yunda:problems"]
        self.assertEqual(category["count"], page["total"])
        self.assertEqual(["new", "updated", "day30"], [item["id"] for item in page["items"]])
        self.assertEqual("day30", page["items"][-1]["reply"]["external_id"])
        self.assertEqual(4, current.post.call_count)

    def test_problem_reply_is_shown_and_finished_record_fails_closed(self):
        current = session()
        current.post.side_effect = [Response({"total": 1, "rows": [problem_row(reply_text="已安排", reply_time="2026-11-18 10:00:00")]})] + [empty_page()] * 5
        result = source.collect_items(current, "yunda:problems", 1)
        self.assertIn("最新回复（2026-11-18 10:00:00）：已安排", result["items"][0]["content"])
        current = session()
        current.post.side_effect = [Response({"total": 1, "rows": [problem_row(prob_status="已完结")]})] + [empty_page()] * 5
        result = source.collect_items(current, "yunda:problems", 1)
        self.assertEqual("error", result["status"])
        self.assertEqual([], result["items"])

    def test_problem_pages_are_read_until_total_and_duplicates_count_once(self):
        first = [problem_row(prob_main_id=str(i)) for i in range(source.FETCH_PAGE_SIZE)]
        current = session()
        current.post.side_effect = [
            Response({"total": source.FETCH_PAGE_SIZE + 1, "rows": first}),
            Response({"total": source.FETCH_PAGE_SIZE + 1, "rows": [problem_row(prob_main_id="0")]}),
        ] + [empty_page()] * 5
        rows = source._problem_rows(current)
        self.assertEqual(source.FETCH_PAGE_SIZE, len(rows))
        self.assertEqual(2, current.post.call_args_list[1].kwargs["data"]["page"])

    def test_short_page_with_larger_total_is_failure_not_partial(self):
        current = session()
        current.post.side_effect = [Response({"total": 5, "rows": []})]
        result = source.collect_items(current, "yunda:problems", 1)
        self.assertEqual("error", result["status"])
        self.assertIsNone(result["total"])

    def test_arbitration_opens_sso_page_then_queries_only_open_states(self):
        current = session()
        current.get.side_effect = [ARB_LANDING, Response({"total": 1, "rows": [arbitration_row()]}),
                                   Response({"total": 1, "rows": [arbitration_row()]})]
        result = source.collect_items(current, "yunda:arbitrations", 1)
        self.assertEqual(1, result["total"])
        self.assertEqual(["k.declare_date", "g.assignment_update_time"],
                         [call.kwargs["params"]["searchDate"] for call in current.get.call_args_list[1:]])
        self.assertEqual("ok", result["status"])
        self.assertEqual("已接单,处理中", result["items"][0]["status_label"])
        self.assertIn("虚构申报网点", result["items"][0]["content"])
        self.assertTrue(current.get.call_args_list[0].kwargs["allow_redirects"])
        list_call = current.get.call_args_list[1]
        self.assertEqual(source.ARBITRATION_LIST, list_call.args[0])
        codes = set(list_call.kwargs["params"]["disposeState"].split(","))
        self.assertTrue({"jsshtg", "jsshbtg", "zxbsl"}.isdisjoint(codes))
        self.assertIn("tdkjxsb", codes)
        self.assertFalse(list_call.kwargs["allow_redirects"])
        current.post.assert_not_called()

    def test_case_search_reads_every_state_in_the_chosen_range(self):
        """投诉/仲裁页（用户 2026-12-02）：全部状态不传 disposeState（原页只读核对），按单号筛选。"""
        current = session()
        rows = [arbitration_row(), arbitration_row(declId="ARB-2", waybillCode="SYN-2", disposeState="结算审核通过")]
        current.get.side_effect = [ARB_LANDING, Response({"total": 2, "rows": rows}), empty_page()]
        query = monitoring_window.CaseQuery(dt.date(2026, 11, 1), dt.date(2026, 11, 20), keyword="syn-2", open_only=False)
        result = source.search_cases(current, query)
        self.assertEqual([], result["failures"])
        self.assertEqual(["ARB-2"], [item["id"] for item in result["items"]])
        self.assertEqual("yunda:arbitrations", result["items"][0]["category_id"])
        params = current.get.call_args_list[1].kwargs["params"]
        self.assertNotIn("disposeState", params)
        self.assertEqual(("2026-11-01", "2026-11-20"), (params["startDate"], params["endDate"]))
        current = session()
        current.get.side_effect = [ARB_LANDING, Response({"total": 1, "rows": [rows[1]]}), empty_page()]
        failed = source.search_cases(current, monitoring_window.CaseQuery(dt.date(2026, 11, 1), dt.date(2026, 11, 20)))
        self.assertEqual([], failed["items"])  # 未完结查询返回终态：明确失败，不显示
        self.assertIn("已结束", failed["failures"][0])

    def test_arbitration_item_colors_follow_original_page_legend(self):
        refund = source._arbitration_item(arbitration_row(disposeState="退单，可继续申报", money="5000.01"))
        self.assertEqual(("danger", True), (refund["status_tone"], refund["large_amount"]))
        plain = source._arbitration_item(arbitration_row(money="5000"))
        self.assertEqual(("", False), (plain["status_tone"], plain["large_amount"]))
        self.assertEqual("success", source._arbitration_tone("结算审核通过"))
        self.assertEqual("danger", source._arbitration_tone("中心不受理"))
        self.assertFalse(source._arbitration_large_amount("无"))

    def test_arbitration_final_state_and_login_landing_fail_closed(self):
        current = session()
        current.get.side_effect = [ARB_LANDING, Response({"total": 1, "rows": [arbitration_row(disposeState="结算审核通过")]}),
                                   empty_page()]
        self.assertEqual("error", source.collect_items(current, "yunda:arbitrations", 1)["status"])
        current = session()
        current.get.side_effect = [Response(status_code=200, text="<title>登录</title>", url="https://ky-sso.yunda56.com/login")]
        result = source.collect_items(current, "yunda:arbitrations", 1)
        self.assertEqual("auth_required", result["status"])
        self.assertEqual(1, current.get.call_count)

    def test_transfers_only_read_pending_acceptance(self):
        current = session()
        current.post.side_effect = [Response({"total": 1, "rows": [transfer_row()]})]
        result = source.collect_items(current, "yunda:transfers", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual("TR-1", result["items"][0]["id"])
        for call in current.post.call_args_list:
            self.assertEqual(source.TRANSFER_LIST, call.args[0])
            self.assertEqual("0", call.kwargs["data"]["Replace_Status"])
        current = session()
        current.post.side_effect = [Response({"total": 1, "rows": [transfer_row(Replace_Status_Code="2")]})]
        self.assertEqual("error", source.collect_items(current, "yunda:transfers", 1)["status"])

    def test_windowed_items_sort_then_paginate(self):
        rows = [problem_row(prob_main_id=str(i), prob_status="未处理", created_time=f"2026-11-{10 + i:02d} 08:00:00")
                for i in range(3)]
        current = session()
        current.post.side_effect = [Response({"total": 3, "rows": rows})] + [empty_page()] * 5
        result = source.collect_items(current, "yunda:problems", 2, 2)
        self.assertEqual(3, result["total"])
        self.assertEqual(["0"], [item["id"] for item in result["items"]])
        self.assertFalse(result["has_more"])

    def test_redirect_and_timeout_are_reported_without_request_details(self):
        current = session()
        current.post.return_value = Response(status_code=302)
        self.assertEqual("auth_required", source.collect_items(current, "yunda:transfers", 1)["status"])
        current = session()
        current.post.side_effect = requests.Timeout("URL?token=synthetic-token")
        result = source.collect_items(current, "yunda:problems", 1)
        self.assertIn("超时", result["message"])
        self.assertNotIn("synthetic-token", str(result))

    def test_categories_are_independent_and_message_center_is_not_read(self):
        current = session()

        def post(url, **kwargs):
            if url == source.PROBLEM_LIST:
                return Response({"code": 500, "total": 0, "rows": []})
            return Response({"total": 2, "rows": [transfer_row(Replace_Id="A"), transfer_row(Replace_Id="B")]})

        def get(url, **kwargs):
            if url == source.ARBITRATION_PAGE:
                return ARB_LANDING
            if url == source.ARBITRATION_LIST:
                return empty_page()
            if url.endswith("/getUser"):
                return Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}})
            if "cuiPageQuery" in url:
                return empty_page()
            return Response({"total": 3, "rows": [{"complaintId": "new", "compTime": RECENT},
                                                  {"complaintId": "older", "compTime": OLD},
                                                  {"complaintId": "same-day", "compTime": "2026-11-16 08:00:00"}]})

        current.post.side_effect = post
        current.get.side_effect = get
        categories = {item["category_id"]: item for item in source.collect_categories(current)}
        self.assertEqual(set(source._SOURCES), set(categories))
        self.assertEqual("error", categories["yunda:problems"]["status"])
        self.assertIsNone(categories["yunda:problems"]["count"])
        self.assertEqual(0, categories["yunda:arbitrations"]["count"])
        self.assertEqual(2, categories["yunda:transfers"]["count"])
        self.assertEqual(2, categories["yunda:work_orders"]["count"])
        self.assertTrue(all(not item["include_in_total"] for item in categories.values()))
        urls = [call.args[0] for call in current.get.call_args_list + current.post.call_args_list]
        self.assertFalse(any("ky-export" in url or "ky-client" in url for url in urls))


class YundaSourceTests(FixedToday):
    def test_pending_work_order_items_carry_the_prompt_response_rule_from_the_detail(self):
        # 工单自动响应插件（2026-12-04）：读详情得到“立即响应”按钮；已接单（10）可点，其他状态被拦
        current = session()

        def get(url, **_kwargs):
            if url.endswith("/getUser"):
                return Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}})
            if "compDealPageQuery" in url:
                return Response({"total": 2, "rows": [
                    {"complaintId": "C-10", "listId": "W1", "compTime": RECENT, "compTypeName": "测试工单"},
                    {"complaintId": "C-1", "listId": "W2", "compTime": RECENT, "compTypeName": "测试工单"}]})
            if url.endswith("/newTree"):
                return Response({"code": 0, "data": []})
            complaint = url.rsplit("/", 1)[-1]
            return Response({"complaintId": complaint, "compContent": "正文", "compStatus": 10 if complaint == "C-10" else 1})

        current.get.side_effect = get
        items = source.pending_work_order_items(current)
        rule = {item["id"]: next(spec["blocked"] for spec in item["actions"]["specs"] if spec["operation"] == "prompt_resp")
                for item in items}
        self.assertEqual("", rule["C-10"])
        self.assertIn("不能立即响应", rule["C-1"])
        current.post.assert_not_called()

    def test_work_order_page_uses_default_pending_list_and_read_only_details(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"total": 1, "rows": [{
                "complaintId": "synthetic-order", "listId": "SYNTHETIC-WAYBILL",
                "compTime": RECENT, "compTypeName": "测试工单",
                "compStatusName": "已响应待首回", "dealOverTime": "2026-10-15 12:00:00",
            }]}),
            Response({"complaintId": "synthetic-order", "compContent": "<p>请处理虚构记录</p>"}),
        ]
        result = source.collect_items(current, "yunda:work_orders", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual({"offset": 0, "limit": source.FETCH_PAGE_SIZE,
                          "startTime": "2026-11-16 00:00:00", "endTime": "2026-11-18 23:59:59"},
                         current.get.call_args_list[1].kwargs["params"])
        self.assertEqual(8, current.get.call_args_list[2].kwargs["timeout"])
        self.assertEqual("请处理虚构记录", result["items"][0]["content"])
        self.assertEqual("已响应待首回", result["items"][0]["status_label"])
        self.assertEqual("2026-10-15 12:00:00", result["items"][0]["deadline"])
        current.post.assert_not_called()

    def test_reply_field_changes_are_not_guessed(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"total": 1, "rows": [{"unexpected": "synthetic"}]}),
        ]
        result = source.collect_items(current, "yunda:work_order_replies", 1)
        self.assertEqual("error", result["status"])
        self.assertIsNone(result["total"])
        self.assertIn("缺少", result["message"])
        self.assertEqual([], result["items"])

    def test_replies_use_mine_user_scope_and_verified_content(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user", "deptId": "not-the-scope"}}),
            Response({"total": 1, "rows": [{
                "complaintId": "synthetic-order", "colTime": RECENT,
                "remark": "<p>虚构催单内容</p>", "listId": "SYNTHETIC-WAYBILL",
            }]}),
        ]
        result = source.collect_items(current, "yunda:work_order_replies", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual("虚构催单内容", result["items"][0]["content"])
        self.assertEqual("待回复", result["items"][0]["status_label"])
        self.assertEqual("synthetic-cssp-user", current.get.call_args.kwargs["params"]["userId"])
        self.assertNotIn("orgCode", current.get.call_args.kwargs["params"])
        current.post.assert_not_called()

    def test_missing_cssp_identity_does_not_query_all_replies(self):
        current = session()
        current.get.return_value = Response({"code": 0, "User": {"deptId": "not-the-scope"}})
        result = source.collect_items(current, "yunda:work_order_replies", 1)
        self.assertEqual("error", result["status"])
        self.assertIsNone(result["total"])
        self.assertEqual(1, current.get.call_count)

    def test_empty_work_orders_are_explicitly_zero(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"total": 0, "rows": []}),
        ]
        result = source.collect_items(current, "yunda:work_orders", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual(0, result["total"])
        self.assertFalse(result["has_more"])

    def test_work_order_business_failure_cannot_look_empty(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"code": 500, "total": 0, "rows": []}),
        ]
        result = source.collect_items(current, "yunda:work_orders", 1)
        self.assertEqual("error", result["status"])
        self.assertIsNone(result["total"])

    def test_missing_work_order_body_does_not_fabricate_content(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"total": 1, "rows": [{"complaintId": "synthetic-order"}]}),
            Response({"unexpected": "synthetic"}),
        ]
        result = source.collect_items(current, "yunda:work_orders", 1)
        self.assertEqual("error", result["status"])
        self.assertIn("compContent", result["message"])
        self.assertEqual([], result["items"])

    def test_detail_work_is_bounded_to_page_size(self):
        current = session()
        rows = [{"complaintId": str(i), "compTime": RECENT} for i in range(21)]

        def get(url, **kwargs):
            if url.endswith("/getUser"):
                return Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}})
            if "/compInfo/" in url:
                complaint_id = url.rsplit("/", 1)[1]
                return Response({"complaintId": complaint_id, "compContent": "虚构正文"})
            return Response({"total": 21, "rows": rows})

        current.get.side_effect = get
        result = source.collect_items(current, "yunda:work_orders", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual(21, result["total"])
        self.assertTrue(result["has_more"])
        details = [call for call in current.get.call_args_list if "/compInfo/" in call.args[0]]
        self.assertEqual(20, len(details))
        with self.assertRaises(ValueError):
            source.collect_items(current, "yunda:work_orders", 1, 21)

    def test_old_work_orders_and_reminders_are_hidden(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"total": 1, "rows": [{"complaintId": "old", "colTime": OLD, "remark": "旧催单"}]}),
        ]
        result = source.collect_items(current, "yunda:work_order_replies", 1)
        self.assertEqual("ok", result["status"])
        self.assertEqual(0, result["total"])
        self.assertEqual([], result["items"])

    def test_work_order_details_cannot_be_attached_to_another_id(self):
        current = session()
        current.get.side_effect = [
            Response({"code": 0, "User": {"userId": "synthetic-cssp-user"}}),
            Response({"total": 1, "rows": [{"complaintId": "synthetic-order"}]}),
            Response({"complaintId": "synthetic-other", "compContent": "不应展示的虚构内容"}),
        ]
        result = source.collect_items(current, "yunda:work_orders", 1)
        self.assertEqual("error", result["status"])
        self.assertNotIn("不应展示", str(result))


if __name__ == "__main__":
    unittest.main()
