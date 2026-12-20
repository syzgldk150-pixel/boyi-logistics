"""The portable edition must not accept a call when retrieval is unavailable."""

import io
import json
import queue
import threading
import time
from contextlib import closing, nullcontext
from email.message import Message
from unittest.mock import Mock

import pytest

import workstation
from workstation import lab, lab_link, maxkb, session, loopback
from workstation.lab_link import LabLink
from workstation.maxkb import Book, LabError, MaxKB


VERSION = "a" * 32
REF = "b" * 32
QUESTION = "提货地址在哪里"
KB = "cccccccc-cccc-cccc-cccc-cccccccccccc"
QUERY = "提货地址"
BOOK = "BOOK " + json.dumps({"version": VERSION, "items": [{"question": QUESTION, "ref": REF}]})
REQUEST = "SEARCH " + json.dumps({"version": VERSION, "id": "e" * 32, "query": QUERY})
TAG = "d" * 16
NUMBER = "13" + "0" * 9


def hit():
    citation = {"knowledge_id": KB, "paragraph_id": "para", "document_id": "doc"}
    return {
        **citation,
        "content": "问：" + QUESTION,
        "title": " BOYI-" + VERSION + "-" + REF,
        "citation": citation,
        "similarity": 0.8,
    }


@pytest.fixture(autouse=True)
def lab_environment(monkeypatch):
    monkeypatch.setenv("BOYI_AI_LAB", "1")
    monkeypatch.setattr(maxkb, "free_memory", lambda: maxkb.MIN_FREE)


class Ws:
    def __init__(self):
        self.incoming = queue.Queue()
        self.sent = queue.Queue()
        self.incoming.put(BOOK)
        self.incoming.put("KBOK " + VERSION)
        self.closed = False

    def send(self, frame):
        if frame == "PING":
            self.incoming.put("PONG")
        else:
            self.sent.put(frame)

    def recv(self, timeout):
        message = self.incoming.get(timeout=timeout)
        if self.closed:
            raise ConnectionError()
        return message

    def close(self):
        self.closed = True
        self.incoming.put(None)


@pytest.fixture
def backend(monkeypatch):
    ws = Ws()
    client = Mock()
    client.query.return_value = [hit()]
    monkeypatch.setattr(maxkb.MaxKB, "load", lambda: client)
    monkeypatch.setattr(lab_link, "join", Mock(return_value=ws))
    return ws, client


def wait_until(test):
    until = time.monotonic() + 1
    while not test():
        assert time.monotonic() < until
        time.sleep(0.005)


def test_v3_post_is_local_bounded_and_never_follows_redirects(monkeypatch):
    owner = Mock()
    monkeypatch.setattr(maxkb, "verify_owner", owner)
    response = Mock()
    response.status = 200
    response.headers = Message()
    response.headers["Content-Type"] = "application/json"
    response.read.return_value = json.dumps({"knowledge_id": KB, "hits": [hit()]}).encode()
    transport = Mock()
    transport.return_value.getresponse.return_value = response
    monkeypatch.setattr(maxkb.http.client, "HTTPConnection", transport)
    client = MaxKB(maxkb.ORIGIN + maxkb.ENDPOINT.format(KB), "x" * 25)
    assert Book(BOOK).lookup(client, QUERY) == [REF]
    transport.assert_called_once_with("127.0.0.1", 18080, timeout=2.0)
    owner.assert_called_once_with(transport.return_value.sock.getsockname.return_value)
    assert not transport.return_value.auto_open
    method, path, payload, headers = transport.return_value.request.call_args.args
    assert method == "POST" and path == "/chat/api/v3/knowledge/" + KB + "/retrieve"
    assert headers["Authorization"].startswith("Bearer ")
    assert json.loads(payload) == {
        "query_text": QUERY,
        "search_mode": "embedding",
        "top_number": 5,
        "image_list": [],
        "similarity": 0,
    }
    for status in [301, 401, 403, 503]:
        response.status = status
        with pytest.raises(LabError):
            client.query(QUERY)
    assert transport.return_value.request.call_count == 5
    response.status = 200
    for error in [
        {**hit(), "citation": {"knowledge_id": "wrong"}},
        {**hit(), "paragraph_id": "wrong"},
        {**hit(), "similarity": float("nan")},
    ]:
        response.read.return_value = json.dumps({"knowledge_id": KB, "hits": [error]}).encode()
        with pytest.raises(LabError):
            client.query(QUERY)
    response.read.return_value = b" " * (maxkb.MAX_REPLY + 1)
    with pytest.raises(LabError):
        client.query(QUERY)


