"""Isolated Console handover drills with no MySQL or Agent connections."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import datetime, timedelta
import hashlib
import http.client
import io
import multiprocessing
from pathlib import Path
import tempfile
import secrets
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import parse_qs, urlparse

import pytest

from console import app as composition
from console.app import LocalDocFlowApp
from console.database import DocumentRepository
from console.services.original_page_grants import GrantStore
from shared.release_slot import ReleaseBlocked, slot_request


class Repository:
    def __init__(self, settings):
        self.pending = 0
        self.session = {
            "session_id": "isolated-user-id",
            "user_id": 7,
            "username": "local",
            "control_plane_role": "super_admin",
            "is_active": True,
            "expires_at": datetime.now() + timedelta(hours=1),
        }

    def initialize(self):
        pass

    def pending_ocr_count(self):
        return self.pending

    def count_admin_users(self):
        return 1

    def get_admin_session(self, value, *, by_digest=False):
        sid = self.session["session_id"]
        expected = hashlib.sha256(sid.encode()).hexdigest() if by_digest else sid
        return dict(self.session) if value == expected else None


class Handler:
    def __init__(self, **headers):
        self.headers = headers
        self.sent = {}
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, name, value):
        self.sent[name] = value

    def end_headers(self):
        pass


def command(app, action="status"):
    control = app.release.control
    target = control.identity.target()
    previous = control.command({**target, "action": "status"})
    return control.command({**previous, "action": action})


def eventually(check):
    deadline = time.monotonic() + 3
    while not check():
        assert time.monotonic() < deadline
        time.sleep(0.005)


@pytest.fixture
def slots(monkeypatch, tmp_path):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    runtime, config, assets = (tmp_path / name for name in ("runtime", "config", "releases"))
    (runtime / "state").mkdir(parents=True)
    (runtime / "state/active_template.txt").write_text("test")
    (config / "templates").mkdir(parents=True)
    (config / "templates/test.json").write_text('{"template_name": "test"}')
    for slot in ("a", "b"):
        static = assets / (slot * 40) / "console/static"
        static.mkdir(parents=True)
        (static / "style.css").write_text(slot)
        (static / "console_ui.js").write_text(slot)
    for key, value in {
        "BOYI_RELEASE_CONTROL_DIR": root, "BOYI_RELEASE_EPOCH": "1",
        "BOYI_CONSOLE_RUNTIME_DIR": runtime, "BOYI_CONSOLE_CONFIG_DIR": config,
        "BOYI_CONSOLE_ASSET_ROOT": assets, "DOCFLOW_SESSION_SECRET": secrets.token_hex(32),
        "DOCFLOW_OCR_WORKER_COUNT": "1",
    }.items():
        monkeypatch.setenv(key, str(value))
    monkeypatch.setattr(composition, "DocumentRepository", Repository)
    monkeypatch.setattr(composition, "build_qwen_provider", lambda settings: None)
    monkeypatch.setattr(composition.read_metrics, "start_writer", Mock())
    monkeypatch.setattr(LocalDocFlowApp, "_ensure_seed_admin_user", Mock(side_effect=AssertionError))
    apps = []

    def launch(role):
        slot = "A" if role == "active" else "B"
        monkeypatch.setenv("BOYI_RELEASE_SLOT", slot)
        monkeypatch.setenv("BOYI_RELEASE_ROLE", role)
        monkeypatch.setenv("BOYI_RELEASE_SHA", slot.lower() * 40)
        monkeypatch.setenv("BOYI_RELEASE_PORT", "8765" if slot == "A" else "8767")
        instance = LocalDocFlowApp()
        apps.append(instance)
        if role == "active":
            instance.release.transition("activate")
        return instance

    token = composition._CURRENT_ADMIN_USER.set(None)
    try:
        yield launch
    finally:
        composition._CURRENT_ADMIN_USER.reset(token)
        for app in apps:
            app.release.control.close()
            app.task_queue.stop()


def snapshot(directory):
    return sorted((p, p.stat().st_mtime_ns) for p in directory.rglob("*"))


def test_candidate_prepares_without_writes_activates_once_and_reads_old_assets(slots, tmp_path):
    old = slots("active")
    before = snapshot(tmp_path)
    app = slots("candidate")
    assert app.settings.port == 8767 and app.settings.host == "127.0.0.1"
    assert app.settings.agent_base_url == "http://127.0.0.1:9000"
    assert app.settings.runtime_dir == old.settings.runtime_dir
    assert not app.release.control.try_enter()
    assert command(app, "promote")["state"] == "prepared"
    assert not app.release.control.try_enter()
    assert not app.task_queue._workers
    assert snapshot(tmp_path) == before
    assert composition.read_metrics.start_writer.call_count == 1

    sha = app.release.identity.sha
    assert old.release.static_root(sha) is None
    assert command(app, "activate")["accepting"]
    assert composition.read_metrics.start_writer.call_count == 2
    assert len(app.task_queue._workers) == 1
    with pytest.raises(ReleaseBlocked):
        command(app, "activate")

    response = Handler()
    response.path = "/login"
    app.handle_get(response)
    assert response.status == 200
    html = response.wfile.getvalue()
    assert f"&release={sha}".encode() in html
    assert b"/static/style.css?v=" in html and b"/static/console_ui.js?v=" in html
    fonts = b'url("./assets/fonts/InterVariable-Latin.woff2?v=4f95b56c")'
    pinned = app.release.pin_dependencies(sha, "style.css", fonts).split(b'"')[1]
    assert pinned in html and pinned.endswith(sha.encode())
    assert app.release.pin_dependencies(sha, "line_scan.js", b'"/static/vendor/sdk/"') == (
        f'"/static/_release/{sha}/vendor/sdk/"'.encode()
    )
    for version in ("a", "b"):
        output = Handler()
        output.path = f"/static/style.css?v=previous&release={version * 40}"
        app._serve_static_file(output, "style.css")
        assert output.wfile.getvalue() == version.encode() and output.status == 200
        assert "immutable" in output.sent["Cache-Control"]
    for path in ("../style.css", "c" * 40 + "/style.css", "a" * 40 + "/%2e%2e/app.py"):
        output = Handler()
        app._serve_static_file(output, "_release/" + path)
        assert output.status == 404


def test_candidate_rejects_missing_or_different_shared_state(slots, monkeypatch, tmp_path):
    slots("active")
    with monkeypatch.context() as m:
        for value in ("", secrets.token_hex(32)):
            m.setenv("DOCFLOW_SESSION_SECRET", value)
            with pytest.raises(ReleaseBlocked):
                slots("candidate")
    (tmp_path / "runtime/state/active_template.txt").unlink()
    with pytest.raises(RuntimeError):
        slots("candidate")
    assert not (tmp_path / "runtime/state/active_template.txt").exists()


@pytest.mark.parametrize("verb", ["GET", "POST", "PUT", "PATCH", "DELETE"])
def test_all_http_methods_wait_then_dispatch_once_and_never_replay(slots, verb, monkeypatch):
    app = slots("active")
    seen = []

    def execute(handler, *args):
        seen.append(command(app)["blockers"]["admitted_requests"])
        with pytest.raises(ReleaseBlocked):
            command(app, "freeze")

    app.handle_get = app.handle_post = app.handle_proxy_write = execute
    cls = app._build_handler()
    handler = cls.__new__(cls)
    handler.path, handler.headers = "/finance/upload", {}
    handler.send_error = Mock()
    dispatch = getattr(handler, "do_" + verb)
    command(app, "freeze")
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(dispatch)
        eventually(lambda: command(app)["waiting"] == 1)
        assert not seen
        command(app, "thaw")
        pending.result(timeout=2)
    assert seen == [1] and command(app)["blockers"] == {}
    monkeypatch.setattr(app.release.control, "enter", Mock(return_value=False))
    dispatch()
    app.release.control.enter.assert_called_once_with(timeout=5.0)
    assert handler.send_error.call_args.args[0] == 503 and handler.close_connection
    assert seen == [1]


def test_idle_monitoring_stream_disconnects_but_snapshot_is_protected(slots):
    app = slots("active")
    cls = app._build_handler()
    handler = cls.__new__(cls)
    handler.path, handler.headers = "/monitoring/stream", {}
    handler.send_response = handler.send_header = handler.end_headers = Mock()
    handler.wfile = io.BytesIO()
    app.handle_get = lambda request: app._handle_monitoring_stream(request, {})

    def read_snapshot(_query):
        assert command(app)["blockers"] == {"admitted_requests": 1}
        return {"poll_interval_sec": 60}

    app._monitoring_snapshot_from_agent = read_snapshot
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(handler.do_GET)
        eventually(lambda: handler.wfile.tell() and not command(app)["blockers"])
        command(app, "freeze")
        pending.result(timeout=2)
    assert handler.close_connection
    assert handler.wfile.getvalue().count(b"event: snapshot") == 1
    assert command(app, "thaw")["accepting"]


def test_ocr_queue_processing_stranded_rows_and_async_reads_block_release(slots):
    app = slots("active")
    release_worker = threading.Event()
    app.task_queue.handler = lambda _id: release_worker.wait(5)
    try:
        assert app.task_queue.enqueue(1)
        eventually(lambda: command(app)["blockers"].get("ocr_processing"))
        assert app.task_queue.enqueue(2)
        assert command(app)["blockers"] == {"ocr_queued": 1, "ocr_processing": 1}
        with pytest.raises(ReleaseBlocked):
            command(app, "freeze")
    finally:
        release_worker.set()
    eventually(lambda: not command(app)["blockers"])
    app.repository.pending = 1
    assert command(app)["blockers"] == {"ocr_pending_rows": 1}
    with pytest.raises(ReleaseBlocked):
        command(app, "freeze")
    app.repository.pending = 0
    app._automation_catalog_cache_lock = threading.Lock()
    app._automation_catalog_inflight = {"active": object()}
    assert command(app)["blockers"] == {"catalog_refresh": 1}
    app._automation_catalog_inflight.clear()
    assert command(app, "freeze")["state"] == "frozen"


def test_ocr_claim_checks_changed_row_and_expected_status():
    repo = DocumentRepository(SimpleNamespace())
    cursor = Mock(rowcount=0)
    repo.connect = lambda: nullcontext(SimpleNamespace(cursor=lambda: cursor))
    assert not repo.update_document(42, expected_status="queued", status="processing")
    sql, params = cursor.execute.call_args.args
    assert sql.endswith("WHERE id = %s AND status = %s")
    assert params[-2:] == [42, "queued"]
    cursor.rowcount = 1
    assert repo.update_document(42, expected_status="approved", status="queued")
    cursor.fetchone.return_value = {"pending": 4}
    assert repo.pending_ocr_count() == 4
    assert "'uploaded','queued','processing'" in cursor.execute.call_args.args[0]
    repo.get_admin_session("digest", by_digest=True)
    assert "SHA2(s.session_id, 256) = %s" in cursor.execute.call_args.args[0]


def test_cross_slot_ticket_session_and_capability_with_single_winner(slots):
    old, new = slots("active"), slots("candidate")
    command(new, "promote")
    command(new, "activate")
    sid = old.repository.session["session_id"]
    cookie = old._encode_session_cookie(sid)
    assert new._decode_session_cookie(cookie) == sid
    launch = Handler(Host="boyi.homes", Cookie=f"docflow_admin_session={cookie}")
    old._mint_isolated_original_page_ticket(launch, "yunda")
    ticket = parse_qs(urlparse(launch.sent["Location"]).query)["ticket"][0]

    barrier = threading.Barrier(2)

    def exchange(target):
        handler = Handler(Host="www.boyi.homes")
        barrier.wait(timeout=2)
        target._exchange_original_page_ticket(handler, "yunda", ticket)
        return handler

    with ThreadPoolExecutor() as pool:
        attempts = list(pool.map(exchange, [old, new]))
    assert sorted(result.status for result in attempts) == [303, 401]
    issued = next(response for response in attempts if response.status == 303)
    capability = issued.sent["Set-Cookie"].split(";")[0]
    for target in (old, new):
        assert target._authorize_isolated_original_page(Handler(Cookie=capability), "yunda")
    for path in old.release.directory.iterdir():
        material = path.name.encode() + path.read_bytes()
        for value in (sid, cookie, ticket, capability.partition("=")[2]):
            assert value.encode() not in material
    new.repository.session["is_active"] = False
    assert not new._authorize_isolated_original_page(Handler(Cookie=capability), "yunda")


def test_grants_expire_and_reject_forged_or_swapped_state(tmp_path):
    store = GrantStore(tmp_path, "ticket", secrets.token_bytes(32))
    state = {"provider": "yunda", "session_id": "isolated", "expires_at": time.time() - 1}
    store["issued"] = state
    store._path("forged").write_bytes(store._path("issued").read_bytes())
    assert store.get("forged") is None
    store.prune(time.time())
    assert store.get("issued") is None


def run_real_console(sender):
    """Start the real service with a stubbed business boundary on an ephemeral port."""
    class ProbeServer(composition.ConsoleHTTPServer):
        def server_activate(self):
            super().server_activate()
            sender.send(self.server_port)

    composition.ConsoleHTTPServer = ProbeServer
    composition.DocumentRepository = Repository
    composition.build_qwen_provider = lambda settings: None
    composition._validate_console_service_identity = lambda: None
    composition.read_metrics.start_writer = lambda directory: None
    composition.LocalDocFlowApp().run()


def test_console_process_waits_for_activation_and_cleans_control_socket(slots, monkeypatch):
    parent = Path(__file__).resolve().parents[1] / ".task_tmp/v3/console"
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix="ctl-") as root:
        monkeypatch.setenv("BOYI_RELEASE_CONTROL_DIR", root)
        slots("active")
        identity = slots("candidate").release.identity
        monkeypatch.setenv("BOYI_RELEASE_PORT", "0")
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        process = context.Process(target=run_real_console, args=(sender,))
        process.start()
        sender.close()
        try:
            assert receiver.poll(10)
            port = receiver.recv()
            eventually(identity.address.is_socket)
            previous = slot_request(identity)
            assert previous["state"] == "standby" and previous["pid"] == process.pid

            def open_login():
                client = http.client.HTTPConnection("127.0.0.1", port, timeout=6)
                try:
                    client.request("GET", "/login")
                    response = client.getresponse()
                    assert response.status == 200
                    return response.read()
                finally:
                    client.close()

            with ThreadPoolExecutor() as pool:
                pending = pool.submit(open_login)
                eventually(lambda: slot_request(identity)["waiting"] == 1)
                prepared = slot_request(identity, "promote", previous=previous)
                assert prepared["state"] == "prepared" and not pending.done()
                active = slot_request(identity, "activate", previous=prepared)
                assert b"release=" + identity.sha.encode() in pending.result(timeout=3)
            eventually(lambda: not slot_request(identity)["blockers"])
            assert slot_request(identity, "freeze", previous=active)["state"] == "frozen"
        finally:
            receiver.close()
            process.terminate()
            process.join(timeout=5)
            if process.is_alive():
                process.kill()
                process.join(timeout=5)
        assert process.exitcode == 0 and not identity.address.exists()


def test_legacy_entry_and_managed_package_prefer_this_release(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    shadow = tmp_path / "site-packages" / "console"
    shadow.mkdir(parents=True)
    (shadow / "__init__.py").write_text("raise ImportError('unrelated installed console package')")
    env = {"PYTHONPATH": f"{repo}:{repo / 'agent'}:{shadow.parent}"}
    for cwd, entry in ((repo / "console", "import app"), (tmp_path, "import console.app as app")):
        subprocess.run(
            [sys.executable, "-B", "-c", entry + "\n"
             "from pathlib import Path\n"
             "from console.services import release, original_page_grants\n"
             "from shared import release_slot\n"
             "import sys\n"
             "root = Path(sys.argv[1])\n"
             "assert app.load_settings().runtime_dir == root / 'console/runtime'\n"
             "assert release_slot.SlotIdentity.from_env('console') is None\n"
             "for module in (app, release, original_page_grants, release_slot):\n"
             "    assert Path(module.__file__).is_relative_to(root)\n", str(repo)],
            cwd=cwd, env=env, timeout=15, check=True,
        )
