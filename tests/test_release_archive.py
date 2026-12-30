"""Offline archive acceptance and release instrumentation."""
import asyncio
import hashlib
import io
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest
from pymysql.connections import Connection

from agent.release_timing import MeasuredConnection, release_phase
from deploy import release_archive as archive
from scripts import release_scope


def make_archive(stage, *, extra=None, link=False, omit=False):
    path = stage / archive.ARCHIVE
    with tarfile.open(path, "w:gz") as stream:
        entries = [(f"_manifests/{s}.txt", b"nested/a.py\n") for s in archive.SCOPES]
        entries += [(f"{s}/nested/a.py", s.encode()) for s in archive.SCOPES]
        if omit:
            entries.pop()
        if extra:
            entries.append((extra, b"unlisted"))
        for name, data in entries:
            member = tarfile.TarInfo(name)
            member.size = len(data)
            if link and name == extra:
                member.type = tarfile.SYMTYPE
                member.linkname = "../outside"
                member.size = 0
            stream.addfile(member, io.BytesIO(data))
    return archive.digest(path)


@pytest.mark.parametrize("path", [
    "agent/docs/finance_module.md", "agent/docs/common/finance_data_baseline.md",
    "agent/deploy/slots/README.md", "agent/deploy/publish_to_ecs.md", "agent/CLAUDE.md",
    "agent/tools/AGENTS.md", "console/AGENTS.md", "console/README.md", "console/known_issues.md",
])
def test_reviewed_manuals_are_reference_material(path):
    assert archive.is_reference_document(path)


@pytest.mark.parametrize("path", [
    "agent/main.py", "agent/deploy/slots/host.py", "agent/docs/loader.py", "console/app.py",
    "agent/knowledge/README.md", "agent/prompts/system.md", "agent/tms_docs/tms_index.md",
    "agent/service_v2_plugins/README.md", "agent/service_v2_plugins/one/AGENTS.md",
    "console/static/browser_extensions/ronghui/README.md", "agent/migrations/notes.md",
    "shared/README.md", "agent/requirements.lock", "console/requirements.txt",
])
def test_runtime_files_are_never_hidden_as_reference_material(path):
    assert not archive.is_reference_document(path)


def test_scope_uses_each_active_tree_without_modifying_payload_or_workspace(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, timeout=10, text=True).strip()

    def change(files):
        for name, content in files.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                path.unlink()
            else:
                path.write_text(content)
        git("add", "--", *files)
        return git("write-tree")

    git("init", "-q")
    finance = "agent/docs/finance_module.md"
    old_note = "agent/docs/old.md"
    new_note = "agent/docs/new.md"
    agent = change({"agent/requirements.lock": "base==1\n", "console/requirements.lock": "app==1\n",
                    finance: "active", old_note: "removed", "agent/main.py": "service",
                    "agent/prompts/system.md": "rules", "shared/api.py": "contract",
                    "console/app.py": "app", "console/README.md": "inactive"})
    console = change({finance: "inactive", "console/README.md": "live"})
    candidate = change({finance: "updated", old_note: None, new_note: "added",
                        "console/README.md": "changed", "console/app.py": "search"})
    members = {"agent": ["main.py", "docs/new.md", "docs/finance_module.md", "prompts/system.md", "requirements.lock"],
               "console": ["app.py", "README.md", "requirements.lock"], "shared": ["api.py"]}
    names = [f"{s}/{p}" for s, paths in members.items() for p in paths]
    full = archive.git_hashes(tmp_path, candidate, names)
    original = full.copy()
    (tmp_path / "agent/main.py").write_text("uncommitted")
    preview = archive.comparison_files(tmp_path, candidate, agent, console, {"members": members})
    observed = preview["files"]
    assert observed == archive.comparison_files(tmp_path, candidate, agent, console, {"files": full})["files"]
    assert len(preview["dependency_diff"]) == 3
    assert all(line.endswith("lock=same added=0 removed=0 version_changed=0") for line in preview["dependency_diff"])
    assert full == original and old_note not in full and new_note in full
    assert new_note not in observed
    for name, text in ((finance, "active"), (old_note, "removed"), ("console/README.md", "live"),
                       ("agent/main.py", "service"), ("agent/prompts/system.md", "rules"),
                       ("shared/api.py", "contract"), ("console/app.py", "search")):
        assert observed[name] == hashlib.sha256(text.encode()).hexdigest()
    assert (tmp_path / "agent/main.py").read_text() == "uncommitted"
    assert not (tmp_path / archive.ARCHIVE).exists()
    with pytest.raises(subprocess.CalledProcessError):
        archive.comparison_files(tmp_path, candidate, "f" * 40, console, {"files": full})


