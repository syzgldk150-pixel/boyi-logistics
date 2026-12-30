"""Retirement drills with private fixtures and no running service or real data."""

import os
from pathlib import Path
import shutil
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from console.services.documents import DocumentServiceMixin
from console.services.release import ConsoleRelease
from deploy.slots import static_archive
from deploy.slots.coordinator import atomic_json, read_json
from deploy.slots.host import code_digest
from deploy.slots.static_archive import archive_static, prune_static
from shared.release_slot import ReleaseBlocked

OLD = "a" * 40
ACTIVE = "b" * 40
WEEK = 7 * 24 * 3600 * 10**9


def registry(root, *, agent=ACTIVE, console=ACTIVE, prior="d" * 40):
    old = {key: dict(service=key, sha=prior, slot="A", epoch=1) for key in ("agent", "console")}
    active = {key: dict(service=key, sha=sha, slot="B", epoch=2)
              for key, sha in (("agent", agent), ("console", console))}
    atomic_json(root / "current.json", active)
    atomic_json(root / "previous.json", old)
    atomic_json(root / "handover.json", dict(phase="complete", scope="shared", epoch=2,
                                             old=old, new=active, independent_ok=True))


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / ".boyi-deploy/v3"
    root.mkdir(mode=0o700, parents=True)
    grants = root / "console-grants"
    grants.mkdir(mode=0o700)
    registry(root)
    marker = grants / f"served-{OLD}"
    marker.touch(mode=0o600)
    # Activation may precede retirement by months. Preserve a realistic old mtime.
    os.utime(marker, (1, 1))
    releases = tmp_path / "releases"
    releases.mkdir(mode=0o700)
    code = releases / OLD
    code.mkdir(mode=0o700)
    files = {
        "app.py": "not a public file",
        "static/style.css": 'url("./assets/font.woff2")',
        "static/assets/font.woff2": "old font",
        "static/console_ui.js": "old script",
    }
    for name, content in files.items():
        target = code / "console" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    (code / "_manifests").mkdir()
    manifest = code / "_manifests/console.txt"
    manifest.write_text("".join(name + "\n" for name in files))
    atomic_json(code / "release.json", {"console": code_digest(code, "console")})
    release = ConsoleRelease.__new__(ConsoleRelease)
    release.assets, release.directory = releases, grants
    release.identity = SimpleNamespace(sha=ACTIVE)
    app = DocumentServiceMixin()
    app.release = release
    app._send_text, app._send_bytes = Mock(), Mock()
    return SimpleNamespace(
        home=tmp_path, root=root, code=code, source=code / "console/static", marker=marker, manifest=manifest,
        archive=tmp_path / "static-archive" / OLD, app=app, release=release,
    )


def get(tree, name, *, query=None, etag=None):
    handler = Mock()
    handler.headers = {"If-None-Match": etag} if etag else {}
    handler.path = "/static/" + name + ("?release=" + query if query is not None else "")
    tree.app._send_text.reset_mock()
    tree.app._send_bytes.reset_mock()
    tree.app._serve_static_file(handler, name)
    if tree.app._send_text.called:
        return tree.app._send_text.call_args.args[1], None, {}
    if tree.app._send_bytes.called:
        args, kwargs = tree.app._send_bytes.call_args
        return args[1], args[2], kwargs
    return handler.send_response.call_args.args[0], None, {}


def retire(tree):
    tree.code.rename(tree.home / "retired")


def test_immutable_files_and_cache_survive_removing_old_code(tree):
    first = get(tree, "style.css", query=OLD)
    assert first[0] == 200 and f"/static/assets/font.woff2?release={OLD}".encode() in first[1]
    assert archive_static(tree.home, OLD, dry_run=True)
    assert not tree.archive.parent.exists()
    assert archive_static(tree.home, OLD)
    assert not (tree.archive / "app.py").exists()
    assert sorted(p.name for p in tree.archive.iterdir()) == ["archive.json", "static"]
    assert (tree.archive / "static/style.css").stat().st_ino != (tree.source / "style.css").stat().st_ino
    retire(tree)
    assert archive_static(tree.home, OLD)
    assert get(tree, "style.css", query=OLD) == first
    assert get(tree, "style.css", query=OLD, etag=first[2]["extra_headers"]["ETag"])[0] == 304
    assert get(tree, f"_release/{OLD}/assets/font.woff2")[:2] == (200, b"old font")
    assert get(tree, "console_ui.js", query=OLD)[:2] == (200, b"old script")
    assert "immutable" in first[2]["cache_control"]


