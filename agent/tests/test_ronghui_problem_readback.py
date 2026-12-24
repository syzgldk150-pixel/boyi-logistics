import datetime as dt
import hashlib
import json
import unittest
from unittest.mock import patch

from agent.tms_runtime.scripts import ronghui_problem_upload


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _Session:
    def __init__(self, payloads):
        self._payloads = list(payloads)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, "kwargs": kwargs})
        return _Response(self._payloads.pop(0))


def _problem_row(**overrides):
    row = {
        "GUID": "guid-1",
        "BILL_CODE": "R1",
        "TYPE": "有发未到",
        "OWNER_PROBELM_TYPE": "通知类（不顺延时效）",
        "PROBLEM_CAUSE": "有发未到",
        "SEND_SITE_CODE": "notice-code",
        "SEND_SITE": "notice-site",
        "REGISTER_SITE_CODE": "login-code",
        "REGISTER_SITE": "login-site",
        "REGISTER_MAN_CODE": "emp-code",
        "REGISTER_MAN": "emp-name",
        "REGISTER_SAVE_DATE": "2026-08-15T01:00:00Z",
    }
    row.update(overrides)
    return row


class _ShanghaiMidnight(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 9, 1, 16, 2, tzinfo=dt.timezone.utc).astimezone(tz or dt.timezone.utc)


class RonghuiProblemHistoryTests(unittest.TestCase):
    def query(self, session, opened_on=dt.date(2026, 8, 4)):
        with patch.object(ronghui_problem_upload.dt, "datetime", _ShanghaiMidnight):
            return ronghui_problem_upload.query_registered_problem_history(
                session,
                bill_code="R1",
                login_context={"site_code": "login-code"},
                page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
                opened_on=opened_on,
            )

    def test_history_uses_shanghai_dates_and_only_same_bill_and_site_across_pages(self):
        session = _Session([
            {"data": [_problem_row(BILL_CODE="R2"), _problem_row(REGISTER_SITE_CODE="other")], "total": 3},
            {"data": [_problem_row()], "total": 3},
        ])
        self.assertEqual(self.query(session), [_problem_row()])
        self.assertEqual(len(session.calls), 2)
        for index, call in enumerate(session.calls):
            data = call["kwargs"]["data"]
            self.assertEqual(data["BILL_CODE"], "R1")
            self.assertEqual(data["LOGIN_SITE_CODE"], "login-code")
            self.assertEqual(data["pageIndex"], index)
            self.assertEqual(json.loads(data["REGISTER_DATE"]), {
                "start": "2026/08/04 00:00:00", "end": "2026/09/02 23:59:59",
            })

    def test_history_reaches_opening_day_in_disjoint_windows(self):
        old = _problem_row(REGISTER_SAVE_DATE="2026-07-04 10:00:00")
        session = _Session([{"data": [], "total": 0}, {"data": [], "total": 0}, {"data": [old], "total": 1}])
        self.assertEqual(self.query(session, dt.date(2026, 7, 4)), [old])
        self.assertEqual([json.loads(call["kwargs"]["data"]["REGISTER_DATE"]) for call in session.calls], [
            {"start": "2026/08/04 00:00:00", "end": "2026/09/02 23:59:59"},
            {"start": "2026/07/05 00:00:00", "end": "2026/08/03 23:59:59"},
            {"start": "2026/07/04 00:00:00", "end": "2026/07/04 23:59:59"},
        ])

    def test_opening_requires_exact_waybill_and_valid_date(self):
        bill = {"BILL_CODE": "R1", "REGISTER_DATE": "2026-08-15 10:10:10"}
        self.assertEqual(ronghui_problem_upload.bill_open_day(bill), dt.date(2026, 8, 15))
        for value in ("", "2026-08-32 00:00:00", None):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                ronghui_problem_upload.bill_open_day({"REGISTER_DATE": value})
        for rows in ([bill, bill], [{"BILL_CODE": "R2"}], [{}]):
            with patch.object(ronghui_problem_upload, "query_rows", return_value=rows), self.assertRaises(RuntimeError):
                ronghui_problem_upload.fetch_bill_info(None, "R1", {}, require_exact=True)

    def test_history_in_recent_window_does_not_repeat_or_collapse_ambiguous_matches(self):
        session = _Session([{"data": [_problem_row(), _problem_row(GUID="guid-2")], "total": 2}])
        rows = self.query(session, dt.date(2026, 8, 15))
        self.assertEqual(len(session.calls), 1)
        with self.assertRaisesRegex(RuntimeError, "2 条指纹一致记录"):
            ronghui_problem_upload.find_unique_registered_problem_fingerprint(
                rows, bill_code="R1", problem_type="有发未到", problem_owner_type="通知类（不顺延时效）",
                problem_cause_sha256=hashlib.sha256("有发未到".encode()).hexdigest(),
            )

    def test_history_malformed_or_incomplete_results_are_not_empty(self):
        for field in ("REGISTER_SITE_CODE", "BILL_CODE", "GUID", "REGISTER_SAVE_DATE"):
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, field):
                self.query(_Session([{"data": [_problem_row(**{field: ""})], "total": 1}]))
        with self.assertRaisesRegex(RuntimeError, "空页"):
            self.query(_Session([{"data": [], "total": 0}, {"data": [], "total": 1}]), dt.date(2026, 6, 1))

    def test_history_rejects_invalid_opening_dates_before_lookup(self):
        for day in (dt.date(2026, 9, 3), dt.datetime(2026, 8, 15), "2026-08-15"):
            with self.subTest(day=day), self.assertRaisesRegex(ValueError, "日期无效"):
                self.query(_Session([]), day)

    def test_existing_query_does_not_send_a_date_by_default(self):
        session = _Session([{"data": [], "total": 0}])
        self.assertEqual(ronghui_problem_upload.query_registered_problem_items(
            session,
            bill_code="R1",
            login_context={"site_code": "login-code"},
            page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
        ), [])
        self.assertNotIn("REGISTER_DATE", session.calls[0]["kwargs"]["data"])


