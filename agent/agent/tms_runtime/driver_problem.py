"""One driver's screenshot-backed Ronghui registration. Uncertain writes are read back only."""

from __future__ import annotations

import hashlib
import io
import json
import re
from contextlib import suppress
from urllib.parse import unquote, urlsplit

from PIL import Image

from agent.tms_runtime import driver_delivery as delivery
from agent.tms_runtime.scripts import customer_service_problem as customer
from agent.tms_runtime.scripts import ronghui_problem_upload as problem
from shared.driver_dispatch import PROBLEM_OWNER, PROBLEM_TYPES, STATION, digest
from shared.original_page_attachments import ronghui_descriptor
from shared.problem_write_intents import UnresolvedProblemWrite, problem_target


class _Stop(Exception):
    """Only messages authored here are safe to return to the driver."""


def _require(ok, message):
    if not ok:
        raise _Stop(message)


def _lookup(session, page, call_id, data):
    # Keep the complete MiniUI response. Filtering out malformed rows could hide an ambiguous match.
    reply = session.post(
        f"{problem.DATA_QUERY_URL}?id={call_id}",
        data=data,
        headers=problem._headers(page, content_type="application/x-www-form-urlencoded; charset=UTF-8"),
        timeout=20,
        allow_redirects=False,
    )
    _require(reply.status_code == 200, "融辉查询失败，请办公室核对")
    rows = reply.json()
    if isinstance(rows, dict):
        _require(rows.get("success", True) is True, "融辉查询失败，请办公室核对")
        _require(
            all(str(rows[key]) == str(len(rows["data"])) for key in ("total", "count") if key in rows),
            "融辉查询记录数量不符",
        )
        rows = rows["data"]
    _require(isinstance(rows, list) and all(isinstance(row, dict) for row in rows), "融辉查询格式异常")
    return rows


def _one(session, page, call_id, data, *, empty_ok=False):
    rows = _lookup(session, page, call_id, data)
    if empty_ok and not rows:
        return None
    _require(len(rows) == 1, "融辉记录缺失或不唯一")
    return rows[0]


def _check_category(session, page, job):
    # 问题件录入 uses PROBLEM_NAME for TYPE. Its select handler copies PROBELM_TYPE
    # (the spelling on the source system) into OWNER_PROBELM_TYPE.
    catalog = _lookup(session, page, "GET_DISTINCT_PROBLEM_NAME", {"USE_OBJECT": "网点"})
    _require(
        all(isinstance(row.get("PROBLEM_NAME"), str) and row["PROBLEM_NAME"].strip() for row in catalog),
        "融辉问题类型字典格式异常，未登记",
    )
    matches = [row for row in catalog if row["PROBLEM_NAME"].strip() == job["problem_type"]]
    _require(
        len(matches) == 1 and matches[0]["PROBLEM_NAME"] == job["problem_type"], "融辉问题类型缺失或不唯一，未登记"
    )
    _require(
        matches[0].get("PROBELM_TYPE") == job["owner_type"] == PROBLEM_OWNER,
        "融辉问题归属与客户原因不符，未登记",
    )


def _file_path(value):
    """Allow only original attachments from this Ronghui origin, never a user-supplied host."""
    parsed = urlsplit(value)
    path = unquote(parsed.path)
    _require(
        (
            not parsed.scheme
            and not parsed.netloc
            or (parsed.scheme, parsed.netloc) == ("https", urlsplit(problem.BASE_URL).netloc)
        )
        and not parsed.query
        and not parsed.fragment
        and path.startswith("/unauth/download/")
        and not any(p in ("", ".", "..") for p in path.split("/")[1:])
        and not any(c in path for c in ("\\", "%", "?", "#", "\r", "\n", "\0")),
        "融辉截图地址待核",
    )
    return parsed.path


def _multipart(session, page, url, files):
    # requests builds the multipart boundary. Never forward a write on a redirect.
    response = session.post(
        url,
        files=files,
        headers={**problem._headers(page), "Content-Type": None},
        timeout=40,
        allow_redirects=False,
    )
    _require(response.status_code == 200, "融辉未确认写入，请只回查")
    return response.json()


def _upload(session, page, jpeg):
    result = _multipart(session, page, customer.RONGHUI_UPLOAD_URL, {"file": ("call.jpg", jpeg, "image/jpeg")})
    _require(isinstance(result.get("data"), list) and len(result["data"]) == 1, "截图上传结果待核")
    file = ronghui_descriptor(result)
    _require(file["file_name"], "融辉未返回截图文件名")
    return _file_path(file["file_path"]), file["file_name"]


