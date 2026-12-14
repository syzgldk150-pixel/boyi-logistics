"""Local Windows test window. Only one exact caller, no audio files on output."""

import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from hfp_trial import WAIT_SECONDS, Admission, AudioFault, Board, load_prompts, open_board, prompt


def main():
    voices = load_prompts(Path(sys.argv[1]))
    cancel = threading.Event()
    messages = queue.Queue()
    window = tk.Tk()
    window.title("博益物流 · iPhone 来电验收")
    window.configure(bg="white", padx=26, pady=22)
    window.attributes("-topmost", True)
    window.resizable(False, False)

    def label(text, **kwargs):
        item = tk.Label(window, text=text, bg="white", anchor="w", justify="left", **kwargs)
        item.pack(fill="x", pady=6)
        return item

    label("iPhone 来电测试", font=("Microsoft YaHei UI", 16, "bold"))
    label(
        "填拨出电话的那张 SIM 卡号码（11 位），请勿填 iPhone 号码。\n仅匹配一次，其他来电跳过。本机核对，不录音、不发短信。",
        font=("Microsoft YaHei UI", 11),
    )
    field = tk.Entry(window, font=("Consolas", 17), width=32, justify="center")
    field.pack(fill="x", pady=9, ipady=5)
    status = label("请先填写来电号码，暂时不要拨打。", font=("Microsoft YaHei UI", 11), fg="#1d4267")
    counter = label("", font=("Microsoft YaHei UI", 11, "bold"), fg="#216849")
    current = None
    started = False
    finished = False

    def show(text):
        print(time.strftime("%H:%M:%S"), text, flush=True)
        messages.put(text)

    def worker(gate):
        nonlocal finished, current
        try:
            with open_board() as port:
                board = Board(port)
                if not board.select("probe"):
                    show("蓝牙连接未确认，请检查手机。")
                    return
                try:
                    gate.begun = time.monotonic()
                    current = gate
                    ok = prompt(board, gate, voices, show, cancel.is_set)
                    if ok:
                        show("检测到双向音频，已收到挂机回执。")
                    else:
                        show((gate.reason or "测试结束。") + "\n未能确认全部测试项目。")
                finally:
                    if gate.accepted and not gate.finished and not gate.manual:
                        board.send("TAKE")
        except AudioFault as exc:
            show(str(exc) + "\n测试已停止，请检查手机通话状态。")
        except Exception as exc:
            print("TEST_STOPPED", type(exc).__name__, flush=True)
            show("测试已停止，请检查手机和 USB 连接。")
        finally:
            finished = True

    def begin():
        nonlocal started
        if started:
            return
        try:
            gate = Admission(field.get())
        except ValueError:
            status.configure(text="请填写完整的 11 位测试手机号码。")
            return
        field.delete(0, tk.END)
        field.configure(state="disabled")
        button.configure(state="disabled")
        status.configure(text="正在检查蓝牙，请等待提示再拨号。")
        started = True
        threading.Thread(target=worker, args=(gate,), daemon=False).start()

    def close():
        cancel.set()
        window.destroy()

    def update():
        while not messages.empty():
            status.configure(text=messages.get_nowait())
        if current and not current.matched and not finished:
            left = max(0, WAIT_SECONDS - int(time.monotonic() - current.begun))
            counter.configure(text=f"剩余 {left} 秒  ·  仅接听本次填写的号码")
        else:
            counter.configure(text="")
        if finished:
            button.configure(text="关闭", command=close, state="normal")
            window.after(60000, close)
            return
        window.after(120, update)

    button = tk.Button(
        window,
        text="开始等待来电",
        font=("Microsoft YaHei UI", 11, "bold"),
        bg="#ad1f2b",
        fg="white",
        command=begin,
        relief="flat",
    )
    button.pack(fill="x", pady=8, ipady=7)
    window.protocol("WM_DELETE_WINDOW", close)
    window.bind("<Return>", lambda e: begin())
    window.bind("<Escape>", lambda e: close())
    window.update_idletasks()
    window.geometry(
        f"+{(window.winfo_screenwidth() - window.winfo_width()) // 2}+{(window.winfo_screenheight() - window.winfo_height()) // 2}"
    )
    field.focus_force()
    print("TEST_WINDOW_READY", flush=True)
    update()
    window.mainloop()


if __name__ == "__main__":
    main()
