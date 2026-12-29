"""Read-only SQLite capability proof. Also executed by the selected venv with -I -B -S.

This file travels beside gateway_bundle.py and uses only the standard library.
Never install a package, initialize an inbox or trust output from an unknown binary.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import sysconfig


@dataclass(frozen=True)
class Build:
    implementation: str
    version: str
    executable_sha256: str
    platform: str
    machine: str
    soabi: str
    suffix: str


@dataclass(frozen=True)
class Facts:
    locks: tuple[tuple[str, str], ...]
    build: Build
    site: Path
    wrapper: Path
    source: str
    origin: Path | None
    sqlite_version: str
    artifact_rule: str | None
    site_kind: str = "venv_platlib"

    @property
    def target(self) -> Path:
        return self.site / ("_sqlite3" + self.build.suffix)


@dataclass(frozen=True)
class Artifact:
    rule_id: str
    sha256: str
    provenance: str
    retire_when: str


# 8ffd8c5e recorded the identical extension in two known-good environments.
# It did not certify another build or provide an independent base build digest.
# This single legacy rule is bound ONLY to the verified original executable
# and its complete ABI below. Never add a fallback based on version alone.
LEGACY = Artifact(
    "receipt-v1-8ffd8c5e",
    "b12abb3f69d059aa544ecf6898d380c0f7b87b6c15e780fda574f5e57d99535d",
    "8ffd8c5e: original receipt runtime, two matching copies",
    "after the last dependent slot, rollback and offline receiver have retired",
)


def _require(ok, code):
    if not ok:
        raise ValueError(code)


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(256 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _query():
    """Exercise the inbox's URI, immediate writer, commit, reader and rollback semantics in RAM."""
    import sqlite3

    db = sqlite3.connect("file::memory:?cache=private", uri=True, timeout=1)
    try:
        _require(db.execute("PRAGMA database_list").fetchall() == [(0, "main", "")], "not_memory")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA synchronous=FULL")
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE probe (id BLOB PRIMARY KEY, phase INTEGER NOT NULL)")
            db.execute("INSERT INTO probe VALUES (?, 1)", (b"local",))
        db.execute("BEGIN IMMEDIATE")
        db.execute("UPDATE probe SET phase=2")
        db.rollback()
        with db:
            db.execute("BEGIN")
            _require(db.execute("SELECT phase FROM probe WHERE id=?", (b"local",)).fetchall() == [(1,)], "bad_result")
    finally:
        db.close()
    return sqlite3.sqlite_version


def _candidate():
    """Resolve without importing an extension. Only a checked location may enter the query phase."""
    _require(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode, "not_isolated")
    root = Path(sys.executable).parent.parent
    # On CPython 3.10 -S leaves prefix at the base. Use the candidate's own
    # install scheme without executing .pth files or sitecustomize.
    site = sysconfig.get_path("platlib", scheme="posix_prefix", vars={"base": str(root), "platbase": str(root)})
    _require(sysconfig.get_config_var("EXT_SUFFIX") in importlib.machinery.EXTENSION_SUFFIXES, "unsupported_suffix")
    sys.path.append(site)
    spec = importlib.util.find_spec("_sqlite3")
    layout = dict(
        executable=sys.executable, base=sys.base_prefix, stdlib=sysconfig.get_path("stdlib"), site=site,
        implementation=sys.implementation.name, version=sys.version, platform=sysconfig.get_platform(),
        machine=os.uname().machine, soabi=sysconfig.get_config_var("SOABI"), suffix=sysconfig.get_config_var("EXT_SUFFIX"),
        wrapper=importlib.util.find_spec("sqlite3").origin, origin=None if spec is None else spec.origin,
    )
    encoded = json.dumps(layout, sort_keys=True)
    if sys.argv[1:] == ["layout"]:
        print(encoded)
        return 42 if spec is None else 0
    _require(sys.argv[1] == "query" and spec is not None
             and hashlib.sha256(encoded.encode()).hexdigest() == sys.argv[2], "layout_changed")
    if sys.argv[3]:
        origin = Path(spec.origin)
        _require(origin.resolve(strict=True) == origin and _digest(origin) == sys.argv[3], "artifact_changed")
    import _sqlite3

    _require(_sqlite3.__spec__.origin == spec.origin and
             getattr(_sqlite3, "__file__", "built-in") == spec.origin, "origin_changed")
    version = _query()
    _require(sys.modules["sqlite3"].__file__ == layout["wrapper"], "wrapper_changed")
    print(json.dumps({"origin": spec.origin, "sqlite_version": version}))
    return 0


