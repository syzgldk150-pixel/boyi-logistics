"""Reproducible evaluation on operator-labelled, de-identified images, outside order storage."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from agent.waybill_order.benchmark import compare, reference, summarize
from agent.waybill_order.contract import OrderError
from agent.waybill_order.ocr import Engine, LIMIT, OrderOCR, PADDLE_MODEL, image_type

MAX_SAMPLES = 100


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise OrderError("清单里有重复字段。")
        obj[key] = value
    return obj


def _image(path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= LIMIT:
        raise OrderError("样本须为同目录下不超过 8 MB 的普通图片文件。")
    data = path.read_bytes()
    image_type(data)
    return data


def samples(folder):
    manifest = folder / "samples.json"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 500_000:
        raise OrderError("请把核对清单 samples.json 和样本图片放到同一目录。")
    data = json.loads(manifest.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_SAMPLES:
        raise OrderError("每批可复测 1 到 100 张图片。")
    images, rows = set(), []
    # Check the *whole* batch before the first call, including duplicates across splits.
    for index, item in enumerate(data, 1):
        if not isinstance(item, dict) or set(item) != {"file", "fields", "group", "split"}:
            raise OrderError(f"清单第 {index} 项格式不正确。")
        name = item["file"]
        if (not isinstance(name, str) or not re.fullmatch(r"[^./\\:\x00-\x1f][^/\\:\x00-\x1f]*\.(?:png|jpeg|jpg|webp)", name, re.I)
                or name.casefold().startswith("secrets.")):
            raise OrderError(f"清单第 {index} 项需使用同目录下的图片文件名。")
        path = folder / name
        expected = reference(item["fields"], item["group"], item["split"])
        digest = sha256(_image(path)).hexdigest()
        if digest in images:
            raise OrderError(f"第 {index} 张图片重复，请避免调试样本和正式评测样本重叠。")
        images.add(digest)
        rows.append((path, expected, item["group"], item["split"], digest))
    return rows


def evaluate(folder: Path, output: Path, reader: OrderOCR, *, resume=False, progress=None):
    rows = samples(folder)
    label = [[ref, group, split, digest] for _, ref, group, split, digest in rows]
    inputs = [label, [(name, reader.model(name), engine.endpoint) for name, engine in sorted(reader.engines.items())]]
    batch = sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    if not resume:
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
    elif output.is_symlink() or not output.is_dir():
        raise OrderError("找不到原评测目录。")
    identity = output / "evaluation.id"
    if resume:
        if identity.is_symlink() or not identity.is_file() or identity.stat().st_size != 64 or identity.read_text() != batch:
            raise OrderError("样本、标注或引擎配置已变，请指定新的结果目录。")
    else:
        with identity.open("x", encoding="ascii") as dest:
            dest.write(batch)
    records = []
    for index, (path, ref, group, split, digest) in enumerate(rows, 1):
        checkpoint = output / f"result-{index:03d}.json"
        if checkpoint.is_symlink():
            raise OrderError("评测结果文件无效。")
        if resume and checkpoint.is_file():
            if checkpoint.stat().st_size > 16_384:
                raise OrderError("原评测结果超出范围。")
            saved = json.loads(checkpoint.read_text(encoding="utf8"), object_pairs_hook=_unique)
            if (saved.get("batch") != batch or saved.get("index") != index or saved.get("row", {}).get("group") != group
                    or saved["row"].get("split") != split or set(saved["row"]["pair"]) != {"qwen", "paddle"}):
                raise OrderError("原评测记录不匹配，请指定新的结果目录。")
            row = saved["row"]
        else:
            image = _image(path)
            if sha256(image).hexdigest() != digest:
                raise OrderError("评测期间图片已变，已停止。")
            row = compare(reader, image, ref, group, split)
            with checkpoint.open("x", encoding="utf8") as dest:
                json.dump({"batch": batch, "index": index, "row": row}, dest, ensure_ascii=False)
        records.append(row)
        if progress:
            progress(index, len(rows))
    report = {"total": len(rows), "records": records, "results": summarize(records)}
    target = output / "report.json"
    if target.is_symlink():
        raise OrderError("报告路径无效。")
    if not target.exists():
        temp = output / f".{uuid4().hex}.tmp"
        with temp.open("x", encoding="utf8") as dest:
            json.dump(report, dest, ensure_ascii=False, indent=2)
        temp.rename(target)
    elif not resume or json.loads(target.read_text(encoding="utf8")) != report:
        raise OrderError("已有报告与本批结果不匹配，请指定新的结果目录。")
    return report


def main():
    parser = argparse.ArgumentParser(description="复测脱敏开单样本，默认只使用本机 Paddle。")
    parser.add_argument("samples", type=Path, help="含 samples.json 及已核对图片的目录")
    parser.add_argument("output", type=Path, help="新报告目录，续测时指定原报告目录")
    parser.add_argument("--resume", action="store_true", help="从上次完整的单张记录继续")
    parser.add_argument("--local-port", type=int, default=18791)
    parser.add_argument("--both", action="store_true", help="将相同脱敏图片分别发送至已配置的千问、Paddle 服务")
    parser.add_argument("--approved-samples", action="store_true", help="已获授权向这两套服务提交本批脱敏图片")
    args = parser.parse_args()
    if args.both and not args.approved_samples:
        parser.error("双引擎对比前必须确认本批脱敏样本的使用授权。")
    if args.both:
        reader = OrderOCR()
        if not all(reader.available(k) for k in ("qwen", "paddle")):
            parser.error("两套引擎尚未全部配置，未发送图片。")
    else:
        if not 1 <= args.local_port <= 65535:
            parser.error("本机端口无效。")
        reader = OrderOCR({"paddle": Engine(PADDLE_MODEL, f"http://127.0.0.1:{args.local_port}/v1")})
    try:
        report = evaluate(args.samples, args.output, reader, resume=args.resume,
                          progress=lambda index, count: print(f"已核对 {index}/{count}", flush=True))
    except OrderError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (ValueError, TypeError, OSError, KeyError, AttributeError, RecursionError):
        print("清单或评测目录无效。请使用新目录，续测时指定 --resume 和同一批样本。", file=sys.stderr)
        return 2
    print("已生成 report.json，未包含图片、原文或人工标注值。")
    if any(row.get("failed") for row in report["results"]):
        print("有识别失败的样本，详见报告。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
