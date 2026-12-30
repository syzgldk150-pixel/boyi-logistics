"""Retain served Console assets independently of retired release trees.

The caller holds the release lock through archiving, retiring the tree and
pruning. Never move the original files: an already open response may need them.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

from deploy.release_archive import check_path, digest
from shared.release_slot import ReleaseBlocked, private_directory

from .coordinator import atomic_json, read_history, read_json
from .host import code_digest, quarantine_for_removal, require_unmounted

_RETENTION_NS = 7 * 24 * 3600 * 10**9
_SHA = re.compile("[0-9a-f]{40}")


def _regular(path: Path, *, private=False):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or path.resolve() != path or info.st_uid != os.geteuid()
            or info.st_nlink != 1 or private and info.st_mode & 0o077):
        raise ReleaseBlocked("unsafe_static_file")
    return info


def _served(root: Path, sha: str):
    grants = root / "console-grants"
    private_directory(grants)
    try:
        info = _regular(grants / f"served-{sha}", private=True)
    except FileNotFoundError:
        return None
    if info.st_size or info.st_mtime_ns <= 0:
        raise ReleaseBlocked("invalid_static_marker")
    return info.st_mtime_ns


def _inventory(root: Path) -> dict[str, str]:
    """Reject links, devices, extra empty directories and unlisted file types."""
    if root.resolve() != root or not root.is_dir():
        raise ReleaseBlocked("unsafe_static_directory")
    device = root.stat().st_dev
    files = {}

    def visit(directory):
        entries = list(directory.iterdir())
        if not entries:
            raise ReleaseBlocked("empty_static_directory")
        for path in entries:
            name = path.relative_to(root).as_posix()
            check_path("console/static/" + name)
            info = path.lstat()
            if info.st_dev != device or info.st_uid != os.geteuid():
                raise ReleaseBlocked("unsafe_static_entry")
            if stat.S_ISDIR(info.st_mode):
                visit(path)
            else:
                _regular(path)
                files[name] = digest(path)

    visit(root)
    if not {"style.css", "console_ui.js"} <= files.keys():
        raise ReleaseBlocked("missing_static_assets")
    return files


def _source(release: Path):
    private_directory(release)
    manifest = release / "_manifests/console.txt"
    _regular(manifest)
    _regular(release / "release.json", private=True)
    names = manifest.read_text(encoding="utf-8").splitlines()
    for name in names:
        check_path("console/" + name)
        _regular(release / "console" / name)
    if (len(set(names)) != len(names)
            or code_digest(release, "console") != read_json(release / "release.json")["console"]):
        raise ReleaseBlocked("static_release_digest_mismatch")
    files = _inventory(release / "console/static")
    if {"static/" + name for name in files} != {name for name in names if name.startswith("static/")}:
        raise ReleaseBlocked("static_manifest_mismatch")
    return files


def _verified(archive: Path, sha: str, *, expiring_before=None):
    private_directory(archive)
    if {entry.name for entry in archive.iterdir()} != {"archive.json", "static"}:
        raise ReleaseBlocked("unexpected_static_archive_entry")
    _regular(archive / "archive.json", private=True)
    data = read_json(archive / "archive.json")
    if (not isinstance(data, dict) or set(data) != {"protocol", "sha", "served_ns", "retired_ns", "files"}
            or data["protocol"] != 1 or data["sha"] != sha
            or any(type(data[key]) is not int or data[key] <= 0 for key in ("served_ns", "retired_ns"))
            or data["retired_ns"] < data["served_ns"] or not isinstance(data["files"], dict)):
        raise ReleaseBlocked("invalid_static_archive")
    # Avoid hashing every retained copy on every release. Always hash the full
    # inventory before either accepting a backup or deleting an expired one.
    if expiring_before is not None and data["retired_ns"] > expiring_before:
        return None
    if data["files"] != _inventory(archive / "static"):
        raise ReleaseBlocked("static_archive_digest_mismatch")
    return data


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(release: Path, archive: Path, files: dict, data: dict):
    archive.parent.mkdir(mode=0o700, exist_ok=True)
    private_directory(archive.parent)
    with tempfile.TemporaryDirectory(dir=archive.parent, prefix=".incoming-") as tmp:
        staged = Path(tmp)
        for name in files:
            source = release / "console/static" / name
            target = staged / "static" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target, follow_symlinks=False)
            _sync(target)
        for directory, _, _ in os.walk(staged / "static", topdown=False):
            _sync(directory)
        atomic_json(staged / "archive.json", data)
        _verified(staged, archive.name)
        staged.rename(archive)
        _sync(archive.parent)
        _sync(archive.parent.parent)


def _paths(home: Path):
    if not home.is_absolute() or home.resolve() != home:
        raise ReleaseBlocked("unsafe_static_home")
    root = home / ".boyi-deploy/v3"
    private_directory(root)
    private_directory(home / "releases")
    archives = home / "static-archive"
    if os.path.lexists(archives):
        private_directory(archives)
    return root, archives


def archive_static(home: Path, sha: str, *, dry_run=False, retiring=False) -> bool:
    """Return False only for a never-served tree. Any uncertain state blocks retirement."""
    if not _SHA.fullmatch(sha):
        raise ReleaseBlocked("invalid_release_sha")
    try:
        root, archives = _paths(home)
        archive = archives / sha
        served = _served(root, sha)
        previous = _verified(archive, sha) if os.path.lexists(archive) else None
        if served is None:
            if previous:
                raise ReleaseBlocked("missing_static_marker")
            return False
        release = home / "releases" / sha
        if not os.path.lexists(release) and previous and previous["served_ns"] == served:
            return True
        files = _source(release)
        data = {"protocol": 1, "sha": sha, "served_ns": served,
                "retired_ns": time.time_ns(), "files": files}
        if len(json.dumps(data).encode()) > 65536:
            raise ReleaseBlocked("static_inventory_too_large")
        if data["retired_ns"] < served:
            raise ReleaseBlocked("static_clock_mismatch")
        if previous:
            if previous["files"] != files or previous["served_ns"] > served:
                raise ReleaseBlocked("static_archive_conflict")
            # A rollback and second retirement of the same SHA starts a new seven days.
            # A prior sweep may have archived but kept the original after a
            # late reference appeared. Grant a full week at actual removal.
            if (retiring or previous["served_ns"] != served) and not dry_run:
                atomic_json(archive / "archive.json", data)
        elif not dry_run:
            _publish(release, archive, files, data)
        if _served(root, sha) != served:
            raise ReleaseBlocked("static_marker_changed")
        return True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked("static_archive_failed") from exc


def _expire(home, root, archive, identity, data, history):
    sha = archive.name

    def recheck(path):
        if (not os.path.samestat(identity, path.lstat()) or _verified(path, sha) != data
                or _served(root, sha) != data["served_ns"] or os.path.lexists(home / "releases" / sha)
                or read_history(root) != history):
            raise ReleaseBlocked("static_prune_failed")

    recheck(archive)
    with quarantine_for_removal(archive, identity, archive.parent, prefix=".expired-") as retired:
        recheck(retired)


def prune_static(home: Path, protected_shas: set[str], *, dry_run=False, limit=None) -> list[str]:
    """Only delete verified managed archives of absent, unreferenced releases."""
    try:
        root, archives = _paths(home)
        if not archives.exists():
            return []
        history = read_history(root)
        if not history.record or history.record["phase"] != "complete" or not history.previous:
            raise ReleaseBlocked("static_prune_failed")
        protected = set(protected_shas)
        for pair in (history.current, history.previous):
            protected.update(slot.sha for slot in pair.values())
        removed = []
        now = time.time_ns()
        for archive in sorted(archives.iterdir()):
            sha = archive.name
            if (not _SHA.fullmatch(sha) or sha in protected
                    or os.path.lexists(home / "releases" / sha)):
                continue
            identity = archive.lstat()
            require_unmounted(archive)
            data = _verified(archive, sha, expiring_before=now - _RETENTION_NS)
            if data is None or _served(root, sha) != data["served_ns"]:
                continue
            if not dry_run:
                _expire(home, root, archive, identity, data, history)
            removed.append(sha)
            if limit is not None and len(removed) >= limit:
                break
        return removed
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ReleaseBlocked("static_prune_failed") from exc
