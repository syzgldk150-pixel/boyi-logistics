"""Collect the reviewed printQS operations without Chromium and submit once."""

import json
import socket
import subprocess
import time
import uuid

from shared.driver_dispatch import DriverError, check
from shared.driver_printer import validate_host, validate_printer
from shared.driver_print_wire import PORT, TIMEOUT, VERSION, receive, send

# The caller verifies the entire JS segment (including artwork) before use.
# The original, authenticated HTML is never loaded or sent to the station.
_DRAW = r"""
const vm = require("node:vm"), fs = require("node:fs");
const {script,data}=JSON.parse(fs.readFileSync(0,"utf8"));
const result=vm.runInNewContext(
  "const mini={get:()=>({getValue:()=>'0'})},calls=[];\n"+script+
  "\nprintQS(data,'签收联',new Proxy({},{get:(_,name)=>(...args)=>calls.push([name,args])}));calls",
  {data}, {timeout:1000,contextCodeGeneration:{strings:false,wasm:false}});
process.stdout.write(JSON.stringify(result));
"""


def draw_verified(script, data):
    try:
        result = subprocess.run(
            ["/usr/bin/node", "--max-old-space-size=48", "-e", _DRAW],
            input=json.dumps({"script": script, "data": data}, ensure_ascii=False).encode(),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={}, cwd="/", timeout=3, check=True,
        )
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise DriverError("无法生成融辉签收联，请检查打印运行环境") from None


_UNAVAILABLE = "无法连接门店原生打印服务，请检查门店电脑和打印程序"
_REJECTED = "门店未能选中唯一可用的佳博 GP-1334D，请核对打印设置和纸张"


def _request(host, op, *, printer=None, calls=None, job=None):
    host = validate_host(host)
    job = job or uuid.uuid4().hex
    packet = {"v": VERSION, "job": job, "op": op}
    writing = op != "list"
    if writing:
        packet.update(printer=validate_printer(printer), expires=int(time.time()) + TIMEOUT)
        if op == "delivery":
            packet["calls"] = calls
    issued = False
    try:
        with socket.create_connection((host, PORT), timeout=3) as sock:
            sock.settimeout(3)
            issued = writing
            send(sock, packet)
            reply = receive(sock)
        if reply.get("v") != VERSION or reply.get("job") != job:
            raise ValueError("mismatched station reply")
        state = reply.get("state")
        if not writing:
            if state != "listed" or not isinstance(reply.get("printers"), list):
                raise ValueError("missing printer list")
            return [validate_printer(name) for name in reply["printers"]]
        if state == "layout_error":
            raise DriverError("签收联文字、条码或二维码校验失败，未打印，请联系办公室")
        if state == "rejected":
            raise DriverError(_REJECTED)
        return state == "queued"
    except DriverError:
        raise
    except (OSError, EOFError, ValueError, RecursionError):
        if issued:
            return False
        raise DriverError(_UNAVAILABLE) from None


def printer_names(host):
    return _request(host, "list")


def test_printer(host, printer, job):
    if _request(host, "test", printer=printer, job=job):
        return {"state": "queued", "reason": "打印机已接收测试页，请检查出纸"}
    return {"state": "unknown", "reason": "未收到测试页打印确认，请先检查出纸，切勿重复打印"}


def spool(host, printer, calls, job):
    check(bool(calls), "未取得签收联，未打印")
    return _request(host, "delivery", printer=printer, calls=calls, job=job)
