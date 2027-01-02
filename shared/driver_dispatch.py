"""Station-scoped delivery projections. All writes use the caller's MySQL transaction."""

import datetime as dt
import hashlib
import io
import json
import re

from shared.driver_publication import DELIVERY_CLASSES, load_publication
from shared.finance.delivery_bills import STATION_NAME as STATION
from shared.finance.money import to_decimal
from shared.waybill_codes import should_include_waybill_tracking

ZONE = dt.timezone(dt.timedelta(hours=8))
PROBLEM_TYPES = {
    "电话不通": "联系不上收件人",
    "联系不上": "联系不上收件人",
    "收货人要求延迟派送": "客户要求延迟派送",
    "改天送": "客户要求延迟派送",
}
PROBLEM_OWNER = "客户原因"
PROBLEM_STATES = {
    "review": "待办公室处理", "ready": "等待上传融辉", "sending": "正在处理",
    "failed": "未上传，已交办公室", "unknown": "结果不明，待办公室核对", "verify": "等待回查",
    "verified": "融辉已核实", "closed": "已结束",
}
ISSUES = ("电话不通", "收货人要求延迟派送", "联系不上", "客户拒收", "改天送", "地址有误", "货物异常")
BUSY = ("waiting", "sending")

# These labels are persisted on the proof, possibly together with unrelated sign-off reasons.
RECEIPT_CODE_REVIEW = "回单号待核"
RECEIPT_REQUIREMENT_REVIEW = "回单要求待核"
RECEIPT_CHANGED = "融辉回单要求变化"
RECEIPT_MISMATCH = "回单号不符，请核对后重新拍摄"
_RECEIPT_ONLY_REASONS = {RECEIPT_CODE_REVIEW, RECEIPT_REQUIREMENT_REVIEW, RECEIPT_CHANGED, RECEIPT_MISMATCH}


def _receipt_review_only(item):
    # A tracking event alone cannot prove that Ronghui accepted the driver's signature photo.
    if item["proof_state"] == "unknown":
        return bool(item["signed_at"] and (not item["receipt_at"] or item["reason"] == RECEIPT_REQUIREMENT_REVIEW))
    if item["proof_state"] == "review":
        return set((item["reason"] or "").split("、")) <= _RECEIPT_ONLY_REASONS
    return False


class DriverError(ValueError):
    def __init__(self, message, *, code="CONFLICT"):
        super().__init__(message)
        self.code = code


class Unbound(DriverError):
    pass


def check(ok, message="数据已变化，请刷新后重试"):
    if not ok:
        raise DriverError(message)


def receipt_code(value):
    """Only the original Ronghui R_BILLCODE may identify the second document."""
    text = str(value or "").strip().upper()
    return text if re.fullmatch(r"H[A-Z0-9-]{4,39}", text) else ""


def read_proof_codes(gray):
    """Use only valid 1D symbols. Re-sample locally without changing the evidence."""
    import zxingcpp
    from PIL import Image

    formats = zxingcpp.BarcodeFormat.Code128 | zxingcpp.BarcodeFormat.Code39

    def scan(image):
        symbols = zxingcpp.read_barcodes(image, formats=formats, return_errors=True)
        return {s.text.strip().upper() for s in symbols if s.valid}, any(not s.valid for s in symbols)

    codes, damaged = scan(gray)
    if codes and not damaged:
        return codes
    # Narrow bars can fail at camera pixel boundaries. Keep conflicting reads across
    # scales so proof_identity can reject a mixed sheet; never select by expected ID.
    for factor in (1.5, 2):
        size = tuple(round(n * factor) for n in gray.size)
        if max(size) <= 3840:
            with gray.resize(size, Image.Resampling.BICUBIC) as enlarged:
                codes.update(scan(enlarged)[0])
    return codes


_STANDARD_WAYBILL = re.compile(r"(R[0-9]{11}|RC[0-9]{10}|200[0-9]{7})(?:[0-9]{4})?")


