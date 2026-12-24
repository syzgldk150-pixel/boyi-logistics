"""Synthetic registration and attachment readback. No network, platform accounts or database."""

import io
import json

import pytest
from PIL import Image

from agent.tms_runtime import driver_problem as adapter
from shared.driver_dispatch import STATION, digest
from shared.problem_write_intents import UnresolvedProblemWrite, problem_target

NO = "R00000006832"
GUID = "example-driver-problem-id"
IMAGE = "/unauth/download/test/image.jpg"


def photo(color="white"):
    output = io.BytesIO()
    Image.new("RGB", (400, 640), color).save(output, "JPEG")
    return output.getvalue()


class Response:
    def __init__(self, payload):
        self.payload = payload
        self.status_code = 200

    def raise_for_status(self):
        assert self.status_code == 200

    def json(self):
        return self.payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, _):
        yield self.payload[:32]
        yield self.payload[32:]


class Intents:
    def __init__(self):
        self.target = None
        self.state = None

    def reserve(self, target):
        if self.target == target and self.state != "NOT_APPLIED":
            raise UnresolvedProblemWrite()
        self.target = target
        self.state = "STARTED"
        return "attempt"

    def settle(self, target, attempt, state):
        assert target == self.target and attempt == "attempt" and self.state == "STARTED"
        self.state = state


class Platform:
    """Wire-level stub of the reviewed Ronghui form and its two independent queries."""

    def __init__(self):
        self.job = dict(
            id=7,
            tracking_number=NO,
            problem_type="联系不上收件人",
            description="示例说明",
            owner_type="客户原因",
            jpeg=photo(),
        )
        self.identity = dict(site_code="S", site_name=STATION, emp_name="示例员工", emp_code="EMP")
        self.bills = [
            dict(
                BILL_CODE=NO,
                REGISTER_SITE_CODE="R",
                REGISTER_SITE="示例登记站",
                SEND_SITE_CODE="P",
                SEND_SITE="示例发货站",
            )
        ]
        self.facts = dict(signed=False, hold=False)
        self.guids = [{"GUID": GUID}]
        self.catalog = [
            {"PROBLEM_NAME": "联系不上收件人", "PROBELM_TYPE": "客户原因"},
            {"PROBLEM_NAME": "客户要求延迟派送", "PROBELM_TYPE": "客户原因"},
            {"PROBLEM_NAME": "少货/分批", "PROBELM_TYPE": "交接异常"},
        ]
        self.catalog_calls = 0
        self.registered = []
        self.intents = Intents()
        self.attachments = []
        self.downloads = []
        self.uploads = []
        self.saves = []
        self.outcome = "success"
        self.upload_result = {"success": True, "data": [{"fileDir": "test/image.jpg", "fileName": "image.jpg"}]}
        self.remote = self.job["jpeg"]

    def register(self, picture, row):
        self.attachments.append(dict(picture))
        self.registered.append(dict(row))

    def get(self, url, **options):
        self.downloads.append(url)
        assert url == adapter.problem.BASE_URL + IMAGE and options["stream"] is True
        assert options["allow_redirects"] is False and 0 < options["timeout"] <= 60
        return Response(self.remote)

    def post(self, url, **options):
        assert 0 < options["timeout"] <= 60
        data = options.get("data")
        if url.endswith("?id=FIND_PROBLEM_REGISTER_LIST"):
            assert options["headers"]["Referer"].endswith("query")
            assert data["BILL_CODE"] == NO and data["LOGIN_SITE_CODE"] == "S"
            return Response(dict(data=self.registered.copy(), total=len(self.registered)))
        assert options["allow_redirects"] is False
        if url.endswith("?id=FIND_PIC_SCAN_BY_BILL_CODE"):
            assert data == {"OUT_GUID": GUID, "PIC_TYPE": "3"}
            return Response(self.attachments)
        assert options["headers"]["Referer"].endswith("form")
        if url.endswith("?id=FIND_BILL_BY_BILL_CODE_NEW"):
            assert data == {"BILL_CODE": NO}
            return Response(self.bills)
        if url.endswith("?id=GET_DISTINCT_PROBLEM_NAME"):
            assert data == {"USE_OBJECT": "网点"}
            self.catalog_calls += 1
            if self.catalog is None:
                raise TimeoutError("synthetic dictionary unavailable")
            return Response(self.catalog)
        if url.endswith("?id=FIND_GUID"):
            return Response(self.guids)
        assert self.intents.state == "STARTED"
        if url == adapter.customer.RONGHUI_UPLOAD_URL:
            self.uploads.append(options["files"]["file"])
            if self.outcome == "upload_timeout":
                raise TimeoutError("synthetic upstream detail")
            return Response(self.upload_result)
        if url == adapter.problem.SAVE_TABLES_URL:
            operations = json.loads(options["files"]["params"][1])
            self.saves.append(operations)
            if self.outcome == "partial":
                self.attachments.append(dict(operations[0]["data"][0]))
            if self.outcome in {"partial", "reject"}:
                return Response({"success": False})
            if self.outcome != "missing":
                self.register(*(operation["data"][0] for operation in operations))
            if self.outcome == "lost_ack":
                raise TimeoutError("synthetic upstream detail")
            return Response({"success": True})
        pytest.fail("Unexpected operation")

    def publish(self, **changes):
        return adapter.publish({**self.job, **changes}, self.intents)

    def verify(self, **changes):
        return adapter.verify({**self.job, **changes})