@pytest.fixture
def isolated_git(tmp_path, monkeypatch):
    # Keep replacement refs inside the disposable repo, even when invoked from a Git hook.
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", *args],
            cwd=repo, timeout=10, text=True,
        ).strip()

    def revision(files):
        for name, data in files.items():
            path = repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        git("add", "--", *files)
        return git("commit-tree", git("write-tree"), "-m", "offline release")

    git("init", "-q")
    return repo, git, revision


@pytest.mark.parametrize("replacement", ["candidate", "active-agent", "active-console", "tree", "blob"])
def test_original_objects_drive_split_preview_fingerprints_and_archive(tmp_path, isolated_git, replacement):
    repo, git, revision = isolated_git
    a, c = "agent/requirements.lock", "console/requirements.lock"
    agent = revision({a: b"old==1\n", c: b"unused", "agent/README.md": b"live agent"})
    console = revision({a: b"unused", c: b"site==1\n", "console/README.md": b"live console"})
    files = {
        a: b"new==1\n", c: b"site==2\n", "agent/main.py": b"original\n", "shared/api.py": b"shared\n",
        "agent/README.md": b"candidate agent", "console/README.md": b"candidate console",
        "console/app.py": b"console\n", "agent/scripts/release_scope.py": Path(release_scope.__file__).read_bytes(),
        "agent/service_v2_plugins/_shared/__init__.py": b"",
    }
    # Exercise the real staged plugin check without copying any local package data.
    for plugin in release_scope.SERVICE_V2_PLUGIN_IDS:
        required = (("payload/main.py",) if plugin in release_scope.STANDALONE_SERVICE_V2_PLUGIN_IDS
                    else ("payload/plugin.py", "settings/index.html"))
        for path in ("manifest.json", *required):
            files[f"agent/service_v2_plugins/{plugin}/{path}"] = b"{}"
    candidate = revision(files)
    alternate = revision({a: b"old==1\n", "agent/main.py": b"replacement\n", "agent/extra.py": b"extra"})
    original, substitute = {
        "candidate": (candidate, alternate), "active-agent": (agent, candidate),
        "active-console": (console, candidate), "tree": (candidate + ":agent", alternate + ":agent"),
        "blob": (candidate + ":" + a, alternate + ":" + a),
    }[replacement]
    git("replace", git("rev-parse", original), git("rev-parse", substitute))
    replaced = git("for-each-ref", "refs/replace")
    assert replaced
    # Prove this is a real change under ordinary Git, including a blob-only replacement.
    revision_to_check, lock = {"active-agent": (agent, a), "active-console": (console, c)}.get(
        replacement, (candidate, a))
    spec = revision_to_check + ":" + lock
    assert git("cat-file", "blob", spec) != git("--no-replace-objects", "cat-file", "blob", spec)

    members = {s: sorted(p.split("/", 1)[1] for p in files if p.startswith(s + "/")) for s in archive.SCOPES}
    preview = archive.comparison_files(repo, candidate, agent, console, {"members": members})
    assert preview["dependency_diff"][-1].endswith("lock=changed added=1 removed=1 version_changed=1")
    assert not (repo / archive.ARCHIVE).exists()
    work = tmp_path / "build"
    manifests = work / "tree/_manifests"
    manifests.mkdir(parents=True)
    for scope, names in members.items():
        (manifests / f"{scope}.txt").write_text("".join(name + "\n" for name in names))
    bundle = archive.build(repo, work, candidate)
    assert bundle["files"] == {p: hashlib.sha256(data).hexdigest() for p, data in files.items()}
    actual = archive.comparison_files(repo, candidate, agent, console, {"files": bundle["files"]})
    expected = files | {"agent/README.md": b"live agent", "console/README.md": b"live console"}
    assert preview["files"] == actual["files"] == {p: hashlib.sha256(data).hexdigest() for p, data in expected.items()}
    archive.unpack(work, bundle["sha256"])
    assert {p: (work / p).read_bytes() for p in files} == files
    assert not (work / "agent/extra.py").exists()
    assert git("for-each-ref", "refs/replace") == replaced and (repo / "agent/main.py").read_bytes() == b"replacement\n"


