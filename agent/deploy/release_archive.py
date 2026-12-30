"""Build in WSL, or verify and unpack in a new, private remote stage (stdlib only)."""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

SCOPES = ("agent", "console", "shared")
ARCHIVE = "payload.tar.gz"
# A blob replacement can change cat-file's bytes even when it echoes the requested OID.
_GIT = ("git", "--no-replace-objects")


def check_path(name: str) -> None:
    parts = name.split("/")
    if (any(part in {"", ".", ".."} for part in parts) or "\\" in name
            or any(ord(char) < 32 for char in name)
            or parts[0] not in (*SCOPES, "_manifests") or len(parts) < 2):
        raise ValueError("invalid archive path")
    lower = parts[-1].lower()
    if (lower.startswith((".env", "credentials", "secrets")) or lower in {"id_ed25519", "id_rsa"}
            or lower.endswith((".key", ".pem", ".p12", ".pfx", ".env", ".ppk"))):
        raise ValueError("forbidden release member")


def read_members(root: Path) -> list[str]:
    members = []
    for scope in SCOPES:
        manifest = f"_manifests/{scope}.txt"
        data = (root / manifest).read_bytes()
        if b"\r" in data or not data.endswith(b"\n"):
            raise ValueError("invalid manifest encoding")
        members.append(manifest)
        for relative in data[:-1].decode("utf-8").split("\n"):
            name = f"{scope}/{relative}"
            check_path(name)
            members.append(name)
    if len(set(members)) != len(members):
        raise ValueError("duplicate manifest path")
    return members


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def is_reference_document(name: str) -> bool:
    """Only reviewed, non-executable manuals. Prompts, knowledge and plugin files are inputs."""
    return bool(re.fullmatch(
        r"(?:agent/(?:docs|deploy)/.+|(?:agent|console)/(?:AGENTS|CLAUDE|README)"
        r"|agent/(?:agent|tools|feishu)/(?:AGENTS|CLAUDE)|console/known_issues)\.md", name
    ))


def git_hashes(repo: Path, commit: str, members=None, *, docs_for=None, payload=None, locks=None) -> dict:
    """Read committed allowlisted bytes. Only an actual build writes staging files."""
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("invalid commit")
    errors = subprocess.DEVNULL if payload is None else None
    tree = subprocess.check_output(
        [*_GIT, "ls-tree", "-rz", commit, "--", *SCOPES], cwd=repo, timeout=30, stderr=errors,
    )
    blobs = {}
    for row in tree.rstrip(b"\0").split(b"\0"):
        header, name = row.split(b"\t", 1)
        mode, kind, oid = header.split()
        if kind == b"blob" and mode in (b"100644", b"100755"):
            blobs[name.decode("utf-8")] = (mode, oid)
    if docs_for is not None:
        members = [name for name in blobs if name.startswith(docs_for + "/") and is_reference_document(name)]
        if locks is not None:
            members.append(f"{docs_for}/requirements.lock")
    files = {}
    # Read immutable Git objects, never a working file that can change after preflight.
    with subprocess.Popen([*_GIT, "cat-file", "--batch"], cwd=repo, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=errors) as git:
        for name in members:
            if name.startswith("_manifests/"):
                continue
            check_path(name)
            if name not in blobs:
                raise ValueError("release member is not a regular committed file")
            mode, oid = blobs[name]
            git.stdin.write(oid + b"\n")
            git.stdin.flush()
            actual, kind, size = git.stdout.readline().split()
            capture = locks is not None and name in ("agent/requirements.lock", "console/requirements.lock")
            if capture and int(size) > 8 * 1024 * 1024:
                raise ValueError("oversized lock")
            data = git.stdout.read(int(size))
            if actual != oid or kind != b"blob" or len(data) != int(size) or git.stdout.read(1) != b"\n":
                raise ValueError("invalid Git object stream")
            if capture:
                locks[name] = data
                if docs_for is not None:
                    continue  # A live lock must never replace a candidate fingerprint.
            if payload is not None:
                path = payload / name
                path.parent.mkdir(exist_ok=True, parents=True)
                with path.open("xb") as dest:
                    dest.write(data)
                path.chmod(0o755 if mode == b"100755" else 0o644)
            files[name] = hashlib.sha256(data).hexdigest()
        git.stdin.close()
        if git.wait(timeout=10):
            raise ValueError("reading committed files failed")
    return files


