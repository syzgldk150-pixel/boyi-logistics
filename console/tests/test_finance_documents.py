"""Voucher attachments must be safe to store and remain private to an authenticated book."""
import io
import subprocess

from PIL import Image
from pypdf import PdfWriter
import pytest

from console.services import document_upload, finance_documents
from shared.finance import FinanceError
from shared.receipt_nas_store import NasStoreError


def pdf(*, count=1, active=False, locked=False):
    out = io.BytesIO()
    doc = PdfWriter()
    for _ in range(count):
        doc.add_blank_page(width=120, height=240)
    if active:
        doc.add_js("void(0)")
    if locked:
        doc.encrypt("")
    doc.write(out)
    return out.getvalue()


def test_accepts_validated_files_by_content():
    for fmt, mime in [("JPEG", "image/jpeg"), ("PNG", "image/png")]:
        buf = io.BytesIO()
        Image.new("RGB", (10, 10)).save(buf, fmt)
        assert finance_documents._document_type(buf.getvalue()) == mime
    assert finance_documents._document_type(pdf(count=2)) == "application/pdf"
    assert finance_documents._file_name("../收款\r\n.html", "image/jpeg") == "收款.jpg"


@pytest.mark.parametrize("data", [b"abc", b"%PDF-x", pdf(count=101), pdf(active=True), pdf(locked=True)])
def test_rejects_unusable_originals(data):
    with pytest.raises(FinanceError):
        finance_documents._document_type(data)


def test_bounded_parse_and_private_folder(monkeypatch):
    def too_long(*args, **kwargs):
        raise subprocess.TimeoutExpired("validator", 6)

    monkeypatch.setattr(subprocess, "run", too_long)
    with pytest.raises(FinanceError, match="校验未完成"):
        finance_documents._document_type(pdf())
    monkeypatch.setattr(document_upload, "load_share_settings", lambda: {
        "RECEIPT_NAS_FOLDER": "/test", "FINANCE_NAS_FOLDER": "/test/ledger",
    })
    with pytest.raises(NasStoreError, match="隔离"):
        document_upload.archive_store(finance=True)


@pytest.mark.parametrize("finance,receipt", [("/finance", "/Finance/receipts"), ("/test/", "/test"), ("/", "/shared")])
def test_finance_and_public_folders_must_be_separate(monkeypatch, finance, receipt):
    monkeypatch.setattr(document_upload, "load_share_settings", lambda: {
        "RECEIPT_NAS_FOLDER": receipt, "FINANCE_NAS_FOLDER": finance,
    })
    with pytest.raises(NasStoreError, match="隔离"):
        document_upload.archive_store(finance=True)


def test_finance_folder_must_be_separate_from_line_archives(monkeypatch):
    monkeypatch.setattr(document_upload, "load_share_settings", lambda: {"FINANCE_NAS_FOLDER": "/internal/vouchers"})
    monkeypatch.setenv("LINE_WAYBILL_NAS_FOLDER", "/internal")
    with pytest.raises(NasStoreError, match="隔离"):
        document_upload.archive_store(finance=True)