def _run(root, *args):
    try:
        result = subprocess.run(
            [root / "bin/python", "-I", "-B", "-S", Path(__file__).resolve(strict=True), *args],
            cwd="/", env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}, timeout=15,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        if result.returncode not in (0, 42) or len(result.stdout) > 8192:
            raise ValueError
        values = json.loads(result.stdout)
        if not isinstance(values, dict):
            raise ValueError
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        raise ValueError("sqlite_probe_failed") from None
    return result.returncode, values


def _trusted_file(path, prefix):
    _require(path.is_relative_to(prefix) and path.resolve(strict=True) == path, "sqlite_untrusted_origin")
    owners = {0, prefix.stat().st_uid}
    for entry in (path, *path.parents):
        info = entry.lstat()
        kind = stat.S_ISREG if entry == path else stat.S_ISDIR
        _require(kind(info.st_mode) and info.st_uid in owners and not info.st_mode & 0o022,
                 "sqlite_untrusted_origin")
        if entry == prefix:
            break


def trusted_base(executable):
    """Authenticate an explicitly approved interpreter before invoking venv."""
    prefixes = {Path(sys.base_prefix).resolve(strict=True), Path("/usr"), Path("/usr/local")}
    prefix = executable.parent.parent
    _require(prefix in prefixes and prefix != Path("/") and executable == prefix / "bin/python3.10"
             and os.access(executable, os.X_OK), "sqlite_untrusted_interpreter")
    _trusted_file(executable, prefix)
    return _digest(executable)


def _trusted_python(root):
    """Authenticate the executable before starting it, including private --copies venvs."""
    python = root / "bin/python"
    resolved = python.resolve(strict=True)
    for prefix in dict.fromkeys((Path(sys.base_prefix).resolve(strict=True), Path("/usr"), Path("/usr/local"))):
        base = prefix / "bin/python3.10"
        if not base.is_file() or prefix == Path("/") or prefix.resolve(strict=True) != prefix:
            continue
        if resolved != base and resolved != python:
            continue
        digest = trusted_base(base)
        if resolved == base:
            return prefix, digest
        info = python.lstat()
        if (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
                and not info.st_mode & 0o022 and info.st_size == base.stat().st_size and _digest(python) == digest):
            return prefix, digest
    raise ValueError("sqlite_untrusted_interpreter")


def _entry(path):
    try:
        info = path.lstat()
        # Reading the file can legitimately advance atime. Replacement,
        # permission changes and content changes invalidate this evidence.
        return info.st_dev, info.st_ino, info.st_ctime_ns
    except FileNotFoundError:
        return None


def require_supported_build(build):
    _require(build.implementation == "cpython" and re.match(r"3\.10\.[0-9]+ ", build.version)
             and build.platform == f"linux-{build.machine}" and build.machine == os.uname().machine
             and re.fullmatch(r"cpython-310-[A-Za-z0-9_-]+", build.soabi)
             and build.suffix == "." + build.soabi + ".so", "sqlite_abi_mismatch")


