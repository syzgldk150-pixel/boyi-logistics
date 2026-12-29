"""Bounded retirement after a confirmed publish, inside the same release flock.

Keep the current pair and one complete rollback pair, including partial releases.
Do not infer ownership of maintenance backups, plugin data or shared environments
from their age. Old stages need a receipt from a successful publication.
"""
from __future__ import annotations

from dataclasses import replace
import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

from deploy.release_archive import SCOPES, read_members
from shared.release_slot import ReleaseBlocked, private_directory
from .coordinator import atomic_json, identities, manifest, read_json
from .runtime_identity import environment, owner_mode
from .host import code_digest, require_unmounted, verified_pair
from .release_references import collect_references
from .static_archive import archive_static, prune_static

_SHA = re.compile(r"[a-f0-9]{40}")
_STAGE = re.compile(r"release-([a-f0-9]{12})-[0-9]{14}")
_LINKS = ("agent/runtime", "agent/agent/state", "agent/agent/tms_runtime/state", "agent/feishu/state")
_RECEIPT = "_rollback/published.json"
_BATCH = 4


def _require(ok):
    if not ok:
        raise ReleaseBlocked("retirement_unverified")


def _regular(home, path: Path):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and owner_mode(info, home=home))
    return info


def _check_tree(home, tree, digests, *, stage):
    """Never descend into a linked state directory, credential file or log."""
    private_directory(tree)
    device = tree.stat().st_dev
    require_unmounted(tree)
    _require(shutil.rmtree.avoids_symlink_attacks)
    _require((tree / "_manifests").resolve(strict=True) == tree / "_manifests")
    for scope in SCOPES:
        _regular(home, tree / f"_manifests/{scope}.txt")
    files = set(read_members(tree))
    links = set() if stage else set(_LINKS)
    files.update({_RECEIPT, "_rollback/slot-manifest.json"} if stage else {"release.json"})
    dirs = {str(p) for name in files | links for p in Path(name).parents}
    seen = set()

    def scan(directory):
        for path in directory.iterdir():
            name = path.relative_to(tree).as_posix()
            info = path.lstat()
            _require(info.st_dev == device and info.st_uid == os.geteuid())
            if name in links:
                _require(path.is_symlink() and path.readlink() == home / name)
            elif stat.S_ISDIR(info.st_mode):
                _require(owner_mode(info, home=home))
                if not stage and name == "agent/logs":
                    # Move as a whole, outside of the tree being deleted.
                    continue
                _require(name in dirs or (stage and path.name == "__pycache__"
                                         and str(Path(name).parent) in dirs))
                scan(path)
                continue
            else:
                _regular(home, path)
                if stage and path.parent.name == "__pycache__":
                    match = re.fullmatch(r"(.+)\.cpython-310(?:\.opt-[12])?\.pyc", path.name)
                    _require(match and str(Path(name).parent.parent / (match[1] + ".py")) in files)
                    continue
                _require(name in files)
            seen.add(name)

    scan(tree)
    _require(seen == files | links)
    for scope in SCOPES:
        _require(code_digest(tree, scope) == digests[scope])


def _receipt(stage, sha, data):
    _require(_SHA.fullmatch(sha) and _STAGE.fullmatch(stage.name)
             and stage.name.startswith("release-" + sha[:12] + "-"))
    rollback = stage / "_rollback/slot-manifest.json"
    _regular(stage.parent.parent, rollback)
    return dict(protocol=1, sha=sha, stage=stage.name,
                rollback=hashlib.sha256(rollback.read_bytes()).hexdigest(),
                digests={key: data[key] for key in SCOPES})


def _guard(manager):
    """Reconcile the committed state and rollback files before any retirement."""
    host = manager.platform
    current = manager.current()
    previous = identities(manager.root, read_json(manager.previous))
    journal = read_json(manager.journal)
    _require(journal == manager.record and journal["phase"] == "complete"
             and journal.get("independent_ok") is True
             and journal["new"] == manifest(current) and journal["old"] == manifest(previous)
             and host.sha in {item.sha for item in current.values()}
             and host.stage.parent == manager.root.parent
             and read_json(host.stage / "_rollback/slot-manifest.json") == manifest(previous))
    host.check_resources(start=False)
    host.verify_route(current)
    host.verify_live(current)
    for target in current.values():
        manager._inspect(target, "active", idle=False)
        status = manager.status[target.address]
        _require(not status["blockers"].get("status_unavailable"))
        if target.service == "agent":
            _require(status["evidence"].get("channel_modes") == 3 and not any(
                count for key, count in status["blockers"].items() if key.startswith(("feishu_", "wechat_"))))
        host.assert_inactive(replace(target, slot="A" if target.slot == "B" else "B"))
    home = manager.root.parent.parent
    try:
        for pair in (current, previous):
            venv, locks = verified_pair(pair)
            environment(home, locks, candidate=venv)
    except (ReleaseBlocked, ValueError, OSError, KeyError, TypeError):
        raise ReleaseBlocked("retirement_unverified") from None
    return current, previous


