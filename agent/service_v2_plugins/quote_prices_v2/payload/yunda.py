"""Yunda's logged-in waybill-page quote protocol (verified 2026-10-12).

Only calculation endpoints are used. The fresh page supplies account context and
ordinary-shipment defaults; no waybill is created and no old quote is reused.
"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_DOWN
from html.parser import HTMLParser

if __package__:
    from .common import QuoteError, money
else:
    from common import QuoteError, money


FORM_FIELDS = tuple("""
CreatedDotCode SenderDistributionCode current_time ProductType PaymentType
GoodsType ServiceType ShippingMethods LogisticsId ItemTotalNumber Freight
ShippingType NoElevator ShippingFloor InsuredAmount DeliversReturn VipService
IsCod CollectionMoney ReturnClass WarehouseCode ExtendField6 IsPreferential
IsDiscount CrmCustomerId InGoodsType CheckHeavyWeight CheckFixedCost CheckSafeArrive
LongestSideLength UnpackWoodenBoxNum UnpackBracketNum ClassificationPlacementNum
UnpackingCountingNum IsUnpacking RepaymentPrescription IsHomeDecoration
IsFoldableBox FoldableBoxNumber OrderSource CheckBulkCargo SignType
DeliversSms1 DeliversSms2 DispatchSms IsSendMsg Del
""".split())
SMS_FIELDS = ("DeliversSms1", "DeliversSms2", "DispatchSms", "IsSendMsg", "IsCod")
LOCAL_ONLY = {"SignType", "Del", *SMS_FIELDS} - {"IsCod"}


class _Page(HTMLParser):
    """Read only the observed quote fields, never authentication/form secrets."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.fields = {}
        self.options = {}
        self._select = None
        self._option = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        name = attrs.get("name")
        if tag == "input" and name in FORM_FIELDS:
            value = attrs.get("value", "")
            if name in self.fields and self.fields[name] != value:
                raise QuoteError("韵达原页报价字段存在歧义")
            self.fields[name] = value
        elif tag == "select":
            self._select = name if name in FORM_FIELDS else None
            if self._select:
                self.options[self._select] = []
        elif tag == "option" and self._select:
            self._option = {
                "value": attrs.get("value", ""), "text": "",
                "selected": "selected" in attrs,
            }

    def handle_data(self, data):
        if self._option is not None:
            self._option["text"] += data

    def handle_endtag(self, tag):
        if tag == "option" and self._option is not None:
            self.options[self._select].append(self._option)
            self._option = None
        elif tag == "select" and self._select:
            options = self.options[self._select]
            selected = [option for option in options if option["selected"]]
            if len(selected) > 1 or not options:
                raise QuoteError("韵达原页报价选项存在歧义")
            self.fields[self._select] = (selected or options)[0]["value"]
            self._select = None

    def option(self, name, label):
        values = [x["value"] for x in self.options.get(name, []) if x["text"].strip() == label]
        if len(values) != 1 or not values[0]:
            raise QuoteError(f"韵达原页缺少唯一的{label}选项")
        return values[0]


def _scalar(value, label, *, blank=False):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise QuoteError(f"韵达{label}字段无效")
    text = str(value).strip()
    if not blank and (not text or "redacted" in text.lower()):
        raise QuoteError(f"韵达缺少{label}")
    return text


