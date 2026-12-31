"""Migration proposals, immutable history and selection of both rollback readers."""
from __future__ import annotations

from dataclasses import replace
import subprocess
from unittest.mock import Mock

import pytest

from deploy import migration_bridge as review
from deploy.slots import host
from scripts import run_migrations as runner
from shared.release_slot import ReleaseBlocked, SlotIdentity


def _through(n):
    return [(v, path) for v, path in runner.discover_migrations() if int(v) <= n]


def _catalogue(n):
    return {path.name: runner.migration_checksum(path) for _, path in _through(n)}


def _rows(n):
    return [dict(version=v, filename=p.name, checksum=runner.migration_checksum(p)) for v, p in _through(n)]


def _bridge(monkeypatch, n):
    monkeypatch.setattr(review, "catalogue", lambda repo, version: _catalogue(version))
    monkeypatch.setattr(runner, "APPROVED_NEXT_MIGRATION", review.proposal(n))
    check = Mock()
    monkeypatch.setattr(runner, "_check_expansion", check)
    return check


@pytest.mark.parametrize("n", [149, 150])
def test_only_reviewed_successor_is_optional_for_read_only_checks(monkeypatch, n):
    assert runner.APPROVED_NEXT_MIGRATION == ()
    monkeypatch.setattr(runner, "_check_expansion", Mock())
    cur = Mock()
    cur.fetchall.return_value = _rows(n - 1)
    assert runner._verify_history(cur, _through(n), read_only=True) == _through(n)[-1:]
    runner._check_expansion.assert_called_with(cur, str(n), False)
    if n == 150:
        runner._check_expansion.assert_any_call(cur, "149", True)
    cur.fetchall.return_value = _rows(n)
    with pytest.raises(RuntimeError, match="unknown migration"):
        runner._verify_history(cur, _through(n - 1), read_only=True)
    check = _bridge(monkeypatch, n)
    for applied in (False, True):
        cur.fetchall.return_value = _rows(n if applied else n - 1)
        assert runner._verify_history(cur, _through(n - 1), read_only=True) == []
        check.assert_called_with(cur, str(n), applied)
    with pytest.raises(RuntimeError, match="unknown migration"):
        runner._verify_history(cur, _through(n - 1))
    assert all(call.args[0].startswith("SELECT ") for call in cur.execute.call_args_list)


@pytest.mark.parametrize("fault", [
    "wrong_filename", "wrong_checksum", "changed_prefix", "unknown", "gap", "duplicate", "two_steps",
])
def test_bridge_never_masks_drift_or_a_missing_predecessor(monkeypatch, fault):
    check = _bridge(monkeypatch, 149)
    rows = _rows(149)
    if fault == "wrong_filename":
        rows[-1]["filename"] = "149_other.sql"
    elif fault == "wrong_checksum":
        rows[-1]["checksum"] = "0" * 64
    elif fault == "changed_prefix":
        rows[0]["checksum"] = "0" * 64
    elif fault == "unknown":
        rows.append(dict(version="999", filename="999_unknown.sql", checksum="0" * 64))
    elif fault == "gap":
        del rows[20]
    elif fault == "duplicate":
        rows.append(dict(rows[0]))
    elif fault == "two_steps":
        rows = _rows(150)
    cur = Mock()
    cur.fetchall.return_value = rows
    with pytest.raises(RuntimeError):
        runner._verify_history(cur, _through(148), read_only=True)
    check.assert_not_called()


def test_bridge_never_hides_pending_or_permits_ddl_or_restore(monkeypatch):
    check = _bridge(monkeypatch, 150)
    cur = Mock()
    cur.fetchall.return_value = _rows(148)
    assert runner._verify_history(cur, _through(149), read_only=True) == _through(149)[-1:]
    check.assert_called_once_with(cur, "149", False)
    connect = Mock(side_effect=AssertionError("no write mode may connect"))
    monkeypatch.setattr(runner, "_connect", connect)
    with pytest.raises(RuntimeError, match="check-only"):
        runner.run(check_only=False)
    monkeypatch.setattr(runner.sys, "argv", ["run_migrations.py", "--restore-domain-database-split"])
    with pytest.raises(SystemExit) as error:
        runner.main()
    assert error.value.code == 2
    connect.assert_not_called()


def test_approval_requires_the_reviewed_full_catalogue(monkeypatch):
    _bridge(monkeypatch, 150)
    base, name, digest = runner.APPROVED_NEXT_MIGRATION
    files = _catalogue(149)
    for invalid in (None, [], (base, name), (base, name, digest.upper()),
                    (base, "150_other.sql", digest), ("0" * 64, name, digest)):
        with pytest.raises(RuntimeError):
            runner.reviewed_successor(files, invalid)
    del files[min(files)]
    with pytest.raises(RuntimeError, match="Incomplete"):
        runner.reviewed_successor(files, (runner.migration_catalog_digest(files), name, digest))
    with pytest.raises(RuntimeError):
        runner.reviewed_successor(_catalogue(150), runner.APPROVED_NEXT_MIGRATION)


def test_missing_local_predecessor_is_rejected_even_if_absent_from_the_ledger(tmp_path):
    (tmp_path / "001_first.sql").write_bytes(b"SELECT 1;")
    (tmp_path / "003_third.sql").write_bytes(b"SELECT 3;")
    with pytest.raises(RuntimeError, match="Non-contiguous"):
        runner.discover_migrations(tmp_path)


def test_empty_or_redirected_sql_cannot_become_a_valid_catalogue(tmp_path):
    with pytest.raises(RuntimeError, match="Missing"):
        runner.discover_migrations(tmp_path)
    (tmp_path / "001_link.sql").symlink_to(_through(1)[0][1])
    with pytest.raises(RuntimeError, match="Invalid migration file"):
        runner.discover_migrations(tmp_path)


