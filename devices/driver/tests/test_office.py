"""Local-only integration tests with mock paper and in-memory printer."""

import base64
import concurrent.futures
import io
import json
import secrets
import ssl
import tempfile
import unittest
from pathlib import Path
from urllib import request

from PIL import Image
from openpyxl import Workbook
import zxingcpp

from devices.driver.office.assistant_app import Hub, extract_forms, serve
from devices.driver.office.dispatch_store import Board, Refused, read_sheet, STATION

FIRST = "R00000006832"
SECOND = "R00000005076"


def picture(color):
    buf = io.BytesIO()
    Image.new("RGB", (256, 256), color=color).save(buf, "JPEG")
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def prepare(path):
    book = Workbook()
    sheet = book.active
    sheet.append(["运单编号", "目的站点", "件数", "累计到货件数", "收件地址", "派送方式", "需要回单"])
    sheet.append([FIRST, STATION, 5, 5, "示例 A 栋", "派送", "是"])
    sheet.append([SECOND, STATION, 5, 3, "示例 B 栋", "派送", "否"])
    sheet.append(["SKIP01", "其他", 5, 3, "示例 C 栋", "派送", "否"])
    sheet.append(["SKIP02", STATION, 5, 3, "示例 D 栋", "自提", "否"])
    book.save(path)


class OfficeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.sent = []
        self.b = Board(self.root, self.sent.append)
        prepare(self.root / "test.xlsx")
        self.rows, skipped = read_sheet(self.root / "test.xlsx")
        self.assertEqual(skipped, 2)
        self.b.load(self.rows)

    def tearDown(self):
        self.b.db.close()
        self.tmp.cleanup()

    def do(self, action, *numbers, name="甲", reprint=False):
        rows = {r["no"]: r for r in self.b.rows("甲")["rows"]}
        orders = [{"no": n, "version": rows[n]["version"]} for n in numbers]
        return self.b.operate(name, action, {"orders": orders, "reprint": reprint})

    def test_race(self):
        def claim(name):
            try:
                self.b.operate(name, "claim", {"orders": [{"no": FIRST, "version": 1}]})
                return True
            except Refused:
                return False

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(claim, ("甲", "乙"))), 1)
        owners = [n for n in ("甲", "乙") if self.b.rows(n)["rows"][0]["owner"] == "me"]
        self.assertEqual(len(owners), 1)

    def test_print(self):
        self.do("claim", FIRST)
        self.do("claim", SECOND)
        self.assertRaises(Refused, self.do, "print", FIRST, SECOND)
        self.assertFalse(self.sent)
        self.b.set_forms({FIRST: b"first", SECOND: b"second"})
        self.do("print", FIRST, SECOND)
        self.assertEqual(self.sent, [[b"first", b"second"]])
        self.assertRaises(Refused, self.do, "print", SECOND)
        self.do("print", SECOND, reprint=True)
        self.assertEqual(len(self.sent), 2)
        self.b.printer = lambda _: (_ for _ in ()).throw(OSError())
        self.assertIn("待核", self.do("print", FIRST, reprint=True)["message"])
        self.assertRaises(Refused, self.do, "print", FIRST)
        self.assertRaises(Refused, self.do, "release", SECOND, name="乙")

    def test_arrival_change_does_not_reprint(self):
        self.do("claim", SECOND)
        self.b.set_forms({SECOND: b"page"})
        self.do("print", SECOND)
        self.rows[SECOND]["arrived"] = 5
        self.b.load(self.rows)
        row = self.b.rows("甲")["rows"][1]
        self.assertEqual((row["arrived"], row["print"], row["owner"]), (5, "queued", "me"))
        self.assertRaises(Refused, self.do, "print", SECOND)

    def test_proof(self):
        self.do("claim", FIRST)
        self.do("claim", SECOND)
        proof = dict(no=FIRST, id=secrets.token_hex(16), version=2, profile=self.b.profile("甲"), sign=picture("red"))
        self.assertRaises(Refused, self.b.proof, "甲", proof)
        proof.update(receipt=picture("blue"))
        self.assertRaises(Refused, self.b.proof, "乙", proof)
        self.assertRaises(Refused, self.b.proof, "甲", dict(proof, no=SECOND))
        self.assertEqual(self.b.proof("甲", proof), self.b.proof("甲", proof))
        self.assertEqual(len(list(self.root.rglob("*.jpg"))), 2)
        self.assertRaises(Refused, self.do, "release", FIRST)
        self.assertRaises(Refused, self.b.proof, "甲", dict(proof, id=secrets.token_hex(16)))

    def test_pdf(self):
        pages = []
        for number in (FIRST, SECOND):
            code = zxingcpp.create_barcode(number, zxingcpp.BarcodeFormat.Code128)
            bar = zxingcpp.write_barcode_to_image(code, scale=4)
            label = Image.new("RGB", (700, 1100), "white")
            label.paste(Image.frombytes("L", (bar.shape[1], bar.shape[0]), bytes(bar)), (15, 300))
            pages.append(label)
        path = self.root / "forms.pdf"
        pages[0].save(path, resolution=240, save_all=True, append_images=pages[1:])
        self.assertRaises(Refused, extract_forms, path, {FIRST})
        self.assertEqual(set(extract_forms(path, set(self.rows))), set(self.rows))

    def test_pair_and_tls(self):
        hub = Hub(self.b)
        ticket = hub.issue("甲")
        server, pin = serve("127.0.0.1", hub)
        try:
            self.assertEqual(len(pin), 43)
            ctx = ssl.create_default_context()
            # Trust only the test instance's self-signed certificate for this loopback call.
            ctx.load_verify_locations(cadata=ssl.get_server_certificate(server.server_address))

            def post(action, body, auth=""):
                req = request.Request(
                    "https://127.0.0.1:18443/v1/" + action,
                    data=json.dumps(body).encode(),
                    headers={"Authorization": auth},
                )
                with request.urlopen(req, context=ctx, timeout=4) as response:
                    return json.load(response)

            result = post("pair", {"ticket": ticket})
            self.assertIn("error", post("pair", {"ticket": ticket}))
            self.assertEqual(len(post("list", {}, "Bearer " + result["session"])["rows"]), 2)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
