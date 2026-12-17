"""Per-page reading on the generated eval fixtures. The transcriber is faked: no model calls."""

from pathlib import Path

from pypdf import PdfReader

from docreader import read_pdf

FIXTURES = Path(__file__).resolve().parents[3] / "evals/datasets/submission_intake/fixtures"


class FakeOCR:
    def __init__(self):
        self.calls: list[bytes] = []

    def __call__(self, pdf: bytes) -> str:
        self.calls.append(pdf)
        return "TRANSCRIBED"


def test_digital_pages_are_read_without_the_model():
    ocr = FakeOCR()
    pages = read_pdf(str(FIXTURES / "acord125/bakery_clean.pdf"), ocr=ocr)
    assert [p.method for p in pages] == ["text"]
    assert "Rise & Shine Bakery LLC" in pages[0].text and not ocr.calls


def test_each_scanned_page_goes_to_the_model_alone():
    ocr = FakeOCR()
    pages = read_pdf(str(FIXTURES / "loss_runs/rotated_scanned_3pages.pdf"), ocr=ocr)
    assert [(p.number, p.method) for p in pages] == [(1, "ocr"), (2, "ocr"), (3, "ocr")]
    assert all(len(PdfReader(__import__("io").BytesIO(b)).pages) == 1 for b in ocr.calls)


def test_mixed_document_is_decided_page_by_page():
    # a whole-document text check would pass this file and lose the faxed second page
    ocr = FakeOCR()
    pages = read_pdf(str(FIXTURES / "loss_runs/mixed_digital_scanned.pdf"), ocr=ocr)
    assert [p.method for p in pages] == ["text", "ocr"]
    assert "LS-23-4410" in pages[0].text and pages[1].text == "TRANSCRIBED"