def test_review_uses_original_blobs_and_rejects_a_changed_prefix(tmp_path, monkeypatch):
    # No full-history checkout is needed by the ordinary unit suite.
    for name in ("GIT_NO_REPLACE_OBJECTS", "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(name, raising=False)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=tmp_path, text=True, timeout=20,
        ).strip()

    def commit():
        git("add", "--", "agent/migrations")
        git("commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    folder = tmp_path / "agent/migrations"
    folder.mkdir(parents=True)
    for _, path in _through(148):
        (folder / path.name).write_bytes(path.read_bytes())
    first = commit()
    successor = _through(149)[-1][1]
    target = folder / successor.name
    target.write_bytes(successor.read_bytes())
    second = commit()
    other = git("hash-object", "-w", "--", "agent/migrations/" + min(_catalogue(148)))
    oid = git("rev-parse", "HEAD:agent/migrations/" + target.name)
    git("replace", oid, other)
    git("replace", second, first)
    target.write_bytes(b"uncommitted\n")
    monkeypatch.setattr(review, "SOURCES", {148: first, 149: second})
    assert review.proposal(149, repo=tmp_path) == (
        runner.migration_catalog_digest(_catalogue(148)), successor.name, runner.migration_checksum(successor),
    )
    git("replace", "-d", second, oid)
    (folder / min(_catalogue(148))).write_bytes(b"changed prefix\n")
    monkeypatch.setitem(review.SOURCES, 149, commit())
    with pytest.raises(ValueError, match="history changed"):
        review.proposal(149, repo=tmp_path)
    with pytest.raises(ValueError, match="Unsupported"):
        review.proposal(151, repo=tmp_path)


@pytest.mark.parametrize(("services", "same_python", "expected"), [
    (("agent", "console"), True, 2), (("agent",), False, 2),
    (("console",), True, 1), (("console",), False, 2),
])
def test_check_readers_bound_to_each_real_agent_and_interpreter(
    tmp_path, monkeypatch, services, same_python, expected,
):
    platform, before, after, calls = _pair(tmp_path, monkeypatch, services, same_python)
    platform.prepare(before, after, services)
    assert len(calls) == expected
    for (args, kwargs), pair in zip(calls, (after, before)):
        code = host.RELEASES / pair["agent"].sha
        python = tmp_path / ("old" if pair is before or same_python else "new") / "bin/python"
        assert args == (python, "-B", code / "agent/scripts/run_migrations.py", "--check")
        assert kwargs["env"]["PYTHONPATH"] == f"{code}:{code / 'agent'}"
        assert kwargs["guard"] is None
    assert platform.code == host.RELEASES / after["agent"].sha
    assert platform.python == calls[0].args[0]
    assert platform.preflight.call_count == int("agent" in services)


def _pair(root, monkeypatch, services, same_python):
    monkeypatch.setattr(host, "ROOT", root)
    monkeypatch.setattr(host, "HOME", root)
    monkeypatch.setattr(host, "RELEASES", root / "releases")
    checked = Mock(return_value="migration_check=ok pending=0")
    monkeypatch.setattr(host, "run", checked)
    before = {k: SlotIdentity(k, "A", "a" * 40, "active", root, 1) for k in ("agent", "console")}
    after = {k: replace(t, sha="b" * 40, slot="B", epoch=2) if k in services else t for k, t in before.items()}
    platform = host.Host(None, None, None)

    def select(pair):
        platform.code = host.RELEASES / pair["agent"].sha
        platform.python = root / ("old" if pair is before or same_python else "new") / "bin/python"

    platform.select_runtime = select
    platform.verify_rollback_environment = Mock()
    platform.preflight = Mock()
    return platform, before, after, checked.call_args_list


@pytest.mark.parametrize("failure", [
    "migration_check=ok pending=1", "migration_check=ok pending=00", "migration_check=ok pending=0\nextra",
    ReleaseBlocked("host_operation_failed"),
])
@pytest.mark.parametrize("incumbent", [False, True])
def test_bad_reader_blocks_before_preflight(tmp_path, monkeypatch, incumbent, failure):
    services = ("agent", "console")
    platform, before, after, calls = _pair(tmp_path, monkeypatch, services, True)
    host.run.side_effect = (["migration_check=ok pending=0"] if incumbent else []) + [failure]
    with pytest.raises(ReleaseBlocked, match="migration_requires_maintenance|host_operation_failed"):
        platform.prepare(before, after, services)
    assert len(calls) == (2 if incumbent else 1)
    platform.preflight.assert_not_called()


@pytest.mark.parametrize("args", [(), ("--restore-domain-database-split",), ("--check", "unexpected")])
def test_slot_runner_cannot_apply_or_restore(tmp_path, monkeypatch, args):
    platform, _, _, calls = _pair(tmp_path, monkeypatch, ("agent",), True)
    with pytest.raises(ReleaseBlocked, match="unsafe_migration_mode"):
        platform._migration(*args)
    with pytest.raises(ReleaseBlocked, match="unsafe_migration_mode"):
        platform._migration("--check-running-protected-writes", selected=(tmp_path, tmp_path / "bin/python"))
    assert not calls


@pytest.mark.parametrize("read_only", [True, False])
def test_regular_reader_never_fills_an_out_of_order_history_gap(read_only):
    rows = _rows(150)
    del rows[148]
    cursor = Mock()
    cursor.fetchall.return_value = rows
    with pytest.raises(RuntimeError, match="Missing predecessor"):
        runner._verify_history(cursor, _through(150), read_only=read_only)
    assert all(call.args[0].startswith("SELECT ") for call in cursor.execute.call_args_list)