def scan_main(code):
    match = isinstance(code, str) and _STANDARD_WAYBILL.fullmatch(code)
    check(match, "请扫描融辉主单或四位后缀的子单条码")
    return match[1]


def proof_identity(no, expected, sign_codes, receipt_codes=None):
    """Reject conflicting IDs. A missing ID can only go to the review desk."""
    expected = receipt_code(expected)
    all_codes = sign_codes | (receipt_codes or set())
    receipts = {code for code in all_codes if code.startswith("H")}
    if len(receipts) > 1 or (expected and receipts - {expected}):
        raise DriverError(RECEIPT_MISMATCH, code="RETAKE")

    def own(code):
        return code == no or bool(no and re.fullmatch(re.escape(no) + r"[0-9]{4}", code))

    mains = {m.group(1) for code in all_codes if (m := _STANDARD_WAYBILL.fullmatch(code))}
    if len(mains) > 1:
        raise DriverError("照片包含多票运单，请每票单独拍摄", code="RETAKE")
    if sign_codes and sign_codes <= receipts:
        raise DriverError("这是回单，请先拍签收单", code="RETAKE")
    if not no:
        return False, False
    if mains - {no} or any(not own(code) for code in sign_codes - receipts):
        raise DriverError("照片条码与运单不符，请核实后重拍", code="RETAKE")
    sign_ok = any(own(code) for code in sign_codes) and (not receipts.intersection(sign_codes) or bool(expected))
    receipt_ok = receipt_codes is None or bool(
        expected and expected in receipt_codes and all(own(code) for code in receipt_codes - receipts)
    )
    return sign_ok, receipt_ok


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def validate_photos(job, facts):
    """Re-read stored images, including jobs queued before receipt validation existed."""
    from PIL import Image

    def codes(kind):
        raw = job[kind + "_image"]
        check(raw and digest(raw) == job[kind + "_digest"], "签收照片校验失败，请人工复核")
        check(len(raw) <= 1024 * 1024, "照片超过融辉单张 1 MB 限制，请办公室核实")
        try:
            with Image.open(io.BytesIO(raw)) as image:
                return read_proof_codes(image.convert("L"))
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise DriverError("签收照片无法读取，请人工复核") from exc

    sign, receipt = proof_identity(
        job["tracking_number"],
        facts.get("receiptCode"),
        codes("sign"),
        codes("receipt") if job["receipt_image"] is not None else None,
    )
    check(sign and receipt, "无法确认签收单或回单与原运单一致，请人工复核")


def event(cur, actor, action, no=None, detail="", *, driver=None, revision=None):
    cur.execute(
        "INSERT INTO driver_events(actor,action,tracking_number,detail,task_driver_id,task_revision) VALUES(%s,%s,%s,%s,%s,%s)",
        (actor, action, no, str(detail), driver, revision),
    )


def settings(cur, *, locking=False):
    cur.execute("SELECT automatic FROM driver_settings WHERE id=1" + (" FOR SHARE" if locking else ""))
    result = cur.fetchone()
    check(result, "派送参数缺失，请联系管理员")
    return {"automatic": bool(result["automatic"])}


def complete(row):
    return bool(row["total"] and row["total"] > 0 and row["arrived"] == row["total"])


def ready_to_deliver(row):
    """A driver's physical count permits delivery, never an automatic signature or an arrival write."""
    return complete(row) or bool(row.get("physicalConfirmed") and row["total"] and row["total"] > 0)


def dial_numbers(*values):
    """Expose only complete dial strings. Never join a list of numbers into a single call."""
    result = []
    for value in values:
        for part in re.split(r"[,，、;；/|\r\n]+", str(value or "")):
            groups = part.split()
            # Two complete numbers may also be separated by spaces, unlike a formatted mobile number.
            if not all(re.fullmatch(r"\+?[0-9-]{7,}", group) for group in groups):
                groups = [part]
            for group in groups:
                number = re.sub(r"[\s()（）-]", "", group)
                if re.fullmatch(r"\+?[0-9]{5,15}", number) and number not in result:
                    result.append(number)
    return result