@pytest.fixture
def platform(monkeypatch):
    site = Platform()
    monkeypatch.setattr(adapter.delivery, "session", lambda: (site, "example"))
    monkeypatch.setattr(adapter.delivery, "query", lambda session, no: site.facts)
    monkeypatch.setattr(adapter.problem, "fetch_login_context", lambda session: site.identity)
    monkeypatch.setattr(adapter.problem, "resolve_problem_page_context", lambda session: {"url": "form"})
    monkeypatch.setattr(adapter.problem, "resolve_registered_problem_query_context", lambda session: {"url": "query"})
    return site


@pytest.mark.parametrize("kind", ["客户要求延迟派送", "联系不上收件人"])
@pytest.mark.parametrize("outcome", ["success", "lost_ack"])
def test_exact_form_one_write_two_readbacks_and_replay(platform, kind, outcome):
    site = platform
    site.outcome = outcome
    site.job.update(problem_type=kind)
    first = site.publish()
    assert first["state"] == "verified" and first["verified"] and first["guid"] == GUID
    assert site.uploads == [("call.jpg", site.job["jpeg"], "image/jpeg")]
    assert len(site.downloads) == 1
    (operations,) = site.saves
    assert [item["operationKey"] for item in operations] == ["TAB_PIC_SCAN_ADD", "TAB_PROBLEM_ADD"]
    image, registration = [op["data"][0] for op in operations]
    assert registration["TYPE"] == kind and registration["OWNER_PROBELM_TYPE"] == "客户原因"
    assert registration["PROBLEM_CAUSE"] == site.job["description"]
    assert image["BILL_CODE"] == registration["BILL_CODE"] == NO
    assert image["OUT_GUID"] == registration["GUID"] == GUID
    assert image["SAVE_POS"] == IMAGE and image["PIC_TYPE"] == 3 and image["SCAN_SITE"] == STATION
    assert registration["SEND_SITE"] == "示例登记站" and registration["SEND_SITE_CODE"] == "R"
    assert site.intents.target == problem_target(
        "S",
        dict(
            bill_code=NO,
            problem_type=kind,
            problem_owner_type="客户原因",
            problem_cause_sha256=digest(site.job["description"]),
        ),
    )
    assert site.intents.state == "VERIFIED"
    site.facts["signed"] = True
    site.catalog = None
    assert site.verify(guid=GUID) == site.verify() == site.publish(id=12) == first
    assert site.catalog_calls == 1
    assert len(site.uploads) == len(site.saves) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"problem_type": "开单为自提件"},
        {"owner_type": "  "},
        {"description": ""},
        {"tracking_number": NO + "0001"},
        {"tracking_number": "H00000000001"},
        {"jpeg": b""},
        {"jpeg": b"not an image"},
    ],
)
def test_bad_request_never_writes(platform, changes):
    assert platform.publish(**changes)["state"] == "failed"
    assert not platform.uploads and not platform.saves and not platform.intents.target


