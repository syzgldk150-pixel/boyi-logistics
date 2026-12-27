"""Optional loopback-only PaddleOCR-VL 1.8 inference worker. No business access."""
from __future__ import annotations

import argparse
import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from pathlib import Path

from PIL import Image, ImageOps

MODEL = "PaddleOCR-VL-1.8"
MAX_BODY = 11_200_000
MAX_BYTES = 8 * 1024 * 1024


def read_image(payload):
    if not isinstance(payload, dict) or payload.get("model") != MODEL:
        raise ValueError
    message, = payload["messages"]
    if message["role"] != "user":
        raise ValueError
    image, task = message["content"]
    if task != {"type": "text", "text": "OCR:"} or image["type"] != "image_url":
        raise ValueError
    header, data = image["image_url"]["url"].split(",", 1)
    if header not in {"data:image/png;base64", "data:image/jpeg;base64", "data:image/webp;base64"}:
        raise ValueError
    raw = base64.b64decode(data, validate=True)
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError
    with Image.open(BytesIO(raw), formats=["PNG", "JPEG", "WEBP"]) as src:
        if src.width * src.height > 24_000_000 or getattr(src, "n_frames", 1) != 1:
            raise ValueError
        return ImageOps.exif_transpose(src).convert("RGB")


class Recognizer:
    def __init__(self, directory: Path):
        import torch
        from transformers import AutoModelForImageTextToText, AutoProcessor

        if not directory.is_dir() or not (directory / "model.safetensors").is_file():
            raise ValueError("请指定包含完整本地模型的目录。")
        self.torch = torch
        device = "cuda" if torch.cuda.is_available() else "cpu"
        dtype = torch.bfloat16 if device == "cuda" and torch.cuda.is_bf16_supported() else torch.float32
        self.model = AutoModelForImageTextToText.from_pretrained(
            directory, dtype=dtype, local_files_only=True, trust_remote_code=False, use_safetensors=True,
        ).to(device).eval()
        self.processor = AutoProcessor.from_pretrained(directory, local_files_only=True, trust_remote_code=False)

    def __call__(self, image):
        messages = [{"role": "user", "content": [
            {"type": "image", "image": image}, {"type": "text", "text": "OCR:"},
        ]}]
        with self.torch.inference_mode():
            size = {"shortest_edge": self.processor.image_processor.size["shortest_edge"],
                    "longest_edge": 1280 * 28 * 28}
            inputs = self.processor.apply_chat_template(
                messages, add_generation_prompt=True, tokenize=True, return_dict=True, return_tensors="pt",
                processor_kwargs={"images_kwargs": {"size": size}},
            ).to(self.model.device)
            outputs = self.model.generate(**inputs, max_new_tokens=768, do_sample=False)
            response = outputs[0, inputs["input_ids"].shape[-1]:].tolist()
            if response[-1:] == [self.processor.tokenizer.eos_token_id]:
                response.pop()
            elif len(response) >= 768:
                raise ValueError("识别结果不完整。")
            return self.processor.decode(response).strip()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # No paths, image data or customer details in request logs.
        return

    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def _reply(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if (self.path != "/v1/chat/completions" or self.headers.get("Origin") is not None
                or self.headers.get("Host") not in {f"127.0.0.1:{self.server.server_port}",
                                                     f"localhost:{self.server.server_port}"}
                or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding")):
            return self._reply(403, {"error": "invalid_request"})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= MAX_BODY:
                raise ValueError
            image = read_image(json.loads(self.rfile.read(size)))
        except Exception:
            return self._reply(400, {"error": "invalid_image"})
        try:
            text = self.server.recognize(image)
            if not text:
                raise ValueError
        except Exception:
            return self._reply(422, {"error": "recognition_failed"})
        return self._reply(200, {"model": MODEL, "choices": [{"finish_reason": "stop",
                             "message": {"role": "assistant", "content": text}}]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18791)
    args = parser.parse_args()
    # Serialize requests on a single local GPU. Never bind to the LAN or a public interface.
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.recognize = Recognizer(args.model_dir.resolve())
        print(f"{MODEL} ready at 127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