def numeric_text(value):
    """Keep the platform precision and distinguish an unknown value from a real zero."""
    try:
        number = to_decimal(value)
    except ValueError:
        return None
    return (
        format(number, "f")
        if number >= 0 and -12 <= number.as_tuple().exponent <= 16 and number.adjusted() <= 16
        else None
    )


def driver_cod(details):
    """Only a returned blank GOODS_PAYMENT means zero. A missing field or failed lookup stays unknown."""
    if "collect" not in details or details.get("error"):
        return None
    value = details["collect"]
    if value is None or (isinstance(value, str) and not value.strip()):
        return "0"
    return numeric_text(value)


def _latest_r13_publication(cur, now):
    # A newer run can update the ledger before its sheet is confirmed. Only trust the latest run.
    cur.execute("""SELECT status, degraded, r13_complete, completed_at
                   FROM daily_sign_sync_runs ORDER BY id DESC LIMIT 1""")
    run = cur.fetchone()
    if not run or run["status"] != "success" or run["degraded"] or not run["r13_complete"] or not run["completed_at"]:
        return None
    # Daily sign stores naive Beijing time. The driver's attempts are epoch seconds.
    published = run["completed_at"].replace(tzinfo=ZONE)
    return published.timestamp() if published <= now else None


def detail_failures(details):
    # Older tasks recorded a failed attempt without a counter.
    return details.get("detail_failures", 1) if details.get("error") else 0


def _detail_due(checked_at, details, now_utc):
    if not checked_at:
        return True
    minutes = {1: 5, 2: 15}.get(detail_failures(details), 120)
    return checked_at <= now_utc - dt.timedelta(minutes=minutes)


def signature_day(item, extra):
    """Prefer the actual station scan over the time an asynchronous proof check completed."""
    for stamp in (item.get("scan_time"), item.get("tms_signed_at"), item.get("r13_sign_at"),
                  item.get("signed_day"), extra.get("signed_day")):
        if isinstance(stamp, dt.datetime):
            return stamp.date()
        if isinstance(stamp, dt.date):
            return stamp
        if isinstance(stamp, str):
            try:
                return dt.date.fromisoformat(stamp)
            except ValueError:
                continue
    # Legacy confirmations have no scan time. A same-day assignment bounds the possible delivery day.
    if item.get("signed_epoch"):
        confirmed = dt.datetime.fromtimestamp(item["signed_epoch"], ZONE).date()
        if confirmed == item.get("claimed_day"):
            return confirmed
    return None


def past_assignment(task, today):
    return bool(task["driver_id"] and (task["handover"] or task["claimed_day"] != today))


def _review_reason(sign_class, extra, *, outside, signed, in_scope, owner, arrived):
    if signed:
        return ""
    if extra.get("abnormal_sign"):
        return "融辉异常签收"
    if sign_class == "pickup":
        return "已接单后转自提，请办公室核实" if owner else ""
    if extra.get("outside_delivery"):
        return "派送范围变化，请办公室核实"
    if outside:
        return "未列入本次飞书应签明细"
    if not arrived and sign_class in DELIVERY_CLASSES:
        return "本站到货待核"
    if not in_scope:
        return "派送范围变化，请办公室核实"
    return ""


