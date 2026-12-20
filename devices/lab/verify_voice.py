"""Verify only the audio models. Does not open a phone, serial port, WSS or microphone."""

import time

from workstation import lab_mode
from workstation.__main__ import isolate


def main():
    isolate()
    if not lab_mode():
        raise RuntimeError("仅适用于独立试用包")
    import numpy as np
    import soxr
    from workstation.speech import Recognizer, Synthesizer
    from workstation.maxkb import ensure_memory

    ensure_memory()
    start = time.monotonic()
    recog, synth = Recognizer(), Synthesizer()
    print("loaded", round(time.monotonic() - start, 2), "CUDA", synth.gpu, flush=True)
    ensure_memory()
    start = time.monotonic()
    chunks = synth.generate("您好，我想查询一下我的物流信息。")
    first = next(chunks)
    print("first_chunk_s", round(time.monotonic() - start, 3), flush=True)
    speech = np.frombuffer(first + b"".join(chunks), "<i2")
    assert len(speech) > 8000 and np.max(np.abs(speech)) > 400
    for rate in (8000, 16000):
        ensure_memory()
        recog.reset(rate)
        audio = bytes(rate) + soxr.resample(speech, 16000, rate).tobytes() + bytes(rate * 3)
        events = list(recog.feed(audio))
        final = "".join(text for kind, text in events if kind == "final")
        assert any(kind == "begin" for kind, _ in events)
        print("rate", rate, "recognized", final, flush=True)
        assert "物流" in final or "查询" in final


if __name__ == "__main__":
    main()
