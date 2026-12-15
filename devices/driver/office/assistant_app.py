"""博益派送 · Windows 局域网助手。仅处理用户在本机选中的派件表和平台原版签收单。"""

import base64
import datetime
import ipaddress
import io
import json
import os
import secrets
import socket
import ssl
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pypdfium2 as pdf
import qrcode
import zxingcpp
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from PIL import Image

from devices.driver.office.dispatch_store import Board, Refused, read_sheet


def extract_forms(path, known):
    result = {}
    with pdf.PdfDocument(path) as doc:
        if not 1 <= len(doc) <= 300:
            raise Refused("每次导入 1 至 300 页，每页只放一票原版签收单")
        for index in range(len(doc)):
            page = doc[index]
            if max(page.get_size()) > 850:
                raise Refused("请导出单张热敏纸大小的原版签收单")
            image = page.render(scale=3.5).to_pil().convert("RGB")
            codes = {
                c.text.strip().upper()
                for c in zxingcpp.read_barcodes(image)
                if c.format in (zxingcpp.BarcodeFormat.Code128, zxingcpp.BarcodeFormat.Code39)
            }
            matched = known.intersection(codes)
            if len(matched) != 1 or not matched.isdisjoint(result):
                raise Refused(f"第 {index + 1} 页主单条码不唯一、重复或不在清单，整批未导入")
            buf = io.BytesIO()
            image.save(buf, format="PNG")
            result[matched.pop()] = buf.getvalue()
    return result


def print_pages(printer, pages):
    import win32ui
    from PIL import ImageWin

    dc = win32ui.CreateDC()
    dc.CreatePrinterDC(printer)
    try:
        width, height = dc.GetDeviceCaps(8), dc.GetDeviceCaps(10)
        dc.StartDoc("博益派送 · 原版签收单")
        try:
            for page in pages:
                with Image.open(io.BytesIO(page)) as im:
                    scale = min(width / im.width, height / im.height)
                    w, h = int(im.width * scale), int(im.height * scale)
                    x = (width - w) // 2
                    dc.StartPage()
                    ImageWin.Dib(im).draw(dc.GetHandleOutput(), (x, 0, x + w, h))
                    dc.EndPage()
            dc.EndDoc()
        except Exception:
            dc.AbortDoc()
            raise
    finally:
        dc.DeleteDC()


def tls_context(ip):
    key = ec.generate_private_key(ec.SECP256R1())
    cn = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, ip)])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(cn)
        .issuer_name(cn)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), False)
        .sign(key, hashes.SHA256())
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    with tempfile.TemporaryDirectory() as work:
        bundle = Path(work) / "session.pem"
        bundle.write_bytes(
            cert.public_bytes(serialization.Encoding.PEM)
            + key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )
        context.load_cert_chain(bundle)
    pin = base64.urlsafe_b64encode(cert.fingerprint(hashes.SHA256())).decode().rstrip("=")
    return context, pin


class Hub:
    def __init__(self, board):
        self.board = board
        self.pairing = None
        self.sessions = {}
        self.lock = threading.Lock()

    def issue(self, name):
        with self.lock:
            code = secrets.token_urlsafe(24)
            self.pairing = (code, time.monotonic() + 120, name)
            return code

    def handle(self, action, auth, body):
        if action == "pair":
            with self.lock:
                if not self.pairing:
                    raise Refused("请让办公室生成新的配对码")
                code, until, name = self.pairing
                if time.monotonic() > until or not secrets.compare_digest(code, body.get("ticket", "")):
                    raise Refused("配对码无效或过期")
                profile = self.board.profile(name)
                if body.get("expected") and body["expected"] != profile:
                    raise Refused("手机有待传照片，请使用原司机身份配对")
                self.pairing = None
                self.sessions = {k: v for k, v in self.sessions.items() if v != name}
                token = secrets.token_urlsafe()
                self.sessions[token] = name
                return dict(self.board.rows(name), session=token)
        with self.lock:
            name = self.sessions.get(auth.removeprefix("Bearer ")) if auth.startswith("Bearer ") else None
        if not name:
            raise PermissionError
        return self.board.operate(name, action, body)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 14_000_000 or not self.path.startswith("/v1/"):
                self.send_error(400)
                return
            payload = json.loads(self.rfile.read(length))
            result = self.server.hub.handle(self.path[4:], self.headers.get("Authorization", ""), payload)
        except PermissionError:
            self.send_error(401)
            return
        except Refused as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "办公室操作未确认，请同步核对清单和打印机"}
        data = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


class Server(ThreadingHTTPServer):
    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(12)
        return self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False), addr


def serve(ip, hub):
    server = Server((ip, 18443), Handler)
    server.hub = hub
    server.context, pin = tls_context(ip)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, pin