def rows(cur, driver=None, *, numbers=(), for_refresh=False, pool_dial=False, now=None,
         publication=None, desk=False):
    """Rank before filtering destination, delivery mode or quantity. Never sum daily totals."""
    if pool_dial:
        check(driver is None and len(numbers) == 1 and not for_refresh)
    now = now or dt.datetime.now(ZONE)
    if not for_refresh:
        meta, by_no = publication if publication is not None else load_publication(cur, now)
        ready = meta["state"] == "ready"
    today = now.date()
    now_utc = now.astimezone(dt.timezone.utc).replace(tzinfo=None)
    params = [today]
    clause = ""
    if numbers:
        clause = " AND a.tracking_number IN (" + ",".join(["%s"] * len(numbers)) + ")"
        params.extend(numbers)
    # Never let a replacement arrival snapshot silently erase a case sent to the office.
    # Empty rows carry only the assignment identity. They cannot be reclaimed or auto-signed.
    missing = ""
    include_office = driver is None and not pool_dial
    office_filter = """{t}.driver_id IS NOT NULL AND ({t}.handover IN ('unknown','delivered')
                       OR ({t}.handover='' AND ({t}.claimed_day IS NULL OR {t}.claimed_day<%s)))"""
    # A same-day assignment can also leave the sheet or lose its arrival snapshot.
    if include_office and not for_refresh:
        office_filter = "{t}.driver_id IS NOT NULL AND {t}.handover<>'closed'"
    if driver is not None:
        office_filter = "{t}.driver_id=%s AND {t}.scan_claim_id IS NOT NULL AND {t}.handover<>'closed'"
        params.append(driver)
    elif for_refresh:
        office_filter = "(" + office_filter + " OR ({t}.driver_id IS NOT NULL AND {t}.scan_claim_id IS NOT NULL AND {t}.handover<>'closed'))"
    if include_office or driver is not None:
        missing = """
        UNION ALL
        SELECT a.tracking_number,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1 FROM driver_tasks a
        WHERE """ + office_filter.format(t="a") + """
        AND NOT EXISTS (SELECT 1 FROM snapshots s WHERE s.tracking_number=a.tracking_number)""" + clause
        if for_refresh:
            params.append(today)
        params.extend(numbers)
    if desk:
        # The published sheet also has pickups and waybills without an arrival.
        # Keep the join one-to-one even when an old assignment still exists.
        missing += """
        UNION ALL
        SELECT d.tracking_number,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1 FROM daily_sign_ledger d
        WHERE d.r13_current=1
          AND NOT EXISTS (SELECT 1 FROM snapshots s WHERE s.tracking_number=d.tracking_number)
          AND NOT EXISTS (SELECT 1 FROM driver_tasks t WHERE t.tracking_number=d.tracking_number
                          AND t.driver_id IS NOT NULL AND t.handover<>'closed')"""
    params.append(STATION)
    if include_office and for_refresh:
        params.append(today)
    order = " ORDER BY a.business_date,a.tracking_number"
    if for_refresh:
        refresh_stamp = _latest_r13_publication(cur, now)
        order = """ AND t.proof_id IS NULL
          AND COALESCE(t.details->>'$.signed', 'false') <> 'true'
          ORDER BY t.driver_id IS NULL, t.checked_at, a.business_date DESC, a.tracking_number"""
    cur.execute(
        """WITH snapshots AS (
        SELECT a.tracking_number,a.destination_station,a.delivery_method,a.expected_quantity,
            a.arrived_quantity,a.recipient_address,a.goods_name,r.business_date,r.completed_at,
            ROW_NUMBER() OVER(PARTITION BY a.tracking_number ORDER BY r.business_date DESC,r.id DESC) seq
        FROM arrival_stat_runs r JOIN arrival_stat_items a ON a.run_id=r.run_id
        WHERE r.is_active=1 AND r.status='success' AND r.business_date<=%s"""
        + clause
        + """
    ), latest AS (SELECT * FROM snapshots WHERE seq=1
    """ + missing + """
    )
    SELECT a.*,w.recipient_name,w.recipient_phone,w.settlement_weight,w.receipt_number,w.recipient_address address2,w.goods_name goods2,
        d.tms_signed,d.tms_signed_at,d.r13_current,d.last_seen_r13_at,d.delivery_method ledger_method,d.r13_sign_at,
        t.claimed_day,t.delivery_progress,t.handover,t.handover_reason,t.signed_day,
        t.driver_id,t.revision,t.partial_claim,t.print_state,t.issue,t.proof_id,t.details,t.location,t.checked_at,
        sc.id scan_id,sc.scanned_code,sc.expected scan_total,sc.arrived scan_arrived,sc.observed_at,
        sc.confirmed_at,sc.listed_at_claim,sc.rechecked_at,sc.rechecked_arrived,sc.rechecked_total,sc.closed_at,
        f.name,p.state proof_state,p.reason,p.signed_at,p.receipt_at,p.receipt_image IS NOT NULL has_receipt,
        UNIX_TIMESTAMP(p.signed_at) signed_epoch,
        (SELECT e.detail FROM driver_events e WHERE e.tracking_number=t.tracking_number
         AND e.task_driver_id=t.driver_id AND e.task_revision=t.revision AND e.action='retake'
         ORDER BY e.id DESC LIMIT 1) retake_reason,
        (SELECT j.reason FROM driver_print_jobs j WHERE j.tracking_number=a.tracking_number AND j.state<>'cancelled'
         ORDER BY j.id DESC LIMIT 1) print_reason,
        (SELECT MAX(s.scanned_at) FROM waybill_sign_events s WHERE s.tracking_number=a.tracking_number
               AND s.is_main_waybill=1 AND s.scan_type='签收'
               AND s.scanned_at>=COALESCE(d.first_arrival_date,'1000-01-01')) scan_time
    FROM latest a
    LEFT JOIN daily_sign_ledger d ON d.tracking_number=a.tracking_number
    LEFT JOIN waybill_data w ON w.tracking_number=a.tracking_number
    LEFT JOIN driver_tasks t ON t.tracking_number=a.tracking_number
    LEFT JOIN driver_scan_claims sc ON sc.id=t.scan_claim_id AND sc.driver_id=t.driver_id
        AND sc.tracking_number=t.tracking_number
    LEFT JOIN finance_delivery_drivers f ON f.id=t.driver_id
    LEFT JOIN driver_proofs p ON p.id=t.proof_id
    WHERE ((a.destination_station=%s AND a.delivery_method='派送') OR sc.id IS NOT NULL
    """
        + (" OR (" + office_filter.format(t="t") + ")" if include_office else "")
        + (" OR d.r13_current=1" if desk else "")
        + ")"
        + order,
        tuple(params),
    )
    result = []
    for item in cur.fetchall():
        no = item["tracking_number"]
        show_sheet = desk and not for_refresh and no in by_no
        valid_no = bool(re.fullmatch(r"[A-Z0-9-]{5,40}", no) and should_include_waybill_tracking(no))
        if not valid_no and not show_sheet:
            continue
        owner = item["driver_id"]
        if driver and owner and owner != driver:
            continue
        extra = json.loads(item["details"] or "{}")
        scanned = bool(owner and item["scan_id"])
        count_conflict = False
        if scanned:
            # Keep the checked main bill while waiting for the first statistics run. A newer
            # cumulative snapshot supersedes the live count, without changing any published cells.
            if item["business_date"] is None:
                item.update(destination_station=STATION, delivery_method="派送")
            snapshot = item["completed_at"]
            rechecked = item["rechecked_at"]
            latest = rechecked or item["observed_at"]
            if not snapshot or snapshot < latest or item["business_date"] < latest.date():
                item.update(expected_quantity=item["scan_total"], arrived_quantity=(
                    item["rechecked_arrived"] if rechecked else item["scan_arrived"]))
                count_conflict = bool(rechecked and item["rechecked_total"] != item["scan_total"])
            else:
                count_conflict = item["expected_quantity"] != item["scan_total"]
            if extra.get("quantity") is not None and str(extra["quantity"]) != str(item["scan_total"]):
                count_conflict = True
        in_scope = item["destination_station"] == STATION and item["delivery_method"] == "派送"
        signed = bool(
            item["tms_signed"]
            or item["scan_time"]
            or item["r13_sign_at"]
            or extra.get("signed")
            or item["signed_at"]
            or item["proof_state"] == "signed"
        )
        signed_day = signature_day(item, extra) if signed else None
        handover = item["handover"] or ""
        arrived = (item["arrived_quantity"] or 0) > 0
        if not owner and (signed or not arrived or not in_scope) and not show_sheet:
            continue
        if driver and owner:
            # Only the owner sees their own Beijing-day counts, never the arrival batch's date.
            if past_assignment(item, today) or (signed and signed_day != today):
                continue
        elif signed and not show_sheet and not numbers and item["business_date"] != today and signed_day != today:
            if not item["proof_id"] or item["proof_state"] == "signed":
                continue
        if for_refresh:
            if not signed:
                # A route check doesn't populate the cargo card or postpone its first refresh.
                attempt = extra.get("sign_attempt_at", 0)
                failed = extra.get("sign_error")
                # Leaving R13 is only a hint to recheck a cached negative, never evidence of delivery.
                priority = not item["r13_current"] and not failed and refresh_stamp is not None and 0 < attempt < refresh_stamp
                result.append(
                    dict(
                        tracking_number=no,
                        revision=item["revision"] or 1,
                        detail_due=in_scope and _detail_due(item["checked_at"], extra, now_utc),
                        outside_delivery=not in_scope or bool(extra.get("outside_delivery")),
                        sign_due=priority or attempt <= now.timestamp() - (300 if failed else 600),
                        sign_priority=priority,
                        sign_attempt_at=attempt,
                        problem_attempt_at=extra.get("problem_attempt_at", 0),
                    )
                )
            continue
        sheet = by_no.get(no, {})
        sign_class = sheet.get("signClass", "")
        # An interrupted publication never grants eligibility or reopens a known pickup.
        if not ready and owner and item["r13_current"] and item["ledger_method"] == "自提":
            sign_class = "pickup"
        abnormal = extra.get("abnormal_sign")
        if not owner and extra.get("outside_delivery") and not show_sheet and not abnormal:
            continue
        # A previously withdrawn assignment stays with the office while another run is pending.
        withdrawn = owner and not ready and item["last_seen_r13_at"] and not item["r13_current"]
        outside = (ready and not sheet) or withdrawn
        if scanned and not item["listed_at_claim"] and not (
            item["last_seen_r13_at"] and item["last_seen_r13_at"] >= item["observed_at"]
        ):
            outside = False
        review = _review_reason(sign_class, extra, outside=outside, signed=signed, in_scope=in_scope,
                                owner=owner, arrived=arrived or scanned)
        if scanned and not signed and not review:
            if count_conflict:
                review = "开单件数变化，请办公室核实"
            elif extra.get("hold"):
                review = "运单尚未放货，请办公室核实"
        rerouted = owner and sign_class != "pickup" and (extra.get("outside_delivery") or not in_scope)
        dispatchable = bool(valid_no and (sign_class in DELIVERY_CLASSES or scanned) and not review and not signed
                            and not item["proof_id"] and not handover and not past_assignment(item, today))
        claimable = dispatchable and not owner
        if (pool_dial or (driver and not owner)) and not claimable:
            continue
        if driver and owner and (sign_class == "pickup" or (review and not signed)):
            continue
        address = (extra.get("address") or item["recipient_address"] or item["address2"] or "").strip()
        geo = json.loads(item["location"] or "{}")
        if not address or geo.get("address") != address:
            geo = {}
        due = sheet["sheetCells"][1] if sheet else None
        retake = item["retake_reason"] if not signed and not item["proof_id"] else None
        receipt = extra.get("receipt")
        if item["receipt_number"] and item["receipt_number"].strip():
            receipt = True
        phones = dial_numbers(extra.get("phone") or item["recipient_phone"])
        dial = phones[0] if len(phones) == 1 else ""
        weight = extra.get("weight")
        if weight is None or weight == "":
            weight = item["settlement_weight"]
        # Historical pay_on_arrival may contain GOODS_PAYMENT (COD), not TOPAYMENT (freight).
        row = dict(
            no=no,
            address=address or "地址待核",
            goods=extra.get("goods") or item["goods_name"] or item["goods2"] or "",
            recipient=extra.get("recipient") or item["recipient_name"] or "",
            weight=numeric_text(weight),
            method=item["delivery_method"],
            total=item["expected_quantity"],
            arrived=item["arrived_quantity"],
            date=str(item["business_date"] or ""),
            claimedDay=str(item["claimed_day"] or ""),
            signedDay=str(signed_day or ""),
            later=bool(owner and not signed and item["delivery_progress"] in ("later", "pending")),
            receipt=receipt,
            phone=dial if owner or pool_dial else "",
            phoneHint="尾号 " + dial[-4:] if not owner and len(dial) >= 8 else "",
            pay=numeric_text(extra.get("pay")),
            cod=driver_cod(extra),
            detailError=not in_scope or bool(extra.get("error") or extra.get("sign_error") or extra.get("outside_delivery")),
            lng=geo.get("lng"),
            lat=geo.get("lat"),
            owner="me" if driver and owner else "",
            version=item["revision"] or 1,
            print=item["print_state"] or "",
            printReason=item["print_reason"] or "",
            due=str(due)[:16] if due else "",
            signClass=sign_class,
            r13=bool(sheet),
            issue=item["issue"] or "",
            proof=bool(item["proof_id"]) or signed,
            signed=signed,
            hasProof=bool(item["proof_id"]),
            proofState=item["proof_state"] or ("retake" if retake is not None else ""),
            retakeReason=(retake or "办公室要求重拍，请拍清单号和签名") if retake is not None else "",
            receiptSent=bool(item["receipt_at"]),
            hasReceipt=bool(item["has_receipt"]),
            partialClaim=bool(item["partial_claim"]),
            scanClaim=scanned,
            physicalConfirmed=bool(scanned and item["confirmed_at"] and not count_conflict),
            arrivalReview=bool(scanned and item["confirmed_at"] and not item["closed_at"]),
            scanCode=item["scanned_code"] if scanned else "",
        )
        if driver:
            # Only an eligible pool ticket or this driver's own card reaches this point.
            # Problem text is part of the encrypted offline list, not the contact directory.
            checked = extra.get("problem_attempt_at")
            records = extra.get("problems")
            row["problemTime"] = dt.datetime.fromtimestamp(checked, ZONE).strftime("%m-%d %H:%M") if checked else ""
            row["problemError"] = bool(checked and not isinstance(records, list))
            row["problems"] = records if checked and isinstance(records, list) else None
        if owner and (not driver or owner == driver):
            row["receiptCode"] = receipt_code(extra.get("receiptCode"))
        if driver and owner == driver:
            row.update(
                officePhones=extra.get("officePhones") or [],
                sender=extra.get("sender") or "",
                senderPhones=extra.get("senderPhones") or [],
                senderSite=extra.get("senderSite") or "",
                senderSitePhones=extra.get("senderSitePhones") or [],
            )
        if driver is None:
            row.update(published=bool(sheet), sheetCells=sheet.get("sheetCells", []),
                       sheetOrder=sheet.get("sheetOrder"), sheetColor=sheet.get("sheetColor", ""),
                       dispatchable=dispatchable, claimable=claimable, abnormalSign=abnormal,
                       outsideReview=bool(review and (abnormal or outside or rerouted or scanned)), reviewReason=review)
            # A failed signature check is independent of the cargo detail request.
            money_status = "ready"
            if extra.get("error"):
                money_status = "failed"
            elif row["pay"] is None or row["cod"] is None:
                money_status = "incomplete" if item["checked_at"] else "pending"
            office = handover if not signed and handover in ("unknown", "delivered") else ""
            row.update(
                handover=office, handoverReason=item["handover_reason"] if office else "",
                canReturn=bool(office == "unknown" and sign_class in DELIVERY_CLASSES and not review and not row["proof"] and retake is None
                               and (row["arrived"] or 0) > 0 and row["print"] not in BUSY and not row["detailError"]
                               and item["delivery_progress"] not in ("later", "pending")),
            )
            row.update(driverId=owner, name=item["name"], proofId=item["proof_id"], reason=item["reason"] or "",
                       receiptReviewOnly=_receipt_review_only(item), moneyStatus=money_status)
        result.append(row)
    if driver or desk:
        order_by_no = {no: data["sheetOrder"] for no, data in by_no.items()}
        result.sort(key=lambda r: order_by_no.get(r["no"], len(by_no) + 1))
    return result


