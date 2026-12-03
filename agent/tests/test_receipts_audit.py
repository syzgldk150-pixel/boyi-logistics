import unittest
import sys
import json
import types
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "agent" / "tms_runtime" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import receipts_audit


class ReceiptAuditTests(unittest.TestCase):
    def test_target_is_registered_for_runtime_routing(self):
        dispatch_source = (Path(__file__).resolve().parents[1] / "agent" / "tms_runtime" / "dispatch.py").read_text(
            encoding="utf-8"
        )

        self.assertIn('"receipts_audit"', dispatch_source)
        self.assertIn("agent.tms_runtime.scripts.receipts_audit", dispatch_source)

    def test_ronghui_audit_posts_captured_save_tables_payload(self):
        class Response:
            text = '{"success": true, "message": "数据保存成功"}'

            def raise_for_status(self):
                return None

            def json(self):
                return {"success": True, "message": "数据保存成功"}

        class Session:
            def __init__(self):
                self.cookies = {
                    "userInfo": json.dumps(
                        {
                            "loginSiteCode": "7390004",
                            "loginSiteName": "邵阳大祥站",
                            "loginEmpCode": "73900040001",
                            "loginEmpName": "邵阳大祥站(管理员)",
                        },
                        ensure_ascii=False,
                    )
                }
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append({"url": url, "kwargs": kwargs})
                return Response()

        session = Session()
        broker = types.SimpleNamespace(build_requests_session=lambda validate=True: session)
        readback_rows = [
            {
                "GUID": "5445D4B0062D7152E0630100007F6598",
                "BILL_CODE": "2606000040",
                "R_BILLCODE": "R001",
                "AUDIT_STATUS": "2",
            }
        ]

        with (
            patch.object(receipts_audit, "get_session_broker", return_value=broker),
            patch.object(
                receipts_audit,
                "resolve_ronghui_entry_url",
                return_value="https://tms.ronghuiwl.com/widget/home?authenticationKey=auth-1&pageId=page-1",
            ),
            patch.object(receipts_audit, "fetch_ronghui_process_rows", return_value=readback_rows),
        ):
            result = receipts_audit.run_once(
                {
                    "platform": "ronghui",
                    "result": "passed",
                    "waybill_no": "2606000040",
                    "receipt_no": "R001",
                    "reason": "",
                    "raw_payload": {
                        "GUID": "5445D4B0062D7152E0630100007F6598",
                        "BILL_CODE": "2606000040",
                        "REPLY_CONTENT": "回单签名生成",
                        "token": "must-not-echo",
                    },
                }
            )

        self.assertTrue(result["ok"])
        self.assertEqual("ronghui", result["platform"])
        self.assertEqual("direct_api_executed", result["result_status"])
        self.assertEqual("审核通过", result["audit_status"])
        self.assertEqual(
            result["verification"],
            {
                "verified": True,
                "external_id": "5445D4B0062D7152E0630100007F6598",
                "waybill_no": "2606000040",
                "audit_status": "2",
                "observed_at": result["verification"]["observed_at"],
            },
        )
        self.assertNotIn("token", repr(result).lower())
        self.assertEqual("https://tms.ronghuiwl.com/dataOperation/saveTables", session.calls[0]["url"])
        headers = session.calls[0]["kwargs"]["headers"]
        self.assertEqual("auth-1", headers["authenticationKey"])
        self.assertEqual("page-1", headers["pageId"])
        self.assertNotIn("auth-1", repr(result))
        self.assertNotIn("page-1", repr(result))
        files = session.calls[0]["kwargs"]["files"]
        payload = json.loads(files["params"][1])
        self.assertEqual("TAB_PROCESS_RECORD_UPT", payload[0]["operationKey"])
        row = payload[0]["data"][0]
        self.assertEqual("5445D4B0062D7152E0630100007F6598", row["GUID"])
        self.assertEqual("2606000040", row["BILL_CODE"])
        self.assertEqual("2", row["AUDIT_STATUS"])
        self.assertEqual("7390004", row["AUDIT_SITE_CODE"])
        self.assertEqual("邵阳大祥站(管理员)", row["AUDIT_MAN"])
        self.assertNotIn("token", json.dumps(payload, ensure_ascii=False))

    def _no_return_session(self):
        class Response:
            text = '{"success": true}'

            def raise_for_status(self):
                return None

            def json(self):
                return {"success": True, "message": "数据保存成功"}

        class Session:
            def __init__(self):
                self.cookies = {
                    "userInfo": json.dumps(
                        {
                            "loginSiteCode": "7390004",
                            "loginSiteName": "示例网点",
                            "loginEmpCode": "73900040001",
                            "loginEmpName": "示例管理员",
                            "loginUserName": "示例管理员",
                            "loginUserId": "u-1",
                            "loginSiteType": "一级网点",
                        },
                        ensure_ascii=False,
                    )
                }
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append({"url": url, "kwargs": kwargs})
                return Response()

        return Session()

    def _run_no_return(self, session, *, process_rows, list_rows, direction="send", platform="ronghui"):
        broker = types.SimpleNamespace(build_requests_session=lambda validate=True: session)
        with (
            patch.object(receipts_audit, "get_session_broker", return_value=broker),
            patch.object(
                receipts_audit,
                "resolve_ronghui_entry_url",
                return_value="https://tms.ronghuiwl.com/widget/home?authenticationKey=a&pageId=p",
            ),
            patch.object(receipts_audit, "fetch_ronghui_process_rows", return_value=process_rows),
            patch.object(receipts_audit, "_fetch_ronghui_send_return_rows", return_value=list_rows) as list_mock,
        ):
            result = receipts_audit.run_once(
                {
                    "platform": platform,
                    "direction": direction,
                    "result": "passed_no_return",
                    "waybill_no": "R0001",
                    "raw_payload": {"GUID": "G1", "BILL_CODE": "R0001", "REPLY_CONTENT": ""},
                }
            )
        return result, list_mock

    def test_ronghui_no_return_audit_sets_bl_finish_and_finishes_bill(self):
        session = self._no_return_session()
        result, list_mock = self._run_no_return(
            session,
            process_rows=[{"GUID": "G1", "BILL_CODE": "R0001", "AUDIT_STATUS": "2", "BL_FINISH": 1}],
            list_rows=[{"BILL_CODE": "R0001", "RETURNBILL_STATUS": "已完结"}],
        )

        self.assertTrue(result["ok"], result)
        self.assertEqual("审核通过", result["audit_status"])
        self.assertEqual("已完结", result["verification"]["returnbill_status"])
        first = json.loads(session.calls[0]["kwargs"]["files"]["params"][1])[0]
        self.assertEqual("TAB_PROCESS_RECORD_UPT", first["operationKey"])
        self.assertEqual("2", first["data"][0]["AUDIT_STATUS"])
        self.assertEqual(1, first["data"][0]["BL_FINISH"])
        second = json.loads(session.calls[1]["kwargs"]["files"]["params"][1])[0]
        self.assertEqual("TAB_BILL_UPT", second["operationKey"])
        bill = second["data"][0]
        self.assertEqual("已完结", bill["RETURNBILL_STATUS"])
        self.assertEqual("R0001", bill["BILL_CODE"])
        self.assertEqual("u-1", bill["MODIFIER_CODE"])
        self.assertEqual("7390004", bill["MODIFY_SITE_CODE"])
        list_mock.assert_called_once()

    def test_ronghui_no_return_fails_when_bill_status_not_finished(self):
        session = self._no_return_session()
        result, _ = self._run_no_return(
            session,
            process_rows=[{"GUID": "G1", "BILL_CODE": "R0001", "AUDIT_STATUS": "2", "BL_FINISH": 1}],
            list_rows=[{"BILL_CODE": "R0001", "RETURNBILL_STATUS": "待寄方审核"}],
        )
        self.assertFalse(result["ok"])
        self.assertEqual("RONGHUI_RETURN_FINISH_FAILED", result["error_code"])
        self.assertIn("待寄方审核", result["message"])

    def test_ronghui_no_return_fails_when_bl_finish_not_read_back(self):
        session = self._no_return_session()
        result, list_mock = self._run_no_return(
            session,
            process_rows=[{"GUID": "G1", "BILL_CODE": "R0001", "AUDIT_STATUS": "2", "BL_FINISH": None}],
            list_rows=[],
        )
        self.assertFalse(result["ok"])
        self.assertEqual("POSTCONDITION_UNVERIFIED", result["error_code"])
        self.assertEqual(1, len(session.calls))
        list_mock.assert_not_called()

    def test_no_return_only_for_ronghui_send(self):
        for platform, direction in (("yunda", "send"), ("ronghui", "receive")):
            session = self._no_return_session()
            result, _ = self._run_no_return(session, process_rows=[], list_rows=[], platform=platform, direction=direction)
            self.assertFalse(result["ok"])
            self.assertEqual("UNSUPPORTED_AUDIT_RESULT", result["error_code"])
            self.assertEqual([], session.calls)

    def test_ronghui_audit_fetches_process_guid_before_save(self):
        class Response:
            text = '{"success": true}'

            def raise_for_status(self):
                return None

            def json(self):
                return {"success": True}

        class Session:
            def __init__(self):
                self.cookies = {
                    "userInfo": json.dumps(
                        {
                            "loginSiteCode": "7390004",
                            "loginSiteName": "邵阳大祥站",
                            "loginEmpCode": "73900040001",
                            "loginEmpName": "邵阳大祥站(管理员)",
                        },
                        ensure_ascii=False,
                    )
                }
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append({"url": url, "kwargs": kwargs})
                return Response()

        session = Session()
        broker = types.SimpleNamespace(build_requests_session=lambda validate=True: session)
        process_rows = [
            {
                "GUID": "5445D4B0062D7152E0630100007F6598",
                "BILL_CODE": "2606000040",
                "REPLY_CONTENT": "回单签名生成",
                "AUDIT_STATUS": "1",
            }
        ]

        with (
            patch.object(receipts_audit, "get_session_broker", return_value=broker),
            patch.object(
                receipts_audit,
                "resolve_ronghui_entry_url",
                return_value="https://tms.ronghuiwl.com/widget/home?authenticationKey=auth-1&pageId=page-1",
            ),
            patch.object(
                receipts_audit,
                "fetch_ronghui_process_rows",
                side_effect=[
                    process_rows,
                    [{**process_rows[0], "AUDIT_STATUS": "2"}],
                ],
            ) as fetch_rows,
        ):
            result = receipts_audit.run_once({"platform": "ronghui", "result": "passed", "waybill_no": "2606000040"})

        self.assertTrue(result["ok"])
        self.assertEqual(fetch_rows.call_count, 2)
        headers = session.calls[0]["kwargs"]["headers"]
        self.assertEqual("auth-1", headers["authenticationKey"])
        self.assertEqual("page-1", headers["pageId"])
        payload = json.loads(session.calls[0]["kwargs"]["files"]["params"][1])
        row = payload[0]["data"][0]
        self.assertEqual("5445D4B0062D7152E0630100007F6598", row["GUID"])
        self.assertEqual("回单签名生成", row["REPLY_CONTENT"])
        self.assertEqual("2", row["AUDIT_STATUS"])

    def test_ronghui_audit_fails_when_saved_row_cannot_be_read_back(self):
        class Response:
            text = '{"success": true}'

            def raise_for_status(self):
                return None

            def json(self):
                return {"success": True}

        class Session:
            def __init__(self):
                self.cookies = {
                    "userInfo": json.dumps(
                        {
                            "loginSiteCode": "7390004",
                            "loginSiteName": "邵阳大祥站",
                            "loginEmpCode": "73900040001",
                            "loginEmpName": "邵阳大祥站(管理员)",
                        },
                        ensure_ascii=False,
                    )
                }

            def post(self, url, **kwargs):
                return Response()

        broker = types.SimpleNamespace(build_requests_session=lambda validate=True: Session())
        with (
            patch.object(receipts_audit, "get_session_broker", return_value=broker),
            patch.object(
                receipts_audit,
                "resolve_ronghui_entry_url",
                return_value="https://tms.ronghuiwl.com/widget/home?authenticationKey=auth-1&pageId=page-1",
            ),
            patch.object(receipts_audit, "fetch_ronghui_process_rows", return_value=[]),
        ):
            result = receipts_audit.run_once(
                {
                    "platform": "ronghui",
                    "result": "passed",
                    "waybill_no": "2606000040",
                    "raw_payload": {
                        "GUID": "5445D4B0062D7152E0630100007F6598",
                        "BILL_CODE": "2606000040",
                    },
                }
            )

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "POSTCONDITION_UNVERIFIED")

    def test_ronghui_audit_fails_without_guid_instead_of_guessing(self):
        class Session:
            cookies = {
                "userInfo": json.dumps(
                    {
                        "loginSiteCode": "7390004",
                        "loginSiteName": "邵阳大祥站",
                        "loginEmpCode": "73900040001",
                        "loginEmpName": "邵阳大祥站(管理员)",
                    },
                    ensure_ascii=False,
                )
            }

        broker = types.SimpleNamespace(build_requests_session=lambda validate=True: Session())

        with (
            patch.object(receipts_audit, "get_session_broker", return_value=broker),
            patch.object(
                receipts_audit,
                "resolve_ronghui_entry_url",
                return_value="https://tms.ronghuiwl.com/widget/home?authenticationKey=auth-1&pageId=page-1",
            ),
            patch.object(receipts_audit, "fetch_ronghui_process_rows", return_value=[]),
        ):
            result = receipts_audit.run_once({"platform": "ronghui", "result": "passed", "waybill_no": "2606000040"})

        self.assertFalse(result["ok"])
        self.assertEqual("MISSING_RONGHUI_AUDIT_FIELDS", result["error_code"])

    def _run_yunda(self, params, rows_sequence, payload=None, status_code=200):
        class Response:
            def __init__(self):
                self.status_code = status_code
                self.text = json.dumps(payload or {"info": 1, "msg": "审核成功"}, ensure_ascii=False)

            def json(self):
                return json.loads(self.text)

        class Session:
            def __init__(self):
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append({"url": url, "kwargs": kwargs})
                return Response()

        session = Session()
        broker = types.SimpleNamespace(build_requests_session=lambda validate=True: session)
        with (
            patch.object(receipts_audit, "resolve_yunda_session_profile", return_value="yunda"),
            patch.object(receipts_audit, "get_session_broker", return_value=broker),
            patch.object(receipts_audit, "_fetch_yunda_send_receipt_rows", side_effect=rows_sequence),
        ):
            result = receipts_audit.run_once({"platform": "yunda", "direction": "send", "waybill_no": "Y001",
                                              "receipt_no": "1000Y001", **params})
        return result, session.calls

    @staticmethod
    def _yunda_row(status):
        return {"Id": 415377481, "Logistics_Id": "Y001", "Return_Logistics_Id": "1000Y001", "Audit_Status": status}

    def test_yunda_pass_posts_page_form_and_verifies_readback(self):
        result, calls = self._run_yunda({"result": "passed"}, [[self._yunda_row(3)], [self._yunda_row(1)]])

        self.assertTrue(result["ok"])
        self.assertEqual("direct_api_executed", result["result_status"])
        self.assertEqual("审核通过", result["audit_status"])
        self.assertEqual(1, len(calls))
        self.assertTrue(calls[0]["url"].endswith("/business/waybill/mailing/audit.html"))
        self.assertEqual({"Id": "415377481", "Audit_Status": "1", "Audit_Reason": ""}, calls[0]["kwargs"]["data"])
        self.assertFalse(calls[0]["kwargs"]["allow_redirects"])
        verification = result["verification"]
        self.assertEqual(("415377481", "Y001", "1"),
                         (verification["external_id"], verification["waybill_no"], verification["audit_status"]))

    def test_yunda_fail_requires_reason_and_posts_it(self):
        missing, calls = self._run_yunda({"result": "failed"}, [[self._yunda_row(3)]])
        self.assertEqual("YUNDA_AUDIT_REASON_REQUIRED", missing["error_code"])
        self.assertEqual([], calls)

        result, calls = self._run_yunda({"result": "failed", "reason": "未盖章"},
                                        [[self._yunda_row(3)], [self._yunda_row(2)]])
        self.assertTrue(result["ok"])
        self.assertEqual({"Id": "415377481", "Audit_Status": "2", "Audit_Reason": "未盖章"}, calls[0]["kwargs"]["data"])

    def test_yunda_already_at_target_does_not_resubmit(self):
        result, calls = self._run_yunda({"result": "passed"}, [[self._yunda_row(1)]])

        self.assertTrue(result["ok"])
        self.assertEqual("already_applied", result["result_status"])
        self.assertEqual([], calls)

    def test_yunda_rejections_fail_explicitly(self):
        receive, calls = self._run_yunda({"result": "passed", "direction": "receive"}, [])
        self.assertEqual("YUNDA_AUDIT_UNSUPPORTED_DIRECTION", receive["error_code"])

        missing, calls = self._run_yunda({"result": "passed"}, [[]])
        self.assertEqual("MISSING_YUNDA_AUDIT_FIELDS", missing["error_code"])
        self.assertEqual([], calls)

        duplicate, calls = self._run_yunda({"result": "passed"}, [[self._yunda_row(3), self._yunda_row(3)]])
        self.assertEqual("MISSING_YUNDA_AUDIT_FIELDS", duplicate["error_code"])

        not_required, calls = self._run_yunda({"result": "passed"}, [[self._yunda_row(4)]])
        self.assertEqual("YUNDA_AUDIT_NOT_REQUIRED", not_required["error_code"])
        self.assertEqual([], calls)

        rejected, _ = self._run_yunda({"result": "passed"}, [[self._yunda_row(3)]], payload={"info": 0, "msg": "无权限"})
        self.assertEqual(("YUNDA_AUDIT_SAVE_FAILED", "无权限"), (rejected["error_code"], rejected["message"]))

        expired, _ = self._run_yunda({"result": "passed"}, [[self._yunda_row(3)]], status_code=302)
        self.assertEqual("AUTH_REQUIRED", expired["error_code"])

        unverified, _ = self._run_yunda({"result": "passed"}, [[self._yunda_row(3)], [self._yunda_row(3)]])
        self.assertEqual("POSTCONDITION_UNVERIFIED", unverified["error_code"])

    def test_validates_result_and_platform(self):
        bad_result = receipts_audit.run_once({"platform": "yunda", "result": "approved", "waybill_no": "Y001"})
        self.assertFalse(bad_result["ok"])
        self.assertEqual("INVALID_AUDIT_RESULT", bad_result["error_code"])

        bad_platform = receipts_audit.run_once({"platform": "other", "result": "failed", "waybill_no": "Y001"})
        self.assertFalse(bad_platform["ok"])
        self.assertEqual("UNSUPPORTED_PLATFORM", bad_platform["error_code"])


if __name__ == "__main__":
    unittest.main()