def _context(html):
    page = _Page()
    page.feed(html)
    missing = set(FORM_FIELDS) - page.fields.keys()
    if missing:
        raise QuoteError("韵达原页报价字段不完整")
    form = dict(page.fields)
    # ini_set() selects normal goods; other selections retain this fresh page's defaults.
    form["GoodsType"] = page.option("GoodsType", "正常货物")
    for field in ("CreatedDotCode", "SenderDistributionCode", "current_time", "ProductType", "PaymentType"):
        _scalar(form[field], field)
    codes = set(re.findall(r'\b(?:var|let|const)\s+CreatedByCode\s*=\s*[\'"]([^\'"]*)[\'"]', html))
    if len(codes) != 1:
        raise QuoteError("韵达原页缺少唯一的开单身份")
    form["CreatedByCode"] = _scalar(codes.pop(), "开单身份")
    # The page can force surcharge rows visible regardless of settlement weight.
    switches = set(re.findall(
        r"""\b(?:var|let|const)\s+\$ShowSurchargeSpecialArea\s*=\s*['"]([01])['"]""", html))
    page.show_surcharge = switches.pop() if len(switches) == 1 else None
    page.thresholds = {}
    for name in ("$BubbleRatio", "$HeavyMinWeight"):
        values = set(re.findall(
            r"\b(?:var|let|const)\s+" + re.escape(name) + r"\s*=\s*['\"]([0-9.]+)['\"]", html,
        ))
        if len(values) != 1:
            raise QuoteError("韵达原页缺少大货计费阈值")
        page.thresholds[name] = money(values.pop())
    # Quote-only calls must start with a fresh empty waybill and ordinary options.
    if form["LogisticsId"] or form["CrmCustomerId"]:
        raise QuoteError("韵达原页不是空白报价上下文")
    for name in ("CheckHeavyWeight", "CheckFixedCost", "CheckSafeArrive", "CheckBulkCargo", *SMS_FIELDS):
        if form[name] not in {"0", "1", "2"}:
            raise QuoteError("韵达原页报价开关无效")
    form.update({
        "LogisticsId": "0", "PageType": "1", "PageName": "WaybillEntry",
        "ThirdCategory": "", "InstallPiece": "", "ReplaceId": "",
        "SenderTown": "", "SenderMustSend": "",
    })
    return page, form


def _success(response, label):
    if not isinstance(response, dict) or str(response.get("info")) != "1":
        # Keep the platform's own reason (e.g. 请填写完整的省|自治区|直辖市) when it gives one.
        reason = response.get("data") if isinstance(response, dict) else None
        reason = reason.strip() if isinstance(reason, str) and reason.strip() and len(reason) <= 200 else ""
        raise QuoteError(f"韵达{label}失败：{reason}" if reason
                         else f"韵达{label}失败，请核对完整省市区地址及账号可用范围")
    return response


def _region_names(value):
    return [value.strip()] if isinstance(value, str) and value.strip() else []


def _full_address(client, address):
    """Complete a missing province/city/district the way the entry page's 解析地址 does.

    2026-12-02: 韵达's site matcher rejects an address without its province
    ("请填写完整的省|自治区|直辖市") while 融辉/百世 accept it. The page's own
    getAddressAnalysis (收方, IsSend=1) returns the region names, so the missing
    leading parts are prepended and the user's own wording is kept. Returns the
    address to query and whether it was completed.
    """
    try:
        result = client.request("yunda_analysis", {"IsSend": "1", "AddressInfo": address})
    except QuoteError:
        return address, False
    data = result.get("data") if isinstance(result, dict) and str(result.get("info")) == "1" else None
    if not isinstance(data, dict):
        return address, False
    names = [
        _region_names(data.get(key))
        for key in ("Buyer_Province_Name", "Buyer_City_Name", "Buyer_Area_Name")
    ]
    if not all(names):
        return address, False
    names = [items[0] for items in names]

    # Full names first, so 吉林市… is completed to 吉林省吉林市… instead of being
    # mistaken for the short province name; short names (广东广州…) only after that.
    for shorten in (False, True):
        for index, name in enumerate(names):
            if shorten:
                name = re.sub(r"(省|市|自治区|特别行政区|壮族|回族|维吾尔)+$", "", name)
            if name and address.startswith(name):
                return ("".join(names[:index]) + address, index > 0)
    return address, False


def _detail_text(value):
    if value is None or value == "":
        return "无数据"
    if not isinstance(value, str):
        return "无数据（平台字段格式异常）"
    return value.strip() or "无数据"