def lock_task(cur, no):
    check(isinstance(no, str) and re.fullmatch(r"[A-Z0-9-]{5,40}", no), "运单号格式不符")
    cur.execute(
        "INSERT INTO driver_tasks (tracking_number) VALUES (%s) ON DUPLICATE KEY UPDATE tracking_number=tracking_number",
        (no,),
    )
    cur.execute("SELECT * FROM driver_tasks WHERE tracking_number=%s FOR UPDATE", (no,))
    return cur.fetchone()


def current(cur, no, revision, driver=None, *, pool_dial=False, office=False, publication=None):
    task = lock_task(cur, no)
    check(task["revision"] == revision and (not driver or task["driver_id"] == driver), "接单状态已变化，请同步清单")
    if driver and not office:
        check(not past_assignment(task, dt.datetime.now(ZONE).date()), "已跨天交接，请同步清单")
    if pool_dial:
        check(task["driver_id"] is None and not task["proof_id"], "这票已不在待派，请同步清单")
    # A previous consistent read in this transaction can predate a detail update at the same revision.
    details = json.loads(task["details"] or "{}")
    if not task["driver_id"] and details.get("signed"):
        raise DriverError("该票已签收，请同步清单")
    if not task["driver_id"] and details.get("outside_delivery"):
        raise DriverError("该票已改派其他网点或转自提，请同步清单")
    if (not task["driver_id"] or (driver and not office)) and details.get("abnormal_sign"):
        raise DriverError("融辉已有异常签收，请办公室核实")
    now = dt.datetime.now(ZONE)
    if publication is None or publication[0]["day"] != str(now.date()):
        publication = load_publication(cur, now, locking=True)
    found = rows(cur, numbers=[no], pool_dial=pool_dial, now=now, publication=publication)
    check(len(found) == 1, "该票不在大祥 S 站派送范围，请核对到货和签收状态")
    row = found[0]
    check(not details.get("signed") or row["signed"], "签收状态已变化，请同步清单")
    check(not details.get("outside_delivery") or row["reviewReason"] or row["signed"], "派送范围已变化，请同步清单")
    check(details.get("abnormal_sign") == row["abnormalSign"], "签收状态已变化，请同步清单")
    if not task["driver_id"]:
        check(row["claimable"], publication[0]["message"] or "该票不在本次可接单清单，请同步")
    elif driver and not office:
        check(not row["reviewReason"], row["reviewReason"] or "请办公室核实")
    check(row["version"] == revision and task["driver_id"] == row["driverId"]
          and row["proofId"] == task["proof_id"] and row["claimedDay"] == str(task["claimed_day"] or "")
          and (row["signed"] or row["handover"] == task["handover"]))
    return row


