"""Build the guest disk. No guest shell, credential or system log is exposed to the host."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time


def run(root, ram):
    vm = root / "vm"
    folder = root / "build"
    env = os.environ.copy()
    for key in ("HOME", "TEMP", "TMP", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "APPDATA", "LOCALAPPDATA"):
        env[key] = str(folder)
    disk = vm / "preparing.qcow2"
    if disk.exists() or (vm / "maxkb.qcow2").exists():
        raise FileExistsError("Refusing to overwrite an existing guest disk")
    shutil.copyfile(folder / "alpine.qcow2", disk)
    subprocess.run([str(vm / "qemu/qemu-img.exe"), "resize", str(disk), "110G"], env=env, check=True, cwd=vm)
    proc = subprocess.Popen(
        [
            str(vm / "qemu/qemu-system-x86_64.exe"),
            "-L",
            "qemu/share",
            "-machine",
            "pc,accel=whpx",
            "-smp",
            "2",
            "-m",
            str(ram),
            "-display",
            "none",
            "-no-reboot",
            "-monitor",
            "none",
            "-serial",
            "stdio",
            "-netdev",
            "user,id=setup",
            "-device",
            "virtio-net-pci,netdev=setup",
            "-drive",
            "file=preparing.qcow2,format=qcow2,if=virtio",
            "-drive",
            "file=../build/image/maxkb.tar,format=raw,if=virtio,readonly=on",
            "-cdrom",
            "seed.iso",
            "-boot",
            "c",
        ],
        env=env,
        cwd=vm,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    observed = set()
    progress = folder / "guest-stage.txt"
    progress.write_text("starting\n", encoding="utf-8")

    def report():
        for line in proc.stdout:
            for status in (
                b"SeaBIOS",
                b"Booting",
                b"Linux version",
                b"initramfs",
                b"Welcome to Alpine",
                b"cloud-init",
                b"Cloud-init",
                b"Kernel panic",
                b"failed",
                b"ERROR",
                b"login:",
                b"network unreachable",
                b"WHPX:",
                b"Unable",
                b"Could not",
                b"WARNING: fetching",
                b"Permission denied",
                b"No space left",
                b"not found",
                b"certificate verify failed",
                b"BOYI:services",
                b"BOYI:check-overlay",
                b"BOYI:check-cgroup",
                b"BOYI:check-permission",
                b"BOYI:check-storage",
                b"BOYI:check-containerd",
                b"BOYI:check-daemon.json",
                b"BOYI:check-kernel",
                b"BOYI:cloud",
                b"BOYI:space",
                b"BOYI:archive",
                b"BOYI:packages",
                b"BOYI:engine",
                b"BOYI:import",
                b"BOYI:create",
                b"BOYI:complete",
                b"BOYI:boot",
            ):
                if status in line and status not in observed:
                    observed.add(status)
                    with progress.open("a", encoding="utf-8") as f:
                        print(status.decode(), file=f)
                    print(status.decode(), flush=True)

    listener = threading.Thread(target=report, daemon=True)
    listener.start()
    try:
        proc.wait(900)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise RuntimeError("Guest setup timeout, retain the incomplete disk for diagnosis") from None
    listener.join(3)
    if proc.returncode or b"BOYI:complete" not in observed:
        raise RuntimeError("Guest setup incomplete")
    subprocess.run([str(vm / "qemu/qemu-img.exe"), "check", str(disk)], env=env, cwd=vm, check=True)
    disk.rename(vm / "maxkb.qcow2")
    print("Offline disk ready")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("--ram", type=int, default=1024)
    args = parser.parse_args()
    run(args.root, args.ram)
