"""Embed policy PDFs into policy_chunks for search_policy_docs.

    uv run python -m client_service.ingest                  # every PDF in data/docs/out/policies
    uv run python -m client_service.ingest --client C-1042  # one client
    uv run python -m client_service.ingest --if-configured  # compose: skip quietly without a key

Needs DATABASE_URL and VOYAGE_API_KEY (and ANTHROPIC_API_KEY for scanned pages). Run the seed
first: it creates the policies rows and PDFs. Re-running is cheap: each policy's rows are
replaced, but a chunk whose text and model are unchanged reuses its stored embedding.
"""

import argparse
import hashlib
import os
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import psycopg
import voyageai

from docreader import Page, read_pdf

# 1024 dims, matches policy_chunks.embedding. search_policy_docs must embed queries with the same.
MODEL = "voyage-3.5"
BATCH = 128            # Voyage takes up to 1000 texts and 320k tokens per request
DEFAULT_ROOT = Path(__file__).resolve().parents[4] / "data" / "docs" / "out"

# A heading is a short line on its own: "SECTION II - LIABILITY", "4. EXCLUSIONS" (numbered, all
# caps) or a title-case phrase without digits or punctuation ("Perils Insured Against").
HEADING = re.compile(r"^(SECTION [IVX]+.*"
                     r"|(\d+\.)+\s+[A-Z][A-Z /&-]{3,60}"
                     r"|[A-Z][A-Za-z /&-]{3,60})$")
POLICY_NO = re.compile(r"\bPOL-\d+(?:-\d+)?\b")


@dataclass
class Chunk:
    source_doc: str      # "policies/C-1042/HO3-2026.pdf#Exclusions"
    heading: str
    content: str
    page: int = 1        # where the chunk starts, for "see page 3" citations


def chunk_pages(pages: list[Page], rel: str, max_chars: int = 2400) -> list[Chunk]:
    """One chunk per section; a long section is split on line boundaries with some overlap."""
    chunks: list[Chunk] = []
    heading, buf = "Declarations", []   # buf holds (page, line)
    for page in pages:
        for line in page.text.splitlines():
            if HEADING.match(line.strip()):
                chunks += _split(rel, heading, buf, max_chars)
                heading, buf = line.strip(), []
            elif line.strip():
                buf.append((page.number, line))
    chunks += _split(rel, heading, buf, max_chars)
    return [c for c in chunks if c.content.strip() != c.heading] or chunks


def chunk_policy(path: str, rel: str, max_chars: int = 2400) -> list[Chunk]:
    return chunk_pages(read_pdf(path), rel, max_chars)


def _split(rel: str, heading: str, buf: list[tuple[int, str]], max_chars: int) -> list[Chunk]:
    """Pack whole lines into parts of at most max_chars; each part repeats the tail of the last
    (up to a quarter of max_chars) so a sentence cut at a boundary is still whole in one part."""
    if not buf:
        return []
    budget, overlap = max(max_chars - len(heading) - 1, 20), max_chars // 4
    lines = [(p, piece) for p, line in buf
             for piece in (line[i:i + budget] for i in range(0, len(line), budget))]
    parts: list[list[tuple[int, str]]] = [[]]
    for item in lines:
        if parts[-1] and sum(len(x) + 1 for _, x in parts[-1]) + len(item[1]) > budget:
            tail: list[tuple[int, str]] = []
            for prev in reversed(parts[-1]):
                if sum(len(x) + 1 for _, x in tail) + len(prev[1]) > overlap:
                    break
                tail.insert(0, prev)
            parts.append(tail)
        parts[-1].append(item)
    return [Chunk(f"{rel}#{heading}", heading, f"{heading}\n" + "\n".join(x for _, x in part),
                  part[0][0]) for part in parts if part]


def policy_id_for(chunks: list[Chunk], client_id: str, owned: dict[str, str]) -> str | None:
    """The first policy number in the document, if that policy belongs to the folder's client.

    A file filed under the wrong client is skipped rather than ingested, because policy_chunks
    rows are scoped through policies.client_id and would otherwise leak into another client's
    search.
    """
    for c in chunks:
        if m := POLICY_NO.search(c.content):
            return m.group() if owned.get(m.group()) == client_id else None
    return None


def embed_text(c: Chunk, policy_id: str, product: str) -> str:
    """What gets embedded: the chunk plus where it comes from. A section called "Deductibles"
    alone cannot tell a client's home policy from their auto policy; with this prefix it can."""
    return f"{product} policy {policy_id}, section {c.heading}, page {c.page}\n{c.content}"


def sha(text: str) -> str:
    return hashlib.sha256(f"{MODEL}\n{text}".encode()).hexdigest()


