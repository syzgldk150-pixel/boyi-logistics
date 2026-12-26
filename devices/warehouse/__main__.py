"""Explicit local CLI. Run with python -m devices.warehouse from the repository root."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sqlite3
import sys
from pathlib import Path

from .calibration import Site
from .coverage import coverage
from .events import KINDS, confirm, encode, journal, query_events, reference
from .report import render_report, write_exclusive
from .survey import survey
from .sync import follow, sync_once
from .vision import CargoDetector, LabelReader, TemplateDetector, load_jpeg
from .worker import analyze_video, capture, digest, mark, recorder


def _emit(summary: dict) -> None:
    print(encode(summary), flush=True)


def _hidden_code() -> str:
    if sys.stdin.isatty():
        return getpass.getpass("请核对画面后输入完整条码（输入已隐藏） ").strip()
    return sys.stdin.readline(128).strip()


def _vision(args):
    detector, labels, detector_id = None, None, "motion:v1"
    if args.weights or args.text_weights:
        if not (args.weights and args.text_weights) or getattr(args, "template", None):
            raise ValueError("请同时提供两个本地权重文件，不能与局部图像比对混用")
        detector = CargoDetector(
            args.weights,
            args.text_weights,
            cache=args.database.parent / "vision-cache",
            device=args.device,
            threshold=args.threshold,
        )
        detector_id = reference("yoloe", digest(args.weights), digest(args.text_weights), args.threshold, args.device)
    elif getattr(args, "template", None):
        if not args.box:
            raise ValueError("请为局部比对提供参考框坐标")
        detector = TemplateDetector(load_jpeg(args.template), args.box)
        detector_id = reference("template", digest(args.template), args.box)
    if getattr(args, "box", None) and not args.template:
        raise ValueError("选框需要同一机位的参考图")
    if args.labels_file:
        if not detector:
            raise ValueError("条码自动关联需要可定位货物的检测器")
        if (
            args.labels_file.suffix.lower() != ".txt"
            or args.labels_file.stat().st_size > 4_000_000
            or args.labels_file.is_symlink()
        ):
            raise ValueError("请选择本地核对清单文本文件")
        lines = args.labels_file.read_text("utf-8").splitlines()
        labels = LabelReader({line.strip() for line in lines if line.strip()})
    return {"detector": detector, "detector_id": detector_id, "labels": labels}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="仓库本机视觉采样、标定与证据复核。仅 sync 子命令发送元数据。")
    sub = parser.add_subparsers(dest="action", required=True)

    def command(action: str, purpose: str, *, site: bool = False, database: bool = False, output: bool = False):
        p = sub.add_parser(action, help=purpose, description=purpose)
        for key, enabled in (("--site", site), ("--database", database), ("--output", output)):
            if enabled:
                p.add_argument(key, type=Path, required=True)
        return p

    command("init-site", "生成空白七机位配置，不预填未经核对的区域", output=True)
    command("validate", "检查标定、机位关系和边界", site=True)
    p = command("survey", "依据已复核的蓝牌中心从本地巡拍视频提取地标", site=True, output=True)
    p.add_argument("--video", type=Path, required=True)
    p.add_argument("--annotations", type=Path, required=True)
    for action, purpose in (
        ("analyze", "按时间戳分析本地固定机位录像，可断点续查"),
        ("live", "使用已有只读客户端，错开各机位快照"),
    ):
        p = command(action, purpose, site=True, database=True)
        p.add_argument("--interval", type=float, default=0.5 if action == "analyze" else 2.0)
        p.add_argument("--keep", type=int, default=1024)
        p.add_argument("--weights", type=Path)
        p.add_argument("--text-weights", type=Path)
        p.add_argument("--device", choices=("cpu", "cuda:0"), default="cpu")
        p.add_argument("--threshold", type=float, default=0.24)
        p.add_argument("--labels-file", type=Path, help="仅在检测到外框时核对清单中的完整条码，每行一项")
        if action == "analyze":
            p.add_argument("--video", type=Path, required=True)
            p.add_argument("--camera", type=int, required=True)
            p.add_argument("--start", required=True, help="时间带时区，按已知原始录像起点传入")
            p.add_argument("--max-samples", type=int)
            p.add_argument("--osd-start", help="可选，同一段录像第一帧的原始水印时间，须带时区")
            p.add_argument("--template", type=Path, help="同机位、同分辨率参考 JPEG")
            p.add_argument("--box", type=float, nargs=4, metavar=("X1", "Y1", "X2", "Y2"))
        else:
            p.add_argument("--project", type=Path, required=True, help="已安装且可信的本地录像客户端项目根目录")
            p.add_argument("--cycles", type=int)
    p = command("compare", "在同机位 JPEG 中逐张复核一个人工选框，仅输出相关值和候选位置", output=True)
    p.add_argument("--reference", type=Path, required=True)
    p.add_argument("--box", type=float, nargs=4, metavar=("X1", "Y1", "X2", "Y2"), required=True)
    p.add_argument("--images", type=Path, nargs="+", required=True)
    p = command("coverage", "只读检查录像活动索引，按机位导出缺口和变化时段", output=True)
    p.add_argument("--index", type=Path, required=True)
    p.add_argument("--since", required=True)
    p.add_argument("--until", required=True)
    p = command("mark", "记录一张人工定位的本机候选画面，保留原始水印时间", site=True, database=True)
    p.add_argument("--image", type=Path, required=True)
    p.add_argument("--camera", type=int, required=True)
    p.add_argument("--at", required=True)
    p.add_argument("--osd")
    p.add_argument("--kind", choices=sorted(KINDS - {"gap"}), default="last_seen")
    p.add_argument("--box", type=float, nargs=4, metavar=("X1", "Y1", "X2", "Y2"), required=True)
    p.add_argument("--keep", type=int, default=1024)
    p = command("confirm", "核对过画面后绑定条码，条码由隐藏输入或标准输入读取", database=True)
    p.add_argument("--event", required=True)
    p.add_argument("--pallet-id")
    p.add_argument("--kind", choices=sorted(KINDS - {"gap"}))
    p.add_argument("--verified", action="store_true", required=True, help="已复核此件或同托的独立证据")
    p = command("report", "生成自包含的本机 HTML，可编辑预览并下载标定", site=True, output=True)
    p.add_argument("--database", type=Path)
    p.add_argument("--study", type=Path)
    p.add_argument("--coverage", type=Path, help="活动覆盖命令导出的单段或多段 JSON")
    p.add_argument("--limit", type=int, default=60)
    p.add_argument("--evidence", help="按事件编号或证据引用复核")
    p = command("export", "将一批事件导出为私有 JSON，不导出图像和本地备注", database=True, output=True)
    p.add_argument("--since")
    p.add_argument("--until")
    p.add_argument("--after", type=int, default=0)
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--filter-code", action="store_true", help="仅导出隐藏输入的单件条码")
    p = command("sync", "显式向已授权的 HTTPS 控制台发送最少元数据或空心跳", database=True)
    p.add_argument("--origin", required=True)
    p.add_argument("--since")
    p.add_argument("--follow", action="store_true")
    p.add_argument("--interval", type=float, default=8.0)
    return parser


def _run(args: argparse.Namespace) -> dict:
    action = args.action
    if action == "init-site":
        document = {
            "schema_version": 1,
            "cameras": [
                {"camera": i, "label": f"{i} 号机位", "neighbors": [], "regions": [], "blind_spots": []}
                for i in range(1, 8)
            ],
        }
        Site.parse(document)
        write_exclusive(args.output, json.dumps(document, ensure_ascii=False, indent=2))
        return {"cameras": 7}
    site = Site.load(args.site) if hasattr(args, "site") else None
    if action == "validate":
        return {
            "revision": site.revision,
            "cameras": len(site.cameras),
            "regions": sum(len(c.regions) for c in site.cameras.values()),
            "named_regions": sum(r.station is not None for c in site.cameras.values() for r in c.regions),
        }
    if action == "survey":
        return survey(args.video, args.annotations, args.output, site)
    if action == "compare":
        if len(args.images) > 500:
            raise ValueError("每批最多复核五百张同机位原图")
        detector = TemplateDetector(load_jpeg(args.reference), args.box)
        rows = []
        for index, path in enumerate(args.images, start=1):
            candidates = detector.detect(load_jpeg(path))
            rows.append({"index": index, **detector.scores, "candidate_box": candidates[0].box if candidates else None})
        write_exclusive(args.output, encode({"comparisons": rows}))
        return {"frames": len(rows), "candidates": sum(r["candidate_box"] is not None for r in rows)}
    if action == "coverage":
        result = coverage(args.index, args.since, args.until)
        write_exclusive(args.output, encode(result))
        return {"cameras": len(result["cameras"]), "coverage_gaps": sum(len(c["gaps"]) for c in result["cameras"])}
    if action == "analyze":
        return analyze_video(
            args.database,
            site,
            args.camera,
            args.video,
            args.start,
            interval=args.interval,
            keep=args.keep,
            max_samples=args.max_samples,
            osd_start=args.osd_start,
            **_vision(args),
        )
    if action == "live":
        settings = _vision(args)
        with recorder(args.project) as read:
            return capture(
                args.database,
                site,
                read,
                interval=args.interval,
                keep=args.keep,
                max_cycles=args.cycles,
                notify=_emit,
                **settings,
            )
    if action == "mark":
        event_id = mark(
            args.database,
            site,
            args.camera,
            args.image,
            args.at,
            tuple(args.box),
            kind=args.kind,
            osd=args.osd,
            keep=args.keep,
        )
        return {"event_id": event_id, "association": "candidate"}
    if action == "report":
        return render_report(
            site,
            args.output,
            study=args.study,
            database=args.database,
            limit=args.limit,
            evidence=args.evidence,
            coverage=args.coverage,
        )
    if not args.database.is_file():
        raise ValueError("请指定已有事件库")
    if action == "confirm":
        code = _hidden_code()
        with journal(args.database) as db, db:
            db.execute("BEGIN IMMEDIATE")
            review = confirm(
                db, args.event, code=code, pallet_id=args.pallet_id, kind=args.kind, verified=args.verified
            )
        return {"review_id": review}
    if action == "export":
        result = query_events(
            args.database,
            after=args.after,
            since=args.since,
            until=args.until,
            code=_hidden_code() if args.filter_code else None,
            limit=args.limit,
        )
        write_exclusive(args.output, encode({"schema_version": 1, "events": result["events"]}))
        return {"count": len(result["events"]), "next_cursor": result["next_cursor"], "has_more": result["has_more"]}
    if action == "sync":
        key = os.getenv("WAREHOUSE_VIDEO_TOKEN", "")
        if args.follow:
            follow(args.database, origin=args.origin, key=key, since=args.since, interval=args.interval, notify=_emit)
        return sync_once(args.database, origin=args.origin, key=key, since=args.since)
    raise ValueError("未知操作")


def _error(exc: Exception) -> str:
    if isinstance(exc, FileExistsError):
        return "输出已存在，请选择新文件或目录"
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        return "缺少本地视觉依赖或录像客户端，请核对设备环境"
    if isinstance(exc, (OSError, sqlite3.Error)):
        return "文件、数据库或设备访问失败，请核对输入和权限"
    if isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        return "无法解析输入文件，请检查 UTF-8 编码和 JSON 格式"
    # Never pass external loader failures, arbitrary IDs, media paths or HTTP response bodies into logs.
    trace = exc.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    if trace and isinstance(exc, ValueError):
        module = trace.tb_frame.f_globals.get("__name__", "")
        if module.startswith("devices.warehouse.") or module in {"shared.warehouse_contract", __name__}:
            if str(exc) and "\u4e00" <= str(exc)[0] <= "\u9fff":
                return str(exc)
    return "本机任务失败，请检查时间、输入格式、标定与本地模型配置"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        _emit(_run(args))
    except KeyboardInterrupt:
        print("已停止，保留最后成功的断点。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(_error(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
