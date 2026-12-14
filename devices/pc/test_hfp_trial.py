import base64
import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import Mock, patch

from hfp_trial import Admission, AudioFault, Board, loopback, mobile, prompt

CALLER = "1" + "3" + "0" * 9


class LineTest(unittest.TestCase):
    def test_unmatched_incoming(self):
        gate = Admission(CALLER)
        self.assertIsNone(gate.command("ANSWER"))
        self.assertEqual(gate.observe("RING"), [])
        self.assertEqual(gate.observe("NUMBER 1" + "5" + "0" * 9), [])
        self.assertFalse(gate.finished)
        self.assertIsNone(gate.command("ANSWER"))
        self.assertEqual(gate.observe("PCM AAAA"), [])
        self.assertEqual(gate.observe("NUMBER " + CALLER), [])
        self.assertIsNone(gate.command("ANSWER"))
        gate.observe("MISSED")
        gate.observe("RING")
        gate.observe("NUMBER " + CALLER)
        self.assertIsNone(gate.command("ANSWER"))
        gate.observe("STATE 1 0 0")
        gate.observe("RING")
        self.assertIsNone(gate.command("ANSWER"))
        self.assertEqual(gate.observe("NUMBER 86" + CALLER), ["RING", "NUMBER " + CALLER])
        self.assertEqual(gate.command("ANSWER"), "TESTANSWER")
        self.assertIsNone(gate.command("ANSWER"))

    def test_two_missed_rings_and_one_valid_caller_over_serial(self):
        port = Mock()
        other = "1" + "5" + "0" * 9
        stream = (
            f"@RING\n@NUMBER {other}\n@MISSED\n@STATE 1 0 0\n"
            "@RING\n@MISSED\n@STATE 1 0 0\n"
            f"@RING\n@NUMBER +86 {CALLER[:3]} {CALLER[3:7]} {CALLER[7:]}\n@ACTIVE\n@END\n"
        ).encode()
        port.read.side_effect = [stream[i : i + 7] for i in range(0, len(stream), 7)]
        port.in_waiting = 7
        port.write.side_effect = len
        progress = []
        gate = Admission(CALLER)
        with redirect_stdout(io.StringIO()):
            self.assertFalse(prompt(Board(port), gate, {}, progress.append))
        commands = [call.args[0] for call in port.write.call_args_list]
        self.assertEqual([c for c in commands if c != b"@PING\n"], [b"@TESTANSWER\n"])
        self.assertTrue(gate.ended)
        self.assertNotIn(other, "".join(progress))
        self.assertNotIn(CALLER, "".join(progress))

    def test_skip_does_not_extend_deadline(self):
        with patch("hfp_trial.time.monotonic") as clock:
            clock.return_value = 0
            gate = Admission(CALLER)
            clock.return_value = 97
            for event in ("RING", "NUMBER private", "MISSED", "STATE 1 0 0", "RING"):
                gate.observe(event)
            clock.return_value = 100
            self.assertEqual(gate.observe("NUMBER " + CALLER), [])
            self.assertTrue(gate.finished)
            self.assertIsNone(gate.command("ANSWER"))

    def test_no_cross_call_number(self):
        gate = Admission(CALLER)
        gate.observe("NUMBER " + CALLER)
        gate.observe("MISSED")
        gate.observe("STATE 1 0 0")
        gate.observe("RING")
        self.assertIsNone(gate.command("ANSWER"))
        gate.observe("STATE 0 0 0")
        self.assertTrue(gate.finished)

    def test_whitelisted_once(self):
        for reverse in (True, False):
            gate = Admission(CALLER)
            events = ["RING", "NUMBER +86" + CALLER]
            if reverse:
                events.reverse()
            self.assertEqual(gate.observe(events[0]), [])
            self.assertEqual(gate.observe(events[1]), ["RING", "NUMBER " + CALLER])
            self.assertEqual(gate.observe("STATE 1 1 0"), ["STATE 1 1 0 0"])
            self.assertEqual(gate.observe("PCM AAAA"), [])
            self.assertEqual(gate.command("ANSWER"), "TESTANSWER")
            self.assertIsNone(gate.command("ANSWER"))
            self.assertIsNone(gate.command("HANG"))
            self.assertEqual(gate.observe("ACTIVE"), ["ACTIVE"])
            self.assertEqual(gate.observe("RATE 16000"), ["RATE 16000"])
            self.assertEqual(gate.observe("PCM AAAA"), ["PCM AAAA"])
            self.assertEqual(gate.command("PLAY AAAA"), "PLAY AAAA")
            self.assertEqual(gate.observe("TAKEN"), ["TAKEN"])
            self.assertIsNone(gate.command("HANG"))
            self.assertIsNone(gate.command("PLAY AAAA"))
            self.assertEqual(gate.observe("PCM AAAA"), [])

    def test_refuse_outbound_and_injection(self):
        gate = Admission(CALLER)
        gate.active = True
        self.assertIsNone(gate.command("TESTPAIR"))
        for msg in ["SMS id", "DIAL " + CALLER, "HANG\n@DIAL", "PLAY .", "PLAY " + "X" * 900]:
            self.assertIsNone(gate.command(msg))
            with self.assertRaises(ValueError):
                Board(None).send(msg)
        self.assertEqual(mobile("private"), "")
        self.assertEqual(mobile("+86 " + CALLER), CALLER)

    def test_in_band_ringtone(self):
        gate = Admission(CALLER)
        gate.observe("RING")
        self.assertEqual(gate.observe("RATE 8000"), [])
        gate.observe("NUMBER " + CALLER)
        gate.command("ANSWER")
        gate.observe("ACTIVE")
        self.assertEqual(gate.observe("STATE 1 1 8000"), ["STATE 1 1 8000 0", "RATE 8000"])
        self.assertEqual(gate.observe("STATE 1 1 8000"), ["STATE 1 1 8000 0"])

    def test_loopback_duplex_idle_and_mismatch(self):
        audio = bytes(range(160)) * 4
        echo = "ECO " + base64.b64encode(audio[:320] * 2).decode()
        board = Mock(profile="TEST", state=(1, 0, 0))
        board.events.return_value = ["STATE 1 0 0", echo, echo]
        with redirect_stdout(io.StringIO()):
            loopback(board, {16000: audio})
        board.send.assert_called_once_with("LOOP " + base64.b64encode(audio).decode())
        board.events.return_value = ["ECO AAAA"]
        with self.assertRaises(AudioFault):
            loopback(board, {16000: audio})
        board.events.return_value = ["RING"]
        with self.assertRaises(AudioFault):
            loopback(board, {16000: audio})
        board.send.reset_mock()
        board.state = (1, 1, 0)
        with self.assertRaises(AudioFault):
            loopback(board, {16000: audio})
        board.send.assert_not_called()

    def test_error_diagnostics_do_not_echo_input(self):
        port = Mock(in_waiting=90)
        port.write.side_effect = len
        board = Board(port)
        for code in ("PLAY_FULL", "PLAY_FRAME", "CALLBACK", "USB_QUEUE", CALLER):
            port.read.return_value = ("@ERROR " + code + "\n").encode()
            with self.assertRaises(AudioFault) as err:
                list(board.events())
            self.assertNotIn(CALLER, str(err.exception))

    def test_no_play_before_actual_sco_and_no_play_on_stall(self):
        with patch("hfp_trial.time.monotonic") as clock:
            clock.return_value = 1
            gate = Admission(CALLER)
            board = Mock()

            def events():
                if not gate.accepted:
                    return ["RING", "NUMBER " + CALLER]
                if not gate.active:
                    return ["ACTIVE", "RATE 16000"]
                clock.return_value = 6
                return ["STATE 1 1 16000"]

            board.events.side_effect = events
            with self.assertRaises(AudioFault):
                prompt(board, gate, {16000: bytes(640)}, lambda _: None)
            board.send.assert_called_once_with("TESTANSWER")

    def test_stale_calls(self):
        with patch("hfp_trial.time.monotonic") as clock:
            clock.return_value = 1
            gate = Admission(CALLER)
            gate.observe("RING")
            clock.return_value = 12
            self.assertEqual(gate.observe("NUMBER " + CALLER), [])
            self.assertIsNone(gate.command("ANSWER"))
            clock.return_value = 102
            self.assertEqual(gate.observe("RING"), [])
            self.assertTrue(gate.finished)

    def test_national_prefix_is_exact(self):
        for prefix in ("+86", "0086", "86", ""):
            self.assertEqual(mobile(prefix + CALLER), CALLER)
        for prefix in ("+1", "001", "+8686", "0", "00", "86x"):
            self.assertFalse(mobile(prefix + CALLER))

    def test_manual_silences_and_waits_for_end(self):
        gate = Admission(CALLER)
        gate.observe("RING")
        gate.observe("NUMBER " + CALLER)
        gate.command("ANSWER")
        gate.observe("ACTIVE")
        self.assertEqual(gate.observe("TAKEN"), ["TAKEN"])
        self.assertFalse(gate.finished)
        self.assertEqual(gate.observe("STATE 1 1 0"), ["STATE 1 1 0 0"])
        self.assertIsNone(gate.command("HANG"))
        self.assertEqual(gate.observe("PCM AAAA"), [])
        self.assertEqual(gate.observe("END"), ["END"])
        self.assertTrue(gate.finished)

    def test_offline_sound_and_hang_receipt(self):
        for rate in (8000, 16000):
            for final_event, success in [("END", True), ("LOST", False)]:
                with self.subTest(rate=rate, event=final_event):
                    clock = [10]
                    commands = []
                    voice = b"\xff\x01" * (rate // 50)
                    frame = "PCM " + base64.b64encode(voice[:320] + voice[:320]).decode()
                    series = iter(
                        [
                            ["RING", "NUMBER " + CALLER],
                            ["ACTIVE", "STATE 1 1 %d" % rate, frame],
                            [frame, "DONE 1"],
                            [frame],
                            [],
                            ["TAKEN", final_event],
                        ]
                    )

                    class FakeBoard:
                        def send(self, command):
                            commands.append(command)

                        def events(self):
                            clock[0] += 3
                            return next(series)

                    progress = []
                    output = io.StringIO()
                    with patch("hfp_trial.time.monotonic", side_effect=lambda: clock[0]), redirect_stdout(output):
                        ok = prompt(FakeBoard(), Admission(CALLER), {rate: voice}, progress.append)
                    self.assertEqual(ok, success)
                    self.assertNotIn(CALLER, output.getvalue() + "".join(progress))
                    self.assertEqual(
                        commands, ["TESTANSWER", "PLAY " + base64.b64encode(voice).decode(), "DRAIN 1", "HANG"]
                    )

    def test_missing_caller_or_manual_pickup_is_never_answered(self):
        for event in ("MANUAL", "MISSED", "LOST"):
            gate = Admission(CALLER)
            gate.observe("RING")
            gate.observe(event)
            self.assertIsNone(gate.command("ANSWER"))
            self.assertEqual(gate.observe("NUMBER " + CALLER), [])
            self.assertEqual(gate.finished, event != "MISSED")


if __name__ == "__main__":
    unittest.main()