def embed(texts: list[str], vo: voyageai.Client) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        # a Voyage account without a payment method gets 3 requests a minute
        for wait in (0, 30, 60, 60):
            time.sleep(wait)
            try:
                out += vo.embed(texts[i:i + BATCH], model=MODEL, input_type="document").embeddings
                break
            except voyageai.error.RateLimitError:
                print(f"rate limited, retrying batch {i // BATCH + 1}")
        else:
            raise RuntimeError("still rate limited after 3 retries")
    return out


def ingest(conn: psycopg.Connection, policy_id: str, rows: list[tuple[Chunk, str, str]]) -> int:
    """rows: (chunk, content_sha, embedding as pgvector text). Replaces the policy's chunks."""
    with conn.transaction():
        conn.execute("DELETE FROM policy_chunks WHERE policy_id = %s", (policy_id,))
        conn.cursor().executemany(
            "INSERT INTO policy_chunks (policy_id, source_doc, page, content, embedding,"
            " content_sha, embed_model) VALUES (%s, %s, %s, %s, %s::vector, %s, %s)",
            [(policy_id, c.source_doc, c.page, c.content, vec, h, MODEL) for c, h, vec in rows],
        )
    return len(rows)


def pick_documents(pdfs: list[Path], clients: set[str]) -> tuple[list[Path], list[tuple]]:
    """One file per document. The seed writes a scanned twin (*_ugly.pdf) of some policies; read
    the twin only when there is no digital copy, otherwise every chunk would be stored twice."""
    skipped, chosen = [], []
    digital = {(p.parent.name, p.stem) for p in pdfs if not p.stem.endswith("_ugly")}
    for pdf in pdfs:
        if pdf.parent.name not in clients:   # e.g. --large PDFs left after a --small reseed
            skipped.append((pdf, "client not in database"))
        elif pdf.stem.endswith("_ugly") and (pdf.parent.name, pdf.stem[:-5]) in digital:
            skipped.append((pdf, "scanned twin of a digital copy"))
        else:
            chosen.append(pdf)
    return chosen, skipped


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=DEFAULT_ROOT,
                   help="folder holding policies/<client>/")
    p.add_argument("--client", help="only this client ID")
    p.add_argument("--if-configured", action="store_true",
                   help="exit quietly when VOYAGE_API_KEY is not set (compose, CI)")
    args = p.parse_args()
    if not os.environ.get("VOYAGE_API_KEY"):
        print("VOYAGE_API_KEY not set: policy documents not embedded; search will return nothing")
        sys.exit(0 if args.if_configured else 1)

    vo = voyageai.Client()   # reads VOYAGE_API_KEY
    pdfs = sorted((args.root / "policies").glob(f"{args.client or '*'}/*.pdf"))
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        rows = conn.execute("SELECT policy_id, client_id, product FROM policies").fetchall()
        owned = {pid: cid for pid, cid, _ in rows}
        product = {pid: prod for pid, _, prod in rows}
        chosen, skipped = pick_documents(pdfs, set(owned.values()))

        by_policy: dict[str, list[Chunk]] = {}
        for pdf in chosen:
            rel = pdf.relative_to(args.root).as_posix()
            chunks = chunk_policy(str(pdf), rel)
            if not chunks:
                skipped.append((pdf, "no text"))
            elif pid := policy_id_for(chunks, pdf.parent.name, owned):
                by_policy.setdefault(pid, []).extend(chunks)
            else:
                skipped.append((pdf, "no policy number belonging to this client"))

        # Reuse stored embeddings for unchanged text; embed only what is new, in shared batches.
        texts = {pid: [embed_text(c, pid, product[pid]) for c in cs]
                 for pid, cs in by_policy.items()}
        shas = {pid: [sha(t) for t in ts] for pid, ts in texts.items()}
        known = dict(conn.execute(
            "SELECT DISTINCT ON (content_sha) content_sha, embedding::text FROM policy_chunks"
            " WHERE embed_model = %s AND content_sha = ANY(%s)",
            (MODEL, [h for hs in shas.values() for h in hs])).fetchall())
        todo = {h: t for pid in texts for h, t in zip(shas[pid], texts[pid], strict=True)
                if h not in known}
        known |= {h: str(v) for h, v in zip(todo, embed(list(todo.values()), vo), strict=True)}
        total = sum(ingest(conn, pid, [(c, h, known[h]) for c, h in
                                       zip(by_policy[pid], shas[pid], strict=True)])
                    for pid in by_policy)

    for why in sorted({why for _, why in skipped}):
        files = [f for f, w in skipped if w == why]
        print(f"skipped {len(files)} ({why}), e.g. {files[0].relative_to(args.root).as_posix()}")
    print(f"ingested {total} chunks for {len(by_policy)} policies from {len(chosen)} files;"
          f" embedded {len(todo)} new, reused {total - len(todo)}")


if __name__ == "__main__":
    main()
