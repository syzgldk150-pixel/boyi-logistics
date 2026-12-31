"""Real 148→149→150 ledger, two-way slot rollback and exclusive Agent ownership.

Requires the three pinned Git commits and an explicitly disposable MySQL 8.
Only systemd, the traffic router and the installed environment are simulated.
"""
from contextlib import contextmanager, redirect_stdout
from dataclasses import replace
from functools import partial
import importlib.util
from io import StringIO
import os
from pathlib import Path
import shutil
import sys
import tempfile
from uuid import uuid4

import pymysql
import pytest

from deploy import migration_bridge as review, release_archive
from deploy.slots import host
from deploy.slots.coordinator import Coordinator, read_history
from scripts import run_migrations
from shared.release_slot import ReleaseBlocked, SlotControl, slot_request
from tests import test_mysql_orchestration_integration as orchestration
from tests.mysql_database_cleanup import drop_test_database
from tests.test_v3_transfer import DrillHost

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_MYSQL_INTEGRATION") != "1" or os.getenv("V3_ISOLATED_MYSQL") != "1",
    reason="requires explicit V3 opt-in and isolated MySQL",
)
BRIDGES = {148: "a" * 40, 149: "b" * 40}
ORDINARY = {149: "c" * 40, 150: "d" * 40}
SECOND_BRIDGE_149 = "e" * 40
SCRIPTS = (
    "run_migrations", "migration_055_domain_databases", "business_module_migration_contract",
    "migration_connection", "scheduled_write_window", "migration_row_export",
)


def _stage(releases):
    """Stock trees stay byte-for-byte intact. Each bridge is a separate test release."""
    for n, sha in review.SOURCES.items():
        members = ["agent/scripts/" + name + ".py" for name in SCRIPTS]
        members += ["shared/__init__.py", "shared/mysql_connection.py"]
        members += ["agent/migrations/" + name for name in review.catalogue(review.REPOSITORY, n)]
        release_archive.git_hashes(review.REPOSITORY, sha, members, payload=releases / sha)
        script = Path(run_migrations.__file__).read_text(encoding="utf-8")
        if n in ORDINARY:
            target = shutil.copytree(releases / sha, releases / ORDINARY[n])
            (target / "agent/scripts/run_migrations.py").write_text(script, encoding="utf-8")
        if n in BRIDGES:
            target = shutil.copytree(releases / sha, releases / BRIDGES[n])
            approval = review.proposal(n + 1)
            assert script.count("APPROVED_NEXT_MIGRATION = ()") == 1
            (target / "agent/scripts/run_migrations.py").write_text(
                script.replace("APPROVED_NEXT_MIGRATION = ()", f"APPROVED_NEXT_MIGRATION = {approval!r}"),
                encoding="utf-8",
            )
    # Both registered 149 combinations must remain readable immediately after 150.
    shutil.copytree(releases / BRIDGES[149], releases / SECOND_BRIDGE_149)


def _runner(sha):
    path = host.RELEASES / sha / "agent/scripts/run_migrations.py"
    spec = importlib.util.spec_from_file_location("isolated_" + sha, path)
    runner = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runner)
    return runner


@pytest.fixture
def database(tmp_path, monkeypatch):
    if (os.getenv("AGENT_DB_HOST"), os.getenv("AGENT_DB_PORT"), os.getenv("AGENT_DB_NAME")) != (
        "127.0.0.1", "33330", "agent_control_plane_test"
    ):
        pytest.fail("migration rollback requires the disposable loopback server on port 33330")
    monkeypatch.setattr(host, "HOME", tmp_path)
    monkeypatch.setattr(host, "RELEASES", tmp_path / "releases")
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.setenv("MIGRATION_ENV_FILE", str(tmp_path / "unused"))
    monkeypatch.setenv("MIGRATION_BACKUP_DIRECTORY", str(tmp_path / "backups"))
    _stage(host.RELEASES)
    name = "test_rollback_" + uuid4().hex
    monkeypatch.setenv("AGENT_DB_NAME", name)

    class Database(orchestration.MySqlOrchestrationIntegrationTests):
        host, port, database = "127.0.0.1", 33330, name
        user, password = os.environ["AGENT_DB_USER"], os.getenv("AGENT_DB_PASS", "")
        runner = _runner(review.SOURCES[148])

    Database.pymysql = pymysql
    with Database._server_connection() as admin, admin.cursor() as cursor:
        cursor.execute(f"CREATE DATABASE {name} CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci")
        try:
            Database._apply_through(name, "017")
            Database._seed_required_project_resources(name)
            with redirect_stdout(StringIO()):
                assert Database.runner.run(check_only=False) == 0
            yield partial(
                pymysql.connect, host=Database.host, port=Database.port, database=name,
                user=Database.user, password=Database.password, autocommit=True,
                connect_timeout=3, read_timeout=5, write_timeout=5, cursorclass=pymysql.cursors.DictCursor,
            )
        finally:
            drop_test_database(cursor, name)


