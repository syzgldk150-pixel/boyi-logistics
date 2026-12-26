"""新插件上手全流程验收（2026-12-03 用户：每次装新插件总有各种问题，要固定验收、但不要太重）。

用真实 ZIP、真实后台页面、真实插件服务端与隔离 MySQL，按用户的路线走一遍：
安装 → 打开设置选账号并保存 → 点“返回自动化”回到列表 → 设定时 → 启用 → 升级 → 暂停 → 卸载。
每一步截图，并检查三件事：页面没有英文报错、没有误报的红字、该能点的按钮能点。
不执行业务：所有平台接口都注册成“一调用就失败”，这套验收绝不碰融辉、韵达等真实平台。

新插件只要把目录名加进 ONBOARDING_PLUGINS。截图在 .task_tmp/plugin-onboarding/<插件>/。
本机运行见 docs/plugin_onboarding_acceptance.md。
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import pytest

from agent.automation_plugins.developer_v2 import build_service_v2_package
from tests.direct_invocation_fixture import direct_repository  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / "agent" / "service_v2_plugins"

# 要验收的插件（agent/service_v2_plugins 下的目录名）。新增插件在这里加一行。
ONBOARDING_PLUGINS = (
    "auto_accept_ronghui_orders_v2",
    "auto_accept_yunda_transfers_v2",
    "auto_respond_ronghui_work_orders_v2",
    "auto_respond_yunda_work_orders_v2",
    "warehouse_tracking_v2",
)

SYSTEM_LABELS = {"ronghui": "融辉", "yunda": "韵达", "best": "百世", "r7": "R7", "r13": "R13"}
# 连续 4 个以上英文单词视为没翻译的报错（版本号、单号等不受影响）。
ENGLISH_SENTENCE = re.compile(r"[A-Za-z]+(?:[ _-][A-Za-z]+){3,}")
# 卡片上不该出现的说法：只要出现就说明状态翻译又漏了。
CONFUSING_LABELS = ("依赖阻断", "状态未知", "未声明后台手动入口", "运行环境不可用")


class OnboardingAccounts:
    """每个平台两个隔离账号；状态都可用，不读任何真实账号。"""

    def __init__(self, systems):
        self.accounts = [{
            "account_id": f"onboarding-{system}-{index}", "system": system, "is_active": True,
            "name": f"验收{SYSTEM_LABELS.get(system, system)}账号{index}",
            "label": f"验收{SYSTEM_LABELS.get(system, system)}账号{index}",
            "system_label": SYSTEM_LABELS.get(system, system), "status_label": "已登录",
            "account_purpose": "general", "session_profile": f"onboarding-{system}-{index}",
        } for system in sorted(systems) for index in (1, 2)]

    def list_accounts(self, **_options):
        return [dict(item) for item in self.accounts]

    def require_active_binding_descriptor(self, account_id):
        matches = [item for item in self.accounts if item["account_id"] == account_id]
        if len(matches) != 1:
            raise ValueError("unknown onboarding account")
        return dict(matches[0])

    def public_credentials(self, account_id):
        self.require_active_binding_descriptor(account_id)
        return {"username": "onboarding-" + account_id}


class NeverCalledPrimitives(dict):
    """主程序的平台接口全部注册，但验收里一旦被调用就失败。"""

    def __init__(self):
        super().__init__()
        self.calls = []

    def get(self, key, default=None):
        def refuse(*_args, **_kwargs):
            self.calls.append(key)
            raise AssertionError(f"上手验收不应调用平台接口：{key}")
        return refuse


def _bumped(version: str) -> str:
    major, minor, patch = (int(part) for part in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


def _build_packages(plugin: str, directory: Path):
    """当前源码打一个包，再打一个只改了版本号的升级包。"""
    source = PLUGINS / plugin
    manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    first = directory / f"{plugin}-{manifest['version']}.zip"
    build_service_v2_package(source, first)
    upgrade_source = directory / "upgrade-source"
    shutil.copytree(source, upgrade_source, ignore=shutil.ignore_patterns("__pycache__"))
    upgraded = dict(manifest, version=_bumped(manifest["version"]))
    (upgrade_source / "manifest.json").write_text(
        json.dumps(upgraded, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    second = directory / f"{plugin}-{upgraded['version']}.zip"
    build_service_v2_package(upgrade_source, second)
    return manifest, first, upgraded["version"], second


class Journey:
    """一步一截图；每一步都检查页面有没有英文报错、误报红字或脚本错误。"""

    def __init__(self, page, shots: Path, instance_name: str):
        self.page, self.shots, self.name = page, shots, instance_name
        self.step = 0
        self.page_errors = []
        page.on("pageerror", lambda error: self.page_errors.append(str(error)))

    def card(self):
        return self.page.locator(".main-content:not([hidden]) [data-automation-task-row]").filter(
            has=self.page.locator(f'[data-instance-name="{self.name}"]'))

    def snap(self, title: str, *, check_card=True):
        self.step += 1
        self.page.screenshot(path=str(self.shots / f"{self.step:02d}-{title}.png"), full_page=True)
        text = self.page.locator(".main-content:not([hidden])").inner_text()
        english = ENGLISH_SENTENCE.findall(text)
        assert not english, f"第 {self.step} 步「{title}」页面出现英文：{english}"
        assert not self.page_errors, f"第 {self.step} 步「{title}」页面脚本出错：{self.page_errors}"
        if check_card:
            card_text = self.card().inner_text()
            confusing = [label for label in CONFUSING_LABELS if label in card_text]
            assert not confusing, f"第 {self.step} 步「{title}」卡片出现让人误会的说法：{confusing}"
            assert self.card().locator(".auto-project-governance--unavailable").count() == 0, (
                f"第 {self.step} 步「{title}」卡片误报红字")


@pytest.fixture
def onboarding_directory():
    directory = ROOT / ".task_tmp" / ("onb-" + uuid4().hex[:8])
    directory.mkdir(parents=True)
    try:
        yield directory
    finally:
        directory.resolve().relative_to((ROOT / ".task_tmp").resolve())
        for current, _, _ in os.walk(directory):
            Path(current).chmod(0o700)
        shutil.rmtree(directory)


@pytest.mark.parametrize("plugin", ONBOARDING_PLUGINS)
def test_new_plugin_onboarding_journey(plugin, direct_repository, onboarding_directory):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    from agent.automation_plugins.capability_proxy_v2 import (
        UNAVAILABLE_SERVICE_V2_HANDLER_KEYS, build_service_v2_capability_handler_map,
    )
    from agent.automation_plugins.production_connectors import build_production_connector_registry
    from shared.contracts import api_success
    from tests.v32_acceptance.console_fixture import ConsoleFixture
    from tests.v32_acceptance.management_fixture import ManagementFixture

    manifest, first_zip, next_version, upgrade_zip = _build_packages(plugin, onboarding_directory)
    systems = {system for role in manifest.get("account_roles", []) for system in role.get("allowed_systems", [])}
    accounts = OnboardingAccounts(systems)
    primitives = NeverCalledPrimitives()
    connectors = build_production_connector_registry(primitives)
    handlers = build_service_v2_capability_handler_map(direct_repository, connector_registry=connectors)
    handlers = {key: value for key, value in handlers.items() if key not in UNAVAILABLE_SERVICE_V2_HANDLER_KEYS}
    shots = ROOT / ".task_tmp" / "plugin-onboarding" / plugin
    shutil.rmtree(shots, ignore_errors=True)
    shots.mkdir(parents=True)
    instance_name = "上手验收" + manifest["name"]

    with ManagementFixture(connection_factory=direct_repository._connection_factory,
            runtime_root=onboarding_directory / "management", account_manager=accounts,
            broker_handlers=handlers, connector_registry=connectors,
            enable_directory_faults=False) as management:
        management.app.add_api_route("/internal/v1/admin/accounts",
            lambda: api_success({"accounts": accounts.list_accounts()}), methods=["GET"])
        with ConsoleFixture(agent_base_url=management.url, internal_token=management.internal_token,
                signing_secret=management.signing_secret,
                runtime_root=onboarding_directory / "console") as console, sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ["V32_CHROMIUM_EXECUTABLE"], headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.route("**/*", lambda route: route.continue_()
                if urlparse(route.request.url).hostname == "127.0.0.1" else route.abort())
            journey = Journey(page, shots, instance_name)
            # 像线上用户一样从概览点侧栏进自动化页（页签内打开），不直接整页打开
            console.login(page, next_path="/")
            page.locator(".sidebar a[href='/automations']").first.click()
            # 切页时先挂载 HTML，再加载安装向导脚本。等事件绑定完成后再点第一次。
            automation = page.locator('.main-content:not([hidden])[data-automation-initialized="true"]')
            install = automation.locator("[data-extension-open]")
            expect(install).to_be_visible(timeout=60000)

            try:
                # 1. 安装：拖入 ZIP（等同选择文件）→ 检查 → 填名称、勾选权限 → 安装
                install.click()
                expect(page.locator("[data-extension-dialog]")).to_be_visible()
                page.set_input_files("[data-extension-inspect-form] .extension-package-input", str(first_zip))
                expect(page.locator("[data-extension-inspection]")).to_be_visible(timeout=60000)
                page.fill("[data-extension-instance-name]", instance_name)
                page.check("[data-extension-permissions-confirmed]")
                page.click("[data-extension-install-submit]")
                expect(journey.card()).to_be_visible(timeout=60000)
                journey.snap("安装后")
                if plugin == "warehouse_tracking_v2":
                    expect(journey.card()).to_contain_text("请打开设置，确认并保存后再启用插件")

                # 2. 设置：每个账号角色选上账号，必填文字填上，其余参数留空用默认值，保存
                journey.card().get_by_role("link", name="设置").click()
                form = page.locator(".main-content:not([hidden]) [data-default-plugin-settings]")
                expect(form.locator("button[type=submit]")).to_be_enabled(timeout=60000)
                journey.snap("设置页", check_card=False)
                for group in form.locator("[data-account-role]").all():
                    group.locator("input[type=checkbox]").first.check()
                for select in form.locator("[data-account-fields] select").all():
                    select.select_option(index=1)
                # 必填的文字参数（如工单自动响应的“回复内容”）填一句虚构内容，其余留空用默认值
                for field in form.locator("input[data-config-key][type=text][required]").all():
                    field.fill("已联系投诉人响应工单诉求。处理人：测试员")
                form.locator("button[type=submit]").click()
                expect(form.locator("[data-settings-feedback]")).to_contain_text("设置已保存", timeout=90000)
                journey.snap("设置已保存", check_card=False)

                # 3. 点“返回自动化”回到原来那个页签（这里正是 12-03 启用报错的来路）
                page.locator(".main-content:not([hidden])").get_by_role("link", name=re.compile("^返回")).click()
                expect(automation).to_be_visible()
                expect(journey.card()).to_be_visible()
                journey.snap("回到列表")

                # 4. 定时：插件声明了“每隔几分钟”就设每天 8 点到 20 点每 5 分钟，否则设每天一个时间
                card = journey.card()
                if manifest["contributes"]["scheduler"]:
                    card.locator("[data-settings-toggle]").click()
                kind = card.locator("[data-plugin-schedule-kind]")
                options = kind.locator("option").evaluate_all("nodes => nodes.map(node => node.value)")
                if "interval" in options and "daily_times" in options:
                    # 切到“每天指定时间”时间隔/运行时段要藏起来（12-04 线上两种设置同时显示）
                    kind.select_option("daily_times")
                    expect(card.locator("[data-plugin-schedule-interval-field]")).to_be_hidden()
                if "interval" in options:
                    kind.select_option("interval")
                    card.locator("[data-plugin-schedule-interval]").select_option("5")
                    card.locator("[data-plugin-schedule-window]").select_option("range")
                    card.locator("[data-plugin-schedule-window-start]").select_option("08:00")
                    card.locator("[data-plugin-schedule-window-end]").select_option("20:00")
                elif "daily_times" in options:
                    kind.select_option("daily_times")
                    if card.locator("[data-schedule-time]").count() == 0:
                        card.locator("[data-add-schedule-time]").click()
                    card.locator("[data-schedule-time]").first.fill("09:00")
                if len(options) > 1:
                    card.locator("[data-plugin-configuration-save]").click()
                    # 测试环境没有起定时调度器，提示“已保存，但调度状态尚未同步”也算保存成功
                    saved = card.locator("[data-plugin-settings-feedback], [data-plugin-instance-feedback]").filter(
                        has_text="已保存")
                    expect(saved.first).to_be_visible(timeout=90000)
                    journey.snap("定时已保存")

                # 5. 保存定时后卡片版本可能已旧。先读取最新版本，一次点击只发一次启用。
                enable_posts = []
                page.on("request", lambda req: enable_posts.append(1)
                        if req.method == "POST" and urlparse(req.url).path.endswith("/enable") else None)
                page.evaluate("document.querySelector('.main-content:not([hidden])').dataset.onboardingMark = '1'")
                enable = journey.card().locator('[data-extension-action="enable"]')
                expect(enable).to_be_enabled(timeout=60000)
                enable.click()
                feedback = journey.card().locator("[data-extension-feedback]")
                expect(feedback).to_have_attribute("data-kind", "success", timeout=60000)
                expect(journey.card().locator(".automation-plugin-state")).to_have_text("已启用")
                # 启用后整页重新读取：执行按钮、项目权限都要跟着变，不能一半新一半旧
                expect(journey.card().locator("[data-run-now]")).not_to_contain_text("启用后", timeout=30000)
                # 只刷新卡片，不整页刷新（2026-12-03 用户：启用完整页刷新很突兀）
                assert page.evaluate("document.querySelector('.main-content:not([hidden])').dataset.onboardingMark") == "1"
                assert len(enable_posts) == 1
                journey.snap("已启用")

                # 6. 升级到下一个版本
                journey.card().locator('[data-extension-action="upgrade"]').click()
                page.set_input_files("[data-extension-upgrade]", str(upgrade_zip))
                page.click("[data-extension-upgrade-confirm]")
                expect(journey.card().locator("[data-extension-instance]")).to_have_attribute(
                    "data-current-version", next_version, timeout=120000)
                journey.snap("已升级")

                # 7. 暂停，再卸载
                journey.card().locator('[data-extension-action="disable"]').click()
                expect(journey.card().locator('[data-extension-action="enable"]')).to_be_visible(timeout=60000)
                journey.snap("已暂停")
                journey.card().locator('[data-extension-action="uninstall"]').click()
                page.click(".bf-confirm [data-bf-ok]")
                expect(journey.card()).to_have_count(0, timeout=60000)
                journey.snap("已卸载", check_card=False)
            except Exception:
                page.screenshot(path=str(shots / "失败时.png"), full_page=True)
                raise
            browser.close()

    assert primitives.calls == [], f"上手验收调用了平台接口：{primitives.calls}"
