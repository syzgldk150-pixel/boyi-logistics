"""Create an independent runtime from the verified distribution, never from user state."""

import argparse
import hashlib
from pathlib import Path, PurePosixPath


def copy_voice(source: Path, dest: Path):
    if dest.exists():
        raise FileExistsError(dest)
    dest.mkdir(parents=True)
    (dest / ".lab-mode").touch()
    count = total = 0
    for entry in (source / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        digest, name = entry.split("  ", 1)
        rel = PurePosixPath(name)
        if rel.parts[0] not in {"app", "engine", "models", "runtime", "licenses"} and name not in {
            "博益语音工作站.exe",
            "portable.lock.json",
        }:
            continue
        if (
            ".." in rel.parts
            or "\\" in name
            or ":" in name
            or any(part.lower().startswith((".env", "credentials.", "secrets.")) for part in rel.parts)
            or rel.suffix.lower() in {".pfx", ".key", ".pem", ".log"}
            and (name != "runtime/python/Lib/site-packages/certifi/cacert.pem")
        ):
            raise ValueError("不允许的运行文件")
        path = source / name
        if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()):
            raise ValueError("不允许重定向")
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        h = hashlib.sha256()
        with path.open("rb") as src, out.open("xb") as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                h.update(chunk)
                dst.write(chunk)
                total += len(chunk)
        if h.hexdigest() != digest:
            raise ValueError("原包完整性校验不通过")
        count += 1
    print("Verified voice files", count, "bytes", total)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    copy_voice(args.source, args.dest)