def _site_details(row):
    # The live entry page displays these fields from the address matcher.
    details = [
        f"{label}：{_detail_text(row.get(field))}"
        for label, field in (
            ("匹配网点", "target_center"), ("网点地址", "SiteAddress"),
            ("查件电话", "qry_phone"), ("客服电话", "cxdh"),
            ("派送范围", "remark"), ("特殊区域", "special_range"),
        )
    ]
    for label, field in (
        ("业务电话", "sale_phone"), ("经理电话", "site_manager_phone"),
        ("目的分拨", "business_center"), ("覆盖类型", "CoverageName"),
        ("派送情况", "SendMsg"), ("乡镇派送说明", "TownMsg"),
        ("服务限制", "servicemsg"), ("重量限制", "LimitingMsg"),
        ("特殊区域提示", "SpecialAreaMsg"), ("大票货服务范围", "ServiceScope"),
        ("派送时效", "deliverprescription"),
    ):
        if row.get(field) not in (None, ""):
            details.append(f"{label}：{_detail_text(row[field])}")
    areas = row.get("SpecialArea")
    if areas not in (None, {}, []):
        if not isinstance(areas, dict):
            details.append("特殊区域参考：无数据（平台字段格式异常）")
        else:
            # The page lists every candidate and highlights nonzero Similarity.
            # A candidate is not evidence that this address is in that area.
            for name, area in areas.items():
                if not isinstance(area, dict):
                    details.append("特殊区域参考：无数据（平台字段格式异常）")
                    continue
                details.append(
                    f"特殊区域参考：{_detail_text(name)}"
                    f"（平台相似度：{_detail_text(area.get('Similarity'))}）；"
                    f"说明：{_detail_text(area.get('remark'))}"
                )
    return details


def _match_details(matches):
    groups = []
    for delivery, match in matches:
        if not match:
            continue
        same = next((group for group in groups if (
            match["code"] and all(match.get(k) == group[1].get(k) for k in ("code", "site_name", "details", "notice"))
        )), None)
        if same is None:
            groups.append(([delivery], match))
        else:
            same[0].append(delivery)
    details = []
    for deliveries, match in groups:
        first, *rest = match["details"]
        details.extend(["/".join(deliveries) + first, *rest])
    return details


def _notice_details(matches):
    notices = {}
    for delivery, match in matches:
        if match.get("notice"):
            notices.setdefault(match["notice"], []).append(delivery)
    return [f"{'/'.join(modes)}原页弹窗提示：{text}" for text, modes in notices.items()]


