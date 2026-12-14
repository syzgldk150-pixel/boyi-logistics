"""Local-only mono PCM16. The board and the PC share exactly one audio pipeline."""

import hashlib
import io
import re
from pathlib import Path

import numpy as np
import soxr

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models"


class Recognizer:
    """Stateful 32 ms Silero frames, 600 ms Paraformer chunks, bounded utterances."""

    def __init__(self):
        import onnxruntime as ort
        from funasr_onnx.paraformer_online_bin import Paraformer

        self.asr = Paraformer(str(MODELS / "funasr"), quantize=True, intra_op_num_threads=3)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 1
        model = ROOT / "runtime/python/Lib/site-packages/silero_vad/data/silero_vad.onnx"
        self.vad = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        self.reset()

    def reset(self, rate=16000):
        self.rate = rate
        self.buf = bytearray()
        self.context = np.zeros((1, rate // 250), np.float32)
        self.state = np.zeros((2, 1, 128), np.float32)
        self.asr.frontend.cache_reset()
        self.reset_turn()

    def reset_turn(self):
        self.cache = {}
        self.waves = []
        self.voiced = self.quiet = self.length = 0
        self.talking = False
        self.words = ""

    def decode(self, final):
        if not self.waves:
            return
        data = np.concatenate(self.waves)
        count = len(data) if final else 9600
        self.waves = [data[count:]] if count < len(data) else []
        for row in self.asr(data[:count], param_dict={"cache": self.cache, "is_final": final}):
            self.words += row["preds"][0]

    def feed(self, raw):
        self.buf.extend(raw)
        n = self.rate * 32 // 1000 * 2
        while len(self.buf) >= n:
            frame = np.frombuffer(bytes(self.buf[:n]), "<i2").astype("float32") / 32768
            del self.buf[:n]
            inputs = np.concatenate([self.context, frame[None]], axis=1)
            prob, self.state = self.vad.run(
                None, {"input": inputs, "state": self.state, "sr": np.array(self.rate, np.int64)}
            )
            self.context = inputs[:, -self.rate // 250 :]
            if self.rate == 8000:
                frame = soxr.resample(frame, 8000, 16000)
            self.waves.append(frame)
            if not self.talking:
                self.waves = self.waves[-10:]
                self.voiced = self.voiced + 1 if prob.item() >= 0.58 else 0
                if self.voiced < 3:
                    continue
                self.talking = True
                yield "begin", ""
            self.quiet = self.quiet + 1 if prob.item() < 0.36 else 0
            self.length += 1
            if self.quiet >= 16 or self.length >= 625:
                self.decode(True)
                yield "final", self.words.strip()
                self.reset_turn()
            elif sum(map(len, self.waves)) >= 9600:
                self.decode(False)
                if self.words:
                    yield "partial", self.words.strip()


class Synthesizer:
    """SFT uses a built-in speaker. No cloning assets or downloaded executable config."""

    def __init__(self):
        import torch
        from cosyvoice.cli.model import CosyVoiceModel
        from hyperpyyaml import load_hyperpyyaml
        from whisper.tokenizer import get_tokenizer

        path = MODELS / "cosyvoice"
        spec = (path / "cosyvoice.yaml").read_bytes()
        if hashlib.sha256(spec).hexdigest() != "5475b9b2f788f3ddd3798898041197e076d20cb2ea783ef9638e6eed36ba16db":
            raise ValueError("配置校验失败")
        torch.set_num_threads(4)
        self.gpu = torch.cuda.is_available()
        cfg = load_hyperpyyaml(io.StringIO(spec.decode().split("# processor functions")[0]))
        self.model = CosyVoiceModel(cfg["llm"], cfg["flow"], cfg["hift"], fp16=self.gpu)
        self.model.load(*(str(path / name) for name in ["llm.pt", "flow.pt", "hift.pt"]))
        if self.gpu:
            from .accelerate import optimize

            self.model.llm.llm.half()
            optimize(self.model)
            self.model.token_min_hop_len = 60
        self.speaker = torch.load(path / "spk2info.pt", weights_only=True, map_location="cpu")["中文女"]["embedding"]
        self.tk = get_tokenizer(multilingual=True, num_languages=100, language="en", task="transcribe")

    def generate(self, sentence):
        import torch

        text = sentence.translate(str.maketrans("0123456789", "零一二三四五六七八九"))
        for phrase in re.findall(r"[^。！？\n]{1,55}[。！？]?", text[:500]):
            data = torch.tensor([self.tk.encode(phrase)], dtype=torch.int32)
            for part in self.model.tts(text=data, llm_embedding=self.speaker, flow_embedding=self.speaker, stream=True):
                wav = part["tts_speech"].float().numpy().ravel()
                if not len(wav) or not np.isfinite(wav).all():
                    raise ValueError("语音合成失败")
                yield (soxr.resample(wav, 22050, 16000).clip(-1, 1) * 30000).astype("<i2").tobytes()
