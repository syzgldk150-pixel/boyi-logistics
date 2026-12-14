"""Offline smoke and interrupt test for a built Windows distribution. No real devices opened."""

import base64
import threading
import time
from unittest.mock import patch

from workstation.__main__ import isolate


def main():
    isolate()
    from workstation.link import crypt
    from workstation.session import Session, SpeechOutput, cached
    from workstation.speech import Synthesizer, Recognizer
    import numpy as np
    import soxr

    assert crypt(crypt(b"test only", True), False) == b"test only"
    start = time.monotonic()
    recognizer = Recognizer()
    model = Synthesizer()
    print("Loaded models in", round(time.monotonic() - start, 2), "CUDA", model.gpu)
    start = time.monotonic()
    media = model.generate("您好，我想查询一下我的物流信息。")
    frame = next(media)
    delay = time.monotonic() - start
    samples = frame + b"".join(media)
    print(
        "First chunk / elapsed / speech seconds",
        round(delay, 3),
        round(time.monotonic() - start, 3),
        len(samples) / 32000,
    )
    assert len(samples) > 16000 and np.max(np.abs(np.frombuffer(samples, "<i2"))) > 400
    output = SpeechOutput(model)
    caller = "1" + "3" + "0" * 9

    for rate in (16000, 8000):
        stop = threading.Event()
        actions, transcript = [], []
        voice = soxr.resample(np.frombuffer(samples, "<i2"), 16000, rate).tobytes()
        stream = bytes(rate) + voice + bytes(rate * 17)

        class FakeBoard:
            def __init__(self, port):
                self.steps = iter(self.events_source())

            def events(self):
                return [next(self.steps)]

            def select(self, mode, cancelled):
                return mode == "probe"

            def send(self, command):
                actions.append(command.partition(" ")[0])
                if command.startswith("DRAIN"):
                    stop.set()

            def events_source(self):
                yield "RING"
                yield "NUMBER " + ("1" + "5" + "0" * 9)
                yield "MISSED"
                yield "STATE 1 0 0"
                assert not actions
                yield "NUMBER +86" + caller
                yield "RING"
                yield "ACTIVE"
                yield "RATE " + str(rate)
                for p in range(0, len(stream), rate // 50):
                    data = stream[p : p + rate // 50]
                    time.sleep(0.01)
                    yield "PCM " + base64.b64encode(data + bytes(len(data))).decode()
                raise RuntimeError("没有得到完整回复")

        session = Session(recognizer, output, lambda k, t: transcript.append((k, t)), stop)
        from contextlib import nullcontext

        with (
            patch("workstation.session.open_board", return_value=nullcontext()),
            patch("workstation.session.Board", FakeBoard),
        ):
            session.start({"action": "phone", "caller": caller})
        spoken = [x for kind, x in transcript if kind == "user"]
        print(rate, "recognized", spoken, "frames", actions.count("PLAY"))
        assert spoken and actions.count("TESTANSWER") == 1
        assert actions.index("PLAY") < actions.index("STOP") < actions.index("DRAIN")
        assert actions[-1] == "TAKE" and "HANG" not in actions
        assert all(cached(x).exists() for k, x in transcript if k == "assistant")
    print("OK")


if __name__ == "__main__":
    main()