def _address(client, form, request, mode, match):
    body = {
        "BuyerProvince": "", "BuyerCity": "", "BuyerArea": "",
        "CreatedDotCode": form["CreatedDotCode"], "IsCod": form["IsCod"],
        "PaymentType": form["PaymentType"], "ServiceType": mode,
        "GetIsProvinceSite": "1", "IsOrderAddress": "1", "LogisticsId": "",
        "IsInternational": "0", "OrderSource": form["OrderSource"],
        "SplitWord": "1", "BuyerAddress": request["address"], "SettleNumber": form["Del"],
    }
    result = _success(client.request("yunda_address", body), "地址识别")
    data = result.get("data")
    rows = list(data.values()) if isinstance(data, dict) else data
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        raise QuoteError("韵达地址未匹配唯一目的网点，请补充完整地址")
    row = rows[0]
    # Retain this exact mode's matched site even when its service is restricted.
    match.update({
        "code": str(row["target_center_code"]) if isinstance(row.get("target_center_code"), (str, int))
        and not isinstance(row.get("target_center_code"), bool) else "",
        "site_name": row["target_center"].strip() if isinstance(row.get("target_center"), str) else "",
        "details": _site_details(row),
        "areas": row.get("SpecialArea"), "threshold": row.get("WeightSurcharge"),
    })
    # Original page (read 2026-11-15): info=2 alerts servicemsg (e.g. Hainan
    # sea-freight goods notice) and still fills the site, so quoting continues and
    # the alert is surfaced first. Other values (3 no site, 4/5 payment/COD,
    # 6 closed line) stop or need input on the page.
    info = str(row.get("info"))
    reason = row.get("servicemsg").strip() if isinstance(row.get("servicemsg"), str) else ""
    if info == "2" and reason:
        match["notice"] = reason
        match["details"] = [line for line in match["details"] if line != f"服务限制：{reason}"]
    if info not in {"0", "1", "2"}:
        raise QuoteError(f"韵达目的网点不可直接开单：{reason or '平台未说明原因'}，请在原页核实")
    code = _scalar(row.get("target_center_code"), "目的网点")
    if code in {"BA", "OR", "RF", "AE", "AY"}:
        raise QuoteError("韵达地址属于盲区、超区或不可报价范围")
    if mode == "111" and str(row.get("Coverage")) == "4":
        raise QuoteError("韵达该地址仅支持自提")
    updates = {"BuyerDestinationDotCode": code}
    for dest, source in (
        ("BuyerProvince", "BuyerProvinceCode"), ("BuyerCity", "BuyerCityCode"),
        ("BuyerArea", "BuyerAreaCode"), ("DestinationDotScope", "business_center_code"),
    ):
        updates[dest] = _scalar(row.get(source), source)
    for dest, source in (("BuyerTown", "TownCode"), ("ExtendField6", "IsMustSend"), ("SpecialAreaCode", "SpecialAreaCode")):
        updates[dest] = _scalar(row.get(source), source, blank=True)
    # GisAssignment strips the exact region returned by the current address query.
    short = request["address"].strip()
    for field in ("BuyerProvince", "BuyerCity", "BuyerArea"):
        region = _scalar(row.get(field), field)
        if short.startswith(region):
            short = short[len(region):]
    if not short:
        raise QuoteError("韵达缺少省市区以外的详细地址")
    updates["BuyerAddress"] = short
    return updates


def _page_number(value):
    return format(money(value).quantize(Decimal("0.01"), rounding=ROUND_DOWN), "f")


def _amount(response, form):
    result = _success(response, "费用计算")
    data = result.get("data")
    if not isinstance(data, dict) or str(result.get("lb")) not in {"1", "2"}:
        raise QuoteError("韵达报价缺少费用层级")
    key = "CostTotal" if str(result["lb"]) == "2" else "DotCostTotal"
    total = money(data.get(key))
    message = sum((Decimal("0.05") for name in SMS_FIELDS if form[name] == "1"), Decimal(0))
    # The page adds JavaScript Numbers, then getFloatStr_1 truncates two places.
    return _page_number(str(float(total) + float(message)))


def _surcharge_notice(match, show_all, measured):
    """Mirror specialRange + maxWeight visibility, never assess money or exemption."""
    site_details = [line for line in match["details"] if not line.startswith("特殊区域提示：")]
    result = {"scope": "unverified", "site": match["site_name"], "site_details": site_details, "lines": []}
    areas = match["areas"]
    if areas is None:
        return result
    if areas == []:
        areas = {}
    if not isinstance(areas, dict):
        return result
    lines = []
    for name, item in areas.items():
        if not isinstance(item, dict) or str(item.get("charge_type")) not in {"0", "1"}:
            return result
        if str(item["charge_type"]) != "1":
            continue
        if str(item.get("is_limit_length_weight")) != "1" and show_all != "1":
            if show_all is None or match["threshold"] in (None, ""):
                return result
            try:
                if measured <= money(match["threshold"]):
                    continue
            except QuoteError:
                return result
        if not isinstance(name, str) or not name.strip() or not isinstance(item.get("remark"), str):
            return result
        lines.append(name + "　" + item["remark"])
    return {**result, "scope": "ticket", "lines": lines}


