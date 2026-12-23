"""No network, signing key or live service is used by the publisher tests."""

import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from devices.driver import release_update as publisher


def release(code=16, blob=b"example"):
    return {
        "packageName": publisher.PACKAGE,
        "versionCode": code,
        "versionName": f"2.3.{code - 10}",
        "size": len(blob),
        "sha256": hashlib.sha256(blob).hexdigest(),
        "notes": "改进单票操作",
    }


class ReleaseUpdateTests(unittest.TestCase):
    def setUp(self):
        temp = Path(__file__).resolve().parents[3] / ".task_tmp"
        temp.mkdir(exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(dir=temp)
        self.addCleanup(sandbox.cleanup)
        self.home = Path(sandbox.name)
        self.root = self.home / ".boyi-driver-updates"
        self.root.mkdir(mode=0o700)
        self.uid = "f" * 32
        self.working = self.root / f".{self.uid}.part"
        self.current = self.root / "current.json"

    def test_local_check_requires_installed_signer_and_standalone_driver_package(self):
        apk = self.home / "driver.apk"
        apk.write_bytes(b"example")
        good = (
            "Verified using v2 scheme (APK Signature Scheme v2): true\n"
            f"Signer #1 certificate SHA-256 digest: {publisher.SIGNER}\n",
            "package: name='cn.boyi.driver' versionCode='16' versionName='2.3.6'\n"
            "sdkVersion:'29'\nlaunchable-activity: name='cn.boyi.driver.MainActivity'\n",
            "android.permission.REQUEST_INSTALL_PACKAGES",
        )
        with patch.object(publisher, "android_tool", side_effect=good):
            self.assertEqual(publisher.describe(apk, "改进单票操作"), release())
        for index, old, new in (
            (0, publisher.SIGNER, "1" * 64),
            (0, ": true", ": false"),
            (1, "cn.boyi.driver", "cn.other"),
            (1, "versionCode='16'", "versionCode='15'"),
            (1, "sdkVersion:'29'", "sdkVersion:'30'"),
            (1, "2.3.6", "2.3.6-test"),
            (1, "sdkVersion:", "application-debuggable\nsdkVersion:"),
            (2, "REQUEST_INSTALL_PACKAGES", "other"),
        ):
            answers = list(good)
            answers[index] = good[index].replace(old, new)
            with self.subTest(field=old), patch.object(publisher, "android_tool", side_effect=answers):
                with self.assertRaises(ValueError):
                    publisher.describe(apk, "")

    def test_remote_activation_roundtrips_unicode_and_rejects_overwrite_and_downgrade(self):
        info = release(17)
        encoded = base64.b64encode(json.dumps(info).encode()).decode()
        for status in ("published", "unchanged"):
            self.working.write_bytes(b"example")
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-", "activate", self.uid, encoded],
                input=Path(publisher.__file__).read_bytes(),
                env={"HOME": str(self.home)},
                capture_output=True,
                timeout=10,
                check=True,
            )
            self.assertEqual(result.stdout.decode().strip(), f"{status} 17 {info['sha256']}")
            self.assertEqual(json.loads(self.current.read_text()), info)
            self.assertFalse(self.working.exists())
        for code in (16, 17):
            self.working.write_bytes(b"another")
            with self.assertRaises(ValueError):
                publisher.activate(self.root, self.uid, release(code, b"another"))
            self.assertEqual(json.loads(self.current.read_text()), info)
        self.assertEqual((self.root / (info["sha256"] + ".apk")).read_bytes(), b"example")

    def test_interrupted_activation_keeps_last_release(self):
        self.working.write_bytes(b"example")
        publisher.activate(self.root, self.uid, release())
        second = release(17, b"second")
        self.working.write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            publisher.activate(self.root, self.uid, second)
        self.working.write_bytes(b"second")
        with patch.object(os, "replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            publisher.activate(self.root, self.uid, second)
        self.assertEqual(json.loads(self.current.read_text()), release())
        self.working.write_bytes(b"second")
        publisher.activate(self.root, self.uid, second)
        self.assertEqual(json.loads(self.current.read_text()), second)
        self.assertEqual(len(list(self.root.glob("*.apk"))), 2)

    def test_invalid_paths_and_manifest_are_not_published(self):
        for key, bad in (
            ("versionCode", True),
            ("versionCode", 2100000001),
            ("notes", "字" * 301),
            ("size", 0),
            ("sha256", "../bad"),
            ("size", publisher.MAX_APK + 1),
            ("versionName", "0." + "1" * 31 + ".1"),
        ):
            self.working.write_bytes(b"example")
            with self.subTest(field=key), self.assertRaises(ValueError):
                publisher.activate(self.root, self.uid, {**release(), key: bad})
        with self.assertRaises(ValueError):
            publisher.activate(self.root, "../upload", release())
        self.assertFalse(self.current.exists())
