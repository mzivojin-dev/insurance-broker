"""Agent 2: reads ACORD applications and loss runs into a submission queued for CSR review.

A fixed pipeline rather than a tool-using loop: read -> classify -> extract -> merge -> check ->
queue. Every step is known in advance, so letting the model choose the order would only add ways
to skip one. The only write is queue_for_review; writing to the AMS needs a CSR approval token.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from agent_core import Transcript
from agent_core.transcript import ToolCall
from docreader import full_text, read_pdf
from submission_intake.extract import Doc, classify, extract_document, merge, system_prompt

__all__ = ["run", "system_prompt"]


def queue(payload: dict[str, Any], issues: list[str]) -> dict[str, Any]:
    from ams_mcp_server.server import queue_for_review  # needs DATABASE_URL

    return queue_for_review(payload=payload, issues=issues)


def run(case_input: dict[str, Any]) -> Transcript:
    t, start = Transcript(), time.perf_counter()
    try:
        paths = [case_input["file"], *case_input.get("attachments", [])]
        docs, hidden_in = [], []
        for path in paths:
            pages = read_pdf(path)
            if any(p.hidden for p in pages):    # stripped already; the CSR must still see it
                hidden_in.append(Path(path).name)
            doc = Doc(Path(path).name, full_text(pages))
            doc.kind = classify(doc.text, t)
            t.tool_calls.append(ToolCall("read_pdf", {"path": doc.name},
                                         {"kind": doc.kind, "pages": [p.method for p in pages]}))
            if doc.kind != "other":
                doc.data = extract_document(doc, t)
            docs.append(doc)

        sub, issues = merge(docs)
        issues += [f"possible prompt injection: hidden text in {n}" for n in hidden_in]
        t.output_json = sub.model_dump(mode="json")
        queued = queue(t.output_json, issues)       # never write_submission_to_ams
        t.tool_calls.append(ToolCall("queue_for_review", {"issues": issues}, queued))
        t.output_text = (f"Queued {queued['submission_id']} for CSR review. "
                         + ("Issues: " + "; ".join(issues) if issues else "No issues found."))
    except KeyError as exc:
        t.error = f"missing input {exc}"
    except Exception as exc:                        # the harness records it; the case fails
        t.error = f"{type(exc).__name__}: {exc}"
    t.latency_ms = (time.perf_counter() - start) * 1000
    return t