def _rated_form(client, page, base, request, delivery, match):
    form = dict(base)
    form["ServiceType"] = page.option("ServiceType", delivery)
    form["ShippingMethods"] = page.option("ShippingMethods", "送货") if delivery == "派送" else ""
    form.update(_address(client, form, request, form["ServiceType"], match))
    gross, volume = money(request["weight"]), money(request["volume"])
    ratio = page.thresholds["$BubbleRatio"]
    heavy = (
        ratio != 0 and gross > volume * Decimal(1000000) / ratio
        and gross > page.thresholds["$HeavyMinWeight"]
    )
    return form, gross, heavy


def _quote_mode(client, page, base, request, delivery, match):
    """The 一口价 quote for one delivery way, and the non-一口价 price as a detail line.

    2026-11-17 user decision: show both, 一口价 first. The non-一口价 price is a detail, not a quote,
    so the Console comparison (cheapest quote per way) still uses 一口价.
    """
    form, gross, heavy = _rated_form(client, page, base, request, delivery, match)
    fixed_error = None
    try:
        amount, measured = _price(client, form, request, gross, heavy=heavy, fixed=True)
        match["delivery_notice"] = _surcharge_notice(match, page.show_surcharge, measured)
    except QuoteError as exc:
        fixed_error = exc
    try:
        other = f"{_price(client, form, request, gross, heavy=heavy, fixed=False)[0]}元"
    except QuoteError as exc:
        other = f"无报价（{exc}）"
    other_line = f"韵达{delivery}（非一口价）：{other}"
    if fixed_error is not None:
        raise QuoteError(str(fixed_error), details=[other_line])
    quote = {"label": f"韵达{delivery}（一口价）", "amount": amount, "delivery_method": delivery}
    if match["site_name"]:
        quote["site_name"] = match["site_name"]
    options = "韵重货＋一口价" if heavy else "仅一口价（韵重货不适用）"
    return quote, f"韵达{delivery}报价选项：{options}", other_line


def _price(client, base_form, request, gross, *, heavy, fixed, breakdown=None):
    """One price with the page's product options: 一口价 ticked or not, 韵重货 when the page allows it."""
    form = dict(base_form)
    # Selecting fixed/heavy clears bulk on the page and recalculates weight.
    # The weight and price requests must use the same requested product options.
    form.update(
        GrossWeight=request["weight"], Volume=request["volume"],
        CheckFixedCost="1" if fixed else "0", CheckHeavyWeight="1" if heavy else "0", CheckBulkCargo="0",
    )
    weight = _success(client.request("yunda_weight", {
        "current_time": form["current_time"], "vol": request["volume"],
        **{key: form[key] for key in (
            "CrmCustomerId", "CreatedDotCode", "BuyerDestinationDotCode", "ProductType",
            "InGoodsType", "GrossWeight", "BuyerCity", "SignType", "CheckBulkCargo",
            "CheckFixedCost", "CheckHeavyWeight",
        )},
        "LogisticsId": "",
    }), "计费重量计算")
    for field in ("data", "Tfr", "Del"):
        money(weight.get(field))
    bulk = _scalar(weight.get("CheckBulkCargo"), "大票货开关")
    if bulk not in {"0", "1", "2"}:
        raise QuoteError("韵达计费重量返回的开关无效")
    if bulk == "1":
        raise QuoteError("平台计重结果要求大票货，无法按" + ("一口价" if fixed else "非一口价") + "报价，请在原页核实")
    form["SettlementTotalNumber"] = _page_number(max(gross, money(weight["data"])))
    if money(form["SettlementTotalNumber"]) <= 0:
        raise QuoteError("韵达计费重量不足原页最小精度")
    insured = _success(client.request("yunda_insured", {
        "GoodsType": form["GoodsType"], "SettlementTotalNumber": form["SettlementTotalNumber"],
    }), "保价范围查询").get("data")
    if not isinstance(insured, dict):
        raise QuoteError("韵达保价范围缺失")
    minimum, maximum = money(insured.get("MIN")), money(insured.get("MAX"))
    if minimum > maximum:
        raise QuoteError("韵达保价范围无效")
    if not minimum <= money(form["InsuredAmount"]) <= maximum:
        form["InsuredAmount"] = format(minimum, "f")
    result = client.request("yunda_price", {key: value for key, value in form.items() if key not in LOCAL_ONLY})
    total = _amount(result, form)
    if breakdown is not None:
        # Display only components actually returned at the total's own level.
        # The carrier total is authoritative. Components need not sum to it.
        prefix = "" if str(result["lb"]) == "2" else "Dot"
        for key, label in _FEE_LABELS.items():
            raw = result["data"].get(prefix + key)
            if raw not in (None, ""):
                breakdown.append(f"{label} ¥{money(raw):f}")
    return total, max(gross, money(weight["data"]))


