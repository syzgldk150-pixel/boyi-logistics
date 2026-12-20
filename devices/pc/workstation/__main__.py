"""Private child process: message-only stdin/stdout, no listening socket, no persistent log."""

import contextlib
import json
import os
import sys
import threading

from . import ROOT

CHANNEL = sys.stdout
LOCK = threading.Lock()


def emit(kind, text):
    with LOCK:
        print(json.dumps({"event": kind, "text": text}, ensure_ascii=False), file=CHANNEL, flush=True)


def isolate():
    for name in (
        "HF_HOME",
        "TORCH_HOME",
        "NUMBA_CACHE_DIR",
        "CUDA_CACHE_PATH",
        "XDG_CACHE_HOME",
        "TMP",
        "TEMP",
        "TMPDIR",
        "TIKTOKEN_CACHE_DIR",
        "MPLCONFIGDIR",
        "TRITON_CACHE_DIR",
        "TORCHINDUCTOR_CACHE_DIR",
        "HF_HUB_CACHE",
        "HOME",
    ):
        path = ROOT / "cache" / name
        path.mkdir(exist_ok=True, parents=True)
        os.environ[name] = str(path)
    os.environ.update(
        HF_HUB_OFFLINE="1",
        TRANSFORMERS_OFFLINE="1",
        HF_HUB_DISABLE_TELEMETRY="1",
        DO_NOT_TRACK="1",
        TOKENIZERS_PARALLELISM="false",
        CUDA_CACHE_DISABLE="1",
    )
    os.chdir(ROOT)


def run():
    isolate()
    emit("status", "正在加载本机语音识别和端点检测…")
    from .speech import Recognizer, Synthesizer
    from .link import BINDING, pair
    from .session import Session, SpeechOutput
    from .maxkb import LabError
    from .demo import Demo
    from hfp_trial import mobile

    recognizer = Recognizer()
    emit("status", "正在加载中文女声，首次启动可能需要几分钟…")
    voice = Synthesizer()
    output = SpeechOutput(voice)
    stop = threading.Event()
    demo = Demo()

    def handle(opts):
        action = opts["action"]
        try:
            if action == "pair":
                pair(opts["url"].strip(), opts["code"].strip().upper())
                emit("status", "设备配对成功。接听仍处于关闭状态。")
            elif action == "forget":
                BINDING.unlink(missing_ok=True)
                emit("status", "已清除本机授权，请在后台撤销设备。")
            elif action == "check":
                from serial.tools import list_ports
                import sounddevice as sd

                count = sum(p.vid == 0x10C4 and p.pid == 0xEA60 for p in list_ports.comports())
                emit(
                    "diagnosis",
                    f"CP210x 开发板 {count} 个　·　默认音频输入 {sd.default.device[0]} / 输出 {sd.default.device[1]}　·　"
                    + ("已保存设备授权" if BINDING.exists() else "本机未配对"),
                )
            elif action == "text":
                emit("user", opts["text"][:160])
                reply, _ = demo.answer(opts["text"][:160])
                emit("assistant", reply)
            elif action in {"phone", "mic", "speak"}:
                if action == "phone" and not mobile(opts.get("caller")):
                    emit("error", "请输入完整的授权测试手机号。")
                    return
                emit("status", "正在准备测试…")
                Session(recognizer, output, emit, stop).start(opts)
                emit("status", "测试已停止，自动接听已关闭。")
        except LabError as error:
            emit("error", str(error))
        except Exception as error:
            if stop.is_set():
                emit("status", "测试已停止。请在手机上确认通话状态。")
            else:
                tip = "请核对音频设备和模型文件。"
                if action == "phone":
                    tip = "请核对 USB、蓝牙免提和手机通话状态。"
                if action == "pair" or opts.get("online"):
                    tip = "请核对工作站配对、专网和后台录音配置。"
                emit("error", "测试已停止，" + tip + "（" + type(error).__name__ + "）")
        finally:
            emit("idle", "")

    worker = None
    emit("ready", "NVIDIA CUDA" if voice.gpu else "CPU · 动态合成较慢")
    for line in sys.stdin:
        if len(line) > 4096:
            continue
        opts = json.loads(line)
        if opts["action"] in ("stop", "exit"):
            stop.set()
            if opts["action"] == "exit":
                break
        elif not worker or not worker.is_alive():
            stop.clear()
            worker = threading.Thread(target=handle, args=(opts,), daemon=True)
            worker.start()
    stop.set()
    if worker:
        worker.join(2)


if __name__ == "__main__":
    with contextlib.redirect_stdout(sys.stderr):
        try:
            run()
        except Exception as error:
            emit("error", "语音引擎启动失败，请核对完整包。（" + type(error).__name__ + "）")
            sys.exit(1)
