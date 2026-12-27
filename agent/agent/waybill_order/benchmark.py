"""Paired, side-effect-free OCR measurements. Reports never contain customer field values."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import math
from statistics import median
from time import perf_counter

from agent.waybill_order.contract import OrderError, clean_fields
from agent.waybill_order.ocr import OCR_FIELDS

GROUPS = ("handwriting", "printed", "screenshot")
SPLITS = ("development", "evaluation")


def _equal(key, actual, expected):
    if key in {"volume_m3", "weight_kg"}:
        try:
            return Decimal(actual) == Decimal(expected)
        except InvalidOperation:
            return False
    return actual == expected


def _score(result, expected):
    keys = set(expected) | set(result.fields) | set(result.uncertain)
    grades = {}
    for k in sorted(keys):
        if k in result.uncertain:
            grades[k] = "uncertain"
        elif k not in result.fields:
            grades[k] = "missing"
        elif k not in expected:
            grades[k] = "extra"
        elif _equal(k, result.fields[k], expected[k]):
            grades[k] = "correct"
        else:
            grades[k] = "wrong"
    swapped = any(expected.get("sender_" + k) and expected.get("receiver_" + k)
                  and expected["sender_" + k] != expected["receiver_" + k]
                  and result.fields.get("sender_" + k) == expected["receiver_" + k]
                  and result.fields.get("receiver_" + k) == expected["sender_" + k]
                  for k in ("name", "phone", "address"))
    return {"grades": grades, "swapped": swapped, "changes": sum(v != "correct" for v in grades.values())}


def reference(fields, group, split):
    expected = clean_fields(fields)
    if not expected or set(expected) - set(OCR_FIELDS) or group not in GROUPS or split not in SPLITS:
        raise OrderError("评测需要指定分组和人工核对的非金额识别字段。")
    return expected


def compare(ocr, image, fields, group, split):
    expected = reference(fields, group, split)
    pair = {}
    for name in ("qwen", "paddle"):
        begin = perf_counter()
        engine = {"model": ocr.model(name), "status": "unconfigured"}
        if ocr.available(name):
            try:
                measurement = ocr.recognize(name, image)
                engine.update(_score(measurement, expected), status="ok", model=measurement.model)
            except Exception as exc:
                engine.update(status="failed", message=str(exc) if isinstance(exc, OrderError) else "识别失败",
                              changes=len(expected), grades={}, swapped=False)
            engine["duration_ms"] = round(1000 * (perf_counter() - begin))
        pair[name] = engine
    return {"group": group, "split": split, "pair": pair}


def summarize(records):
    """Aggregate without mixing tuning vs acceptance, document type or model revisions."""
    groups = {}
    for record in records:
        for name, row in record["pair"].items():
            key = (record["split"], record["group"], name, row["model"])
            groups.setdefault(key, []).append(row)
    report = []
    for (split, group, engine, model), rows in sorted(groups.items()):
        measured = [r for r in rows if r["status"] != "unconfigured"]
        item = {"split": split, "group": group, "engine": engine, "model": model,
                "samples": len(rows), "attempted": len(measured), "cost": None}
        if not measured:
            report.append(item)
            continue
        totals, by_field = Counter(), {}
        for row in measured:
            for k, grade in row["grades"].items():
                totals[grade] += 1
                by_field.setdefault(k, Counter())[grade] += 1
        times = sorted(r["duration_ms"] for r in measured)
        item.update(
            counts=dict(totals), fields={k: dict(v) for k, v in by_field.items()},
            usable=sum(r["status"] == "ok" and r["changes"] == 0 for r in measured),
            failed=sum(r["status"] != "ok" for r in measured), swapped=sum(r["swapped"] for r in measured),
            mean_changes=round(sum(r["changes"] for r in measured) / len(measured), 3),
            median_ms=median(times), p95_ms=times[math.ceil(.95 * len(times)) - 1],
        )
        report.append(item)
    return report