class RonghuiProblemReadbackTests(unittest.TestCase):
    def test_page_query_reads_every_declared_row_with_exact_protocol(self):
        session = _Session(
            [
                {"data": [_problem_row(GUID="guid-1")], "total": 2},
                {"data": [_problem_row(GUID="guid-2")], "total": 2},
            ]
        )

        rows = ronghui_problem_upload.query_page_rows(
            session,
            call_id="FIND_PROBLEM_REGISTER_LIST",
            data={"BILL_CODE": "R1", "LOGIN_SITE_CODE": "login-code"},
            page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
            page_size=1,
            max_rows=10,
        )

        self.assertEqual(["guid-1", "guid-2"], [row["GUID"] for row in rows])
        self.assertEqual([0, 1], [call["kwargs"]["data"]["pageIndex"] for call in session.calls])
        self.assertTrue(
            all(call["kwargs"]["data"]["pageSize"] == 1 for call in session.calls)
        )
        self.assertTrue(
            all(call["kwargs"]["data"]["BILL_CODE"] == "R1" for call in session.calls)
        )
        self.assertTrue(
            session.calls[0]["url"].endswith(
                "/dataQuery/findPageByCallId?id=FIND_PROBLEM_REGISTER_LIST"
            )
        )

    def test_page_query_rejects_missing_total(self):
        session = _Session([{"data": []}])

        with self.assertRaisesRegex(RuntimeError, "分页总数缺失"):
            ronghui_problem_upload.query_page_rows(
                session,
                call_id="FIND_PROBLEM_REGISTER_LIST",
                data={"BILL_CODE": "R1"},
                page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
            )

    def test_problem_match_requires_one_exact_complete_row(self):
        proof = ronghui_problem_upload.match_unique_registered_problem_item(
            [_problem_row()],
            expected=_problem_row(REGISTER_SAVE_DATE="write-time-not-compared"),
        )

        self.assertEqual("guid-1", proof["external_id"])
        self.assertEqual("FIND_PROBLEM_REGISTER_LIST", proof["source"])
        self.assertEqual("login-site", proof["registered_site"])
        self.assertEqual("2026-08-15T01:00:00Z", proof["registered_at"])

    def test_problem_match_fails_for_missing_multiple_and_incomplete_rows(self):
        with self.assertRaisesRegex(RuntimeError, "未找到目标运单"):
            ronghui_problem_upload.match_unique_registered_problem_item(
                [],
                expected=_problem_row(),
            )
        with self.assertRaisesRegex(RuntimeError, "2 条完全一致记录"):
            ronghui_problem_upload.match_unique_registered_problem_item(
                [_problem_row(), _problem_row()],
                expected=_problem_row(),
            )
        incomplete = _problem_row()
        incomplete.pop("REGISTER_SAVE_DATE")
        with self.assertRaisesRegex(RuntimeError, "缺少关键字段"):
            ronghui_problem_upload.match_unique_registered_problem_item(
                [incomplete],
                expected=_problem_row(),
            )

    def test_problem_fingerprint_requires_exact_external_identity_and_fields(self):
        cause_hash = hashlib.sha256("有发未到".encode("utf-8")).hexdigest()
        proof = ronghui_problem_upload.match_unique_registered_problem_fingerprint(
            [_problem_row()],
            bill_code="R1",
            external_id="guid-1",
            problem_type="有发未到",
            problem_owner_type="通知类（不顺延时效）",
            problem_cause_sha256=cause_hash,
        )
        self.assertEqual(cause_hash, proof["problem_cause_sha256"])
        self.assertEqual("guid-1", proof["external_id"])
        self.assertIsNone(
            ronghui_problem_upload.find_unique_registered_problem_fingerprint(
                [_problem_row()],
                bill_code="R1",
                problem_type="少货/分批",
                problem_owner_type="交接异常",
                problem_cause_sha256=cause_hash,
            )
        )

    def test_upload_success_requires_authoritative_readback(self):
        observed = {}

        def verify(_session, *, expected, **_kwargs):
            observed.update(expected)
            return {
                "source": "FIND_PROBLEM_REGISTER_LIST",
                "external_id": expected["GUID"],
            }

        result = ronghui_problem_upload.upload_problem_item(
            object(),
            record={
                "bill_code": "R1",
                "problem_type": "有发未到",
                "problem_owner_type": "通知类（不顺延时效）",
                "problem_cause": "有发未到",
            },
            page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
            login_context={
                "site_code": "login-code",
                "site_name": "login-site",
                "emp_code": "emp-code",
                "emp_name": "emp-name",
                "dept_name": "dept",
            },
            helpers={
                "fetch_bill_info": lambda *_args: {"DESTINATION": "destination"},
                "resolve_notice_site": lambda *_args: ("notice-code", "notice-site"),
                "fetch_guid": lambda *_args: "guid-1",
                "save_tables": lambda *_args: {"success": True, "message": "ok"},
                "verify_registered_problem_item": verify,
            },
        )

        self.assertTrue(result["saved"])
        self.assertTrue(result["verified"])
        self.assertTrue(result["save_acknowledged"])
        self.assertEqual("guid-1", observed["GUID"])

    def test_upload_reconciles_uncertain_ack_only_with_exact_readback(self):
        def failed_save(*_args):
            raise TimeoutError("response unavailable")

        result = ronghui_problem_upload.upload_problem_item(
            object(),
            record={
                "bill_code": "R1",
                "problem_type": "有发未到",
                "problem_owner_type": "通知类（不顺延时效）",
                "problem_cause": "有发未到",
            },
            page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
            login_context={
                "site_code": "login-code",
                "site_name": "login-site",
                "emp_code": "emp-code",
                "emp_name": "emp-name",
                "dept_name": "dept",
            },
            helpers={
                "fetch_bill_info": lambda *_args: {"DESTINATION": "destination"},
                "resolve_notice_site": lambda *_args: ("notice-code", "notice-site"),
                "fetch_guid": lambda *_args: "guid-1",
                "save_tables": failed_save,
                "verify_registered_problem_item": lambda _session, **_kwargs: {
                    "source": "FIND_PROBLEM_REGISTER_LIST",
                    "external_id": "guid-1",
                },
            },
        )

        self.assertTrue(result["verified"])
        self.assertFalse(result["save_acknowledged"])

    def test_upload_fails_when_ack_is_not_backed_by_readback(self):
        with self.assertRaisesRegex(RuntimeError, "权威列表未找到"):
            ronghui_problem_upload.upload_problem_item(
                object(),
                record={
                    "bill_code": "R1",
                    "problem_type": "有发未到",
                    "problem_owner_type": "通知类（不顺延时效）",
                    "problem_cause": "有发未到",
                },
                page_context={"url": "https://tms.ronghuiwl.com/widget/home"},
                login_context={
                    "site_code": "login-code",
                    "site_name": "login-site",
                    "emp_code": "emp-code",
                    "emp_name": "emp-name",
                    "dept_name": "dept",
                },
                helpers={
                    "fetch_bill_info": lambda *_args: {"DESTINATION": "destination"},
                    "resolve_notice_site": lambda *_args: ("notice-code", "notice-site"),
                    "fetch_guid": lambda *_args: "guid-1",
                    "save_tables": lambda *_args: {"success": True},
                    "verify_registered_problem_item": lambda *_args, **_kwargs: (_ for _ in ()).throw(
                        RuntimeError("not found")
                    ),
                },
            )


if __name__ == "__main__":
    unittest.main()
