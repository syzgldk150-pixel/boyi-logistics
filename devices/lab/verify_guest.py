"""Smoke-test a *disposable* guest overlay, with Docker up and MaxKB kept off."""

from pathlib import Path
import os
import subprocess
import sys
import threading

from labcontrol import Monitor, command, free_port, poweroff


def verify(root):
    if not free_port():
        raise RuntimeError("测试端口被占用，未启动任何进程")
    vm = root / "vm"
    args = command(root)
    args[args.index("-m") + 1] = "1024"
    args[args.index("-serial") + 1] = "file:../build/diagnostic.txt"
    args[-1] += ",snapshot=on"
    cache = root / "build"
    dest = cache / "diagnostic.txt"
    if dest.exists():
        raise FileExistsError("Previous diagnostic output exists")
    env = os.environ.copy()
    for key in ("TEMP", "TMP", "HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "APPDATA", "LOCALAPPDATA"):
        env[key] = str(cache)
    with subprocess.Popen(
        args,
        cwd=vm,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as proc:
        qmp = Monitor(proc)
        try:
            qmp.negotiate()
            qmp.call("cont")
            assert qmp.call("query-status")["running"]
            print("QMP ready", flush=True)
            for _ in range(180):
                if dest.exists() and b"BOYI:diagnostic" in dest.read_bytes():
                    print("Verified Docker and MaxKB image on the guest. No MaxKB service started.", flush=True)
                    break
                if proc.poll() is not None:
                    raise RuntimeError("Guest quit")
                threading.Event().wait(1)
            else:
                raise RuntimeError("Guest diagnostic timeout")
            poweroff(qmp)
            assert free_port()
            print("Guest shutdown and port release verified")
        finally:
            if proc.poll() is None:
                proc.kill()  # This disk is explicitly opened with snapshot=on.
                proc.wait()
            dest.unlink(missing_ok=True)


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