@pytest.mark.parametrize("missing", ["commit", "blob"])
def test_replacement_cannot_rescue_missing_original_object(tmp_path, isolated_git, missing):
    repo, git, revision = isolated_git
    lock = "agent/requirements.lock"
    active = revision({lock: b"sample==1\n", "console/requirements.lock": b"site==1\n"})
    absent = "f" * 40
    if missing == "commit":
        candidate, substitute = absent, active
    else:
        substitute = git("rev-parse", active + ":" + lock)
        git("update-index", "--cacheinfo", f"100644,{absent},{lock}")
        candidate = git("commit-tree", git("write-tree", "--missing-ok"), "-m", "missing blob")
    git("update-ref", "refs/replace/" + absent, substitute)
    assert git("cat-file", "blob", candidate + ":" + lock) == "sample==1"
    members = {"agent": ["requirements.lock"], "console": ["requirements.lock"], "shared": []}
    result = subprocess.run(
        [sys.executable, "-I", "-B", archive.__file__, "compare", repo, candidate, active, active],
        input=json.dumps({"members": members}), text=True, capture_output=True, timeout=20,
    )
    assert result.returncode != 0 and result.stdout == ""
    assert result.stderr == "slot_comparison=blocked reason=comparison_unverified\n"
    payload = tmp_path / "tree"
    with pytest.raises((subprocess.CalledProcessError, ValueError)):
        archive.git_hashes(repo, candidate, [lock], payload=payload)
    assert not payload.exists()


def test_verified_stage_matches_every_manifest(tmp_path):
    archive.unpack(tmp_path, make_archive(tmp_path))
    assert not (tmp_path / archive.ARCHIVE).exists()
    for scope in archive.SCOPES:
        assert (tmp_path / scope / "nested/a.py").read_bytes() == scope.encode()


@pytest.mark.parametrize("extra,link", [
    ("agent/../escape", False), ("/outside", False), ("agent/nested/a.py", False),
    ("agent/nested/b.py", True), ("agent/unknown", False), ("_rollback/tree", False),
    ("agent/.env.local", False), ("shared/fake.pem", False), ("console/credentials.json", False),
])
def test_unknown_duplicate_or_unsafe_members_fail(tmp_path, extra, link):
    with pytest.raises(ValueError):
        archive.unpack(tmp_path, make_archive(tmp_path, extra=extra, link=link))


def test_bad_checksum_missing_member_and_existing_stage(tmp_path):
    checksum = make_archive(tmp_path, omit=True)
    with pytest.raises(ValueError, match="checksum"):
        archive.unpack(tmp_path, "0" * 64)
    assert len(list(tmp_path.iterdir())) == 1
    with pytest.raises(ValueError, match="manifests"):
        archive.unpack(tmp_path, checksum)
    with pytest.raises(ValueError, match="private"):
        archive.unpack(tmp_path, checksum)


def test_phase_query_counts_follow_worker_and_do_not_log_arguments(monkeypatch, caplog):
    monkeypatch.setattr(Connection, "connect", lambda self: None)
    monkeypatch.setattr(Connection, "query", lambda self, sql: 7)
    caplog.set_level(logging.INFO)
    async def run():
        with release_phase("startup") as metrics:
            db = MeasuredConnection()
            assert await asyncio.to_thread(db.query, "sensitive argument") == 7
        db.query("outside context")
        assert metrics.queries == metrics.connections == 1
    asyncio.run(run())
    assert "release_phase=startup status=ok" in caplog.text
    assert "sensitive argument" not in caplog.text


