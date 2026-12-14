"""Build a distribution from an explicit allowlist, verify the ZIP, and write SHA-256 checksums."""

import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile, ZIP_DEFLATED


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def release(root, target):
    if target.exists():
        raise FileExistsError(target)
    paths = ["博益语音工作站.exe", "使用说明.txt", "portable.lock.json"]
    for folder in ["app", "engine", "models", "licenses", "runtime"]:
        for f in (root / folder).rglob("*"):
            if f.is_file():
                if f.suffix == ".pyc" or (f.suffix == ".wav" and "tests" in f.parts):
                    continue
                public_ca = f.relative_to(root).as_posix() == "runtime/python/Lib/site-packages/certifi/cacert.pem"
                if (
                    f.is_symlink()
                    or (f.suffix == ".pem" and not public_ca)
                    or f.suffix in {".log", ".key", ".pfx", ".wav"}
                    or f.name.startswith((".env", "credentials.", "secrets."))
                ):
                    raise ValueError("运行时含有非交付文件，请检查源目录")
                paths.append(f.relative_to(root).as_posix())
    locked = json.loads((root / "portable.lock.json").read_text(encoding="utf8"))
    expected = {f"models/{row['file']}": row["sha256"] for row in locked if "/" in row["file"]}
    sums = []
    staging = target.with_suffix(".building")
    with ZipFile(staging, "x", compression=ZIP_DEFLATED, compresslevel=1, allowZip64=True) as archive:
        for name in sorted(paths):
            sha = digest(root / name)
            if name in expected and expected.pop(name) != sha:
                raise ValueError("模型校验失败")
            sums.append(sha + "  " + name + "\n")
            archive.write(root / name, "Boyi-Voice/" + name)
        if expected:
            raise ValueError("模型缺失")
        manifest = root / "SHA256SUMS.txt"
        manifest.write_text("".join(sums), encoding="utf8")
        archive.write(manifest, "Boyi-Voice/SHA256SUMS.txt")
    with ZipFile(staging) as check:
        if check.testzip() or len(check.namelist()) != len(sums) + 1:
            raise ValueError("压缩包校验失败")
    checksum = digest(staging)
    staging.rename(target)
    target.with_suffix(".zip.sha256").write_text(checksum + "  " + target.name + "\n", encoding="utf8")
    print("Verified", len(sums), target.stat().st_size, checksum)


if __name__ == "__main__":
    release(*map(Path, sys.argv[1:]))