class MigrationDrill(DrillHost):
    def __init__(self, root, connect):
        super().__init__(root, connect)
        self.route_targets = {k: replace(t, sha=review.SOURCES[148]) for k, t in self.route_targets.items()}
        self.gates = host.Host(None, None, None)
        # Each staged tree uses the very same test interpreter. No host venv, systemd or proxy.
        self.gates.select_runtime = self.select
        self.gates.verify_rollback_environment = lambda slots: None
        self.gates.check_resources = self.check_resources

    def select(self, slots):
        self.gates.code = host.RELEASES / slots["agent"].sha
        self.gates.python = Path(sys.executable)

    def start(self, target):
        if target.service == "agent":
            return super().start(target)
        control = SlotControl(target, blockers=lambda: {}, transition=lambda action: None)
        self.controls[target.address] = control
        control.start()

    def check_resources(self, *, start, scope=None):
        if start:
            assert scope == "shared"

    def prepare(self, before, after, services):
        assert set(services) == {"agent", "console"}
        self.gates.prepare(before, after, services)

    def preflight(self, scope):
        self.assert_owner(self.route_targets["agent"])
        self.gates.preflight(scope)

    def last_guard(self):
        assert not any(control.accepting for control in self.controls.values())
        self.assert_owner(self.route_targets["agent"])
        self.gates.last_guard()

    def verify_live(self, slots):
        self.assert_owner(slots["agent"])
        assert all(slot_request(target)["accepting"] for target in slots.values())

    @contextmanager
    def maintenance(self):
        current = read_history(self.root).current
        for target in current.values():
            self.stop(target)
        assert not self.leases and not self.controls
        yield
        self.route_targets = current
        for target in current.values():
            self.start(target)


@pytest.fixture
def drill(database, monkeypatch):
    # Keep Unix control addresses within the kernel limit.
    scratch = review.REPOSITORY / ".task_tmp/v3"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="db-") as tmp:
        root = Path(tmp)
        monkeypatch.setattr(host, "ROOT", root)
        platform = MigrationDrill(root, database)
        try:
            platform.setup()
            yield Coordinator(root, platform)
        finally:
            platform.close()


def _snapshot(cursor, n):
    cursor.execute("SELECT version,filename,checksum,applied_at FROM schema_migrations ORDER BY version")
    history = cursor.fetchall()
    assert [row["version"] for row in history] == [f"{i:03d}" for i in range(1, n + 1)]
    data = []
    tables = ["driver_tasks", "driver_scan_claims", "driver_scan_requests"]
    if n == 150:
        tables += ["finance_yunda_statements", "finance_yunda_decisions"]
    for name in tables:
        cursor.execute("SELECT * FROM " + name)
        rows = cursor.fetchall()
        assert len(rows) == 1
        data.append(rows)
    return history, data


def _markers(cursor, n):
    if n == 149:
        cursor.execute("""INSERT INTO driver_scan_claims
            (tracking_number,scanned_code,driver_id,revision,expected,observed_at,listed_at_claim,closed_at)
            VALUES ('fixture','fixture',1,1,1,UTC_TIMESTAMP(),0,UTC_TIMESTAMP())""")
        cursor.execute("""INSERT INTO driver_scan_requests (request_hash,scan_code,expires_at)
            VALUES (REPEAT('c',64),'fixture',UTC_TIMESTAMP() - INTERVAL 1 DAY)""")
    else:
        cursor.execute("""INSERT INTO finance_yunda_statements
            (book_id,period_month,digest,snapshot,actor)
            VALUES (1,'2026-12',REPEAT('a',64),JSON_OBJECT('test',1),'fixture')""")
        cursor.execute("""INSERT INTO finance_yunda_decisions
            (book_id,statement_id,period_month,line_key,decision_kind,evidence,actor)
            VALUES (1,%s,'2026-12',REPEAT('b',64),'claim',JSON_OBJECT('test',2),'fixture')""",
                       (cursor.lastrowid,))


def _blocked(manager, sha, reason):
    before = read_history(manager.root)
    calls = list(manager.platform.activations)
    with pytest.raises(ReleaseBlocked, match=reason):
        manager.run(sha, "shared", rollback=sha is None)
    after = read_history(manager.root)
    assert (after.current, after.previous) == (before.current, before.previous)
    assert manager.platform.activations == calls
    assert len(manager.platform.controls) == 2
    manager.platform.verify_live(before.current)


