"""Hardware-free checks for the portable edition's resource and removal boundary."""

from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import json

from devices.lab import labcontrol as lab
from devices.lab.voice_copy import copy_voice


class SupervisorTests(TestCase):
    def test_memory_shortage_before_guest_process(self):
        with (
            patch.object(lab, "available", return_value=lab.GIB * 4),
            patch.object(lab, "free_port", return_value=True),
            patch.object(lab, "emit") as status,
            patch.object(lab.subprocess, "Popen") as start,
        ):
            self.assertEqual(lab.supervise(Path.cwd()), 2)
            start.assert_not_called()
            self.assertEqual(status.call_args.args[0], "PAUSE")
            self.assertIn("12 GiB", status.call_args.args[1])

    def test_preflight_is_closed_until_every_check_passes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self.assertIn("缺少", lab.preflight(root, lab.START_FREE, lab.MIN_DISK, True))
            (root / "vm/qemu").mkdir(parents=True)
            for name in ("maxkb.qcow2", "qemu/qemu-system-x86_64.exe"):
                (root / "vm" / name).touch()
            self.assertIn("磁盘", lab.preflight(root, lab.START_FREE, 0, True))
            self.assertIn("18080", lab.preflight(root, lab.START_FREE, lab.MIN_DISK, False))
            self.assertEqual(lab.preflight(root, lab.START_FREE, lab.MIN_DISK, True), "")
            args = lab.command(root)
            self.assertIn("user,id=lab,restrict=on,hostfwd=tcp:127.0.0.1:18080-:8080", args)
            self.assertIn("-S", args)
            self.assertNotIn("tcg", " ".join(args))
            self.assertEqual(args[args.index("-m") + 1], "8192")

    def test_monitor_ignores_events_and_old_replies(self):
        guest = Mock(
            stdin=BytesIO(),
            stdout=BytesIO(
                b'{"QMP":{}}\n{"event":"RESET"}\n{"id":9,"return":{}}\n'
                b'{"id":1,"return":{}}\n{"event":"SHUTDOWN"}\n{"id":2,"return":{"ok":true}}\n'
            ),
        )
        control = lab.Monitor(guest)
        control.negotiate()
        self.assertEqual(control.call("query-status"), {"ok": True})
        self.assertTrue(control.shutdown.wait(1))
        self.assertEqual(json.loads(guest.stdin.getvalue().splitlines()[0])["execute"], "qmp_capabilities")
        with self.assertRaises(OSError):
            control.call("query-status")

    def test_parent_loss_does_not_prevent_guest_shutdown(self):
        guest = Mock(returncode=0)
        guest.poll.return_value = None
        monitor = Mock(proc=guest)
        monitor.shutdown.is_set.return_value = True
        guest.poll.side_effect = [None, 0]
        with patch("builtins.print", side_effect=BrokenPipeError):
            lab.poweroff(monitor)
        monitor.call.assert_called_once_with("system_powerdown")
        guest.kill.assert_not_called()

    def test_voice_copy_removes_cleanly_without_copying_user_state(self):
        with TemporaryDirectory() as source, TemporaryDirectory() as output:
            source = Path(source)
            (source / "SHA256SUMS.txt").write_text(
                "ignored  state/pairing.dat\nignored  cache/model.cache\n", encoding="utf8"
            )
            dest = Path(output) / "voice"
            copy_voice(source, dest)
            self.assertEqual([p.name for p in dest.iterdir()], [".lab-mode"])
            self.assertFalse((source / ".lab-mode").exists())
            with self.assertRaises(FileExistsError):
                copy_voice(source, dest)
