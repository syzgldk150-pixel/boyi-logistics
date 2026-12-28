"""One-shot validator for scanned voucher PDFs. Receives bytes on stdin only."""
from __future__ import annotations

import io
import sys


def checked_pages(raw: bytes) -> int:
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    if not raw.startswith(b"%PDF-") or not raw.rstrip().endswith(b"%%EOF"):
        return False
    doc = PdfReader(io.BytesIO(raw), strict=True)
    if doc.is_encrypted or not 1 <= len(doc.pages) <= 100:
        return False
    # Inspect parsed keys (including escaped names and compressed objects).
    forbidden = frozenset({
        "/JS", "/JavaScript", "/OpenAction", "/AA", "/AcroForm", "/RichMedia",
        "/EmbeddedFiles", "/EF", "/Launch", "/XFA", "/Collection", "/Annots",
    })
    stack = [doc.trailer["/Root"]]
    seen = set()
    while stack:
        if len(seen) > 50000:
            return False
        obj = stack.pop()
        if isinstance(obj, IndirectObject):
            obj = obj.get_object()
        if id(obj) in seen:
            continue
        seen.add(id(obj))
        if isinstance(obj, DictionaryObject):
            if forbidden.intersection(obj.keys()):
                return False
            stack.extend(obj.values())
        elif isinstance(obj, ArrayObject):
            stack.extend(obj)
    return len(doc.pages) if all(0 < x.mediabox.width <= 14400 and 0 < x.mediabox.height <= 14400 for x in doc.pages) else 0


def valid(raw: bytes) -> bool:
    return bool(checked_pages(raw))


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (384 * 1024**2,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (4, 4))
    try:
        accepted = checked_pages(sys.stdin.buffer.read(20 * 1024**2 + 1))
        if accepted:
            print(accepted)
    except Exception:
        accepted = False
    sys.exit(0 if accepted else 1)
