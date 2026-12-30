"""All issue writes and verification reads in this file use an in-memory source."""
from copy import deepcopy
import json

import pytest

from agent.tms_runtime.scripts import customer_service_problem as source


IMAGE = {"platform": "yunda", "file_name": "合成.png", "old_name": "合成.png", "new_name": "saved.png",
         "file_path": "/synthetic/test/saved.png"}
ISSUE = {"ship_no": "123456789", "classes_type": "501", "prob_text": "核对外箱", "site_id": ["12", "45"],
         "attachments": [IMAGE]}
PROFILE = {"orgCode": "test", "websiteCode": "synthetic", "orgType": 2, "orgName": "合成站点",
           "superAdmin": False, "subPrincipal": None}
NEW = {"ship_no": ISSUE["ship_no"], "prob_main_id": 841, "prob_text": ISSUE["prob_text"],
       "created_time": source._yunda_issue_today().isoformat() + " 01:02:03"}
DETAIL = {**NEW, "site_id": PROFILE["orgName"], "prob_type_id": 501, "site": [
    {"problem_main_id": 841, "site_id": 45}, {"problem_main_id": 841, "site_id": 12}],
    "attachment": [{"prob_main_id": 841, "problem_reply_id": None, "is_image": 1, "new_name": "saved.png",
                    "old_name": "合成.png", "attachment_path": IMAGE["file_path"]}]}


class Response:
    def __init__(self, result, status=200):
        self.status_code = status
        self.text = json.dumps(result)
        self.headers = {}
        self.result = result

    def json(self):
        return self.result