def test_retirement_between_lookup_and_open_retries_only_that_sha(tree, monkeypatch):
    assert archive_static(tree.home, OLD)
    original = tree.release._static_source
    calls = []

    def locate(sha):
        root = original(sha)
        calls.append(sha)
        if len(calls) == 1:
            retire(tree)
        return root

    monkeypatch.setattr(tree.release, "_static_source", locate)
    assert get(tree, "console_ui.js", query=OLD)[:2] == (200, b"old script")
    assert calls == [OLD, OLD]
    tree.app._send_bytes.assert_called_once()


def test_only_served_versions_can_be_archived_or_read(tree):
    tree.marker.unlink()
    assert not archive_static(tree.home, OLD)
    assert not tree.archive.parent.exists()
    assert get(tree, "style.css", query=OLD)[0] == 404
    tree.marker.touch(mode=0o600)
    assert archive_static(tree.home, OLD)
    retire(tree)
    tree.marker.unlink()
    with pytest.raises(ReleaseBlocked):
        archive_static(tree.home, OLD)
    assert get(tree, "style.css", query=OLD)[0] == 404


@pytest.mark.parametrize("name", ["../app.py", "%2e%2e/app.py", "%2Fetc/passwd", "assets/../style.css",
                                  "assets%5cstyle.css", "console_ui.js%00", "../archive.json"])
def test_versioned_requests_reject_unsafe_paths(tree, name):
    assert archive_static(tree.home, OLD)
    retire(tree)
    assert get(tree, name, query=OLD)[0] == 404


@pytest.mark.parametrize("sha", ["", "../" + OLD, OLD.upper(), OLD + "/", "c" * 39])
def test_invalid_version_cannot_select_directories(tree, sha):
    with pytest.raises(ReleaseBlocked):
        archive_static(tree.home, sha)
    assert get(tree, "style.css", query=sha)[0] == 404


def test_protect_until_full_week_and_never_prune_referenced_archives(tree, monkeypatch):
    assert archive_static(tree.home, OLD)
    data = read_json(tree.archive / "archive.json")
    when = data["retired_ns"] + WEEK
    monkeypatch.setattr(static_archive.time, "time_ns", lambda: when - 1)
    assert archive_static(tree.home, OLD)
    assert data == read_json(tree.archive / "archive.json")
    retire(tree)
    with monkeypatch.context() as guard:
        guard.setattr(static_archive, "_inventory", Mock(side_effect=AssertionError))
        assert prune_static(tree.home, set()) == []
    monkeypatch.setattr(static_archive.time, "time_ns", lambda: when)
    for target in ("agent", "console"):
        registry(tree.root, **{target: OLD})
        assert prune_static(tree.home, set()) == []
    registry(tree.root, prior=OLD)
    assert prune_static(tree.home, set()) == []  # Even if the caller omits the rollback pair.
    registry(tree.root)
    assert prune_static(tree.home, {OLD}) == []
    assert prune_static(tree.home, set(), dry_run=True) == [OLD]
    assert tree.archive.exists()
    assert prune_static(tree.home, set()) == [OLD]
    assert not tree.archive.exists() and tree.marker.exists()
    assert prune_static(tree.home, set()) == []
    assert get(tree, "style.css", query=OLD)[0] == 404


@pytest.mark.parametrize("when", ["verified", "quarantined"])
@pytest.mark.parametrize("fault", ["replacement", "extra", "served", "current", "previous"])
def test_expiring_archive_drift_is_retained(tree, monkeypatch, when, fault):
    assert archive_static(tree.home, OLD)
    retire(tree)
    now = read_json(tree.archive / "archive.json")["retired_ns"] + WEEK
    monkeypatch.setattr(static_archive.time, "time_ns", lambda: now)
    rename, served, changed = Path.rename, static_archive._served, []

    def mutate(path):
        changed.append(path)
        if fault == "replacement":
            original = tree.home / "original"
            rename(path, original)
            shutil.copytree(original, path)
            assert not path.samefile(original)
        elif fault == "extra":
            (path / "unowned").touch()
        elif fault == "served":
            os.utime(tree.marker, (2, 2))
        elif fault == "previous":
            registry(tree.root, prior=OLD)
        else:
            registry(tree.root, console=OLD)

    def observe(root, sha):
        value = served(root, sha)
        if not changed and when == "verified":
            mutate(tree.archive)
        return value

    def move(path, dest):
        result = rename(path, dest)
        if path == tree.archive and when == "quarantined":
            mutate(result)
        return result

    monkeypatch.setattr(static_archive, "_served", observe)
    monkeypatch.setattr(Path, "rename", move)
    with pytest.raises(ReleaseBlocked):
        prune_static(tree.home, set())
    assert len(changed) == 1 and (changed[0] / "static/style.css").is_file()
    assert (changed[0] == tree.archive) == (when == "verified")
    if fault == "extra":
        assert (changed[0] / "unowned").exists()
    assert tree.marker.exists()