_FEE_LABELS = {
    "TransferCost": "中转费", "OperateCost": "操作费", "SubOrderCost": "子单费", "SendCost": "收派费",
    "InsuredCost": "保险费", "InStationCharge": "进港服务费", "ScanCost": "韵心达服务费",
    "UnloadFreight": "卸车服务费", "UpstairsCost": "上楼费", "TownSendCost": "乡镇派费",
    "HeavyGoodsCost": "重货服务费",
}


def _recheck(client, page, base, request):
    # One blank waybill. No manual freight, recipient identity, phone or bill number.
    if (base["ProductType"] != page.option("ProductType", "标准快运")
            or base["PaymentType"] != page.option("PaymentType", "现金")
            or base["IsCod"] == "1" or base["DeliversReturn"] == "1"):
        raise QuoteError("韵达原页不符合普通现付、无回单的复核条件")
    delivery = request["yunda_delivery"]
    match, breakdown = {}, []
    form, gross, heavy = _rated_form(client, page, base, request, delivery, match)
    form["ItemTotalNumber"] = str(request["yunda_pieces"])
    amount, measured = _price(client, form, request, gross, heavy=heavy, fixed=True, breakdown=breakdown)
    notice = _surcharge_notice(match, page.show_surcharge, measured)
    if not match["site_name"] or notice["scope"] != "ticket":
        raise QuoteError("韵达此次网点或加收条件未能核实")
    if match.get("notice"):
        notice["lines"].insert(0, match["notice"])
    row = {"label": f"韵达{delivery}（一口价）", "amount": amount, "delivery_method": delivery,
           "site_name": match["site_name"], "chargeable_weight": _page_number(measured),
           "pieces": request["yunda_pieces"]}
    return {"quotes": [row], "details": breakdown, "delivery_notices": {delivery: notice}}


def quote(client, request):
    page, base = _context(client.request("yunda_entry", text=True))
    address, completed = _full_address(client, request["address"])
    request = {**request, "address": address}
    if "yunda_pieces" in request:
        return _recheck(client, page, base, request)
    quotes, warnings, matches, option_details, other_prices = [], [], [], [], []
    for delivery in ("自提", "派送"):
        match = {}
        matches.append((delivery, match))
        try:
            mode_quote, mode_options, other_line = _quote_mode(client, page, base, request, delivery, match)
            quotes.append(mode_quote)
            option_details.append(mode_options)
            other_prices.append(other_line)
        except QuoteError as exc:
            warnings.append(f"韵达{delivery}：{exc}")
            other_prices.extend(getattr(exc, "details", None) or [])
    # The non-一口价 prices come right under the 一口价 quotes in the reply.
    details = other_prices + _notice_details(matches) + _match_details(matches) + option_details
    if completed:
        details.insert(0, f"韵达按“{address}”查询（原地址缺省份，已按韵达地址解析补全）")
    if not quotes:
        raise QuoteError("；".join(warnings), details=details)
    result = {"quotes": quotes, "warnings": warnings, "details": details,
              "delivery_notices": {method: m["delivery_notice"] for method, m in matches if "delivery_notice" in m}}
    identities = {(match.get("code"), match.get("site_name")) for _, match in matches}
    if len(identities) == 1:
        code, name = identities.pop()
        if code and name:
            result["site_name"] = name
    return result
