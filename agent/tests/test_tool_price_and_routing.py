"""Focused tests extracted from the former TMS runtime aggregate."""

from _tms_runtime_test_support import *  # noqa: F403


class ToolPriceAndRoutingTests(unittest.TestCase):
    def setUp(self):
        self.internal_token_patch = patch.dict(
            os.environ,
            {
                "AGENT_INTERNAL_API_TOKEN": "test-internal-token",
                "AGENT_EXECUTION_CAPABILITY": "test-execution-capability",
            },
            clear=False,
        )
        self.internal_token_patch.start()
        self.addCleanup(self.internal_token_patch.stop)

    def test_fetch_dispatch_collects_all_pages(self):
        calls = []

        def fake_fetch(session, login_site_code, date_range=None, page_index=0, page_size=100):
            calls.append((login_site_code, page_index, page_size))
            pages = {
                0: {"data": [{"BILL_CODE": "R0001", "GOODS_NAME": "货物1"}]},
                1: {"data": [{"BILL_CODE": "R0002", "GOODS_NAME": "货物2"}]},
                2: {"data": []},
            }
            return pages[page_index]

        with patch("fetch_dispatch.fetch_dispatch_records", side_effect=fake_fetch):
            rows = fetch_dispatch.collect_dispatch_records(
                object(),
                login_site_code="73901",
                page_size=1,
                max_pages=5,
            )

        self.assertEqual(["R0001", "R0002"], [row[0] for row in rows])
        self.assertEqual([("73901", 0, 1), ("73901", 1, 1), ("73901", 2, 1)], calls)

    def test_fetch_dispatch_uses_selected_profile_and_session_user_context(self):
        class Cookie:
            name = "userInfo"
            value = json.dumps(
                {
                    "loginUserName": "operator",
                    "loginUserAccount": "account",
                    "loginSiteName": "site",
                    "loginSiteCode": "real-site-code",
                }
            )

        session = Mock(cookies=[Cookie()])
        auth = Mock()
        auth.login_and_get_session.return_value = session
        with (
            patch("fetch_dispatch.TMSAuth", return_value=auth) as auth_type,
            patch("fetch_dispatch.collect_dispatch_records", return_value=[]) as collect,
        ):
            result = fetch_dispatch.run_once({"session_profile": "selected-profile"})

        self.assertEqual([], result)
        auth_type.assert_called_once_with(profile="selected-profile")
        self.assertEqual("real-site-code", collect.call_args.kwargs["login_site_code"])

    def test_fetch_dispatch_rejects_missing_or_conflicting_session_identity(self):
        with self.assertRaisesRegex(
            fetch_dispatch.TMSAuthStateError,
            "explicit account session profile",
        ):
            fetch_dispatch.run_once({})

        class Cookie:
            name = "userInfo"
            value = json.dumps(
                {
                    "loginUserName": "operator",
                    "loginUserAccount": "account",
                    "loginSiteName": "site",
                    "loginSiteCode": "real-site-code",
                }
            )

        session = Mock(cookies=[Cookie()])
        auth = Mock()
        auth.login_and_get_session.return_value = session
        with (
            patch("fetch_dispatch.TMSAuth", return_value=auth),
            self.assertRaisesRegex(fetch_dispatch.TMSAuthStateError, "does not match"),
        ):
            fetch_dispatch.run_once(
                {
                    "session_profile": "selected-profile",
                    "login_site_code": "wrong-site-code",
                }
            )

    def test_tms_browser_auth_uses_configured_shared_session_profile(self):
        page = _FakePage(
            "https://tms.ronghuiwl.com/system/login",
            "https://tms.ronghuiwl.com/module/index?mv=index",
        )
        auth = browser_manager.TMSBrowserAuth(
            home_url="https://tms.ronghuiwl.com/module/index?mv=index",
            profile="price",
        )
        calls: list[str] = []

        class Broker:
            def get_storage_state_path(self, validate=True):
                calls.append(f"path_validate={validate}")
                return "/tmp/test-storage-state.json"

        with patch("browser_manager.get_session_broker", return_value=Broker()) as get_broker:
            auth.login(page, username="", password="")

        get_broker.assert_called_once_with("price")
        self.assertEqual(["path_validate=False"], calls)

    def test_dispatch_load_callable_prefers_runtime_scripts_dir(self):
        from agent.tms_runtime import dispatch

        fake = types.ModuleType("query_waybill_detail")
        fake.__file__ = str(Path(tempfile.gettempdir()) / "query_waybill_detail.py")
        fake.run_once = lambda params: {"wrong": True}
        original = sys.modules.get("query_waybill_detail")
        sys.modules["query_waybill_detail"] = fake
        try:
            fn = dispatch._load_callable(dispatch.TARGETS["query_waybill_detail"])
            loaded_file = Path(sys.modules[fn.__module__].__file__).resolve()
            self.assertTrue(loaded_file.is_relative_to(SCRIPTS_DIR))
            self.assertEqual("agent.tms_runtime.scripts.query_waybill_detail", fn.__module__)
            self.assertIsNot(fn, fake.run_once)
        finally:
            if original is None:
                sys.modules.pop("query_waybill_detail", None)
            else:
                sys.modules["query_waybill_detail"] = original

    def test_feishu_admin_base_ignores_http_service_url(self):
        with patch.dict(
            "os.environ",
            {
                "HTTP_SERVICE_URL": "http://legacy-service:8000/tms",
                "AGENT_PORT": "9100",
            },
            clear=False,
        ):
            self.assertEqual(message_handler._admin_base_url(), "http://127.0.0.1:9100")

    def test_feishu_admin_base_allows_explicit_agent_admin_url(self):
        with patch.dict(
            "os.environ",
            {
                "AGENT_ADMIN_BASE_URL": "http://agent.internal:9000/tms",
                "HTTP_SERVICE_URL": "http://legacy-service:8000/tms",
            },
            clear=False,
        ):
            self.assertEqual(message_handler._admin_base_url(), "http://agent.internal:9000")

    def test_launch_browser_can_skip_tms_storage_state_for_r7(self):
        context = _FakeLaunchContext()
        browser = _FakeLaunchBrowser(context)
        sync_api_module = types.ModuleType("playwright.sync_api")
        sync_api_module.sync_playwright = lambda: _FakeLaunchPlaywright(browser)
        playwright_module = types.ModuleType("playwright")
        playwright_module.sync_api = sync_api_module

        with (
            patch.dict(sys.modules, {"playwright": playwright_module, "playwright.sync_api": sync_api_module}),
            patch("browser_manager.get_session_broker", side_effect=AssertionError("TMS storage should not be used")),
        ):
            browser_manager.launch_browser(use_tms_storage_state=False)

        self.assertIsInstance(context.kwargs, dict)
        self.assertNotIn("storage_state", context.kwargs)
        self.assertEqual({"width": 1440, "height": 900}, context.kwargs["viewport"])

    def test_launch_browser_uses_configured_storage_state_profile(self):
        context = _FakeLaunchContext()
        browser = _FakeLaunchBrowser(context)
        sync_api_module = types.ModuleType("playwright.sync_api")
        sync_api_module.sync_playwright = lambda: _FakeLaunchPlaywright(browser)
        playwright_module = types.ModuleType("playwright")
        playwright_module.sync_api = sync_api_module

        class Broker:
            def get_storage_state_path(self, validate=True):
                return "/tmp/price-storage.json"

        with (
            patch.dict(sys.modules, {"playwright": playwright_module, "playwright.sync_api": sync_api_module}),
            patch("browser_manager.get_session_broker", return_value=Broker()) as get_broker,
        ):
            browser_manager.launch_browser(profile="price")

        get_broker.assert_called_once_with("price")
        self.assertEqual("/tmp/price-storage.json", context.kwargs["storage_state"])

    def test_tms_tool_does_not_double_wrap_task_request_payload(self):
        captured: dict[str, Any] = {}

        class _Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {"ok": True}

        def _fake_post(url, json, timeout, headers):
            captured["url"] = url
            captured["json"] = json
            captured["timeout"] = timeout
            captured["headers"] = headers
            return _Response()

        with patch("tools.tms_tool.httpx.post", side_effect=_fake_post):
            result = tms_tool.call_http_service(
                "/query_waybill_detail",
                {
                    "params": {"bill_codes": ["R0001"]},
                    "timeout_sec": 900,
                    "client_timeout_sec": 960,
                },
            )

        self.assertEqual({"ok": True}, result)
        self.assertNotIn("X-Agent-Internal-Token", captured["headers"])
        self.assertEqual(
            "test-execution-capability",
            captured["headers"]["X-Agent-Execution-Capability"],
        )
        self.assertEqual({"bill_codes": ["R0001"]}, captured["json"]["params"])
        self.assertNotIn("params", captured["json"]["params"])
        self.assertEqual(960, captured["json"]["timeout_sec"])

    def test_tms_tool_preserves_json_http_error_payload(self):
        request = tms_tool.httpx.Request("POST", "http://127.0.0.1:9000/tms/get_qianshou")
        response = tms_tool.httpx.Response(
            500,
            json={"ok": False, "error_type": "RuntimeError", "error": "R13 SSO login failed"},
            request=request,
        )

        class _Response:
            def raise_for_status(self):
                raise tms_tool.httpx.HTTPStatusError("server error", request=request, response=response)

        with patch("tools.tms_tool.httpx.post", return_value=_Response()):
            result = tms_tool.call_http_service("/get_qianshou", {})

        self.assertFalse(result["ok"])
        self.assertEqual(500, result["http_status"])
        self.assertEqual("R13 SSO login failed", result["error"])

    def test_get_qianshou_forwards_account_key_to_r13_auth(self):
        captured: dict[str, Any] = {}

        def _fake_fetch(**kwargs):
            captured.update(kwargs)
            return []

        with patch("get_qianshou.fetch_qianshou", side_effect=_fake_fetch):
            result = get_qianshou.run_once(
                {
                    "r13_account_id": "r13-bound",
                    "accountKey": "r13",
                }
            )

        self.assertEqual([], result)
        self.assertEqual("r13", captured["account_key"])
        self.assertEqual("r13-bound", captured["account_id"])
        self.assertNotIn("disp_site_code", captured)

    def test_get_qianshou_rejects_missing_account_or_site_override(self):
        with self.assertRaisesRegex(RuntimeError, "account identity"):
            get_qianshou.run_once({})
        with self.assertRaisesRegex(RuntimeError, "account identity"):
            get_qianshou.run_once(
                {
                    "account_id": "generic-account-is-not-an-r13-role",
                }
            )
        with self.assertRaisesRegex(RuntimeError, "selected account session"):
            get_qianshou.run_once(
                {
                    "r13_account_id": "r13-bound",
                    "disp_site_code": "caller-site",
                }
            )

    def test_get_qianshou_uses_actual_sign_time_or_sign_site_as_sign_evidence(self):
        self.assertTrue(get_qianshou._has_confirmed_sign_signal({"signTime": "2026-08-11 16:54:54"}))
        self.assertTrue(get_qianshou._has_confirmed_sign_signal({"signSiteName": "长垣魏庄站"}))
        self.assertFalse(
            get_qianshou._has_confirmed_sign_signal(
                {"dispTime": "2026-08-11 16:54:54", "signTime": "", "signSiteName": ""}
            )
        )

    def test_registry_lists_current_core_tools_only(self):
        registry_path = Path(__file__).resolve().parents[1] / "tools" / "registry.yaml"
        registry_text = registry_path.read_text(encoding="utf-8")
        for retired in ("trigger_n8n", "sync_arrive_list", "sync_scan_codes", "sync_arrival_stats",
                        "sync_finance_bills", "init_waybills_sql_from_feishu", "r7_arrival_checkin",
                        "r7_departure_checkin", "clock_in_dual"):
            self.assertNotIn(retired, registry_text)
        self.assertIn("track_waybill", registry_text)
        self.assertIn("automation_profile", registry_text)

    def test_feishu_fixed_command_registry_is_complete_and_read_only(self):
        registrations = direct_tool_router.FEISHU_COMMAND_REGISTRATIONS
        self.assertEqual(
            {
                "sync_scan_codes": "builtin.scan_codes",
                "sync_arrive_list": "builtin.arrive_list",
                "sync_daily_send_orders": "builtin.send_order",
                "sync_yunda_send_waybills": "builtin.yunda_send_waybills",
                "sync_yunda_dispatch_forecast": "builtin.yunda_dispatch_forecast",
                "sync_arrival_stats": "builtin.arrival_stats",
                "preview_self_pickup_problems": "builtin.self_pickup_problem_upload",
                "self_pickup_problem_upload": "builtin.self_pickup_problem_upload",
                "preview_split_pending_problems": "builtin.split_pending_problem_upload",
                "split_pending_problem_upload": "builtin.split_pending_problem_upload",
            },
            dict(direct_tool_router.FIXED_FEISHU_ROUTE_KEYS),
        )
        self.assertEqual(8, len(registrations))
        with self.assertRaises(TypeError):
            direct_tool_router.FIXED_FEISHU_ROUTE_KEYS["unexpected"] = "route"

    def test_feishu_fixed_command_registry_rejects_duplicate_identity(self):
        registration = direct_tool_router.FEISHU_COMMAND_REGISTRATIONS[0]
        duplicate_id = direct_tool_router.FeishuCommandRegistration(
            registration.command_id,
            "builtin.other",
            ("other_tool",),
        )
        duplicate_route = direct_tool_router.FeishuCommandRegistration(
            "other_command",
            registration.route_key,
            ("other_tool",),
        )

        with self.assertRaisesRegex(RuntimeError, "ids.*unique"):
            direct_tool_router._validate_feishu_command_registrations(
                (registration, duplicate_id)
            )
        with self.assertRaisesRegex(RuntimeError, "routes.*unique"):
            direct_tool_router._validate_feishu_command_registrations(
                (registration, duplicate_route)
            )

    def test_reserved_feishu_command_uses_the_fixed_router_contract(self):
        for text in (
            "同步到货清单",
            "报价 湖南省长沙市,1kg",
            "分批问题件",
            "韵达网点派件量预测主单表",
            "登录",
            "重新登录",
            "发送验证码",
            "韵达验证码登录",
            "取消扫描",
            "取消到货统计",
            "确认扫描",
            "绑定审批 23456789AB",
        ):
            with self.subTest(text=text):
                self.assertTrue(
                    direct_tool_router.is_reserved_feishu_command_text(text)
                )

        self.assertFalse(
            direct_tool_router.is_reserved_feishu_command_text("插件自定义只读日报")
        )
        self.assertFalse(direct_tool_router.is_reserved_feishu_command_text("1"))
        self.assertFalse(direct_tool_router.is_reserved_feishu_command_text("2"))

    def test_direct_router_does_not_expose_removed_r7_commands(self):
        for text in ("到达打卡", "R7 到达打卡", "发车", "R7 发车打卡"):
            with self.subTest(text=text):
                self.assertIsNone(direct_tool_router.direct_tool_request_from_text(text))
                self.assertFalse(direct_tool_router.is_reserved_feishu_command_text(text))

    def test_direct_router_maps_arrive_list_command_to_sync_tool(self):
        for text in ("执行一次arrivelist脚本", "同步到货清单", "拉取预到达清单", "arrive-list"):
            with self.subTest(text=text):
                request = direct_tool_router.direct_tool_request_from_text(text)

                self.assertIsNotNone(request)
                self.assertEqual("sync_arrive_list", request["tool_name"])
                self.assertEqual({}, request["params"])
                self.assertEqual("automation_project", request["mode"])

    def test_direct_router_maps_self_pickup_problem_command_to_preview(self):
        for text in (
            "自提到货问题件",
            "自提部到货问题件",
            "自提部到货问题件上传",
            "开单为自提件问题件",
            "大祥S站自提问题件上传",
        ):
            with self.subTest(text=text):
                request = direct_tool_router.direct_tool_request_from_text(text)

                self.assertIsNotNone(request)
                self.assertEqual("preview_self_pickup_problems", request["tool_name"])
                self.assertEqual({}, request["params"])
                self.assertEqual("automation_preview", request["mode"])
                self.assertEqual(
                    {"dry_run": False},
                    request["confirm_intent"]["dynamic_inputs"],
                )

    def test_self_pickup_problem_preview_reply_hides_account_and_session_names(self):
        reply = direct_tool_router.format_tool_reply(
            "self_pickup_problem_upload",
            {
                "success": True,
                "data": {
                    "stage": "dry_run",
                    "candidate_count": 2,
                    "source": {"sheet_title": "每日到货表"},
                    "screenshot_enabled": False,
                    "source_summaries": [
                        {
                            "source_name": "邵阳自提部",
                            "candidate_count": 1,
                            "account_id": "ronghui_self_pickup_problem",
                            "session_profile": "self_pickup_problem_upload",
                            "candidates": [{"bill_code": "R0001"}],
                        },
                        {
                            "source_name": "邵阳大祥S站自提",
                            "candidate_count": 1,
                            "account_id": "ronghui_daxiang_s",
                            "session_profile": "daxiang_s",
                            "candidates": [{"bill_code": "R0002"}],
                        },
                    ],
                },
            },
        )

        self.assertIn("邵阳自提部：1 单", reply)
        self.assertIn("邵阳大祥S站自提：1 单", reply)
        self.assertIn("R0001", reply)
        self.assertIn("R0002", reply)
        self.assertNotIn("账号", reply)
        self.assertNotIn("登录态", reply)
        self.assertNotIn("ronghui_self_pickup_problem", reply)
        self.assertNotIn("self_pickup_problem_upload", reply)
        self.assertNotIn("ronghui_daxiang_s", reply)
        self.assertNotIn("daxiang_s", reply)

    def test_direct_router_recognizes_login_send_code_intent(self):
        for text in ("登录", "登陆", "发验证码", "重新登录", "登录态验证", "TMS发验证码"):
            with self.subTest(text=text):
                self.assertEqual("choice", direct_tool_router.parse_login_send_code_session(text))

        for text in ("大祥登录", "报价登录", "价格发验证码", "price验证码"):
            with self.subTest(text=text):
                self.assertEqual("price", direct_tool_router.parse_login_send_code_session(text))

        for text in ("操作场登录", "后台发验证码", "后台保存账号登录"):
            with self.subTest(text=text):
                self.assertEqual("default", direct_tool_router.parse_login_send_code_session(text))

        for text in ("韵达登录", "韵达发验证码", "yunda验证码"):
            with self.subTest(text=text):
                self.assertEqual("yunda", direct_tool_router.parse_login_send_code_session(text))

        for text in ("1", "大祥账号", "报价账号"):
            with self.subTest(text=text):
                self.assertEqual("price", direct_tool_router.parse_login_account_choice(text))

        for text in ("2", "操作场账号", "后台保存账号"):
            with self.subTest(text=text):
                self.assertEqual("default", direct_tool_router.parse_login_account_choice(text))

        for text in ("3", "韵达账号", "yunda"):
            with self.subTest(text=text):
                self.assertEqual("yunda", direct_tool_router.parse_login_account_choice(text))

        self.assertIsNone(direct_tool_router.parse_login_send_code_session("执行一次arrivelist脚本"))

    def test_direct_router_accepts_alphanumeric_image_codes(self):
        self.assertEqual("a1B2", direct_tool_router.parse_verify_code(" a1B2 "))
        self.assertEqual("123456", direct_tool_router.parse_verify_code("123456"))
        self.assertIsNone(direct_tool_router.parse_verify_code("验证码 a1B2"))

    def test_direct_router_maps_automation_profile_commands(self):
        switch_request = direct_tool_router.direct_tool_request_from_text("切换到韵达自动化")
        self.assertIsNotNone(switch_request)
        self.assertEqual("automation_profile", switch_request["tool_name"])
        self.assertEqual({"action": "set", "profile": "yunda"}, switch_request["params"])

        status_request = direct_tool_router.direct_tool_request_from_text("当前自动化状态")
        self.assertIsNotNone(status_request)
        self.assertEqual("automation_profile", status_request["tool_name"])
        self.assertEqual({"action": "get"}, status_request["params"])

    def test_direct_router_maps_yunda_dispatch_forecast_command(self):
        request = direct_tool_router.direct_tool_request_from_text("韵达网点派件量预测主单表")

        self.assertIsNotNone(request)
        self.assertEqual("sync_yunda_dispatch_forecast", request["tool_name"])
        self.assertEqual({}, request["params"])
        self.assertEqual({}, request["dynamic_inputs"])
        self.assertEqual("automation_project", request["mode"])

    def test_direct_router_maps_yunda_send_waybills_command(self):
        request = direct_tool_router.direct_tool_request_from_text("韵达寄件运单管理")

        self.assertIsNotNone(request)
        self.assertEqual("sync_yunda_send_waybills", request["tool_name"])
        self.assertEqual({}, request["params"])
        self.assertEqual({}, request["dynamic_inputs"])
        self.assertEqual("automation_project", request["mode"])

        range_request = direct_tool_router.direct_tool_request_from_text(
            "韵达寄件运单同步从2026年5月6日到2026年5月16日"
        )
        self.assertIsNotNone(range_request)
        self.assertEqual("sync_yunda_send_waybills", range_request["tool_name"])
        self.assertEqual({}, range_request["params"])
        self.assertEqual(
            {"start_date": "2026-05-06", "end_date": "2026-05-16"},
            range_request["dynamic_inputs"],
        )

    def test_direct_router_maps_send_order_range_command(self):
        request = direct_tool_router.direct_tool_request_from_text(
            "获取当日寄件数据从2026年5月6日到2026年5月16日"
        )

        self.assertIsNotNone(request)
        self.assertEqual("sync_daily_send_orders", request["tool_name"])
        self.assertEqual({}, request["params"])
        self.assertEqual(
            {"start_date": "2026-05-06", "end_date": "2026-05-16"},
            request["dynamic_inputs"],
        )
        self.assertEqual("automation_project", request["mode"])

    def test_direct_router_maps_tracking_commands(self):
        checks = [
            ("977808459", {"tracking_number": "977808459", "provider": "yunda"}),
            ("查物流 977808459", {"tracking_number": "977808459", "provider": "yunda"}),
            ("查单号 R00014513348", {"tracking_number": "R00014513348", "provider": "ronghui"}),
            ("查运单 000123456", {"tracking_number": "000123456", "provider": "zhuanxian"}),
        ]
        for text, params in checks:
            with self.subTest(text=text):
                request = direct_tool_router.direct_tool_request_from_text(text)
                self.assertIsNotNone(request)
                self.assertEqual("track_waybill", request["tool_name"])
                self.assertEqual(params, request["params"])
                self.assertEqual("reply", request["mode"])

    def test_direct_router_returns_local_error_for_invalid_r_tracking_number(self):
        request = direct_tool_router.direct_tool_request_from_text("R000016211453")

        self.assertIsNotNone(request)
        self.assertEqual("track_waybill", request["tool_name"])
        self.assertEqual("reply", request["mode"])
        self.assertEqual({"tracking_number": "R000016211453", "provider": "ronghui"}, request["params"])
        self.assertEqual(
            {
                "success": False,
                "error": "单号格式错误：R 开头融辉单号应为 R+11位主单或 R+15位子单，请检查是否多输/少输数字。",
                "error_code": "INVALID_TRACKING_NUMBER",
            },
            request["local_result"],
        )

    def test_track_waybill_reply_formats_routes_newest_first(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "yunda",
                    "tracking_number": "977808459",
                    "route_rows": [
                        {
                            "scan_time": "2026-05-10 17:28:54",
                            "status": "揽收",
                            "description": "快件在【湖南邵阳双清滨江公司】已揽件开单",
                            "scan_station": "湖南邵阳双清滨江公司",
                            "contact": "湖南邵阳双清滨江公司：0739-1111111",
                        },
                        {
                            "scan_time": "2026-05-12 13:11:45",
                            "status": "签收",
                            "description": "快件已被客户【指定位置】签收",
                            "scan_station": "客户指定位置",
                            "contact": "客户指定位置：无",
                        },
                    ],
                    "waybill_stub": {
                        "pieces": "2 件",
                        "disp_site": "湖南邵阳双清滨江公司",
                        "delivery_method": "自提",
                        "recipient_name": "张三",
                        "recipient_phone": "13800000000",
                    },
                },
            },
        )

        self.assertIn("查询单号：977808459", reply)
        self.assertLess(reply.index("最新路由："), reply.index("最初开单路由："))
        self.assertIn("网点信息：客户指定位置", reply)
        self.assertIn("扫描时间：2026-05-12 13:11:45", reply)
        self.assertIn("路由信息：快件已被客户【指定位置】签收", reply)
        self.assertIn("网点信息：湖南邵阳双清滨江公司", reply)
        self.assertIn("扫描时间：2026-05-10 17:28:54", reply)
        self.assertIn("货物件数：2 件", reply)
        self.assertIn("目的站点：湖南邵阳双清滨江公司", reply)
        self.assertIn("派送方式：自提", reply)
        self.assertIn("收货人：张三 13800000000", reply)
        self.assertNotIn("开单件数：", reply)

    def test_track_waybill_reply_shows_payment_type_and_to_pay_amount_only_when_due(self):
        def reply_for(stub):
            return direct_tool_router.format_tool_reply(
                "track_waybill",
                {"success": True, "data": {
                    "type": "yunda", "tracking_number": "900000001",
                    "route_rows": [{"scan_time": "2026-05-10 17:28:54", "status": "揽收",
                                    "description": "已揽件开单", "scan_station": "示例网点"}],
                    "waybill_stub": stub,
                }},
            )

        due = reply_for({"payment_type": "到付", "to_pay_amount": "90.00", "cod_amount": "0.00"})
        self.assertIn("付款方式：到付\n到付金额：90.00 元", due)
        cash = reply_for({"payment_type": "现金", "to_pay_amount": "0.00"})
        self.assertIn("付款方式：现金", cash)
        self.assertNotIn("到付金额", cash)
        self.assertIn("付款方式：无数据", reply_for({}))

    def test_track_waybill_reply_replaces_yunda_voucher_segment_with_contact(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "yunda",
                    "tracking_number": "978810106",
                    "route_rows": [
                        {
                            "scan_time": "2026-05-22 01:35:14",
                            "status": "到达",
                            "description": (
                                "快件在【辽宁沈阳分拨中心】正发往【吉林长春分拨中心】扫描员是【沈建】  "
                                "凭证号:56011489523;线路名称:沈阳ZZ-长春ZZ;预计发车:2026-05-22 09:00:00;"
                                "预计到达:2026-05-22 14:10:00;实际发车:2026-05-22 07:00:43;实际到达: "
                            ),
                            "contact": "辽宁沈阳分拨中心：分拨经理【李东伟】；分拨客服电话【024-89512469】",
                        }
                    ],
                },
            },
        )

        self.assertIn(
            "路由信息：快件在【辽宁沈阳分拨中心】正发往【吉林长春分拨中心】扫描员是【沈建】",
            reply,
        )
        self.assertIn("货物跟踪查询电话：辽宁沈阳分拨中心：分拨经理【李东伟】；分拨客服电话【024-89512469】", reply)
        self.assertNotIn("凭证号", reply)
        self.assertNotIn("线路名称", reply)

    def test_track_waybill_reply_expands_yunda_problem_routes_until_network_handoff(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "yunda",
                    "tracking_number": "980392474",
                    "route_rows": [
                        {
                            "scan_time": "2026-05-30 18:23:01",
                            "status": "揽收",
                            "description": "快件在【湖南邵阳双清滨江公司】已揽件开单",
                            "scan_station": "湖南邵阳双清滨江公司",
                        },
                        {
                            "scan_time": "2026-06-02 03:03:41",
                            "status": "发件扫描",
                            "description": "快件在【江西南昌分拨中心】正发往【江西九江修水公司】扫描员是【邹循峰】",
                            "scan_station": "江西南昌分拨中心",
                        },
                        {
                            "scan_time": "2026-06-03 07:59:11",
                            "status": "问题",
                            "description": "【江西九江修水公司】已进行【问题】扫描【问题】原因【分拨/网点/乡镇自提】备注【无标签，请问是贵司货物不？】",
                            "scan_station": "江西九江修水公司",
                        },
                        {
                            "scan_time": "2026-06-03 14:19:30",
                            "status": "问题",
                            "description": "【湖南邵阳双清滨江公司】已进行【问题】扫描【问题】原因【运单调整审核】备注【目的地址信息变更】",
                            "scan_station": "湖南邵阳双清滨江公司",
                        },
                    ],
                },
            },
        )

        latest_index = reply.index("路由信息：【湖南邵阳双清滨江公司】已进行【问题】扫描")
        previous_problem_index = reply.index("路由信息：【江西九江修水公司】已进行【问题】扫描")
        handoff_index = reply.index("路由信息：快件在【江西南昌分拨中心】正发往【江西九江修水公司】")
        opening_index = reply.index("最初开单路由：")
        self.assertLess(latest_index, previous_problem_index)
        self.assertLess(previous_problem_index, handoff_index)
        self.assertLess(handoff_index, opening_index)
        self.assertIn("前序路由1：", reply)
        self.assertIn("前序路由2：", reply)

    def test_track_waybill_reply_keeps_single_yunda_latest_route_when_handoff_is_latest(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "yunda",
                    "tracking_number": "980392474",
                    "route_rows": [
                        {
                            "scan_time": "2026-05-30 18:23:01",
                            "status": "揽收",
                            "description": "快件在【湖南邵阳双清滨江公司】已揽件开单",
                            "scan_station": "湖南邵阳双清滨江公司",
                        },
                        {
                            "scan_time": "2026-06-03 07:59:11",
                            "status": "问题",
                            "description": "【江西九江修水公司】已进行【问题】扫描【问题】原因【分拨/网点/乡镇自提】",
                            "scan_station": "江西九江修水公司",
                        },
                        {
                            "scan_time": "2026-06-03 14:19:30",
                            "status": "发件扫描",
                            "description": "快件在【江西南昌分拨中心】正发往【江西九江修水公司】扫描员是【邹循峰】",
                            "scan_station": "江西南昌分拨中心",
                        },
                    ],
                },
            },
        )

        self.assertIn("路由信息：快件在【江西南昌分拨中心】正发往【江西九江修水公司】", reply)
        self.assertNotIn("前序路由1：", reply)
        self.assertNotIn("路由信息：【江西九江修水公司】已进行【问题】扫描", reply)

    def test_track_waybill_reply_formats_ronghui_tms_route_rows(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "ronghui_tms",
                    "tracking_number": "R00014513348",
                    "route_rows": [
                        {
                            "scan_time": "2026-05-10 19:20:58",
                            "type": "网点开单",
                            "description": "快件在【泉州德化站】完成收件扫描",
                            "scan_station": "泉州德化站",
                            "contact": "泉州德化站: 0595-1111111",
                        },
                        {
                            "scan_time": "2026-05-12 19:20:58",
                            "type": "到达",
                            "description": "快件到达【湖南邵阳集配站】",
                            "scan_station": "湖南邵阳集配站",
                            "contact": "湖南邵阳集配站: 0739-5455259",
                        }
                    ],
                    "waybill_stub": {
                        "pieces": "3 件",
                        "goods_name": "吨袋",
                        "disp_site": "萧山分拨",
                        "recipient_name": "李四",
                        "recipient_phone": "13900000000",
                        "recipient_phone_extension": "1097",
                        "recipient_address": "湖南省邵阳市双清区建设南路1号",
                    },
                    "arrival_progress": {"arrived_quantity": 2},
                },
            },
        )

        self.assertIn("查询单号：R00014513348", reply)
        self.assertIn("网点信息：湖南邵阳集配站", reply)
        self.assertIn("扫描时间：2026-05-12 19:20:58", reply)
        self.assertIn("路由信息：快件到达【湖南邵阳集配站】", reply)
        self.assertIn("货物跟踪查询电话：湖南邵阳集配站: 0739-5455259", reply)
        self.assertIn("网点信息：泉州德化站", reply)
        self.assertIn("扫描时间：2026-05-10 19:20:58", reply)
        self.assertIn("货物件数：3 件", reply)
        self.assertIn("目的站点：萧山分拨", reply)
        self.assertIn("货物名称：吨袋", reply)
        self.assertIn("收货人：李四 13900000000 分机号：1097", reply)
        self.assertIn("收货地址：湖南省邵阳市双清区建设南路1号", reply)
        self.assertIn("开单/到达：3 件 / 2 件", reply)

    def test_track_waybill_reply_uses_arrival_progress_for_ronghui_tms_arrived_count(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "ronghui_tms",
                    "tracking_number": "R00014513348",
                    "route_rows": [
                        {
                            "scan_time": "2026-05-12 19:20:58",
                            "type": "到达",
                            "description": "快件到达【湖南邵阳集配站】",
                            "scan_station": "湖南邵阳集配站",
                        }
                    ],
                    "waybill_stub": {
                        "pieces": "3 件",
                        "recipient_name": "李四",
                        "recipient_phone": "13900000000",
                    },
                    "arrival_progress": {
                        "expected_quantity": 3,
                        "arrived_quantity": 1,
                    },
                },
            },
        )

        self.assertIn("开单/到达：3 件 / 1 件", reply)

    def test_track_waybill_reply_shows_no_data_when_arrival_progress_is_missing(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "ronghui_tms",
                    "tracking_number": "R00014513348",
                    "route_rows": [
                        {
                            "scan_time": "2026-06-02 19:20:58",
                            "type": "到达",
                            "description": "快件到达【湖南邵阳集配站】",
                            "scan_station": "湖南邵阳集配站",
                        }
                    ],
                    "waybill_stub": {
                        "pieces": "3 件",
                        "recipient_name": "李四",
                        "recipient_phone": "13900000000",
                    },
                    "child_detail_rows": [{}, {}],
                },
            },
        )

        self.assertIn("开单/到达：3 件 / 无数据", reply)

    def test_track_waybill_reply_keeps_explicit_zero_arrival_count(self):
        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "ronghui_tms",
                    "tracking_number": "R00014513348",
                    "route_rows": [
                        {
                            "scan_time": "2026-06-02 19:20:58",
                            "type": "发件",
                            "description": "快件在【长沙分拨】完成发件扫描",
                            "scan_station": "长沙分拨",
                        }
                    ],
                    "waybill_stub": {"pieces": "3 件"},
                    "arrival_progress": {"arrived_quantity": 0},
                },
            },
        )

        self.assertIn("开单/到达：3 件 / 0 件", reply)

    def test_track_waybill_reply_hides_arrival_line_for_daxiang_opening_station(self):
        for opening_station in ("邵阳大祥站", "邵阳大祥S站"):
            with self.subTest(opening_station=opening_station):
                reply = direct_tool_router.format_tool_reply(
                    "track_waybill",
                    {
                        "success": True,
                        "data": {
                            "type": "ronghui_tms",
                            "tracking_number": "2003441423",
                            "route_rows": [
                                {
                                    "scan_time": "2026-05-30 12:49:31",
                                    "type": "网点开单",
                                    "description": f"快件在【{opening_station}】完成收件扫描",
                                    "scan_station": opening_station,
                                    "contact": f"{opening_station}: 0739-5186128",
                                },
                                {
                                    "scan_time": "2026-06-01 14:08:24",
                                    "type": "发件扫描",
                                    "description": "快件在【沈阳分拨】完成发件扫描",
                                    "scan_station": "沈阳分拨",
                                    "contact": "沈阳分拨: 024-31729337",
                                },
                            ],
                            "waybill_stub": {
                                "pieces": "6件",
                                "goods_name": "泵",
                                "recipient_name": "陈浩",
                                "recipient_phone": "18602419426",
                                "recipient_address": "辽宁省沈阳市皇姑区观音路20-6号",
                            },
                            "arrival_progress": {"arrived_quantity": 0},
                        },
                    },
                )

                self.assertIn(f"网点信息：{opening_station}", reply)
                self.assertIn("货物名称：泵", reply)
                self.assertIn("货物件数：6件", reply)
                self.assertNotIn("开单/到达：", reply)
                self.assertNotIn("开单件数：", reply)

    def _run_ronghui_with_stale_cache(self, stub, detail_response=None):
        code = "R00000000001"
        tracking = {
            "ok": True,
            "data": {
                "ok": True,
                "type": "ronghui_tms",
                "tracking_number": code,
                "route_rows": [{"scan_time": "2026-05-12 19:20:58", "description": "快件到达示例分拨"}],
                "waybill_stub": {"pieces": "3 件", "weight": "36kg", **stub},
            },
        }
        cache = {
            "tracking_number": code,
            "goods_name": "测试货物",
            "package_type": "缓存旧包装",
            "recipient_name": "缓存旧收件人",
            "recipient_phone": "00000000009",
            "recipient_address": "缓存旧地址",
            "destination_station": "缓存旧站",
            "settlement_weight": "98.00",
            "expected_quantity": 3,
            "arrived_quantity": 1,
        }
        responses = [tracking] if detail_response is None else [tracking, detail_response]
        with (
            patch.object(track_waybill_tool, "call_http_service", side_effect=responses) as http,
            patch.object(track_waybill_tool, "get_waybill_tracking_cache", return_value=cache),
            patch.object(track_waybill_tool, "_lookup_feishu_arrival_progress", side_effect=AssertionError),
        ):
            result = track_waybill_tool.run_track_waybill({"tracking_number": code})

        calls = http.call_args_list
        self.assertEqual(len(responses), len(calls))
        self.assertEqual("/tms/tracking_query", calls[0].args[0])
        self.assertIs(False, calls[0].args[1]["params"]["decrypt_masked"])
        if detail_response is not None:
            self.assertEqual("/query_waybill_detail", calls[1].args[0])
            self.assertEqual([code], calls[1].args[1]["bill_codes"])
        reply = direct_tool_router.format_track_waybill_reply({"success": True, "data": result})
        self.assertIn("快件到达示例分拨", reply)
        self.assertNotIn("缓存旧", reply)
        self.assertNotIn(cache["recipient_phone"], reply)
        self.assertNotIn(cache["settlement_weight"], reply)
        return result, reply

    def test_track_waybill_tool_merges_waybill_cache_for_ronghui_tms_summary(self):
        result, reply = self._run_ronghui_with_stale_cache(
            {"recipient_name": "新**"}, {"ok": False, "error": "示例详情读取失败"}
        )
        self.assertIn(result["waybill_detail_error"], reply)
        self.assertIn("结算重量：查询失败", reply)
        self.assertIn("包装类型：查询失败", reply)
        self.assertEqual("测试货物", result["waybill_stub"]["goods_name"])
        self.assertEqual(1, result["arrival_progress"]["arrived_quantity"])
        self.assertIn("收货人：新**", reply)
        self.assertIn("收货地址：无数据", reply)
        self.assertIn("目的站点：无数据", reply)

    def test_track_waybill_tool_keeps_live_tms_arrival_over_stale_zero_cache(self):
        with patch(
            "tools.track_waybill_tool.call_http_service",
            return_value={
                "ok": True,
                "data": {
                    "ok": True,
                    "type": "ronghui_tms",
                    "tracking_number": "R00018097100",
                    "route_rows": [
                        {
                            "scan_time": "2026-07-16 12:59:10",
                            "scan_type": "卸车",
                            "description": "快件在【邵阳操作场】完成卸车",
                            "scan_station": "邵阳操作场",
                        }
                    ],
                    "waybill_stub": {"pieces": "100 件"},
                    "arrival_progress": {
                        "expected_quantity": 100,
                        "arrived_quantity": 100,
                        "pending_quantity": 0,
                        "source": "ronghui_tms_child_distribution",
                    },
                },
            },
        ), patch(
            "tools.track_waybill_tool.get_waybill_tracking_cache",
            return_value={
                "tracking_number": "R00018097100",
                "expected_quantity": 100,
                "arrived_quantity": 0,
                "pending_quantity": 100,
            },
        ):
            result = track_waybill_tool.run_track_waybill({"tracking_number": "R00018097100"})

        self.assertEqual(100, result["arrival_progress"]["arrived_quantity"])
        self.assertEqual(0, result["arrival_progress"]["pending_quantity"])
        self.assertEqual("ronghui_tms_child_distribution", result["arrival_progress"]["source"])

    def test_track_waybill_tool_recomputes_cached_derived_fields_for_live_arrival_count(self):
        with patch(
            "tools.track_waybill_tool.call_http_service",
            return_value={
                "ok": True,
                "data": {
                    "ok": True,
                    "type": "ronghui_tms",
                    "tracking_number": "R00018097100",
                    "route_rows": [],
                    "arrival_progress": {
                        "arrived_quantity": 100,
                        "source": "ronghui_tms_child_distribution",
                    },
                },
            },
        ), patch(
            "tools.track_waybill_tool.get_waybill_tracking_cache",
            return_value={
                "tracking_number": "R00018097100",
                "expected_quantity": 100,
                "arrived_quantity": 0,
                "pending_quantity": 100,
                "arrival_status": "pending",
                "first_arrival_at": "2026-07-16 12:48:00",
            },
        ):
            result = track_waybill_tool.run_track_waybill({"tracking_number": "R00018097100"})

        self.assertEqual(100, result["arrival_progress"]["arrived_quantity"])
        self.assertEqual(0, result["arrival_progress"]["pending_quantity"])
        self.assertEqual("completed", result["arrival_progress"]["arrival_status"])
        self.assertEqual("2026-07-16 12:48:00", result["arrival_progress"]["first_arrival_at"])

    def test_track_waybill_tool_fetches_detail_when_stub_recipient_is_masked(self):
        detail = {
            "tracking_number": "R00000000001",
            "recipient_name": "新收件人",
            "recipient_phone": "00000000002",
            "recipient_address": "测试新地址",
            "destination_station": "测试新站",
            "package_type": "木箱",
            "settlement_weight": "12.50",
        }
        _, reply = self._run_ronghui_with_stale_cache(
            {
                "recipient_name": "新**",
                "recipient_phone": "000****0002",
                "recipient_address": "首查旧地址",
                "disp_site": "首查旧站",
                "package_type": "首查旧包装",
                "settlement_weight": "9kg",
            },
            {"ok": True, "items": [detail]},
        )
        self.assertIn("收货人：新收件人 00000000002", reply)
        self.assertIn("收货地址：测试新地址", reply)
        self.assertIn("目的站点：测试新站", reply)
        self.assertIn("货物名称：测试货物\n包装类型：木箱\n货物件数：3 件", reply)
        self.assertIn("结算重量：12.50 公斤", reply)
        self.assertNotIn("首查旧", reply)
        self.assertNotIn("脱敏", reply)

    def test_ronghui_checks_each_live_field_and_preserves_zero_settlement_weight(self):
        complete = {
            "recipient_name": "新收件人",
            "recipient_phone": "00000000002",
            "recipient_address": "测试新地址",
            "disp_site": "测试新站",
            "package_type": "纸箱*3",
            "settlement_weight": "0kg",
        }
        detail = {**complete, "tracking_number": "R00000000001", "settlement_weight": 0}
        detail["destination_station"] = detail.pop("disp_site")
        for missing in (None, *complete):
            with self.subTest(missing=missing):
                stub = {key: value for key, value in complete.items() if key != missing}
                response = {"ok": True, "items": [detail]} if missing else None
                _, reply = self._run_ronghui_with_stale_cache(stub, response)
                self.assertIn("收货人：新收件人 00000000002", reply)
                self.assertIn("收货地址：测试新地址", reply)
                self.assertIn("目的站点：测试新站", reply)
                self.assertIn("包装类型：纸箱*3", reply)
                self.assertIn("结算重量：0 公斤", reply)

    def test_ronghui_empty_detail_package_preserves_live_tracking_package(self):
        _, reply = self._run_ronghui_with_stale_cache(
            {"package_type": "纸箱"},
            {"ok": True, "items": [{"tracking_number": "R00000000001", "package_type": ""}]},
        )
        self.assertIn("包装类型：纸箱", reply)

    def test_ronghui_rejects_wrong_primary_tracking_number_before_lookup(self):
        response = {"ok": True, "data": {"type": "ronghui_tms", "tracking_number": "R00000000002"}}
        with (
            patch.object(track_waybill_tool, "call_http_service", return_value=response) as http,
            patch.object(track_waybill_tool, "get_waybill_tracking_cache") as cache,
            patch.object(track_waybill_tool, "_lookup_feishu_arrival_progress", side_effect=AssertionError),
        ):
            result = track_waybill_tool.run_track_waybill({"tracking_number": "R00000000001"})
        self.assertTrue(result["error"])
        http.assert_called_once()
        cache.assert_not_called()

    def test_ronghui_still_masked_detail_reports_masking_and_missing_settlement_weight(self):
        masked = {"recipient_name": "新**", "recipient_phone": "000****0002"}
        _, reply = self._run_ronghui_with_stale_cache(
            masked, {"ok": True, "items": [{"tracking_number": "R00000000001", **masked}]}
        )
        self.assertIn("收货人：新** 000****0002", reply)
        self.assertIn("脱敏", reply)
        self.assertIn("包装类型：无数据", reply)
        self.assertIn("结算重量：无数据", reply)

    def test_ronghui_rejects_mismatched_or_duplicate_detail_rows(self):
        detail = {
            "requested_bill_code": "R00000000001",
            "tracking_number": "R00000000001",
            "package_type": "不可采用的包装",
            "recipient_name": "不可采用的收件人",
            "recipient_phone": "00000000003",
            "settlement_weight": "79.50",
        }
        for case, rows in (
            ("错单", [{**detail, "tracking_number": "R00000000002"}]),
            ("重复", [detail, dict(detail)]),
        ):
            with self.subTest(case=case):
                result, reply = self._run_ronghui_with_stale_cache(
                    {"recipient_name": "新**"}, {"ok": True, "items": rows}
                )
                self.assertIn(result["waybill_detail_error"], reply)
                self.assertIn("结算重量：查询失败", reply)
                self.assertIn("包装类型：查询失败", reply)
                self.assertNotIn("不可采用", reply)
                self.assertNotIn("00000000003", reply)
                self.assertNotIn("79.50", reply)

    def test_track_waybill_tool_reads_yunda_recipient_decrypted_in_the_same_query(self):
        tracking_params: list[dict] = []

        def _fake_call_http_service(endpoint, params):
            if endpoint != "/tms/tracking_query":
                raise AssertionError(endpoint)
            tracking_params.append(params["params"])
            return {"ok": True, "data": {
                "ok": True, "type": "yunda", "tracking_number": "622720231", "route_rows": [],
                "waybill_stub": {"recipient_name": "田**", "recipient_phone": "18400000069-7593"},
            }}

        with (
            patch("tools.track_waybill_tool.call_http_service", side_effect=_fake_call_http_service),
            patch("tools.track_waybill_tool.get_waybill_tracking_cache", return_value={}),
        ):
            result = track_waybill_tool.run_track_waybill({"tracking_number": "622720231"})

        self.assertEqual("yunda", tracking_params[0]["provider"])
        self.assertNotIn("decrypt_masked", tracking_params[0])  # Agent default: decrypt
        self.assertEqual("18400000069-7593", result["waybill_stub"]["recipient_phone"])

    def test_track_waybill_tool_uses_feishu_arrival_sheet_when_db_cache_missing(self):
        sheet_values = [
            [
                "运单编号",
                "货物名称",
                "包装类型",
                "派送方式",
                "件数",
                "回单号",
                "实际重量",
                "体积",
                "备注",
                "目的站点",
                "收件人",
                "收件电话",
                "收件地址",
                "结算重量",
                "体积重",
                "运费",
                "支付类型",
                "到付款",
                "累计到货件数",
            ],
            ["R00014513348", "", "", "", "3", "", "", "", "", "", "李四", "13900000000", "", "", "", "", "", "", "1"],
        ]

        with (
            patch(
                "tools.track_waybill_tool.call_http_service",
                return_value={
                    "ok": True,
                    "data": {
                        "ok": True,
                        "type": "ronghui_tms",
                        "tracking_number": "R00014513348",
                        "route_rows": [
                            {
                                "scan_time": "2026-06-02 19:20:58",
                                "type": "到达",
                                "description": "快件到达【湖南邵阳集配站】",
                                "scan_station": "湖南邵阳集配站",
                            }
                        ],
                        "waybill_stub": {
                            "pieces": "3 件",
                            "recipient_name": "李四",
                            "recipient_phone": "13900000000",
                        },
                        "child_detail_rows": [{}, {}],
                    },
                },
            ),
            patch("tools.track_waybill_tool.get_waybill_tracking_cache", return_value={}),
            patch(
                "tools.track_waybill_tool.get_workflow_resource",
                side_effect=lambda key: {
                    "spreadsheet_token": "sheet-token",
                    "range": "sheet-id!A2:S200",
                }
                if key == "phase7.arrive_primary_sheet"
                else None,
            ),
            patch(
                "tools.track_waybill_tool.feishu_operation",
                return_value={"ok": True, "data": {"valueRange": {"values": sheet_values}}},
            ),
        ):
            result = track_waybill_tool.run_track_waybill({"tracking_number": "R00014513348"})

        self.assertEqual("1", result["arrival_progress"]["arrived_quantity"])
        self.assertEqual(3, result["arrival_progress"]["expected_quantity"])

    def test_track_waybill_reply_truncates_when_feishu_text_is_too_long(self):
        rows = [
            {
                "scan_time": f"2026-05-12 13:{index:02d}:45",
                "status": "装车",
                "description": "快件在【沈阳分拨】已装车，站点客服电话【02431729337】" * 240,
            }
            for index in range(80)
        ]

        reply = direct_tool_router.format_tool_reply(
            "track_waybill",
            {
                "success": True,
                "data": {
                    "type": "yunda",
                    "tracking_number": "977808459",
                    "route_rows": rows,
                },
            },
        )

        self.assertLessEqual(len(reply.encode("utf-8")), 4000)
        self.assertIn("已截断", reply)

    def test_automation_profile_tool_sets_and_reads_profile(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            state_path = Path(tmp_dir) / "automation_profile.json"
            with patch.object(automation_profile, "STATE_PATH", state_path):
                set_result = automation_profile_tool.run_automation_profile_tool(
                    {"action": "set", "profile": "yunda"}
                )
                get_result = automation_profile_tool.run_automation_profile_tool({"action": "get"})

        self.assertTrue(set_result["ok"])
        self.assertEqual("yunda", set_result["profile"])
        self.assertEqual("韵达自动化", get_result["label"])

    def test_direct_router_keeps_departure_checkin_command_removed(self):
        for text in ("发车", "R7发车", "发车打卡"):
            with self.subTest(text=text):
                self.assertIsNone(direct_tool_router.direct_tool_request_from_text(text))

    def test_direct_router_maps_scan_command_to_scan_sync_tool(self):
        for text in ("扫描", "获取并扫描数据", "同步扫描", "“扫描”", "\u200b扫描\u200b"):
            with self.subTest(text=text):
                request = direct_tool_router.direct_tool_request_from_text(text)

                self.assertIsNotNone(request)
                self.assertEqual("sync_scan_codes", request["tool_name"])
                self.assertEqual({}, request["params"])
                self.assertEqual("automation_project", request["mode"])
