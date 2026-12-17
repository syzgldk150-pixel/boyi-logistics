"""Runtime-row and scheduler-gate helpers for plugin generation persistence.

This module deliberately keeps the public repository API on
``AutomationPluginGenerationRepositoryMixin``.  The mixin delegates here so
the split does not alter its MRO, transaction ownership, or call contracts.
"""

from __future__ import annotations

from shared import automation_plugin_repository as _repository

Any = _repository.Any
ConcurrentUpdateError = _repository.ConcurrentUpdateError
Mapping = _repository.Mapping
OrchestrationPersistenceError = _repository.OrchestrationPersistenceError
Sequence = _repository.Sequence
_decode_row = _repository._decode_row
_normalized_project_schedule = _repository._normalized_project_schedule
_optional_positive_int = _repository._optional_positive_int
_positive_int = _repository._positive_int
_required_text = _repository._required_text
_row_dict = _repository._row_dict
_rows = _repository._rows
_runtime_contract = _repository._runtime_contract
_schedule_expressions = _repository._schedule_expressions
_validated_generation_row = _repository._validated_generation_row


def scheduler_contribution_binding(
    *,
    snapshot: Mapping[str, Any],
    execution_metadata: Mapping[str, Any],
    enabled_entrypoints: Sequence[str],
    schedule_expressions: Sequence[str],
) -> tuple[str | None, bool]:
    """Resolve one Service V2 scheduler contribution without guessing."""

    _runtime_contract(snapshot)
    contributions = execution_metadata.get("contributions")
    scheduler_items = (
        contributions.get("scheduler")
        if isinstance(contributions, Mapping)
        else None
    )
    if not isinstance(scheduler_items, list) or any(
        not isinstance(item, Mapping)
        or not str(item.get("id") or "")
        or type(item.get("default_enabled")) is not bool
        or (
            "schedule" not in item
            and item.get("default_enabled") is not False
        )
        or ("schedule" in item and not isinstance(item.get("schedule"), Mapping))
        for item in scheduler_items
    ):
        raise OrchestrationPersistenceError(
            "service-v2 scheduler contributions are invalid"
        )
    declared_ids = [str(item.get("id") or "") for item in scheduler_items]
    if len(declared_ids) != len(set(declared_ids)):
        raise OrchestrationPersistenceError(
            "service-v2 scheduler contribution identities are duplicated"
        )
    enabled_ids = sorted(set(enabled_entrypoints) & set(declared_ids))
    if len(enabled_ids) > 1:
        raise OrchestrationPersistenceError(
            "project schedule has multiple enabled scheduler contributions"
        )
    enabled = len(enabled_ids) == 1
    if enabled:
        entrypoint = enabled_ids[0]
    elif len(declared_ids) == 1:
        entrypoint = declared_ids[0]
    else:
        entrypoint = None
    if schedule_expressions and entrypoint is None:
        raise OrchestrationPersistenceError(
            "project schedule contribution cannot be determined"
        )
    if entrypoint is not None:
        declaration = next(
            item
            for item in scheduler_items
            if str(item.get("id") or "") == entrypoint
        )
        default_schedule = declaration.get("schedule")
        if enabled and default_schedule is None and not schedule_expressions:
            raise OrchestrationPersistenceError(
                "enabled scheduler contribution requires an explicit project schedule"
            )
        if (
            schedule_expressions
            and isinstance(default_schedule, Mapping)
            and str(default_schedule.get("timezone") or "") != "Asia/Shanghai"
        ):
            raise OrchestrationPersistenceError(
                "service-v2 scheduler timezone is unavailable"
            )
    return entrypoint, enabled


