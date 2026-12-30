"""Fail when a runtime environment differs from an exact requirements lock."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import re
import subprocess
import sys
from pathlib import Path


_LOCKED_REQUIREMENT = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s;]+)$")
_PAIR = ("agent/requirements.lock", "console/requirements.lock")


def canonical_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def read_lock(path: Path) -> dict[str, tuple[str, str]]:
    return _parse_lock(path.read_bytes(), str(path))


def _parse_lock(data: bytes, path: str) -> dict[str, tuple[str, str]]:
    locked: dict[str, tuple[str, str]] = {}
    for line_number, raw_line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _LOCKED_REQUIREMENT.fullmatch(line)
        if not match:
            raise ValueError(f"{path}:{line_number}: requirement must use an exact name==version pin")
        display_name, version = match.groups()
        name = canonical_name(display_name)
        if name in locked:
            raise ValueError(f"{path}:{line_number}: duplicate package {display_name}")
        locked[name] = (display_name, version)
    if not locked:
        raise ValueError(f"{path}: lock file is empty")
    return locked


def lock_versions(files: dict[str, bytes]) -> dict[str, dict[str, str]]:
    """A shared environment holds each canonical package once, at one exact version."""
    if set(files) != set(_PAIR):
        raise ValueError("invalid_lock_pair")
    versions = {}
    combined = {}
    for path in _PAIR:
        service = path.split("/")[0]
        pins = _parse_lock(files[path], path)
        versions[service] = {key: version for key, (_, version) in pins.items()}
        for key, version in versions[service].items():
            if combined.setdefault(key, version) != version:
                raise ValueError("runtime_lock_conflict")
    return {**versions, "combined": combined}


def read_pair(paths, *, read_file=Path.read_bytes) -> dict[str, str]:
    """Each lock may come from a different release. Reject missing or repeated services."""
    files = {}
    for key, path in zip(_PAIR, paths, strict=True):
        if path.parts[-2:] != Path(key).parts or path.is_symlink():
            raise ValueError("invalid_lock_pair")
        files[key] = read_file(path)
    return lock_versions(files)["combined"]


def dependency_diff(current: dict[str, bytes], candidate: dict[str, bytes], *, preview: bool) -> list[str]:
    """Report only counts. Neither a package difference nor byte equality authorizes a release."""
    before, after = lock_versions(current), lock_versions(candidate)
    phase = "preview" if preview else "locked"
    lines = []
    for scope, old in before.items():
        new = after[scope]
        path = f"{scope}/requirements.lock"
        same = current == candidate if scope == "combined" else current[path] == candidate[path]
        changed = sum(old[key] != new[key] for key in old.keys() & new.keys())
        lines.append(
            f"slot_dependency_diff={phase} from=current to=candidate scope={scope} "
            f"lock={'same' if same else 'changed'} added={len(new.keys() - old.keys())} "
            f"removed={len(old.keys() - new.keys())} version_changed={changed}"
        )
    return lines


def check_deferred_imports(locked: dict[str, tuple[str, str]]) -> list[str]:
    """Probe the same symbols in the short-lived deployment process before handover."""
    problems = []
    for module, symbols in (("openai", ("AsyncOpenAI",)), ("openpyxl", ("Workbook", "load_workbook"))):
        if module not in locked:
            continue
        try:
            package = importlib.import_module(module)
            if not all(callable(getattr(package, name)) for name in symbols):
                raise TypeError("invalid runtime API")
        except Exception as exc:
            problems.append(f"{module}: runtime import failed ({type(exc).__name__})")
    return problems


def _version_problems(locked: dict[str, tuple[str, str]], python_version: str) -> list[str]:
    actual_python = f"{sys.version_info.major}.{sys.version_info.minor}"
    problems: list[str] = []
    if actual_python != python_version:
        problems.append(f"python: expected {python_version}, installed {actual_python}")

    installed = {}
    for distribution in importlib.metadata.distributions():
        if not (display := distribution.metadata.get("Name")):
            continue
        name = canonical_name(display)
        if name in locked:
            if name in installed:
                problems.append(f"{name}: ambiguous installed distribution")
            installed[name] = distribution.version
    for name, (display_name, expected_version) in locked.items():
        actual_version = installed.get(name)
        if actual_version is None:
            problems.append(f"{display_name}: missing (expected {expected_version})")
        elif actual_version != expected_version:
            problems.append(f"{display_name}: expected {expected_version}, installed {actual_version}")
    return problems


def _full_check(locked: dict[str, tuple[str, str]], python_version: str) -> list[str]:
    return _version_problems(locked, python_version) or check_deferred_imports(locked)


def verify(lock_path: Path, python_version: str) -> list[str]:
    return _full_check(read_lock(lock_path), python_version)


def _pins(versions: dict[str, str]) -> dict[str, tuple[str, str]]:
    return {key: (key, version) for key, version in versions.items()}


def _check_pair(python_version: str) -> int:
    """Check authenticated lock contents in this interpreter. Do not import application packages."""
    try:
        values = json.load(sys.stdin.buffer)
        if not isinstance(values, dict) or not all(isinstance(value, str) for value in values.values()):
            return 2
        pins = lock_versions({key: value.encode("utf-8") for key, value in values.items()})["combined"]
        if _version_problems(_pins(pins), python_version):
            return 1
    except (OSError, ValueError):
        return 2
    print("locked_pins=ok")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("lock", type=Path, nargs="?")
    source.add_argument("--check-pair", type=Path, nargs=2, metavar=("AGENT", "CONSOLE"),
                        help="Verify both locks, runtime imports and pip integrity in this shared environment")
    source.add_argument("--check-pins-stdin", action="store_true",
                        help="Only check the exact Agent and Console pins supplied as JSON on stdin")
    parser.add_argument("--python-version", default="3.10")
    args = parser.parse_args()
    if args.check_pins_stdin:
        return _check_pair(args.python_version)

    try:
        if args.check_pair:
            problems = _full_check(_pins(read_pair(args.check_pair)), args.python_version)
        else:
            problems = verify(args.lock, args.python_version)
    except (OSError, ValueError) as exc:
        print(f"locked_environment=invalid: {exc}", file=sys.stderr)
        return 2

    if problems:
        print("locked_environment=mismatch", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 1

    # A new interpreter inherits neither -I nor -B. Keep pip in the caller's scope without writing caches.
    flags = "-IB" if sys.flags.isolated else "-B"
    pip_check = subprocess.run(
        [sys.executable, flags, "-m", "pip", "check"],
        check=False,
        text=True,
        capture_output=True,
    )
    if pip_check.returncode:
        print("locked_environment=pip-check-failed", file=sys.stderr)
        print((pip_check.stdout or pip_check.stderr).strip(), file=sys.stderr)
        return 1

    label = "pair" if args.check_pair else args.lock.name
    print(f"locked_environment=ok python={args.python_version} lock={label}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