class Source:
    def __init__(self):
        self.identities = [PROFILE] * 3
        self.before = {"rows": [], "total": 0}
        self.after = {"rows": [NEW], "total": 1}
        self.detail = deepcopy(DETAIL)
        self.ack = Response({"info": 1})
        self.sent = []

    def get(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        return Response({"code": 200, "details": self.identities.pop(0)})

    def post(self, url, **kwargs):
        assert kwargs["timeout"] > 0
        if url == source.YUNDA_ISSUE_LIST_URL:
            assert kwargs["data"] == {"shipNo[]": ISSUE["ship_no"], "page": 1, "rows": 200}
            return Response(self.after if self.sent else self.before)
        if url == source.YUNDA_ISSUE_SAVE_URL:
            assert kwargs["allow_redirects"] is False
            self.sent.append(kwargs["data"])
            if isinstance(self.ack, Exception):
                raise self.ack
            return self.ack
        assert url == source.YUNDA_QUERY_DETAIL_URL
        assert kwargs["data"] == {"prob_main_id": "841"}
        return Response(self.detail)


def publish(service, **edits):
    return source._yunda_publish(service, {"payload": {**deepcopy(ISSUE), **edits}})


def test_original_form_and_verified_image_and_sites():
    service = Source()
    result = publish(service)
    assert result == {"ok": True, "external_id": "841", "verified": True,
                      "result": {"success": True, "verified_images": 1}}
    assert service.sent == [{
        "ship_no": ISSUE["ship_no"], "classes_type": ISSUE["classes_type"], "prob_text": ISSUE["prob_text"],
        "site_id[]": ["12", "45"], "file_arr[0][file_path]": IMAGE["file_path"],
        "file_arr[0][new_name]": "saved.png", "file_arr[0][old_name]": "合成.png"}]
    assert not service.identities
    assert "saved.png" not in str(result)


@pytest.mark.parametrize("invalid", [
    {"site_id": "12"}, {"site_id": ["12", "12"]}, {"site_id": ["1", "2", "3", "4"]},
    {"site_id": ["12", "x"]}, {"classes_type": "570"}, {"classes_type": "572"},
    {"prob_text": "😀" * 251}, {"ship_no": "12345678"}, {"ship_no": "９" * 9}, {"confirmed": True},
    {"file_arr": [IMAGE]}, {"attachments": [IMAGE, IMAGE]}, {"attachments": [{**IMAGE, "platform": "ronghui"}]},
    {"attachments": [{**IMAGE, "file_path": "/../saved.png"}]},
    {"attachments": [{**IMAGE, "file_path": "https://example.invalid/saved.png"}]},
])
def test_invalid_fields_stop_before_source_request(invalid):
    service = Source()
    with pytest.raises(source.CustomerServiceProblemError):
        publish(service, **invalid)
    assert not service.sent and len(service.identities) == 3


@pytest.mark.parametrize("rows,total,code", [
    ([NEW], 1, "DUPLICATE_PUBLICATION"), ([NEW], 2, "SOURCE_DATA_INVALID"),
    ([{**NEW, "ship_no": "987654321"}], 1, "SOURCE_DATA_INVALID"), ([], None, "SOURCE_DATA_INVALID"),
    ([NEW, NEW], 2, "SOURCE_DATA_INVALID"),
    ([{**NEW, "created_time": None}], 1, "SOURCE_DATA_INVALID"),
    ([{**NEW, "created_time": "2026-02-30"}], 1, "SOURCE_DATA_INVALID"),
])
def test_source_duplicate_or_partial_results_rejected(rows, total, code):
    service = Source()
    service.before = {"rows": rows, "total": total}
    with pytest.raises(source.CustomerServiceProblemError) as error:
        publish(service)
    assert error.value.code == code
    assert not service.sent


@pytest.mark.parametrize("after_write", [False, True])
def test_identity_changed(after_write):
    service = Source()
    service.identities[2 if after_write else 1] = {**PROFILE, "orgCode": "changed"}
    with pytest.raises(source.CustomerServiceProblemError) as error:
        publish(service)
    assert error.value.code == ("WRITE_OUTCOME_UNKNOWN" if after_write else "ACCOUNT_PLATFORM_MISMATCH")
    assert len(service.sent) == int(after_write)


@pytest.mark.parametrize("failure", [
    "timeout", "expired", "boolean", "missing", "multiple", "missing-photo", "other-photo", "wrong-owner",
    "wrong-type", "wrong-waybill", "wrong-notify", "wrong-account", "wrong-text", "wrong-id", "reply-photo",
])
def test_uncertain_publication_is_never_replayed_or_claimed_as_success(failure):
    service = Source()
    if failure == "timeout":
        service.ack = TimeoutError("synthetic-only")
    elif failure == "expired":
        service.ack = Response({"info": 1}, 302)
    elif failure == "boolean":
        service.ack = Response({"info": True})
    elif failure == "missing":
        service.after = service.before
    elif failure == "multiple":
        service.after = {"rows": [NEW, {**NEW, "prob_main_id": 842}], "total": 2}
    elif failure == "missing-photo":
        service.detail["attachment"].clear()
    elif failure == "other-photo":
        service.detail["attachment"][0]["new_name"] = "other.png"
    elif failure == "wrong-owner":
        service.detail["attachment"][0]["prob_main_id"] = 842
    elif failure == "reply-photo":
        service.detail["attachment"][0]["problem_reply_id"] = 2
    elif failure == "wrong-notify":
        service.detail["site"].pop()
    else:
        field = {"wrong-type": "prob_type_id", "wrong-waybill": "ship_no", "wrong-account": "site_id",
                 "wrong-id": "prob_main_id", "wrong-text": "prob_text"}[failure]
        service.detail[field] = "different"
    with pytest.raises(source.CustomerServiceProblemError) as error:
        publish(service)
    assert error.value.code == "WRITE_OUTCOME_UNKNOWN"
    assert "synthetic-only" not in str(error.value)
    assert len(service.sent) == 1


def test_no_image_requires_an_empty_attachment_list():
    service = Source()
    service.detail["attachment"] = []
    assert publish(service, attachments=[])["result"]["verified_images"] == 0
    assert not any(k.startswith("file_arr") for k in service.sent[0])


@pytest.mark.parametrize("mode", ["timeout", "renamed", "invalid_file", "ok"])
def test_yunda_image_upload_has_one_attempt_and_a_scoped_result(mode, tmp_path):
    path = tmp_path / "local-only.png"
    path.write_bytes(b"invalid" if mode == "invalid_file" else b"\x89PNG\r\n\x1a\n" + bytes(24))
    sent = []

    class Upload:
        def post(self, url, **kwargs):
            assert url == source.YUNDA_UPLOAD_URL and kwargs["allow_redirects"] is False
            name, data, mime = kwargs["files"]["file"]
            sent.append((name, mime))
            if mode == "timeout":
                raise TimeoutError
            return Response({"code": 1, "oldName": "wrong.png" if mode == "renamed" else name,
                             "newName": "saved.png", "path": IMAGE["file_path"], "extra": "source-private"})

    params = {"payload": {"purpose": "problem_publish", "file_path": str(path), "file_name": IMAGE["old_name"]}}
    if mode == "ok":
        result = source._upload_yunda_attachment(Upload(), params)
        assert result["attachment"] == IMAGE
        assert "source-private" not in str(result)
    else:
        with pytest.raises(source.CustomerServiceProblemError) as error:
            source._upload_yunda_attachment(Upload(), params)
        assert error.value.code == ("ATTACHMENT_REJECTED" if mode == "invalid_file" else "WRITE_OUTCOME_UNKNOWN")
    assert sent == ([] if mode == "invalid_file" else [(IMAGE["old_name"], "image/png")])
    assert not path.exists()