def _layout(root, read_file, check_directory, expected_python=None):
    cfg = read_file(root / "pyvenv.cfg").decode("utf-8")
    prefix, digest = _trusted_python(root)
    if expected_python is not None:
        _require((str((root / "bin/python").resolve(strict=True)), digest) == expected_python,
                 "runtime_build_mismatch")
    settings = [(key.strip().lower(), value.strip()) for key, sep, value in
                (line.partition("=") for line in cfg.splitlines()) if sep]
    _require(_entry(root / "bin/pyvenv.cfg") is None
             and [v for k, v in settings if k == "home"] == [str(prefix / "bin")]
             and [v.lower() for k, v in settings if k == "include-system-site-packages"] == ["false"],
             "sqlite_untrusted_interpreter")
    status, data = _run(root, "layout")
    _require(data.keys() == {"executable", "base", "stdlib", "site", "implementation", "version", "platform",
                             "machine", "soabi", "suffix", "wrapper", "origin"}
             and all(isinstance(v, str) and v for k, v in data.items() if k != "origin")
             and data["executable"] == str(root / "bin/python") and data["base"] == str(prefix)
             and (data["origin"] is None or isinstance(data["origin"], str))
             and (status == 42) == (data["origin"] is None), "sqlite_invalid_evidence")
    build = Build(data["implementation"], data["version"], digest, data["platform"],
                  data["machine"], data["soabi"], data["suffix"])
    require_supported_build(build)
    site = Path(data["site"])
    _require(site.is_relative_to(root) and site.name == "site-packages"
             and ".." not in site.parts and str(site) == data["site"], "sqlite_untrusted_site")
    check_directory(site)
    stdlib = Path(data["stdlib"])
    wrapper = stdlib / "sqlite3/__init__.py"
    _require(data["wrapper"] == str(wrapper) and stdlib.is_relative_to(prefix), "sqlite_untrusted_origin")
    _trusted_file(wrapper, prefix)
    target = site / ("_sqlite3" + build.suffix)
    if data["origin"] is None:
        source = "missing"
    elif data["origin"] == "built-in":
        source = "builtin"
    elif data["origin"] == str(stdlib / "lib-dynload" / target.name):
        source = "base"
        _trusted_file(Path(data["origin"]), prefix)
    elif data["origin"] == str(target):
        source = "external"
    else:
        raise ValueError("sqlite_untrusted_origin")
    return data, build, target, source


def verified_artifact(data):
    _require(hashlib.sha256(data).hexdigest() == LEGACY.sha256, "sqlite_digest_mismatch")
    return data


def _artifact(root, build, target, *, original, read_file, check_directory):
    """The frozen legacy digest is valid only for this exact original build and ABI."""
    verified_artifact(read_file(target))
    reference = original()
    if reference != root:
        _require((reference / "bin/python").samefile(root / "bin/python"), "sqlite_abi_mismatch")
        _, trusted, source, _ = _layout(reference, read_file, check_directory)
        _require(trusted == build, "sqlite_abi_mismatch")
        verified_artifact(read_file(source))
    return LEGACY


def inspect_environment(root, locks, *, read_file, check_directory, original, allow_missing=False, approved=None):
    """Return private, in-memory facts. There is no installation or repair path here."""
    expected = (approved["python"], approved["build"]["executable_sha256"]) if approved else None
    data, build, target, source = _layout(root, read_file, check_directory, expected)
    if approved:
        _require(build == Build(**approved["build"]), "runtime_build_mismatch")
    entry = _entry(target)
    rule = None
    if entry is not None:
        rule = _artifact(root, build, target, original=original, read_file=read_file, check_directory=check_directory)
    facts = Facts(tuple(sorted(locks.items())), build, target.parent, Path(data["wrapper"]), source,
                  Path(data["origin"]) if source in {"external", "base"} else None, "",
                  rule.rule_id if rule else None)
    if source == "missing":
        _require(entry is None, "sqlite_existing_target")
        _require(allow_missing, "sqlite_missing")
        _require(not approved or approved["sqlite"]["source"] == "external", "runtime_sqlite_mismatch")
        return facts
    _require(source != "external" or rule is not None, "sqlite_untrusted_origin")
    identity = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    digest = rule.sha256 if source == "external" else ""
    if approved:
        declared = approved["sqlite"]
        _require((source, facts.artifact_rule) == (declared["source"], declared["rule"]), "runtime_sqlite_mismatch")
        if facts.origin:
            digest = declared["module_sha256"]
            _require(_digest(facts.origin) == digest, "runtime_sqlite_mismatch")
    status, result = _run(root, "query", identity, digest)
    _require(status == 0 and result.keys() == {"origin", "sqlite_version"}
             and result["origin"] == data["origin"] and isinstance(result["sqlite_version"], str)
             and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", result["sqlite_version"]), "sqlite_probe_failed")
    # A base module can mask a new or replaced site copy throughout the query.
    check_directory(target.parent)
    _require(_entry(target) == entry, "sqlite_environment_changed")
    if rule is not None:
        verified_artifact(read_file(target))
    _require(not approved or result["sqlite_version"] == approved["sqlite"]["version"], "runtime_sqlite_mismatch")
    return replace(facts, sqlite_version=result["sqlite_version"])


if __name__ == "__main__":
    raise SystemExit(_candidate())