def ensure_not_publishing(cur, no):
    # Caller has locked driver_tasks. The worker takes the same lock before changing a report to sending.
    cur.execute("""SELECT p.event_id FROM driver_problem_reports p JOIN driver_events e ON p.event_id=e.id
                WHERE e.tracking_number=%s AND p.state='sending' LIMIT 1 FOR UPDATE""", (no,))
    if cur.fetchone():
        raise DriverError("正在核实融辉问题件，请稍后再操作", code="PROBLEM_BUSY")


def assign(cur, row, target):
    if target:
        check(row["dispatchable"], "该票不在本次可派送清单，请同步")
    ensure_not_publishing(cur, row["no"])
    check(not row["proof"] and row["print"] not in BUSY, "已签收、已交照片或正在打印，不能改派")
    cur.execute(
        """UPDATE driver_tasks SET driver_id=%s,revision=revision+1,partial_claim=%s,
        issue='',checked_at=NULL,estimate=NULL,calculated_at=NULL,scan_claim_id=NULL,claimed_day=%s,delivery_progress='',
        seen_at=NULL,handover='',handover_reason='',signed_day=NULL WHERE tracking_number=%s""",
        (target, bool(target and not complete(row)), dt.datetime.now(ZONE).date() if target else None, row["no"]),
    )