@pytest.mark.parametrize(
    "case",
    [
        "signed",
        "held",
        "unknown_release",
        "wrong_site",
        "wrong_bill",
        "two_bills",
        "duplicate_guid",
        "self_notice",
        "missing_site_name",
        "missing_register_site",
        "incomplete_identity",
    ],
)
def test_ambiguous_or_changed_dispatch_never_writes(platform, case):
    site = platform
    if case == "signed":
        site.facts["signed"] = True
    if case == "held":
        site.facts["hold"] = True
    if case == "unknown_release":
        site.facts["hold"] = None
    if case == "wrong_site":
        site.identity["site_name"] = "其他站"
    if case == "wrong_bill":
        site.bills[0]["BILL_CODE"] = "R00000005076"
    if case == "two_bills":
        site.bills *= 2
    if case == "duplicate_guid":
        site.guids *= 2
    if case == "self_notice":
        site.bills[0].update(REGISTER_SITE_CODE="S", DISPATCH_SITE_CODE="S", DISPATCH_SITE=STATION)
    if case == "missing_site_name":
        del site.bills[0]["REGISTER_SITE"]
    if case == "missing_register_site":
        del site.bills[0]["REGISTER_SITE_CODE"], site.bills[0]["REGISTER_SITE"]
    if case == "incomplete_identity":
        del site.identity["emp_code"]
    assert site.publish()["state"] == "failed"
    assert not site.uploads and not site.saves and not site.intents.target


def test_notice_changes_to_dispatch_site_when_sender_is_here(platform):
    platform.bills[0].update(SEND_SITE_CODE="S", SEND_SITE=STATION, DISPATCH_SITE_CODE="D", DISPATCH_SITE="示例派站")
    assert platform.publish()["verified"]
    assert platform.registered[0]["SEND_SITE_CODE"] == "D"


@pytest.mark.parametrize(
    "case",
    [
        "wrong_notice",
        "wrong_type",
        "wrong_text",
        "wrong_owner",
        "ambiguous",
        "missing",
        "wrong_picture",
        "changed_bytes",
        "wrong_guid",
        "wrong_bill",
        "other_host",
        "traversal",
    ],
)
def test_registration_and_attachment_must_both_match_on_readback(platform, case):
    site = platform
    assert site.publish()["verified"]
    entry, image = site.registered[0], site.attachments[0]
    if case == "wrong_notice":
        entry["SEND_SITE_CODE"] = "other"
    if case == "wrong_type":
        entry["TYPE"] = "客户要求延迟派送"
    if case == "wrong_text":
        entry["PROBLEM_CAUSE"] = "另一条说明"
    if case == "wrong_owner":
        entry["OWNER_PROBELM_TYPE"] = "其他归属"
    if case == "ambiguous":
        site.registered *= 2
    if case == "missing":
        site.attachments.clear()
    if case == "wrong_picture":
        image["PIC_TYPE"] = 4
    if case == "changed_bytes":
        site.remote = photo("black")
    if case == "wrong_guid":
        image["OUT_GUID"] = "other"
    if case == "wrong_bill":
        image["BILL_CODE"] = "R00000005076"
    if case == "other_host":
        image["SAVE_POS"] = "https://example.invalid" + IMAGE
    if case == "traversal":
        image["SAVE_POS"] = "/unauth/download/%2e%2e/payload"
    result = site.verify(guid=GUID)
    assert result["state"] == "unknown" and not result["verified"]
    if case == "changed_bytes":
        assert "压缩" in result["reason"]
    else:
        assert len(site.downloads) == 1
    assert not site.publish(guid=GUID)["verified"]
    assert len(site.uploads) == len(site.saves) == 1


@pytest.mark.parametrize("outcome", ["missing", "upload_timeout", "bad_attachment", "incomplete_upload"])
def test_unknown_write_never_repeats(platform, outcome):
    site = platform
    site.outcome = outcome
    if outcome == "bad_attachment":
        site.remote = photo("blue")
    if outcome == "incomplete_upload":
        site.upload_result["data"] *= 2
    result = site.publish()
    assert result["state"] == "unknown" and not result["verified"] and result["guid"] == GUID
    assert "synthetic upstream detail" not in result["reason"]
    assert site.intents.state == "STARTED"
    assert not site.publish()["verified"] and not site.verify()["verified"]
    assert len(site.uploads) == 1 and len(site.saves) == int(outcome in {"missing", "bad_attachment"})


def test_rejection_with_partial_attachment_never_releases_intent(platform):
    platform.outcome = "partial"
    assert platform.publish()["state"] == "unknown"
    assert platform.intents.state == "STARTED"
    assert platform.publish()["state"] == "unknown"
    assert len(platform.saves) == len(platform.uploads) == 1