def comparison_files(repo: Path, commit: str, agent: str, console: str, candidate: dict) -> dict:
    # Existing immutable releases include manuals in their fingerprints. Compare the candidate
    # runtime with each active service's own manuals, using the same full fingerprint algorithm.
    # The comparison result must never be written into release.json or used to build a package.
    live, proposed = {}, {}
    preview = "members" in candidate
    if preview:
        members = [f"{s}/{path}" for s in SCOPES for path in candidate["members"][s]]
        files = git_hashes(repo, commit, members, locks=proposed)
    else:
        files = candidate["files"]
    compared = {name: value for name, value in files.items() if not is_reference_document(name)}
    for service, revision in (("agent", agent), ("console", console)):
        compared.update(git_hashes(repo, revision, docs_for=service, locks=live if preview else None))
    report = []
    if preview:
        # The local helper runs with -I. Load only its own verifier, never code from a compared revision.
        verifier = Path(__file__).resolve().parents[1] / "scripts/verify_locked_environment.py"
        if not verifier.is_file() or verifier.resolve(strict=True) != verifier:
            raise ValueError("invalid local verifier")
        report = runpy.run_path(str(verifier))["dependency_diff"](live, proposed, preview=True)
    return {"files": compared, "dependency_diff": report}


def build(repo: Path, work: Path, commit: str) -> dict:
    payload = work / "tree"
    members = read_members(payload)
    files = git_hashes(repo, commit, members, payload=payload)
    check = subprocess.check_output(
        [sys.executable, "-B", str(repo / "agent/scripts/release_scope.py"),
         "--repository-root", str(payload), "verify-staged"], timeout=30,
    )
    if check.strip() != b"release_source_scope=ok":
        raise ValueError("invalid staged plugin scope")
    archive = work / ARCHIVE
    with tarfile.open(archive, "x:gz", compresslevel=6) as bundle:
        for name in members:
            bundle.add(payload / name, arcname=name, recursive=False)
    shutil.rmtree(payload)
    raw = hashlib.sha256()
    with gzip.open(archive, "rb") as stream:
        for block in iter(lambda: stream.read(1024**2), b""):
            raw.update(block)
    return dict(files=files, sha256=digest(archive), tar_sha256=raw.hexdigest(),
                count=len(members), bytes=archive.stat().st_size)


def unpack(stage: Path, expected: str) -> None:
    archive = stage / ARCHIVE
    if stage.is_symlink() or set(stage.iterdir()) != {archive} or archive.is_symlink() or not archive.is_file():
        raise ValueError("expected a private empty stage with one archive")
    if digest(archive) != expected:
        raise ValueError("archive checksum mismatch")
    # Only write regular files in this reserved stage. Never call tar.extractall.
    seen = set()
    with tarfile.open(archive, "r|gz") as bundle:
        for entry in bundle:
            check_path(entry.name)
            if entry.name in seen or entry.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                raise ValueError("duplicate or non-regular member")
            seen.add(entry.name)
            path = stage / entry.name
            path.parent.mkdir(exist_ok=True, parents=True)
            with bundle.extractfile(entry) as source, path.open("xb") as dest:
                shutil.copyfileobj(source, dest)
            path.chmod(0o755 if entry.mode & 0o111 else 0o644)
    if seen != set(read_members(stage)):
        raise ValueError("archive differs from manifests")
    archive.unlink()


if __name__ == "__main__":
    if sys.argv[1] == "build":
        print(json.dumps(build(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4])))
    elif sys.argv[1] == "compare":
        try:
            result = comparison_files(Path(sys.argv[2]), *sys.argv[3:6], json.load(sys.stdin))
        except (OSError, ValueError, KeyError, TypeError, ImportError, SyntaxError, subprocess.SubprocessError):
            raise SystemExit("slot_comparison=blocked reason=comparison_unverified") from None
        print(json.dumps(result))
    elif sys.argv[1] == "unpack":
        unpack(Path(sys.argv[2]), sys.argv[3])
    else:
        raise SystemExit("invalid archive operation")
