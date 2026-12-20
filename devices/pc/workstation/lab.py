"""Local launcher actions for the portable edition. No secrets on the command line."""

import ctypes
import sys
import threading
from contextlib import closing

from . import ROOT, lab_mode
from .lab_link import LabLink
from .link import join
from .maxkb import Book, LabError, MaxKB, check_owner, write_private


def prompt():
    """Use a masked Windows credential dialog with persistence disabled."""
    check_owner()

    class Info(ctypes.Structure):
        _fields_ = [
            ("size", ctypes.c_uint32),
            ("parent", ctypes.c_void_p),
            ("message", ctypes.c_wchar_p),
            ("caption", ctypes.c_wchar_p),
            ("banner", ctypes.c_void_p),
        ]

    ui = Info(
        ctypes.sizeof(Info),
        None,
        "用户名填专用知识库 ID 或本机检索地址。密码填对话用户 API Key。请勿输入 Windows 密码。",
        "博益 AI 客服 · MaxKB 检索授权",
        None,
    )
    username = ctypes.create_unicode_buffer(514)
    key = ctypes.create_unicode_buffer(257)
    save = ctypes.c_int(0)
    try:
        # GENERIC_CREDENTIALS | ALWAYS_SHOW_UI | DO_NOT_PERSIST | EXCLUDE_CERTIFICATES
        result = ctypes.windll.credui.CredUIPromptForCredentialsW(
            ctypes.byref(ui),
            "Boyi-AI-Lab MaxKB",
            None,
            0,
            username,
            len(username),
            key,
            len(key),
            ctypes.byref(save),
            0x40000 | 0x80 | 0x02 | 0x08,
        )
        if result != 0:
            raise LabError("未保存检索授权。")
        return MaxKB(username.value, key.value)
    finally:
        ctypes.memset(ctypes.addressof(key), 0, ctypes.sizeof(key))


def export():
    with closing(join("LABTEST")) as ws:
        book = Book(ws.recv(timeout=5))
    path = ROOT / "state" / f"boyi-{book.version}.md"
    write_private(path, book.markdown().encode("utf8"))
    print(f"已导出 {len(book.questions)} 条审核问句至 voice/state/{path.name}。请在专用知识库按一级标题分段导入。")


def wait_for_stop(stream, stop):
    try:
        for line in stream:
            if line.strip().lower() == b"stop":
                break
    finally:
        stop.set()


def preview():
    with closing(LabLink(preview=True)) as link:
        stop = threading.Event()
        threading.Thread(target=wait_for_stop, args=(sys.stdin.buffer.raw, stop), daemon=True).start()
        print("已连接当前发布版本，可在后台试问。此连接无法接听电话。", flush=True)
        while not stop.wait(0.2):
            link.check()
        print("试问连接已关闭。")


def main(args):
    if not lab_mode():
        raise LabError("请从独立试用包启动。")
    if args == ["preview"]:
        preview()
    elif args == ["export"]:
        export()
    elif args in (["check"], ["configure"]):
        configure = args == ["configure"]
        client = prompt() if configure else MaxKB.load()
        client.query("提货地址在哪里", timeout=6)
        if configure:
            client.save()
            print("本机检索验证通过。授权已由当前 Windows 用户加密保存在包内。")
        else:
            print("MaxKB 检索接口可用。开启试问或接听时将核对发布版本。")
    else:
        raise LabError("仅支持 configure、check、export、preview。")


if __name__ == "__main__":
    from .__main__ import isolate

    try:
        isolate()
        main(sys.argv[1:])
    except LabError as error:
        print(str(error))
        sys.exit(1)
    except Exception:
        print("操作未完成，请检查本机设备配对、后台发布及私网连接。")
        sys.exit(1)
