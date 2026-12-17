"""Single-host Console handover. No request is replayed across a release."""

from functools import wraps
import hmac
import os
from pathlib import Path
import re
import threading

from jinja2 import FileSystemLoader
from shared import read_performance as read_metrics
from shared.release_slot import ReleaseBlocked, SlotControl, SlotIdentity, private_directory

from console.services.original_page_grants import GrantStore


class ReleaseLoader(FileSystemLoader):
    """Pin template literals before rendering, without modifying user data."""

    # Preserve the shell's pathname checks for shared CSS and console_ui.js.
    # Existing ?v= values remain independent of the selected release.
    _literal = re.compile(r"""(/static/[a-zA-Z0-9_./@-]+(?:\?v=[a-zA-Z0-9_./-]+)?)(?=['"])""")

    def __init__(self, directory, sha):
        super().__init__(directory)
        self.sha = sha

    @classmethod
    def pin(cls, source: str, sha: str) -> str:
        def add_version(match):
            url = match.group(1)
            separator = "&" if "?" in url else "?"
            return f"{url}{separator}release={sha}"

        return cls._literal.sub(add_version, source)

    def get_source(self, environment, template):
        source, filename, current = super().get_source(environment, template)
        return self.pin(source, self.sha), filename, current


def admitted(method):
    @wraps(method)
    def protected(handler):
        release = handler.release
        if release is None:
            return method(handler)
        if not release.control.enter(timeout=5.0):
            # Close without reading or executing a possibly non-idempotent body.
            handler.close_connection = True
            handler.send_error(503, "Console handover in progress")
            return
        handler.slot_held = True
        try:
            return method(handler)
        finally:
            if handler.slot_held:
                release.control.leave()
                handler.slot_held = False

    return protected


class ConsoleRelease:
    def __init__(self, app, identity: SlotIdentity):
        self.app = app
        self.identity = identity
        self._draining = threading.Event()
        self.control = SlotControl(identity, blockers=self.blockers, transition=self.transition)
        self.directory = identity.root / "console-grants"
        self.assets = Path(os.environ["BOYI_CONSOLE_ASSET_ROOT"])
        private_directory(identity.root)
        if identity.role == "active":
            self.directory.mkdir(mode=0o700, exist_ok=True)
        private_directory(self.directory)
        if not app.settings.session_secret:
            raise ReleaseBlocked("console_shared_signing_required")
        key = app.settings.session_secret.encode()
        self.tickets = GrantStore(self.directory, "ticket", key)
        self.capabilities = GrantStore(self.directory, "capability", key)
        self._check_shared_state(initialize=identity.role == "active")

    def _check_shared_state(self, *, initialize=False):
        settings = self.app.settings
        for path in (settings.runtime_dir, settings.templates_dir, self.assets):
            if not path.is_absolute() or path.resolve() != path or not path.is_dir():
                raise ReleaseBlocked("console_shared_path_invalid")
        writable = (settings.runtime_dir, settings.state_dir, settings.templates_dir, self.directory)
        if any(not os.access(path, os.W_OK | os.X_OK) for path in writable):
            raise ReleaseBlocked("console_shared_path_unwritable")
        static = self.assets / self.identity.sha / "console" / "static"
        for name in ("style.css", "console_ui.js"):
            path = static / name
            if path.resolve() != path or not path.is_file() or not os.access(path, os.R_OK):
                raise ReleaseBlocked("console_static_unavailable")
        self.app.template_store.validate_prepared()
        # A candidate must prove it will use the very same runtime, signer and
        # session database. Never persist the settings or a reusable credential.
        facts = (settings.runtime_dir, settings.templates_dir, self.assets, settings.mysql_host,
                 settings.mysql_port, settings.mysql_database, settings.session_cookie_secure)
        proof = hmac.digest(
            settings.session_secret.encode(),
            b"console-slots-v1\0" + repr(facts).encode() + b"\0" + settings.agent_internal_api_token.encode()
            + b"\0" + os.environ.get("CONSOLE_AGENT_SIGNING_SECRET", "").strip().encode(),
            "sha256",
        )
        marker = self.directory / "shared-state"
        if initialize and not marker.exists():
            with marker.open("xb") as out:
                out.write(proof)
        if not hmac.compare_digest(marker.read_bytes(), proof):
            raise ReleaseBlocked("console_shared_state_mismatch")

    def static_root(self, sha: str):
        if not re.fullmatch("[0-9a-f]{40}", sha):
            return None
        root = self.assets / sha / "console" / "static"
        if (not (self.directory / f"served-{sha}").is_file()
                or root.resolve() != root or not root.is_dir()):
            return None
        return root

    @staticmethod
    def pin_dependencies(sha: str, filename: str, payload: bytes) -> bytes:
        # Fonts must use the same URL as the preload link. The scan engine
        # needs a directory ending with a slash for its own relative URLs.
        if filename in ("style.css", "waybill_label_html.js"):
            source = payload.decode("utf-8").replace("./assets/", "/static/assets/")
            return ReleaseLoader.pin(source, sha).encode()
        if filename == "line_scan.js":
            return payload.replace(b"/static/vendor/", f"/static/_release/{sha}/vendor/".encode())
        return payload

    def blockers(self):
        queue = self.app.task_queue.snapshot()
        lock = getattr(self.app, "_automation_catalog_cache_lock", None)
        background = 0
        if lock is not None:
            with lock:
                background = len(getattr(self.app, "_automation_catalog_inflight", {}))
        return {
            "ocr_queued": queue.queued_count,
            "ocr_processing": queue.processing_count,
            "ocr_pending_rows": self.app.repository.pending_ocr_count(),
            "catalog_refresh": background,
        }

    def transition(self, action):
        if action == "freeze":
            self._draining.set()
            # The gate is now closed. A request could have enqueued async
            # work after the initial snapshot but before admission was closed.
            if any(self.blockers().values()):
                raise ReleaseBlocked("console_background_work")
        elif action == "thaw":
            self._draining = threading.Event()
        elif action in ("promote", "activate"):
            self._check_shared_state()
            if action == "activate":
                self.app.task_queue.start()
                read_metrics.start_writer(self.app.settings.runtime_dir / "logs" / "reads")
                (self.directory / f"served-{self.identity.sha}").touch(mode=0o600)

    def close(self):
        self._draining.set()
        self.control.close()

    def wait_for_next_snapshot(self, handler, interval):
        # Keep the actual read and socket write protected. An idle EventSource
        # can safely reconnect and must not prevent an otherwise idle freeze.
        draining = self._draining
        handler.slot_held = False
        self.control.leave()
        if draining.wait(interval) or not self.control.try_enter():
            handler.close_connection = True
            return False
        handler.slot_held = True
        return True