def test_rejects_user_supplied_hosts_and_paths():
    assert maxkb.knowledge_id("C" * 32) == KB
    for value in ["https://example.invalid/" + KB, "../" + KB, KB + "?x=1", "http://127.0.0.1:18080/" + KB]:
        with pytest.raises(LabError):
            maxkb.knowledge_id(value)


def test_configuration_is_sealed_only_after_verification(monkeypatch):
    client = Mock()
    monkeypatch.setattr(lab, "prompt", lambda: client)
    client.query.side_effect = LabError("不可用")
    with pytest.raises(LabError):
        lab.main(["configure"])
    client.save.assert_not_called()
    client.query.side_effect = None
    lab.main(["configure"])
    client.save.assert_called_once()
    seal, write = Mock(return_value=b"sealed"), Mock()
    monkeypatch.setattr(maxkb, "crypt", seal)
    monkeypatch.setattr(maxkb, "write_private", write)
    MaxKB(KB, "x" * 25).save()
    assert seal.call_args.args[1] is True
    write.assert_called_once_with(maxkb.CONFIG, b"sealed")


def test_approved_questions_only_export_and_strict_reference_binding(backend, monkeypatch):
    ws, client = backend
    write = Mock()
    monkeypatch.setattr(lab, "join", Mock(return_value=ws))
    monkeypatch.setattr(lab, "write_private", write)
    lab.export()
    lab.join.assert_called_once_with("LABTEST")
    assert ws.closed
    path, data = write.call_args.args
    assert path.name == f"boyi-{VERSION}.md"
    assert data.decode() == f"# BOYI-{VERSION}-{REF}\n\n问：{QUESTION}\n"
    book = Book(BOOK)
    for result in [
        [],
        [{**hit(), "title": "BOYI-" + "0" * 32 + "-" + REF}],
        [{**hit(), "content": "未审核"}],
        [hit(), hit()],
    ]:
        client.query.return_value = result
        with pytest.raises(LabError):
            book.verify(client)


@pytest.mark.parametrize("memory", [None, maxkb.MIN_FREE - 1, 0])
def test_no_memory_or_unknown_never_arms(backend, monkeypatch, memory):
    monkeypatch.setattr(maxkb, "free_memory", lambda: memory)
    with pytest.raises(LabError):
        LabLink()
    lab_link.join.assert_not_called()


def test_lab_marker_blocks_offline_phone_even_when_started_directly(monkeypatch):
    monkeypatch.delenv("BOYI_AI_LAB")
    marker = Mock()
    marker.__truediv__ = Mock(return_value=Mock(is_file=Mock(return_value=True)))
    monkeypatch.setattr(workstation, "ROOT", marker)
    monkeypatch.setattr(session, "open_board", Mock())
    station = session.Session(Mock(), Mock(), Mock(), threading.Event())
    with pytest.raises(LabError):
        station.phone({"caller": NUMBER, "online": False})
    session.open_board.assert_not_called()


def test_preview_queries_only_send_reference_and_never_answer(backend):
    ws, client = backend
    with closing(LabLink(preview=True)) as link:
        lab_link.join.assert_called_once_with("LABTEST")
        assert ws.sent.get(timeout=1) == "KBREADY " + VERSION
        ws.incoming.put(REQUEST)
        result = json.loads(ws.sent.get(timeout=1).removeprefix("HITS "))
        assert result == {"version": VERSION, "id": "e" * 32, "refs": [REF]}
        client.query.assert_called_with(QUERY)
        ws.incoming.put(TAG + " ANSWER")
        assert link.stopped.wait(1)
        assert link.inbox.empty()
    for stream in [io.BytesIO(b"stop\n"), io.BytesIO(b"")]:
        stop = threading.Event()
        lab.wait_for_stop(stream, stop)
        assert stop.is_set()


def test_live_answer_rechecks_service_and_fault_cannot_resume(backend):
    ws, client = backend
    with closing(LabLink()) as link:
        lab_link.join.assert_called_once_with("LAB")
        assert ws.sent.get(timeout=1) == "KBREADY " + VERSION
        client.query.side_effect = ConnectionRefusedError()
        ws.incoming.put(TAG + " ANSWER")
        assert ws.sent.get(timeout=1) == "KBDOWN"
        assert link.inbox.empty()
        client.query.side_effect = None
        with pytest.raises(LabError):
            link.allow_answer()
        ws.incoming.put("PAUSE")
        ws.incoming.put(TAG + " ANSWER")
        ws.incoming.put(TAG + " STOP")
        assert link.inbox.get(timeout=1) == TAG + " STOP"
        assert link.paused and link.acknowledged
    assert ws.closed


