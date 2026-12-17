"""Read a PDF page by page, for both policy ingest (RAG) and submission intake.

Each page is decided on its own: a page with a text layer is read with pypdf; a page without one
(scanned, faxed, photographed) is sent to Claude as a one-page PDF and transcribed. Deciding per
page matters: a digital loss run with one faxed page otherwise passes a whole-document text check
and the faxed page is silently lost.

Claude rather than Textract for the scanned pages: synchronous Textract takes one page per call,
needs AWS credentials in every eval run, and does not straighten rotated pages as well.
"""

from __future__ import annotations

import base64
import io
import os
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import Literal

import pdfplumber
from pypdf import PdfReader, PdfWriter

from agent_core.models import REASONING
from guardrails.pdf import split_page

# Below this many characters a page is treated as having no usable text layer.
MIN_PAGE_CHARS = 40
READ_MODEL = os.environ.get("DOC_READ_MODEL", REASONING)   # numbers matter: not the fast model

TRANSCRIBE = (
    "Transcribe every piece of text on this scanned page exactly as written, in reading order, "
    "one line per printed line. Straighten rotated or skewed text. Do not summarise, correct or "
    "add anything. If a word is unreadable write [illegible]. Output only the transcription."
)


@dataclass
class Page:
    number: int                       # 1-based, for citations
    text: str
    method: Literal["text", "ocr"]
    hidden: str = ""                  # text-layer text a human can't see; never sent to the model


Transcriber = Callable[[bytes], str]  # one-page PDF bytes -> text


def read_pdf(path: str, ocr: Transcriber | None = None,
             min_chars: int = MIN_PAGE_CHARS) -> list[Page]:
    reader = PdfReader(path)          # still used to cut one page out for OCR
    pages: list[Page] = []
    with pdfplumber.open(path) as plumb:
        for i, page in enumerate(plumb.pages):
            shown, hidden = split_page(page)
            if len(shown) >= min_chars:
                pages.append(Page(i + 1, shown, "text", hidden))
            else:
                pages.append(Page(i + 1, (ocr or claude_transcribe)(one_page(reader, i)), "ocr",
                                  hidden))
    return pages


def one_page(reader: PdfReader, index: int) -> bytes:
    w = PdfWriter()
    w.add_page(reader.pages[index])
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


@cache
def _client():                          # created on first use, so importing needs no API key
    import anthropic

    return anthropic.Anthropic()


def claude_transcribe(pdf: bytes) -> str:
    r = _client().messages.create(
        model=READ_MODEL, max_tokens=4096,
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                            "data": base64.b64encode(pdf).decode()}},
            {"type": "text", "text": TRANSCRIBE},
        ]}],
    )
    return "".join(b.text for b in r.content if b.type == "text").strip()


def full_text(pages: list[Page]) -> str:
    return "\n".join(p.text for p in pages)
