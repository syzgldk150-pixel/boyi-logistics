"""Assemble the offline inference subset of the pinned upstream sources."""

import shutil
import sys
from pathlib import Path


def assemble(source, root):
    vendor = root / "engine/vendor"
    licenses = root / "licenses"
    licenses.mkdir(exist_ok=True, parents=True)

    def install(pattern, module):
        (path,) = source.glob(pattern)
        shutil.copytree(path, vendor / module, dirs_exist_ok=True)
        for f in path.parent.glob("LICENSE*"):
            shutil.copyfile(f, licenses / (module + ".txt"))

    install("CosyVoice-*/cosyvoice", "cosyvoice")
    install("Matcha-TTS-*/matcha", "matcha")
    install("openai_whisper-*/whisper", "whisper")
    install("antlr4-python3-runtime-*/src/antlr4", "antlr4")
    install("jieba-*/jieba", "jieba")
    # Training-only entry points otherwise import lightning and triton.
    (vendor / "matcha/utils/__init__.py").write_text("", encoding="utf8")
    (vendor / "matcha/utils/pylogger.py").write_text("from logging import getLogger as get_pylogger\n", encoding="utf8")
    (vendor / "whisper/__init__.py").write_text("", encoding="utf8")


if __name__ == "__main__":
    assemble(*map(Path, sys.argv[1:]))