def test_low_memory_during_call_pauses_without_sending_hang(backend, monkeypatch):
    ws, _ = backend
    with closing(LabLink()) as link:
        assert ws.sent.get(timeout=1) == "KBREADY " + VERSION
        ws.incoming.put(TAG + " ANSWER")
        assert link.inbox.get(timeout=1) == TAG + " ANSWER"
        link.allow_answer()
        monkeypatch.setattr(maxkb, "free_memory", lambda: 128)
        link.last_memory = 0
        link.check()
        assert ws.sent.get(timeout=1) == "KBDOWN"
        ws.incoming.put("PAUSE")
        wait_until(lambda: link.acknowledged)
        monkeypatch.setattr(maxkb, "free_memory", lambda: maxkb.MIN_FREE)
        with pytest.raises(LabError):
            link.allow_answer()
        link.send(TAG, "MANUAL")
    assert ws.sent.get(timeout=1) == TAG + " MANUAL"
    assert ws.sent.empty()


def test_pausing_an_active_call_stops_speech_and_preserves_handoff(monkeypatch, backend):
    ws, _ = backend
    board = Mock()
    board.select.return_value = True
    board.state = (1, 0, 0)
    monkeypatch.setattr(session, "open_board", lambda: nullcontext())
    monkeypatch.setattr(session, "Board", lambda port: board)
    station = session.Session(Mock(), Mock(), Mock(), threading.Event())
    station.output.failed = False
    station.output.poll.return_value = []

    def events():
        yield ["RING", "NUMBER " + NUMBER]
        assert ws.sent.get(timeout=1) == "KBREADY " + VERSION
        assert ws.sent.get(timeout=1) == station.tag + " RING " + NUMBER
        ws.incoming.put(station.tag + " ANSWER")
        wait_until(lambda: not station.link.inbox.empty())
        yield []
        yield ["ACTIVE"]
        ws.incoming.put("PAUSE")
        wait_until(lambda: station.link.paused)
        yield []
        yield ["MANUAL"]

    board.events.side_effect = events()
    station.start({"action": "phone", "online": True, "caller": NUMBER})
    assert [c.args[0] for c in board.send.call_args_list] == ["TESTANSWER", "STOP"]
    assert ws.sent.get(timeout=1) == station.tag + " ACTIVE"
    assert ws.sent.get(timeout=1) == station.tag + " MANUAL"
    assert ws.closed


def test_impostor_connection_never_receives_credentials(monkeypatch):
    owner = Mock(side_effect=OSError())
    decrypt, connection = Mock(), Mock()
    monkeypatch.setattr(maxkb, "verify_owner", owner)
    monkeypatch.setattr(maxkb, "crypt", decrypt)
    monkeypatch.setattr(maxkb.http.client, "HTTPConnection", connection)
    with pytest.raises(LabError, match="端口"):
        MaxKB.load()
    decrypt.assert_not_called()
    with pytest.raises(LabError, match="端口"):
        MaxKB(KB, "x" * 25).query(QUERY)
    connection.return_value.request.assert_not_called()


def test_only_exact_qemu_owner_on_both_ends_is_allowed(monkeypatch):
    local = (loopback.HOST, 49152)
    net = loopback.socket.htons
    listen = (loopback.LISTEN, loopback.LOOPBACK, net(loopback.PORT), 0, 0, 41)
    peer = (loopback.ESTABLISHED, loopback.LOOPBACK, net(loopback.PORT), loopback.LOOPBACK, net(local[1]), 41)
    rows = Mock(return_value=[listen, peer])
    image = Mock(return_value=loopback.QEMU)
    monkeypatch.setattr(loopback, "tcp_rows", rows)
    monkeypatch.setattr(loopback, "process_image", image)
    # Stand in for a bundle-local, real existing file for strict resolution.
    monkeypatch.setattr(loopback, "QEMU", loopback.Path(__file__).resolve())
    image.return_value = loopback.QEMU
    loopback.verify_owner()
    loopback.verify_owner(local)
    for sample in [
        [],
        [listen],
        [peer],
        [listen, listen, peer],
        [listen, (*peer[:-1], 42)],
        [(listen[0], 0, *listen[2:]), peer],
        [listen, (*peer[:4], net(local[1] + 1), 41)],
    ]:
        rows.return_value = sample
        with pytest.raises(ValueError):
            loopback.verify_owner(local)
    rows.return_value = [listen, peer]
    image.return_value = loopback.QEMU.with_name("other.exe")
    with pytest.raises(ValueError):
        loopback.verify_owner(local)