def set_project_dependency_scheduler_gate(
    repository: Any,
    automation_id: str,
    *,
    dependency_ready: bool,
    verify_only: bool = False,
) -> dict[str, Any]:
    """Gate physical task rows while retaining the committed desired intent."""

    project_id = _required_text(automation_id, "automation_id")
    if type(dependency_ready) is not bool:
        raise ValueError("dependency_ready must be bool")
    suffix = "" if verify_only else " FOR UPDATE"
    with repository.cursor() as cursor:
        def verify(enabled: bool):
            cursor.execute(
                "SELECT COUNT(*) AS task_count, COUNT(CASE WHEN NOT (enabled <=> %s) THEN 1 END) AS mismatches "
                "FROM scheduled_tasks WHERE automation_id=%s",
                (enabled, project_id),
            )
            row = _row_dict(cursor, cursor.fetchone())
            if not row or row.get("mismatches") != 0:
                raise OrchestrationPersistenceError("stored scheduler gate differs from the required state")
            return {"automation_id": project_id, "scheduler_enabled": enabled, "task_count": int(row["task_count"])}

        if not dependency_ready:
            if verify_only:
                return verify(False)
            cursor.execute(
                "UPDATE scheduled_tasks SET enabled=FALSE WHERE automation_id=%s",
                (project_id,),
            )
            return {
                "automation_id": project_id,
                "scheduler_enabled": False,
                "task_count": int(getattr(cursor, "rowcount", 0) or 0),
            }
        cursor.execute(
            f"""
            SELECT automation_id, enabled, target_generation,
                   committed_generation, reconcile_state
            FROM automation_projects WHERE automation_id=%s{suffix}
            """,
            (project_id,),
        )
        project = _row_dict(cursor, cursor.fetchone())
        if project is None:
            raise OrchestrationPersistenceError("dependency gate project does not exist")
        cursor.execute(
            f"""
            SELECT configured, config_sha256, compiled_invocations_sha256,
                   enabled_entrypoints_json, desired_schedule_json,
                   compiled_invocations_json
            FROM automation_project_configs WHERE automation_id=%s{suffix}
            """,
            (project_id,),
        )
        config = _decode_row(
            _row_dict(cursor, cursor.fetchone()), repository._CONFIG_JSON_FIELDS
        )
        committed = _optional_positive_int(
            project.get("committed_generation"), "committed_generation"
        )
        physical_enabled = False
        if (
            bool(project.get("enabled"))
            and committed is not None
            and project.get("target_generation") == committed
            and str(project.get("reconcile_state") or "") == "STABLE"
            and isinstance(config, Mapping)
            and bool(config.get("configured"))
        ):
            cursor.execute(
                f"""
                SELECT generation, state, project_config_sha256,
                       compiled_invocations_sha256, snapshot_json
                FROM automation_project_generations
                WHERE automation_id=%s AND generation=%s{suffix}
                """,
                (project_id, committed),
            )
            generation = _decode_row(
                _row_dict(cursor, cursor.fetchone()), repository._GENERATION_JSON_FIELDS
            )
            if (
                isinstance(generation, Mapping)
                and str(generation.get("state") or "") == "COMMITTED"
                and generation.get("project_config_sha256") == config.get("config_sha256")
                and generation.get("compiled_invocations_sha256")
                == config.get("compiled_invocations_sha256")
            ):
                snapshot = generation.get("snapshot_json")
                schedule = config.get("desired_schedule_json")
                compiled = config.get("compiled_invocations_json")
                enabled = config.get("enabled_entrypoints_json")
                if (
                    isinstance(snapshot, Mapping)
                    and isinstance(schedule, Mapping)
                    and isinstance(compiled, Mapping)
                    and isinstance(enabled, list)
                    and set(map(str, enabled)) == set(compiled)
                ):
                    normalized = _normalized_project_schedule(schedule)
                    expressions = _schedule_expressions(normalized)
                    entrypoint, scheduler_enabled = scheduler_contribution_binding(
                        snapshot=snapshot,
                        execution_metadata=(
                            snapshot.get("execution_metadata")
                            if isinstance(snapshot.get("execution_metadata"), Mapping)
                            else {}
                        ),
                        enabled_entrypoints=[str(item) for item in enabled],
                        schedule_expressions=expressions,
                    )
                    physical_enabled = bool(
                        entrypoint is not None
                        and normalized["enabled"]
                        and scheduler_enabled
                        and expressions
                    )
        if verify_only:
            return verify(physical_enabled)
        cursor.execute(
            "UPDATE scheduled_tasks SET enabled=%s WHERE automation_id=%s",
            (physical_enabled, project_id),
        )
        return {
            "automation_id": project_id,
            "scheduler_enabled": physical_enabled,
            "task_count": int(getattr(cursor, "rowcount", 0) or 0),
        }


