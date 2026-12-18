"""Measure Agent imports in a fresh offline Linux process. No ASGI lifespan or real client."""
from __future__ import annotations

import argparse
import gc
import importlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
OFFLINE = {"PYTHON_DOTENV_DISABLED": "1", "MIGRATION_ENV_FILE": os.devnull}


def _offline(event, args):
    if event == "open":
        name, _, flags = args
        if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
            raise PermissionError("write during offline import")
        if not isinstance(name, int):
            path = Path(os.fsdecode(name))
            if path.absolute().is_relative_to(ROOT) and path.suffix not in {".py", ".pyc", ".so"}:
                raise PermissionError("only code can be read from the project")
            if path.name.startswith((".env", "credentials.", "secrets.")) and path.suffix not in {".py", ".pyc"}:
                raise PermissionError("configuration read during offline import")
    if event in {"socket.connect", "socket.bind", "socket.sendto", "socket.getaddrinfo",
                 "subprocess.Popen", "os.system", "os.mkdir", "os.remove", "os.rename"}:
        raise PermissionError("external I/O during offline import")


def _sample(with_dependencies: bool) -> dict:
    import resource
    import psutil

    if not sys.flags.isolated or not sys.dont_write_bytecode:
        raise RuntimeError("isolated interpreter required")
    os.environ.clear()
    os.environ.update(OFFLINE)
    sys.addaudithook(_offline)
    sys.path[:0] = [str(ROOT / "agent"), str(ROOT)]
    proc = psutil.Process()
    gc.collect()
    before = proc.memory_full_info().pss // 1024
    start = time.perf_counter()
    entry = importlib.import_module("main")
    elapsed = int((time.perf_counter() - start) * 1000)
    if Path(entry.__file__).resolve() != ROOT / "agent/main.py":
        raise RuntimeError("wrong Agent entry")
    gc.collect()
    pss = proc.memory_full_info().pss // 1024
    result = {
        "pss_kib": pss,
        "delta_pss_kib": pss - before,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "import_ms": elapsed,
        "loaded": [name for name in ("openai", "openpyxl", "numpy", "lark_oapi") if name in sys.modules],
    }
    if with_dependencies:
        # Import only. No client construction, model request, or workbook output.
        for name in ("openai", "openpyxl"):
            importlib.import_module(name)
        gc.collect()
        result["pss_with_dependencies_kib"] = proc.memory_full_info().pss // 1024
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, choices=range(1, 10), default=3)
    parser.add_argument("--with-dependencies", action="store_true",
                        help="Measure PSS again after importing the SDK and workbook library")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not sys.platform.startswith("linux"):
        parser.error("Linux with /proc process memory accounting is required")
    if args.worker:
        print(json.dumps(_sample(args.with_dependencies)))
        return 0

    command = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), "--worker"]
    if args.with_dependencies:
        command.append("--with-dependencies")
    samples = []
    for _ in range(args.samples):
        worker = subprocess.run(
            command,
            cwd=ROOT, env=OFFLINE, capture_output=True, text=True, timeout=60,
        )
        if worker.returncode:
            raise SystemExit(f"isolated Agent import failed (exit {worker.returncode})")
        samples.append(json.loads(worker.stdout))
    medians = {
        key: statistics.median(sample[key] for sample in samples)
        for key in samples[0] if key != "loaded"
    }
    print(json.dumps({"scope": "agent_main_import_only", "samples": samples, "median": medians}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
