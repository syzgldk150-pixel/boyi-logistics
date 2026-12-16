"""Generation history stays complete without per-generation SQL round trips."""
from uuid import uuid4

from agent.automation_plugins.generation import runtime_generation_health
from tests.test_v2_maintenance_mysql import ACTOR, database  # noqa: F401
from tests.v32_acceptance.management_fixture import ManagementFixture


def test_batch_generation_listing_matches_individual_rows(database, tmp_path, monkeypatch):
    fixture, name = database
    monkeypatch.setenv("AGENT_DB_NAME", name)
    statements = []
    connections = []

    class CountingCursor(fixture.pymysql.cursors.DictCursor):
        def execute(self, query, args=None):
            statements.append(query)
            return super().execute(query, args)

    def connect():
        connections.append(True)
        return fixture.pymysql.connect(
            host=fixture.host, port=fixture.port, user=fixture.user,
            password=fixture.password, database=name, charset="utf8mb4",
            autocommit=False, cursorclass=CountingCursor,
        )

    with ManagementFixture(connection_factory=connect, runtime_root=tmp_path / "host",
                           enable_directory_faults=False) as host:
        host.seed_instances(per_module=3)
        entries = host.catalog.list()
        project = next(entry.automation_id for entry in entries
                       if entry.plugin_id == "v32_list_automation")
        for enabled in (True, False, True, False, True, False):
            entry = host.catalog.require(project)
            host.management.save_configuration(
                project, config={}, account_bindings={}, resource_bindings={},
                enabled_entrypoints=("run",) if enabled else (),
                schedule={"kind": "none", "times": [], "enabled": False}, 
                request_id=str(uuid4()), expected_project_configuration_version=entry.project_config_version,
                actor=ACTOR,
            )
            host.targets.reconcile_project(project)
        with host.repository.unit_of_work() as uow:
            statements.clear()
            actual = uow.automation_plugins.list_generation_rows(project)
            # Three batch reads plus the public repository's activation journal.
            assert len(statements) == 4
            assert len(actual) >= 6
            expected = [uow.automation_plugins.get_generation_row(project, row["generation"])
                        for row in actual]
            assert actual == expected
            assert any(row["effects"] for row in actual)
            assert any(row["coeffects"] for row in actual)
            assert any(row["state"] == "DISPOSED" for row in actual)
            ids = tuple(entry.automation_id for entry in entries)
            assert len(ids) >= 3
            statements.clear()
            batch = uow.automation_plugins.generation_histories(ids)
            results = {key: batch.project(key) for key in ids}
            assert len(statements) == 4
            assert results == {key: uow.automation_plugins.list_generation_rows(key) for key in ids}
            assert results[project] == actual
        statements.clear()
        for row in actual:
            assert host.runtime_repository.list_active_generation_leases(project, row["generation"]) == ()
        assert not any("FROM automation_project_generations" in query for query in statements)

        class PerCallReads:
            """The original read behavior, with no operation-scoped transaction."""
            def __getattr__(self, key):
                if key in {"read_scope", "generation_reader", "runtime_pointer_reader", "lease_outcome_reader"}:
                    raise AttributeError(key)
                return getattr(host.runtime_repository, key)

        expected_health = runtime_generation_health(PerCallReads(), expected_automation_ids=(project,))
        connections.clear()
        statements.clear()
        health = runtime_generation_health(host.runtime_repository, expected_automation_ids=(project,))
        assert health == expected_health
        # Runtime pointers, four histories and the lease summary, regardless of project count.
        assert len([sql for sql in statements if sql.strip().upper().startswith("SELECT")]) == 6
        assert len(connections) == 1

        # A later operation must see newly committed configuration, not a
        # cached startup snapshot. Writes retain their separate transaction.
        with host.runtime_repository.read_scope():
            previous = host.runtime_repository.get_project_runtime(project)
        entry = host.catalog.require(project)
        host.management.save_configuration(
            project, config={}, account_bindings={}, resource_bindings={},
            enabled_entrypoints=("run",),
            schedule={"kind": "none", "times": [], "enabled": False}, 
            request_id=str(uuid4()), expected_project_configuration_version=entry.project_config_version,
            actor=ACTOR,
        )
        expected_after = runtime_generation_health(PerCallReads(), expected_automation_ids=(project,))
        connections.clear()
        after = runtime_generation_health(host.runtime_repository, expected_automation_ids=(project,))
        assert after == expected_after
        assert len(connections) == 1
        with host.runtime_repository.read_scope():
            current = host.runtime_repository.get_project_runtime(project)
            assert current.committed_generation > previous.committed_generation
