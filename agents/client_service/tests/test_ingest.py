"""Chunking, document choice and policy mapping for client_service.ingest. No Voyage or database."""

from pathlib import Path

from client_service.ingest import (
    Chunk,
    chunk_pages,
    chunk_policy,
    embed_text,
    pick_documents,
    policy_id_for,
    sha,
)
from data.docs.generate_pdfs import policy_pdf
from data.docs.small_policies import POLICIES
from docreader import Page


def _ho3(tmp_path, monkeypatch):
    monkeypatch.setattr("data.docs.generate_pdfs.OUT", tmp_path)
    cid, pid, name, sections = POLICIES[0]          # C-1042, POL-1042, HO3-2026
    return policy_pdf(cid, pid, sections, filename=name), sections


def test_one_chunk_per_section_with_citable_source(tmp_path, monkeypatch):
    path, sections = _ho3(tmp_path, monkeypatch)
    chunks = chunk_policy(str(path), "policies/C-1042/HO3-2026.pdf")
    assert [c.heading for c in chunks] == list(sections)
    burst = next(c for c in chunks if c.heading == "Perils Insured Against")
    assert burst.source_doc == "policies/C-1042/HO3-2026.pdf#Perils Insured Against"
    assert "burst pipe" in burst.content and burst.page == 1


def test_long_sections_split_on_lines_with_overlap(tmp_path, monkeypatch):
    path, _ = _ho3(tmp_path, monkeypatch)
    parts = [c for c in chunk_policy(str(path), "x.pdf", max_chars=80) if c.heading == "Exclusions"]
    assert len(parts) > 1
    assert all(len(c.content) <= 80 for c in parts)


def test_split_parts_repeat_the_tail_of_the_previous_part():
    body = "\n".join(f"Line {n:02d}." for n in range(20))          # 9-character lines
    parts = chunk_pages([Page(1, "Exclusions\n" + body, "text")], "x.pdf", max_chars=80)
    assert len(parts) > 1
    for prev, nxt in zip(parts, parts[1:], strict=False):
        assert nxt.content.splitlines()[1] in prev.content       # starts inside the previous part


def test_chunks_carry_the_page_they_start_on():
    pages = [Page(1, "Policy Declarations\nPolicy Number: POL-1.", "text"),
             Page(2, "4. EXCLUSIONS\nFlood, as defined, is not covered.", "ocr")]
    chunks = chunk_pages(pages, "p.pdf")
    assert [(c.heading, c.page) for c in chunks] == [("Policy Declarations", 1),
                                                     ("4. EXCLUSIONS", 2)]


def test_embedded_text_says_which_policy_and_section():
    c = Chunk("x#Deductibles", "Deductibles", "Deductibles\n$1,000 per occurrence.", 2)
    text = embed_text(c, "POL-1043", "Auto")
    assert text.startswith("Auto policy POL-1043, section Deductibles, page 2")
    assert sha(text) == sha(text) and sha(text) != sha(text + " ")


def test_scanned_twin_is_read_only_without_a_digital_copy():
    d = Path("policies/C-1")
    pdfs = [d / "POL-1.pdf", d / "POL-1_ugly.pdf", d / "POL-2_ugly.pdf", Path("policies/C-9/X.pdf")]
    chosen, skipped = pick_documents(pdfs, {"C-1"})
    assert chosen == [d / "POL-1.pdf", d / "POL-2_ugly.pdf"]
    assert {why for _, why in skipped} == {"scanned twin of a digital copy",
                                           "client not in database"}


def test_policy_number_must_belong_to_the_folder_client():
    chunks = [Chunk("x#Policy Declarations", "Policy Declarations", "Policy Number: POL-1042.")]
    owned = {"POL-1042": "C-1042"}
    assert policy_id_for(chunks, "C-1042", owned) == "POL-1042"
    assert policy_id_for(chunks, "C-2001", owned) is None      # filed under the wrong client
    assert policy_id_for(chunks, "C-1042", {}) is None         # policy not in the database