def lan_addresses():
    nets = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    return [
        s for s in socket.gethostbyname_ex(socket.gethostname())[2] if any(ipaddress.ip_address(s) in n for n in nets)
    ]


def launch():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    import win32print
    from PIL import ImageTk

    root = tk.Tk()
    root.title("博益派送  ·  办公室助手  0.1")
    root.geometry("955x645")
    root.minsize(860, 570)
    root.configure(bg="#F5F6F8")
    root.option_add("*Font", ("Microsoft YaHei UI", 10))
    style = ttk.Style()
    style.theme_use("clam")
    style.configure("TButton", padding=8, background="#FFFFFF", bordercolor="#D6D9DF")
    style.configure("Treeview", rowheight=32, background="#FFFFFF", fieldbackground="#FFFFFF")
    style.configure("Treeview.Heading", padding=6)
    folder = Path(os.environ["LOCALAPPDATA"]) / "BoyiDriver"
    board = Board(folder, None)
    hub = Hub(board)
    top = tk.Frame(root, bg="white", padx=16, pady=14)
    top.pack(fill="x")
    tk.Label(top, text="博益派送", font=("Microsoft YaHei UI", 15, "bold"), fg="#BE1B22", bg="white").pack(side="left")
    tk.Label(top, text="   邵阳大祥S站    /    局域网试用版    ·    收图后仍需在融辉签收", bg="white").pack(side="left")
    menu = tk.Frame(root, padx=12, pady=12, bg="#F5F6F8")
    menu.pack(fill="x")
    sidebar = tk.Frame(root, bg="white", padx=14, pady=12)
    sidebar.pack(side="right", fill="y", padx=(0, 12), pady=(0, 12))
    left = tk.Frame(root, bg="#F5F6F8")
    left.pack(fill="both", expand=True, padx=12, pady=(0, 12))
    status = tk.StringVar()
    info = tk.Label(left, textvariable=status, bg="#F5F6F8", anchor="w")
    info.pack(fill="x", pady=(0, 8))
    tree = ttk.Treeview(left, columns=("no", "qty", "driver", "form", "status"), show="headings", selectmode="browse")
    for col, title, width in zip(
        tree["columns"], ["运单号", "已到/总件", "司机", "原单", "进度"], [150, 80, 86, 62, 132]
    ):
        tree.heading(col, text=title)
        tree.column(col, width=width, anchor="center", minwidth=45)
    scroll = ttk.Scrollbar(left, command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    tree.pack(fill="both", expand=True)
    last = None

    def refresh():
        nonlocal last
        if board.lock.acquire(blocking=False):
            try:
                jobs = board.db.execute("""SELECT no,data,owner,printed,proof,form IS NOT NULL AS ready
                                           FROM jobs WHERE active=1 ORDER BY proof IS NOT NULL, no""").fetchall()
            finally:
                board.lock.release()
            snapshot = [tuple(j) for j in jobs]
            if snapshot != last:
                last = snapshot
                tree.delete(*tree.get_children())
                for j in jobs:
                    data = json.loads(j["data"])
                    qty = f"{data['arrived'] if data['arrived'] is not None else '?'}/{data['total']}"
                    state = (
                        "已收图 · 待核"
                        if j["proof"]
                        else {"queued": "已交打印机", "unknown": "打印待核"}.get(
                            j["printed"], "已领取" if j["owner"] else "待领取"
                        )
                    )
                    tree.insert(
                        "",
                        "end",
                        iid=j["no"],
                        values=(j["no"], qty, j["owner"] or "—", "有" if j["ready"] else "缺", state),
                    )
                status.set(
                    f"当前 {len(jobs)} 票    待领取 {sum(not j['owner'] for j in jobs)} 票    "
                    f"已收图 {sum(bool(j['proof']) for j in jobs)} 票    双击查看照片"
                )
        root.after(1800, refresh)

    def show_folder(_event=None):
        sel = tree.selection()
        photos = folder / "照片"
        if _event and sel:
            photos = photos / sel[0]
        if photos.is_dir():
            os.startfile(photos)
        else:
            messagebox.showinfo("博益派送", "尚未收到照片")

    tree.bind("<Double-1>", show_folder)

    def load(kind):
        path = filedialog.askopenfilename(
            filetypes=[("待派清单", "*.xlsx")] if kind == "sheet" else [("原版签收单", "*.pdf")]
        )
        if not path:
            return
        try:
            if kind == "sheet":
                rows, skip = read_sheet(path)
                if messagebox.askyesno(
                    "确认清单",
                    f"将导入 {len(rows)} 票，跳过其他站点、自提或已签 {skip} 票。\n"
                    "仅用未签待派表。表外未领单将隐藏，已领单保留。\n已核对这是最新的待派清单？",
                ):
                    board.load(rows)
            else:
                with board.lock:
                    known = {r[0] for r in board.db.execute("SELECT no FROM jobs WHERE active=1 AND proof IS NULL")}
                pages = extract_forms(path, known)
                if messagebox.askyesno("核对签收联", f"匹配到 {len(pages)} 页，确认是融辉原版签收联且每页一票？"):
                    board.set_forms(pages)
        except Refused as exc:
            messagebox.showwarning("导入未完成", str(exc))
        except Exception:
            messagebox.showerror("导入未完成", "文件无法读取，请核对工作表、条码和原版纸张尺寸。")

    ttk.Button(menu, text="导入待派表", command=lambda: load("sheet")).pack(side="left")
    ttk.Button(menu, text="导入原版签收单 PDF", command=lambda: load("forms")).pack(side="left", padx=8)
    ttk.Button(menu, text="照片目录", command=show_folder).pack(side="left")
    devices = [
        item["pPrinterName"] for item in win32print.EnumPrinters(6, None, 2) if "N31C" in item["pDriverName"].upper()
    ]
    printer = ttk.Combobox(menu, values=devices, state="readonly", width=28)
    printer.pack(side="right")
    tk.Label(menu, text="打印机", bg="#F5F6F8").pack(side="right", padx=6)

    def choose_printer(_evt=None):
        name = printer.get()
        if name in devices:
            board.printer = lambda pages: print_pages(name, pages)

    if len(devices) == 1:
        printer.current(0)
        choose_printer()
    else:
        printer.set("请选择 N31C" if devices else "未找到汉印 N31C")
    printer.bind("<<ComboboxSelected>>", choose_printer)
    ips = lan_addresses()
    server = pin = None

    def label(t):
        tk.Label(sidebar, text=t, bg="white", anchor="w").pack(fill="x", pady=(6, 4))

    label("办公室电脑局域网地址")
    ip = ttk.Combobox(sidebar, state="readonly", values=ips, width=23)
    ip.pack(fill="x")
    if len(ips) == 1:
        ip.current(0)
    label("司机姓名（区分同名司机）")
    driver = ttk.Entry(sidebar)
    driver.pack(fill="x", ipady=5)
    image = tk.Label(sidebar, bg="white")
    expiry = None

    def pair():
        nonlocal server, pin, expiry
        name = driver.get().strip()
        if not name or len(name) > 16 or ip.get() not in ips:
            messagebox.showwarning("请检查", "请选择与手机同网的地址并填写司机姓名")
            return
        if not server:
            try:
                server, pin = serve(ip.get(), hub)
                ip.configure(state="disabled")
            except OSError:
                messagebox.showerror("无法启动", "请检查该地址及 18443 端口是否可用")
                return
        if expiry:
            root.after_cancel(expiry)
        qr = qrcode.make(f"BOYI1|{ip.get()}|{pin}|{hub.issue(name)}", box_size=4, border=3)
        image.photo = ImageTk.PhotoImage(qr.get_image())
        image.configure(image=image.photo)
        expiry = root.after(120000, lambda: image.configure(image=""))

    ttk.Button(sidebar, text="生成一次性配对码", command=pair).pack(fill="x", pady=12)
    image.pack()
    label("手机与电脑连接同一局域网。\n配对码两分钟内有效。\n助手重开后请按原姓名重新绑定。")
    refresh()
    root.mainloop()
    if server:
        server.shutdown()
        server.server_close()


def check_runtime():
    """Headless bundle probe. No print, network listener or live records."""
    import win32print
    import win32ui
    from PIL import ImageWin, ImageTk
    import tkinter as tk
    from openpyxl import Workbook

    assert callable(win32print.EnumPrinters) and callable(win32ui.CreateDC) and ImageWin.Dib
    root = tk.Tk()
    root.withdraw()
    try:
        preview = ImageTk.PhotoImage(qrcode.make("TEST").get_image())
        assert preview.width() > 0
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "probe.pdf"
            code = zxingcpp.create_barcode("R00000006832", zxingcpp.BarcodeFormat.Code128)
            bar = zxingcpp.write_barcode_to_image(code, scale=3)
            label = Image.new("RGB", (660, 1024), "white")
            label.paste(Image.frombytes("L", (bar.shape[1], bar.shape[0]), bytes(bar)), (45, 300))
            label.save(path, resolution=240)
            assert len(extract_forms(path, {"R00000006832"})) == 1
            Workbook().save(Path(work) / "probe.xlsx")
            assert len(tls_context("127.0.0.1")[1]) == 43
    finally:
        root.destroy()


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        try:
            check_runtime()
        except Exception as exc:
            raise SystemExit(2) from exc
    else:
        launch()