def test_check_only_reports_split_live_locks_without_staging_or_changing_fingerprints(tmp_path):
    def revision(agent, console):
        for service, data in (("agent", agent), ("console", console)):
            directory = tmp_path / service
            directory.mkdir(exist_ok=True)
            (directory / "requirements.lock").write_bytes(data)
        subprocess.run(["git", "add", "--", "agent", "console"], cwd=tmp_path, check=True, timeout=10)
        return subprocess.check_output(["git", "write-tree"], cwd=tmp_path, timeout=10, text=True).strip()

    def compare(sha, payload):
        return subprocess.run(
            [sys.executable, "-I", "-B", archive.__file__, "compare", tmp_path, sha, agent, console],
            input=json.dumps(payload), capture_output=True, text=True, timeout=20, cwd=tmp_path,
        )

    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, timeout=10)
    # Each active SHA has an unusable sibling. Neither the other tree nor the worktree is evidence.
    agent = revision(b"base==1\nlive_only==1\nshared==1\nmove==1\n", b"wrong sibling")
    console = revision(b"wrong sibling", b"SHARED==1\nother==2\n")
    a = b"\xef\xbb\xbfBase==1\r\ncandidate.only==1\r\nshared==2\r\n"
    c = b"shared==2\nother==2\nmove==1\n"
    candidate = revision(a, c)
    members = {"agent": ["requirements.lock"], "console": ["requirements.lock"], "shared": []}
    paths = ["agent/requirements.lock", "console/requirements.lock"]
    files = archive.git_hashes(tmp_path, candidate, paths)
    (tmp_path / paths[0]).write_text("private-local-data")
    result = compare(candidate, {"members": members})
    assert result.returncode == 0 and result.stderr == ""
    observed = json.loads(result.stdout)
    assert observed["files"] == files
    assert observed["dependency_diff"] == [
        "slot_dependency_diff=preview from=current to=candidate scope=agent lock=changed added=1 removed=2 version_changed=1",
        "slot_dependency_diff=preview from=current to=candidate scope=console lock=changed added=1 removed=0 version_changed=1",
        "slot_dependency_diff=preview from=current to=candidate scope=combined lock=changed added=1 removed=1 version_changed=1",
    ]
    assert (tmp_path / paths[0]).read_text() == "private-local-data"
    assert not (tmp_path / archive.ARCHIVE).exists()
    built = compare(candidate, {"files": files})
    assert built.returncode == 0 and json.loads(built.stdout) == {"files": files, "dependency_diff": []}


@pytest.mark.parametrize("fault", ["missing_active", "symlink", "omitted", "invalid_utf8", "duplicate",
                                   "non_exact", "empty", "conflict", "unknown_revision"])
def test_invalid_lock_comparison_fails_without_counts_or_private_text(tmp_path, fault):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, timeout=10, text=True).strip()

    git("init", "-q")
    for name in ("agent", "console"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "requirements.lock").write_text(f"{name}==1\n")
    git("add", "--", "agent", "console")
    active = git("write-tree")
    path = tmp_path / "agent/requirements.lock"
    members = {"agent": ["requirements.lock"], "console": ["requirements.lock"], "shared": []}
    if fault == "unknown_revision":
        active = "f" * 40
    elif fault == "omitted":
        members["agent"] = []
    elif fault == "missing_active":
        git("rm", "--cached", "--", "agent/requirements.lock")
        active = git("write-tree")
    elif fault == "symlink":
        path.unlink()
        path.symlink_to("../console/requirements.lock")
    else:
        path.write_bytes({
            "invalid_utf8": b"\xff", "duplicate": b"private.Name==1\nPrivate_NAME==1\n",
            "non_exact": b"private-data>=1\n", "empty": b"# private-data\n", "conflict": b"CONSOLE==2\n",
        }[fault])
    git("add", "--", "agent", "console")
    result = subprocess.run(
        [sys.executable, "-I", "-B", archive.__file__, "compare", tmp_path, git("write-tree"), active, active],
        input=json.dumps({"members": members}), text=True, timeout=20, capture_output=True,
    )
    assert result.returncode != 0 and result.stdout == ""
    assert result.stderr == "slot_comparison=blocked reason=comparison_unverified\n"