def test_roll_back_then_retire_same_sha_restarts_retention(tree, monkeypatch):
    assert archive_static(tree.home, OLD)
    previous = read_json(tree.archive / "archive.json")
    now = previous["retired_ns"] + WEEK + 100
    monkeypatch.setattr(static_archive.time, "time_ns", lambda: now)
    assert prune_static(tree.home, set()) == []  # Still has a code tree.
    os.utime(tree.marker, ns=(now - 1, now - 1))
    assert archive_static(tree.home, OLD, dry_run=True)
    assert read_json(tree.archive / "archive.json") == previous
    assert archive_static(tree.home, OLD)
    retire(tree)
    assert read_json(tree.archive / "archive.json")["retired_ns"] == now
    assert prune_static(tree.home, set()) == []
    assert get(tree, "console_ui.js", query=OLD)[0] == 200


@pytest.mark.parametrize("problem", ["marker", "static", "directory", "archive", "manifest", "hardlink",
                                      "unlisted", "changed", "empty"])
def test_unsafe_or_unverified_source_keeps_release(tree, problem):
    target = tree.source / "style.css"
    if problem == "marker":
        tree.marker.unlink()
        tree.marker.symlink_to(target)
    elif problem == "static":
        target.unlink()
        target.symlink_to(tree.code / "console/app.py")
    elif problem == "directory":
        (tree.source / "assets").rename(tree.home / "assets")
        (tree.source / "assets").symlink_to(tree.home / "assets", target_is_directory=True)
    elif problem == "archive":
        tree.archive.parent.symlink_to(tree.home / "releases", target_is_directory=True)
    elif problem == "manifest":
        tree.manifest.rename(tree.home / "list")
        tree.manifest.symlink_to(tree.home / "list")
    elif problem == "hardlink":
        (tree.home / "copy").hardlink_to(target)
    elif problem == "unlisted":
        (tree.source / "extra.js").write_text("extra")
    elif problem == "changed":
        target.write_text("modified")
    else:
        (tree.source / "extra").mkdir()
    for dry_run in (True, False):
        with pytest.raises(ReleaseBlocked):
            archive_static(tree.home, OLD, dry_run=dry_run)
    assert tree.code.is_dir() and not (tree.code / "archive.json").exists()


def test_interrupted_copy_never_exposes_partial_archive(tree, monkeypatch):
    monkeypatch.setattr(static_archive.shutil, "copy2", Mock(side_effect=OSError))
    with pytest.raises(ReleaseBlocked):
        archive_static(tree.home, OLD)
    assert not tree.archive.exists() and not list(tree.archive.parent.iterdir())
    assert get(tree, "style.css", query=OLD)[0] == 200


@pytest.mark.parametrize("problem", ["metadata", "file", "directory", "extra", "replaced", "marker"])
def test_unknown_or_tampered_archives_are_never_deleted(tree, monkeypatch, problem):
    assert archive_static(tree.home, OLD)
    now = read_json(tree.archive / "archive.json")["retired_ns"] + WEEK
    monkeypatch.setattr(static_archive.time, "time_ns", lambda: now)
    text = tree.archive / "static/style.css"
    if problem == "metadata":
        (tree.archive / "archive.json").unlink()
        (tree.archive / "archive.json").symlink_to(tree.code / "release.json")
    elif problem == "file":
        text.unlink()
        text.symlink_to(tree.home / "retired/console/app.py")
    elif problem == "directory":
        (tree.archive / "static/assets").rename(tree.home / "away")
        (tree.archive / "static/assets").symlink_to(tree.home / "away", target_is_directory=True)
    elif problem == "extra":
        (tree.archive / "static/private").write_text("outside the managed inventory")
    elif problem == "replaced":
        text.write_text("modified")
    elif problem == "marker":
        tree.marker.unlink()
        tree.marker.symlink_to(tree.home / "retired/console/app.py")
    with pytest.raises(ReleaseBlocked):
        archive_static(tree.home, OLD)
    retire(tree)
    with pytest.raises(ReleaseBlocked):
        prune_static(tree.home, set())
    assert tree.archive.is_dir() and (tree.home / "retired/console/app.py").is_file()
    file = {"directory": "assets/font.woff2", "extra": "private"}.get(problem, "style.css")
    assert get(tree, file, query=OLD)[0] == 404
