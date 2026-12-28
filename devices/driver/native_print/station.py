"""Single-consumer Windows spooler on the office's Tailscale interface only."""

import argparse
import ipaddress
import os
import re
import socket
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from devices.driver.native_print import renderer
from shared.driver_print_wire import PORT, TIMEOUT, VERSION, receive, send

DRIVER = "Gprinter GP-1334D"
# PAUSED, ERROR, PENDING_DELETION, PAPER_JAM/OUT, MANUAL_FEED, PAPER_PROBLEM,
# OFFLINE, NOT_AVAILABLE, OUTPUT_BIN_FULL, NO_TONER, USER_INTERVENTION,
# OUT_OF_MEMORY, DOOR_OPEN and SERVER_UNKNOWN (Winspool PRINTER_STATUS_*).
BLOCKED = 0xFF | 0x800 | 0x1000 | 0x40000 | 0x100000 | 0x200000 | 0x400000 | 0x800000
TAILNET = ipaddress.IPv4Network("100.64.0.0/10")


def tailnet_ip(value):
    address = ipaddress.IPv4Address(value)
    if address not in TAILNET:
        raise ValueError("A Tailscale IPv4 address is required")
    return str(address)


def station_ip():
    executable = Path(os.environ["ProgramFiles"]) / "Tailscale" / "tailscale.exe"
    return tailnet_ip(subprocess.check_output(
        [str(executable), "ip", "-4"], text=True, timeout=4, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip())


def _supported(info):
    mode = info.get("pDevMode")
    return (info.get("pDriverName") == DRIVER and info.get("pDatatype") == "RAW"
            and mode is not None and mode.PrintQuality == mode.YResolution == renderer.DPI)


class Spooler:
    def __init__(self, api):
        self.api = api
        self.flags = api.PRINTER_ENUM_LOCAL | api.PRINTER_ENUM_CONNECTIONS

    def names(self):
        return [p["pPrinterName"] for p in self.api.EnumPrinters(self.flags, None, 2) if _supported(p)]

    @contextmanager
    def open(self, printer):
        # Level 4 enumerates installed names locally, without connecting to unknown UNC hosts.
        names = [p["pPrinterName"] for p in self.api.EnumPrinters(self.flags, None, 4)]
        if names.count(printer) != 1:
            raise ValueError("ambiguous queue")
        handle = self.api.OpenPrinter(printer)
        try:
            info = self.api.GetPrinter(handle, 2)
            if info["pPrinterName"] != printer or not _supported(info) or info["Status"] & BLOCKED:
                raise ValueError("wrong or unavailable printer")
            yield handle
        finally:
            self.api.ClosePrinter(handle)

    def write(self, handle, data):
        api = self.api
        if not api.StartDocPrinter(handle, 1, ("博益派送", None, "RAW")):
            raise OSError("no spool job")
        try:
            api.StartPagePrinter(handle)
            if api.WritePrinter(handle, data) != len(data):
                raise OSError("incomplete write")
            api.EndPagePrinter(handle)
            api.EndDocPrinter(handle)
        except Exception:
            api.AbortPrinter(handle)
            raise


class Station:
    def __init__(self, spooler, font, ledger):
        self.spooler = spooler
        self.font = font
        self.ledger = ledger
        # Only opaque job IDs and expiry. Never store waybills or a printable payload.
        with ledger:
            ledger.execute("CREATE TABLE IF NOT EXISTS seen(job TEXT PRIMARY KEY, expires INTEGER NOT NULL)")

    def handle(self, packet):
        op, job = packet.get("op"), packet.get("job")
        if packet.get("v") != VERSION or not isinstance(job, str) or not re.fullmatch("[0-9a-f]{32}", job):
            raise ValueError("bad header")
        reply = {"v": VERSION, "job": job, "state": "rejected"}
        common = {"op", "v", "job"}
        if op == "list" and packet.keys() == common:
            return dict(reply, state="listed", printers=self.spooler.names())
        keys = common | {"printer", "expires"}
        if op == "delivery":
            keys.add("calls")
        if op not in ("test", "delivery") or packet.keys() != keys:
            return reply
        printer, expires = packet["printer"], packet["expires"]
        if (type(expires) is not int or not time.time() < expires <= time.time() + TIMEOUT + 3
                or not isinstance(printer, str) or not 0 < len(printer) <= 255 or not printer.isprintable()):
            return reply
        if self.ledger.execute("SELECT 1 FROM seen WHERE job=?", (job,)).fetchone():
            return dict(reply, state="unknown")
        try:
            image = renderer.test_page(self.font) if op == "test" else renderer.render(packet["calls"], self.font)
            raw = renderer.tspl(image)
        except Exception:
            return dict(reply, state="layout_error")
        try:
            with self.spooler.open(printer) as handle:
                with self.ledger:
                    self.ledger.execute("DELETE FROM seen WHERE expires<?", (int(time.time()) - 86400,))
                    self.ledger.execute("INSERT INTO seen VALUES (?,?)", (job, expires))
                if time.time() >= expires:
                    return reply
                # Reserve durably before crossing the first possibly irreversible boundary.
                reply["state"] = "unknown"
                self.spooler.write(handle, raw)
                reply["state"] = "queued"
        except Exception:
            # Never open another handle, issue a second WritePrinter, or leak UNC details.
            pass
        return reply


def serve(station, address, agent):
    address, agent = tailnet_ip(address), tailnet_ip(agent)
    if address == agent:
        raise ValueError("a separate Agent is required")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind((address, PORT))
        listener.listen(4)
        while True:
            conn, (source, _) = listener.accept()
            with conn:
                if source != agent:
                    continue
                try:
                    response = station.handle(receive(conn))
                    conn.settimeout(2)
                    send(conn, response)
                except Exception:
                    # A malformed/disconnected request is never resumed.
                    continue


def main():
    import win32print

    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True, type=tailnet_ip)
    args = parser.parse_args()
    home = Path(os.environ["LOCALAPPDATA"]) / "BoyiDriverPrint"
    home.mkdir(exist_ok=True)
    font = Path(os.environ["WINDIR"]) / "Fonts" / "simhei.ttf"
    if not font.is_file():
        raise SystemExit("请先安装 Windows 黑体字体")
    station = Station(Spooler(win32print), font, sqlite3.connect(home / "jobs.sqlite3"))
    while True:
        try:
            host = station_ip()
        except (OSError, ValueError, subprocess.SubprocessError):
            time.sleep(10)
            continue
        serve(station, host, args.agent)


if __name__ == "__main__":
    main()