def _check_image(session, page, no, guid, jpeg, expected_path):
    row = _one(session, page, customer.RONGHUI_PROBLEM_PIC_SCAN_CALL_ID, {"OUT_GUID": guid, "PIC_TYPE": "3"})
    # The original grid filters by OUT_GUID but may return only path, name and PIC_TYPE.
    _require(
        ("OUT_GUID" not in row or row["OUT_GUID"] == guid)
        and str(row.get("PIC_TYPE")) == "3"
        and ("BILL_CODE" not in row or row["BILL_CODE"] == no)
        and row.get("SAVE_POS"),
        "融辉截图与问题件不匹配，请办公室核对",
    )
    path = _file_path(row["SAVE_POS"])
    _require(not expected_path or path == expected_path, "融辉截图路径不一致，请办公室核对")
    with session.get(problem.BASE_URL + path, timeout=20, stream=True, allow_redirects=False) as response:
        _require(response.status_code == 200, "融辉截图无法读取，请办公室核对")
        length, fingerprint = 0, hashlib.sha256()
        for chunk in response.iter_content(65536):
            length += len(chunk)
            if length > len(jpeg):
                break
            fingerprint.update(chunk)
    _require(
        length == len(jpeg) and fingerprint.hexdigest() == digest(jpeg), "截图与原图字节不一致，可能已压缩，无法核实"
    )


def _validate(job):
    no, jpeg = job["tracking_number"], job["jpeg"]
    _require(isinstance(no, str) and re.fullmatch(r"R[0-9]{11}|RC[0-9]{10}|200[0-9]{7}", no), "请核对派送主单号")
    _require(job["problem_type"] in PROBLEM_TYPES.values(), "请核对问题件类型")
    for key, limit in (("owner_type", 64), ("description", 200)):
        text = job[key]
        _require(
            isinstance(text, str) and 0 < len(text) <= limit and text.strip() == text, "请先核对问题归属和登记说明"
        )
    _require(isinstance(jpeg, bytes) and 0 < len(jpeg) <= 4_000_000, "请核实通话截图")
    with Image.open(io.BytesIO(jpeg)) as image:
        _require(image.format == "JPEG" and min(image.size) >= 150 and max(image.size) <= 2400, "请核实通话截图")
        image.load()


def _guid(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value), "融辉登记编号待核")
    return value


def _save(session, page, expected, login, path, filename):
    """Submit a single MiniUI transaction using the problem GUID as the image's parent."""
    no, guid = expected["BILL_CODE"], expected["GUID"]
    picture = {
        "BILL_CODE": no,
        "OUT_GUID": guid,
        "SAVE_POS": path,
        "FILE_NAME": filename,
        "PIC_TYPE": 3,
        "CREATE_DATE": expected["REGISTER_DATE"],
        "SCAN_SITE": login["site_name"],
        "SCAN_SITE_CODE": login["site_code"],
        "SCAN_MAN": login.get("user_name") or login["emp_name"],
        "SCAN_MAN_CODE": login.get("user_id") or login["emp_code"],
        "DATA_FROM": "K13",
    }
    operations = [
        problem.operation("TAB_PIC_SCAN_ADD", picture),
        problem.operation("TAB_PROBLEM_ADD", expected),
    ]
    try:
        return _multipart(
            session,
            page,
            problem.SAVE_TABLES_URL,
            {"params": (None, json.dumps(operations, ensure_ascii=False, separators=(",", ":")))},
        )
    except Exception:
        # A lost or empty response is not proof that the registration failed.
        return None


