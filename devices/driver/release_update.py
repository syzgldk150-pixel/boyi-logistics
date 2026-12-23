"""Verify the driver APK in WSL and atomically activate its immutable copy on the office host."""

import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


PACKAGE = "cn.boyi.driver"
# Public signing certificate digest from the 2.3.5 APK installed on the drivers' phones.
SIGNER = "9d87bd844392f0e3cccdf72bddf06961ba9b6234bd43600b6eb364a29b79307b"
MAX_APK = 64 * 1024 * 1024


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(apk):
    require(not apk.is_symlink() and apk.is_file() and 0 < apk.stat().st_size <= MAX_APK, "APK 文件或大小无效")
    sha = hashlib.sha256()
    with apk.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(block)
    return sha.hexdigest()


def android_tool(*args):
    local = Path(__file__).resolve().parents[2] / ".task_tmp" / "voice-v1"
    sdk = Path(os.getenv("ANDROID_HOME") or os.getenv("ANDROID_SDK_ROOT") or local / "sdk")
    jdk = Path(os.getenv("JAVA_HOME") or local / "jdk")
    env = {"PATH": f"{sdk}/build-tools/35.0.0:{jdk}/bin:{os.defpath}", "LC_ALL": "C.UTF-8"}
    try:
        result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=60, check=True)
    except FileNotFoundError:
        raise ValueError(f"WSL 缺少 {args[0]}，请检查 Android SDK Build Tools 35.0.0 和 JDK") from None
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        raise ValueError(f"{args[0]} 校验失败，请检查 APK 及 WSL 构建工具") from None
    return result.stdout


def describe(apk, notes):
    require(apk.suffix.lower() == ".apk" and len(notes) <= 300, "请选择 APK 文件，更新说明最多 300 字")
    sha = digest(apk)
    cert = android_tool("apksigner", "verify", "--verbose", "--print-certs", apk)
    signers = re.findall(r"^Signer #\d+ certificate SHA-256 digest: ([0-9a-f]{64})$", cert, re.M)
    require(
        signers == [SIGNER] and re.search(r"^Verified using v[23] .*: true$", cert, re.M),
        "APK 签名与司机已安装版本不匹配",
    )
    details = android_tool("aapt", "dump", "badging", apk)
    entry = re.match(r"package: name='([^']+)' versionCode='([0-9]+)' versionName='([0-9]+\.[0-9]+\.[0-9]+)'", details)
    require(entry and entry[1] == PACKAGE and " split=" not in details.splitlines()[0], "请选择博益派送完整安装包")
    code = int(entry[2])
    require(16 <= code <= 2_100_000_000, "版本号不在司机更新范围内")
    sdk = re.search(r"^sdkVersion:'([0-9]+)'$", details, re.M)
    require(
        sdk and int(sdk[1]) <= 29 and f"launchable-activity: name='{PACKAGE}.MainActivity'" in details,
        "APK 不兼容现有司机设备或缺少主界面",
    )
    manifest = android_tool("aapt", "dump", "xmltree", apk, "AndroidManifest.xml")
    require("application-debuggable" not in details and "android:testOnly" not in manifest, "不允许发布可调试或测试包")
    require("android.permission.REQUEST_INSTALL_PACKAGES" in manifest, "安装包缺少应用更新权限声明")
    require(sha == digest(apk), "校验期间 APK 已变化")
    info = dict(
        packageName=PACKAGE, versionCode=code, versionName=entry[3], sha256=sha, size=apk.stat().st_size, notes=notes
    )
    check_manifest(info)
    return info


def check_manifest(data):
    require(
        isinstance(data, dict)
        and set(data) == {"packageName", "versionCode", "versionName", "sha256", "size", "notes"}
        and data["packageName"] == PACKAGE
        and type(data["versionCode"]) is int
        and 16 <= data["versionCode"] <= 2_100_000_000
        and type(data["size"]) is int
        and 1 <= data["size"] <= MAX_APK
        and isinstance(data["sha256"], str)
        and re.fullmatch(r"[a-f0-9]{64}", data["sha256"])
        and isinstance(data["versionName"], str)
        and len(data["versionName"]) <= 32
        and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", data["versionName"])
        and isinstance(data["notes"], str)
        and len(data["notes"]) <= 300,
        "发布清单错误，未切换版本",
    )


def verify_copy(file, info):
    require(digest(file) == info["sha256"] and file.stat().st_size == info["size"], "服务器文件与发布清单不一致")


def activate(root, upload_id, info):
    """One writer; the new APK must be durable before readers see the new manifest."""
    require(re.fullmatch("[a-f0-9]{32}", upload_id), "上传编号不合法")
    current = root / "current.json"
    stage = root / f".{upload_id}.part"
    temporary = root / f".{upload_id}.json"
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        check_manifest(info)
        verify_copy(stage, info)
        target = root / (info["sha256"] + ".apk")
        if current.exists() or current.is_symlink():
            require(
                not current.is_symlink() and current.is_file() and current.stat().st_size <= 16384, "发布清单路径异常"
            )
            live = json.loads(current.read_text(encoding="utf-8"))
            check_manifest(live)
            require(info["versionCode"] >= live["versionCode"], "禁止降级")
            if live["versionCode"] == info["versionCode"]:
                require(live == info, "相同版本已发布不同内容，请提高 versionCode")
                verify_copy(target, live)
                return "unchanged"
        if target.exists() or target.is_symlink():
            verify_copy(target, info)
        else:
            stage.chmod(0o400)
            with stage.open("rb") as source:
                os.fsync(source.fileno())
            os.link(stage, target)
        os.fsync(directory)
        with temporary.open("x", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o600)
            json.dump(info, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, current)
        os.fsync(directory)
        require(json.loads(current.read_text(encoding="utf-8")) == info, "发布清单回读失败")
        verify_copy(target, info)
        return "published"
    finally:
        os.close(directory)
        stage.unlink(missing_ok=True)
        temporary.unlink(missing_ok=True)


def main(command, arg, encoded):
    if command == "verify":
        info = describe(Path(arg), "" if encoded == "-" else base64.b64decode(encoded, validate=True).decode("utf-8"))
        print(json.dumps(info))
    elif command == "activate":
        os.umask(0o077)
        info = json.loads(base64.b64decode(encoded, validate=True))
        status = activate(Path.home() / ".boyi-driver-updates", arg, info)
        print(f"{status} {info['versionCode']} {info['sha256']}")
    else:
        raise ValueError("发布指令无效")


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except (OSError, ValueError) as exc:
        sys.exit(f"发布失败，请核对文件和服务器状态。{exc}")