def get_project_runtime_row(
    repository: Any,
    automation_id: str,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    suffix = " FOR UPDATE" if for_update else ""
    with repository.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT automation_id, target_generation, committed_generation,
                   reconcile_state, record_version
            FROM automation_projects WHERE automation_id=%s{suffix}
            """,
            (_required_text(automation_id, "automation_id"),),
        )
        return _row_dict(cursor, cursor.fetchone())


def list_project_runtime_rows(repository: Any) -> list[dict[str, Any]]:
    """Return only the runtime pointer projection used by reconciliation."""

    with repository.cursor() as cursor:
        cursor.execute(
            """
            SELECT automation_id, target_generation, committed_generation,
                   reconcile_state, record_version
            FROM automation_projects
            ORDER BY automation_id
            """
        )
        return _rows(cursor)


def get_generation_row(
    repository: Any,
    automation_id: str,
    generation: int,
    *,
    for_update: bool = False,
    include_execution_details: bool = True,
) -> dict[str, Any] | None:
    if type(include_execution_details) is not bool or (for_update and not include_execution_details):
        raise ValueError("locked runtime generation reads require complete execution details")
    suffix = " FOR UPDATE" if for_update else ""
    safe_automation_id = _required_text(automation_id, "automation_id")
    safe_generation = _positive_int(generation, "generation")
    with repository.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT * FROM automation_project_generations
            WHERE automation_id=%s AND generation=%s{suffix}
            """,
            (safe_automation_id, safe_generation),
        )
        row = _decode_row(
            _row_dict(cursor, cursor.fetchone()), repository._GENERATION_JSON_FIELDS
        )
        if row is None:
            return None
        row = _validated_generation_row(row)
        if not include_execution_details:
            return row
        cursor.execute(
            f"""
            SELECT * FROM automation_project_generation_coeffects
            WHERE automation_id=%s AND generation=%s
            ORDER BY coeffect_kind, coeffect_key{suffix}
            """,
            (safe_automation_id, safe_generation),
        )
        row["coeffects"] = [
            _decode_row(item, repository._COEFFECT_JSON_FIELDS) or {}
            for item in _rows(cursor)
        ]
        cursor.execute(
            f"""
            SELECT * FROM automation_project_generation_effects
            WHERE automation_id=%s AND generation=%s
            ORDER BY effect_sequence, effect_id{suffix}
            """,
            (safe_automation_id, safe_generation),
        )
        row["effects"] = [
            _decode_row(item, repository._EFFECT_JSON_FIELDS) or {}
            for item in _rows(cursor)
        ]
        return row


class GenerationHistoryRows:
    """One read-only snapshot; validate each project's complete history on access."""

    def __init__(self, repository: Any, automation_ids: Sequence[str]) -> None:
        ids = tuple(_required_text(value, "automation_id") for value in automation_ids)
        self._data = {key: {} for key in ids}
        if len(self._data) != len(ids):
            raise OrchestrationPersistenceError("duplicate project identity")
        self._fields = {
            "generations": repository._GENERATION_JSON_FIELDS,
            "coeffects": repository._COEFFECT_JSON_FIELDS,
            "effects": repository._EFFECT_JSON_FIELDS,
        }
        if not ids:
            return
        markers = ",".join("%s" for _ in ids)
        with repository.cursor() as cursor:
            for field, table, columns, order in (
                ("generations", "automation_project_generations", "*", ""),
                ("coeffects", "automation_project_generation_coeffects", "*", ", coeffect_kind, coeffect_key"),
                ("effects", "automation_project_generation_effects", "*", ", effect_sequence, effect_id"),
                ("transitions", "automation_project_generation_transitions",
                 "automation_id, generation, transition_token, phase", ""),
            ):
                cursor.execute(
                    f"SELECT {columns} FROM {table} WHERE automation_id IN ({markers}) "
                    f"ORDER BY automation_id, generation{order}", ids,
                )
                for row in _rows(cursor):
                    key = row["automation_id"]
                    if key not in self._data:
                        raise OrchestrationPersistenceError("unexpected generation owner")
                    self._data[key].setdefault(field, []).append(row)

    def project(self, automation_id: str) -> list[dict[str, Any]]:
        data = self._data[automation_id]
        result = [
            _validated_generation_row(_decode_row(dict(row), self._fields["generations"]))
            for row in data.get("generations", ())
        ]
        by_generation = {int(row["generation"]): row for row in result}
        if len(by_generation) != len(result):
            raise OrchestrationPersistenceError("runtime generation identities are duplicated")
        for row in result:
            row["coeffects"] = []
            row["effects"] = []
        for field in ("coeffects", "effects"):
            for child in data.get(field, ()):
                parent = by_generation.get(int(child["generation"]))
                if parent is None:
                    raise ConcurrentUpdateError("runtime generation changed during reconciliation listing")
                parent[field].append(_decode_row(dict(child), self._fields[field]) or {})
        for transition in data.get("transitions", ()):
            parent = by_generation.get(int(transition["generation"]))
            if parent is not None:
                parent["activation_transition_token"] = transition.get("transition_token")
                parent["activation_phase"] = transition.get("phase")
        return result
