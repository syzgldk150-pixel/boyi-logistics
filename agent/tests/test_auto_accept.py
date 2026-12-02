"""Auto-accept of pending orders/transfers (user 2026-12-02): accept once, notify once, never retry a started write."""

import asyncio
import unittest

from agent.tms_runtime import auto_accept


def order(external_id, *, blocked="", content="寄件人：虚构寄件人"):
    return {"id": external_id, "title": f"待接单 {external_id}", "content": content, "source_label": "大祥S站账号 · 代取件 · 待接单",
            "actions": {"platform": "ronghui", "account_id": "ronghui_daxiang_s", "item": {"external_id": external_id},
                        "specs": [{"kind": "order", "operation": "accept", "blocked": blocked, "confirm": "确认是否接单？"}]}}


def transfer(external_id, *, confirm="是否确认接单？"):
    return {"id": external_id, "title": "调拨件待接单", "content": "取件地址：虚构地址", "source_label": "韵达调拨件确认",
            "actions": {"platform": "yunda", "account_id": "yunda_default", "item": {"external_id": external_id},
                        "specs": [{"kind": "transfer", "operation": "abnormal", "blocked": ""},
                                  {"kind": "transfer", "operation": "accept", "blocked": "", "confirm": confirm}]}}


class AutoAcceptTests(unittest.TestCase):
    def setUp(self):
        self.orders, self.order_failures, self.transfers = [], [], []
        self.transfer_error = None
        self.results = {}
        self.accepted, self.notices = [], []

        def read_transfers():
            if self.transfer_error:
                raise self.transfer_error
            return self.transfers

        async def accept(candidate):
            self.accepted.append((candidate.platform, candidate.account_id, candidate.external_id))
            result = self.results.get(candidate.external_id, {"ok": True, "status": "COMPLETED"})
            if isinstance(result, Exception):
                raise result
            return result

        self.service = auto_accept.AutoAcceptService(
            read_orders=lambda: (self.orders, self.order_failures), read_transfers=read_transfers, accept=accept,
            notify=lambda text: self.notices.append(text) or True)

    def run_once(self):
        return asyncio.run(self.service.run_once())

    def test_accepts_both_platforms_once_and_sends_one_notice(self):
        self.orders = [order("D-1")]
        self.transfers = [transfer("Y-1", confirm="此单目的地址为“特殊区域/镇上自提/仓库”可能有加收，请核对后联系客户确认。是否确认接单？")]
        outcomes = self.run_once()
        self.assertEqual({("ronghui", "ronghui_daxiang_s", "D-1"), ("yunda", "yunda_default", "Y-1")}, set(self.accepted))
        self.assertEqual(["accepted", "accepted"], [o.state for o in outcomes])
        self.assertEqual(1, len(self.notices))
        self.assertIn("【自动接单】已接 2 单", self.notices[0])
        self.assertIn("可能有加收", self.notices[0])
        self.run_once()
        self.assertEqual(2, len(self.accepted))
        self.assertEqual(1, len(self.notices))

    def test_fee_order_types_are_only_notified(self):
        self.orders = [order("D-2", blocked="风火递订单接单前原页要先确认收费，请到原系统“订单管理”手动接单。")]
        self.run_once()
        self.run_once()
        self.assertEqual([], self.accepted)
        self.assertEqual(1, len(self.notices))
        self.assertIn("【需要手动接单】", self.notices[0])
        self.assertIn("风火递", self.notices[0])

    def test_started_write_that_is_not_confirmed_is_never_retried(self):
        self.orders = [order("D-3")]
        self.results["D-3"] = {"ok": False, "status": "WRITE_OUTCOME_UNKNOWN", "error": "接单已提交，但读回的订单状态不是待揽收"}
        self.run_once()
        self.run_once()
        self.assertEqual(1, len(self.accepted))
        self.assertIn("【自动接单没成功】", self.notices[0])
        self.assertIn("不是待揽收", self.notices[0])

    def test_write_not_started_is_retried_quietly_then_reported(self):
        self.transfers = [transfer("Y-2")]
        self.results["Y-2"] = {"ok": False, "status": "FAILED", "error_code": "PLUGIN_RELEASE_HELD", "error": "系统正在更新"}
        for _ in range(auto_accept.MAX_NOT_STARTED_PASSES - 1):
            self.run_once()
        self.assertEqual([], self.notices)
        self.results["Y-2"] = {"ok": True, "status": "COMPLETED"}
        self.run_once()
        self.assertIn("已接 1 单", self.notices[-1])
        self.assertEqual(auto_accept.MAX_NOT_STARTED_PASSES, len(self.accepted))

    def test_record_gone_from_a_complete_read_is_forgotten(self):
        self.orders = [order("D-4")]
        self.run_once()
        self.orders = []
        self.run_once()
        self.orders = [order("D-4")]
        self.run_once()
        self.assertEqual(2, len(self.accepted))

    def test_partial_read_still_accepts_but_keeps_memory(self):
        self.orders, self.order_failures = [order("D-5")], ["大祥站账号：读取失败"]
        self.run_once()
        self.orders = []
        self.run_once()
        self.orders = [order("D-5")]
        self.run_once()
        self.assertEqual(1, len(self.accepted))

    def test_read_failures_alert_once_after_three_passes(self):
        self.transfer_error = RuntimeError("韵达来源请求超时")
        for _ in range(auto_accept.READ_FAILURE_ALERT_PASSES + 2):
            self.run_once()
        self.assertEqual(1, len(self.notices))
        self.assertIn("韵达调拨件读取失败", self.notices[0])
        self.transfer_error = None
        self.run_once()
        self.assertEqual(1, len(self.notices))

    def test_items_without_an_accept_action_are_ignored(self):
        item = order("D-6")
        item["actions"]["specs"] = [{"kind": "pickup", "operation": "revoke", "blocked": ""}]
        self.orders = [item]
        self.run_once()
        self.assertEqual(([], []), (self.accepted, self.notices))


if __name__ == "__main__":
    unittest.main()