def _run(job, intents):
    # A known GUID is a read-only request even if a caller offers a new write intent.
    writing = intents is not None and not job.get("guid")
    state = "failed" if writing else "unknown"
    reason = "请核实问题件和通话截图"
    guid = ""
    session = None
    try:
        _validate(job)
        no, jpeg = job["tracking_number"], job["jpeg"]
        guid = _guid(job["guid"]) if job.get("guid") else ""
        plan = dict(
            bill_code=no,
            problem_type=job["problem_type"],
            problem_owner_type=job["owner_type"],
            problem_cause_sha256=digest(job["description"]),
        )
        reason = "融辉账号或网点未能核实"
        session, _ = delivery.session()
        login = problem.fetch_login_context(session)
        _require(
            login["site_name"] == STATION and all(login.get(k) for k in ("site_code", "emp_code", "emp_name")), reason
        )
        page = problem.resolve_problem_page_context(session)
        query = problem.resolve_registered_problem_query_context(session)
        reason = "融辉运单或通知网点未能核实"
        bill = _one(session, page, "FIND_BILL_BY_BILL_CODE_NEW", {"BILL_CODE": no})
        _require(
            bill.get("BILL_CODE") == no
            and str(bill.get("SEND_SITE_CODE") or "").strip()
            and (
                str(bill.get("SEND_SITE_CODE")).strip() == login["site_code"]
                or (str(bill.get("REGISTER_SITE_CODE") or "").strip() and str(bill.get("REGISTER_SITE") or "").strip())
            ),
            reason,
        )
        code, name = problem.resolve_notice_site(bill, login)
        _require(code and name and code != login["site_code"] and name != STATION, reason)

        def registered():
            rows = problem.query_registered_problem_items(
                session, bill_code=no, login_context=login, page_context=query
            )
            _require(all(r.get("BILL_CODE") == no for r in rows), "登记查询返回了其他运单，已停止")
            _require(len({r.get("GUID") for r in rows}) == len(rows), "融辉登记编号重复，请办公室核对")
            return rows

        reason = "融辉登记记录未能核实"
        rows = registered()

        def same_kind(row):
            return str(row.get("TYPE") or "").strip() == plan["problem_type"]

        same_type = [r for r in rows if same_kind(r)]
        if same_type:
            state = "unknown"
        prior = problem.find_unique_registered_problem_fingerprint(rows, **plan)
        if same_type:
            _require(len(same_type) == 1 and prior, "已有同类问题件，内容不一致或不唯一，请办公室核对")
            _require(not guid or guid == prior["external_id"], "融辉登记编号不一致，请办公室核对")
            guid = _guid(prior["external_id"])
        else:
            _require(writing, "未查到对应问题件，请办公室核对，未重传")
            reason = "未能读取融辉问题类型，未登记"
            _check_category(session, page, job)
            reason = "派送主单或签收状态未能核实"
            facts = delivery.query(session, no)
            _require(facts["signed"] is False and not facts["hold"], "已签收或尚未放货，未登记问题件")
            guid = _guid(_one(session, page, "FIND_GUID", {}).get("GUID"))
            _require(all(row.get("GUID") != guid for row in rows), "融辉登记编号已被使用")

        expected = problem.build_problem_row(
            bill_code=no,
            guid=guid,
            notice_site_code=code,
            notice_site=name,
            login_context=login,
            problem_cause=job["description"],
            problem_type=plan["problem_type"],
            problem_owner_type=plan["problem_owner_type"],
        )
        path = ""
        if not prior:
            target = problem_target(login["site_code"], plan)
            reason = "登记占用状态待核，请只回查"
            attempt = intents.reserve(target)
            state, reason = "unknown", "截图上传未确认，请办公室核对，未重传"
            path, filename = _upload(session, page, jpeg)
            reason = "问题件登记结果待核，请只回查"
            ack = _save(session, page, expected, login, path, filename)
            rows = registered()
            if (
                isinstance(ack, dict)
                and ack.get("success") is False
                and not any(r.get("GUID") == guid or same_kind(r) for r in rows)
                and _one(
                    session,
                    query,
                    customer.RONGHUI_PROBLEM_PIC_SCAN_CALL_ID,
                    {"OUT_GUID": guid, "PIC_TYPE": "3"},
                    empty_ok=True,
                )
                is None
            ):
                intents.settle(target, attempt, "NOT_APPLIED")
                return {"state": "failed", "reason": "融辉已拒绝本次登记，请办公室核对", "verified": False}

        reason = "问题件内容未核实，请办公室回查"
        _require(sum(same_kind(r) for r in rows) == 1, reason)
        problem.match_unique_registered_problem_item(rows, expected=expected)
        reason = "问题件截图未核实，请办公室回查"
        _check_image(session, query, no, guid, jpeg, path)
        if not prior:
            reason = "融辉已核实，本地登记状态待核"
            intents.settle(target, attempt, "VERIFIED")
        return {"state": "verified", "reason": "问题件和截图已核实", "verified": True, "guid": guid}
    except UnresolvedProblemWrite:
        return {"state": "unknown", "reason": "已有登记记录，请只回查，未重传", "verified": False}
    except _Stop as exc:
        reason = str(exc)
    except Exception:
        # Never relay platform responses, session metadata or driver image content.
        pass
    finally:
        if session is not None:
            with suppress(Exception):
                session.close()
    result = {"state": state, "reason": reason, "verified": False}
    if guid and state == "unknown":
        result["guid"] = guid
    return result


def publish(job, intents):
    """Send the validated event at most once. The worker owns assignment authorization."""
    return _run(job, intents)


def verify(job):
    """Look up the registration and image without reserving, uploading or changing a waybill."""
    return _run(job, None)