def test_existing_kind_with_whitespace_does_not_bypass_duplicate_check(platform):
    assert platform.publish()["verified"]
    platform.registered[0]["TYPE"] += " "
    platform.intents = Intents()
    assert platform.publish(description="另一说明")["state"] == "unknown"
    assert not platform.intents.target and len(platform.uploads) == len(platform.saves) == 1


def test_ambiguous_count_on_master_lookup_stops_before_upload(platform):
    platform.bills = {"data": platform.bills, "total": 2}
    assert platform.publish()["state"] == "failed"
    assert not platform.intents.target and not platform.uploads


def test_known_rejection_distinct_from_uncertain_result(platform):
    platform.outcome = "reject"
    result = platform.publish()
    assert result["state"] == "failed" and not result["verified"]
    assert platform.intents.state == "NOT_APPLIED"
    assert len(platform.saves) == 1


def test_read_only_lookup_does_not_create_missing_records(platform):
    assert not platform.verify()["verified"]
    assert not platform.verify(guid=GUID)["verified"]
    assert not platform.publish(guid=GUID)["verified"]
    assert not platform.uploads and not platform.saves and not platform.intents.target


def test_same_type_with_changed_description_or_image_is_not_a_new_registration(platform):
    site = platform
    assert site.publish()["verified"]
    site.intents = Intents()
    for changes in (dict(description="另一说明"), dict(jpeg=photo("blue")), dict(owner_type="其他归属")):
        assert site.publish(**changes)["state"] == "unknown"
    assert not site.intents.target and len(site.uploads) == len(site.saves) == 1


def test_original_picture_grid_may_have_only_type_path_and_file_name(platform):
    assert platform.publish()["verified"]
    shot = platform.attachments[0]
    platform.attachments = [{key: shot[key] for key in ("SAVE_POS", "PIC_TYPE", "FILE_NAME")}]
    assert platform.verify()["verified"]
    del platform.attachments[0]["PIC_TYPE"]
    assert not platform.verify()["verified"]
    assert len(platform.saves) == len(platform.uploads) == 1


@pytest.mark.parametrize(
    "case",
    [
        "offline",
        "empty",
        "unrelated",
        "duplicate",
        "different_owner",
        "changed_job",
        "both_changed",
        "wrong_spelling",
        "malformed",
        "truncated",
        "source_error",
        "missing_type",
        "ambiguous_whitespace",
    ],
)
def test_problem_catalog_must_match_exactly_before_reservation_and_upload(platform, case):
    site = platform
    kinds = site.catalog
    if case == "offline":
        site.catalog = None
    elif case == "empty":
        site.catalog = []
    elif case == "unrelated":
        site.catalog = kinds[1:]
    elif case in {"duplicate", "ambiguous_whitespace"}:
        duplicate = dict(kinds[0])
        if case == "ambiguous_whitespace":
            duplicate["PROBLEM_NAME"] += " "
        kinds.append(duplicate)
    elif case in {"different_owner", "changed_job", "both_changed"}:
        if case != "changed_job":
            kinds[0]["PROBELM_TYPE"] = "其他归属"
        if case != "different_owner":
            site.job["owner_type"] = "其他归属"
    elif case == "wrong_spelling":
        kinds[0]["PROBLEM_TYPE"] = kinds[0].pop("PROBELM_TYPE")
    elif case == "malformed":
        kinds.append(None)
    elif case == "truncated":
        site.catalog = {"data": kinds, "total": len(kinds) + 1}
    elif case == "source_error":
        site.catalog = {"success": False, "data": kinds}
    elif case == "missing_type":
        del kinds[0]["PROBLEM_NAME"]
    result = site.publish()
    assert not result["verified"] and result["state"] == "failed" and result["reason"]
    assert site.catalog_calls == 1 and not site.intents.target
    assert not site.uploads and not site.saves


def test_every_new_write_reads_current_catalog_after_a_rejection(platform):
    platform.outcome = "reject"
    assert platform.publish()["state"] == "failed"
    platform.outcome = "success"
    platform.catalog[0]["PROBELM_TYPE"] = "其他归属"
    assert platform.publish()["state"] == "failed"
    assert platform.catalog_calls == 2 and len(platform.uploads) == len(platform.saves) == 1
