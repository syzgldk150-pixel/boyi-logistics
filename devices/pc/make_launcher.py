"""Point the desktop SDK's existing Win64 apphost to its adjacent runtime subdirectory."""

import sys
from pathlib import Path


def make(root):
    data = (root / "app/BoyiVoice.exe").read_bytes()
    old = b"BoyiVoice.dll\0" + bytes(4)
    new = b"app\\BoyiVoice.dll\0"
    if data.count(old) != 1 or len(old) != len(new):
        raise ValueError("无法定位桌面启动入口")
    (root / "博益语音工作站.exe").write_bytes(data.replace(old, new))


if __name__ == "__main__":
    make(Path(sys.argv[1]))