def _archive_capable(releases, slots):
    for sha in {pair["console"].sha for pair in slots}:
        path = releases / sha / "console/services/release.py"
        _regular(releases.parent, path)
        _require(path.resolve(strict=True) == path)
        if b"STATIC_ARCHIVE_PROTOCOL = 1" not in path.read_bytes().splitlines():
            return False
    return True


def _discard(home, root, path, *, stage):
    """Rename before removal. A failed removal leaves a private quarantine."""
    _require(path.parent == (root.parent if stage else home / "releases"))
    private_directory(path)
    require_unmounted(path)
    quarantine = Path(tempfile.mkdtemp(prefix=".retiring-", dir=root))
    retired = quarantine / path.name
    path.rename(retired)
    if not stage and os.path.lexists(retired / "agent/logs"):
        logs = root / "retired-logs"
        logs.mkdir(mode=0o700, exist_ok=True)
        private_directory(logs)
        (retired / "agent/logs").rename(logs / (path.name + "-" + quarantine.name))
    shutil.rmtree(retired)
    quarantine.rmdir()


def retire(manager, *, dry_run=False):
    """Called by publish only. Any unknown dependency fences the affected tree."""
    root, host = manager.root, manager.platform
    home = root.parent.parent
    releases = home / "releases"
    private_directory(root)
    private_directory(releases)
    pairs = _guard(manager)
    protected = {slot.sha for pair in pairs for slot in pair.values()}
    current = read_json(releases / host.sha / "release.json")
    receipt = _receipt(host.stage, host.sha, current)
    if not dry_run:
        atomic_json(host.stage / _RECEIPT, receipt)
    refs = collect_references(home)
    protected.update(path.name for path in refs if path.parent == releases)
    capable = _archive_capable(releases, pairs)
    counts = dict(releases=0, stages=0, archived=0, expired=0, retained=0)

    def remove(path, *, stage):
        if dry_run:
            return
        host.check_resources(start=False)
        _require(read_json(manager.journal) == manager.record
                 and read_json(manager.registry) == manager.record["new"]
                 and read_json(manager.previous) == manager.record["old"])
        _require(path not in collect_references(home))
        _discard(home, root, path, stage=stage)

    for release in sorted(releases.iterdir()):
        sha = release.name
        if not _SHA.fullmatch(sha) or sha in protected:
            continue
        if counts["releases"] >= _BATCH:
            counts["retained"] += 1
            continue
        try:
            _check_tree(home, release, read_json(release / "release.json"), stage=False)
            served = archive_static(home, sha, dry_run=dry_run or not capable, retiring=True)
            if served and not capable:
                counts["retained"] += 1
                continue
        except (OSError, ValueError, TypeError, KeyError, ReleaseBlocked):
            counts["retained"] += 1
            continue
        remove(release, stage=False)
        counts["archived"] += int(served)
        counts["releases"] += 1

    for stage in sorted(root.parent.iterdir()):
        if (not _STAGE.fullmatch(stage.name) or stage in refs or stage == host.stage
                or stage.is_symlink() or not stage.is_dir() or counts["stages"] >= _BATCH):
            continue
        try:
            private_directory(stage)
            stamp = read_json(stage / _RECEIPT)
            sha = stamp["sha"]
            if sha in protected or time.time() - (stage / _RECEIPT).stat().st_mtime < 86400:
                continue
            _require(stamp == _receipt(stage, sha, stamp["digests"]))
            identities(root, read_json(stage / "_rollback/slot-manifest.json"))
            _check_tree(home, stage, stamp["digests"], stage=True)
        except (OSError, ValueError, TypeError, KeyError, ReleaseBlocked):
            counts["retained"] += 1
            continue
        remove(stage, stage=True)
        counts["stages"] += 1
    counts["expired"] = len(prune_static(home, protected, dry_run=dry_run, limit=_BATCH))
    return counts