def _switch(manager, expected, *, rollback=False):
    before = read_history(manager.root).current
    record = manager.run(None if rollback else expected, "shared", rollback=rollback)
    assert record["phase"] == "complete" and record["independent_ok"]
    after = read_history(manager.root)
    assert after.previous == before
    for key, target in after.current.items():
        assert target.sha == expected and target.epoch == before[key].epoch + 1
        assert target.slot != before[key].slot
    manager.platform.verify_live(after.current)


def _assert_stock_readers(n):
    for version, sha in review.SOURCES.items():
        out = StringIO()
        if version < n:
            with pytest.raises(RuntimeError, match="unknown migration versions"):
                _runner(sha).run(check_only=True)
        else:
            with redirect_stdout(out):
                assert _runner(sha).run(check_only=True) == 0
            assert out.getvalue().strip() == f"migration_check=ok pending={version - n}"


def test_migrate_once_and_roll_back_both_ways_without_downgrading(drill, database):
    with database() as conn, conn.cursor() as cursor:
        _assert_stock_readers(148)
        cursor.execute("""INSERT INTO driver_tasks (tracking_number,revision,details)
                          VALUES ('before-149',3,JSON_OBJECT('fixture',1))""")
        cursor.execute("SELECT * FROM driver_tasks")
        original_task = cursor.fetchone()
        for n in (149, 150):
            bridge = _runner(BRIDGES[n - 1])
            new = _runner(ORDINARY[n])
            if n == 150:
                _switch(drill, SECOND_BRIDGE_149)
            _switch(drill, BRIDGES[n - 1])
            _blocked(drill, ORDINARY[n], "migration_requires_maintenance")
            with drill.platform.maintenance():
                # An auto-committed first CREATE is not proof of a completed migration.
                domain = new._load_domain_database_migration()
                path = new.discover_migrations()[-1][1]
                sql = domain.bind_database_names(cursor, path.read_text(encoding="utf-8"))
                cursor.execute(new.split_sql_statements(sql)[0])
                for reader in (bridge, new):
                    with pytest.raises(RuntimeError, match=f"{n} expansion"):
                        reader.run(check_only=True)
                with pytest.raises(RuntimeError, match=f"{n} expansion"):
                    new.run(check_only=False)
                # Reset only the test's empty, unregistered fault-injection table.
                _, _, finance = domain.names(cursor)
                table = "driver_scan_claims" if n == 149 else domain.qualified(finance, "finance_yunda_statements")
                cursor.execute("DROP TABLE " + table)
                out = StringIO()
                with redirect_stdout(out):
                    assert new.run(check_only=False) == 0
                    assert new.run(check_only=False) == 0
                assert out.getvalue().splitlines() == ["migration_applied=" + new.discover_migrations()[-1][1].name]
                _assert_stock_readers(n)
                cursor.execute("SELECT * FROM driver_tasks")
                assert cursor.fetchall() == [dict(original_task, scan_claim_id=None)]
                if n == 149:
                    cursor.execute("ALTER TABLE driver_tasks MODIFY scan_claim_id BIGINT NULL")
                    with pytest.raises(RuntimeError, match="149 expansion"):
                        bridge.run(check_only=True)
                    cursor.execute("ALTER TABLE driver_tasks MODIFY scan_claim_id BIGINT UNSIGNED NULL")
                else:
                    with pytest.raises(RuntimeError, match="unknown migration versions: 150"):
                        _runner(BRIDGES[148]).run(check_only=True)
                    cursor.execute("DROP VIEW finance_yunda_decisions")
                    for reader in (bridge, new):
                        with pytest.raises(RuntimeError, match="150 expansion"):
                            reader.run(check_only=True)
                    domain.refresh_views(cursor)
                    cursor.execute("ALTER ALGORITHM=MERGE SQL SECURITY DEFINER VIEW finance_yunda_decisions AS "
                                   "SELECT * FROM " + domain.qualified(finance, "finance_yunda_decisions"))
                    with pytest.raises(RuntimeError, match="150 projection"):
                        bridge.run(check_only=True)
                    domain.refresh_views(cursor)
                _markers(cursor, n)
            snapshot = _snapshot(cursor, n)
            if n == 149:
                # Reproduce the unusable pre-149 rollback entry. Never bless its original SHA.
                _blocked(drill, None, "host_operation_failed")
            else:
                _blocked(drill, review.SOURCES[149], "host_operation_failed")
                _switch(drill, SECOND_BRIDGE_149, rollback=True)
                _switch(drill, BRIDGES[149], rollback=True)
                assert _snapshot(cursor, n) == snapshot
            for expected, rollback in ((ORDINARY[n], False), (BRIDGES[n - 1], True), (ORDINARY[n], True)):
                _switch(drill, expected, rollback=rollback)
                assert _snapshot(cursor, n) == snapshot
