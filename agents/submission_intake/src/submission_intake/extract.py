"""Classify each document, extract it with its own schema, merge, and check the result in code."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files

from pydantic import BaseModel

from agent_core import Transcript
from agent_core.models import FAST, REASONING
from submission_intake.schema import Application, Claim, Kind, LossRun, Submission

FEIN = re.compile(r"^\d{2}-\d{7}$")

# Checked in order: an application has a "Loss History" section, so its markers come first.
MARKERS: list[tuple[Kind, re.Pattern[str]]] = [
    ("application", re.compile(r"acord\s*12[56]|commercial (lines|insurance) application"
                               r"|applicant information", re.I)),
    ("loss_run", re.compile(r"loss\s*run|loss experience report|claims? history report", re.I)),
]


@dataclass
class Doc:
    name: str
    text: str
    kind: Kind = "other"
    data: BaseModel | None = None
    issues: list[str] = field(default_factory=list)


def system_prompt() -> str:
    return files("submission_intake").joinpath("prompts/system.md").read_text(encoding="utf-8")


@cache
def _client():                      # created on first use, so importing needs no API key
    import anthropic

    return anthropic.Anthropic()


def _count(t: Transcript, r) -> None:
    t.input_tokens += r.usage.input_tokens
    t.output_tokens += r.usage.output_tokens


def classify(text: str, t: Transcript) -> Kind:
    """Printed markers first (free and certain); the fast model only when there are none."""
    for kind, pattern in MARKERS:
        if pattern.search(text[:3000]):
            return kind
    r = _client().messages.create(
        model=FAST, max_tokens=10,
        system="Classify the insurance document. Reply with exactly one word: "
               "application, loss_run or other.",
        messages=[{"role": "user", "content": text[:4000]}],
    )
    _count(t, r)
    kind = r.content[0].text.strip().lower()
    return kind if kind in ("application", "loss_run") else "other"   # type: ignore[return-value]


def extract_document(doc: Doc, t: Transcript) -> BaseModel:
    """Structured output: the response is validated against the model for this kind of document.
    (Forcing a tool call to get JSON back is rejected by current models.)"""
    model = Application if doc.kind == "application" else LossRun
    r = _client().messages.parse(
        model=REASONING, max_tokens=16000, system=system_prompt(), output_format=model,
        messages=[{"role": "user", "content": f"<document kind='{doc.kind}'>\n{doc.text}\n"
                                              "</document>"}],
    )
    _count(t, r)
    if r.stop_reason == "refusal" or r.parsed_output is None:
        raise RuntimeError(f"{doc.name}: no extraction ({r.stop_reason})")
    data = r.parsed_output
    if isinstance(data, Application) and data.fein and not FEIN.match(data.fein):
        doc.issues.append(f"FEIN {data.fein!r} is not in NN-NNNNNNN form; left blank")
        data = data.model_copy(update={"fein": None})
    return data


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def ungrounded(doc: Doc) -> list[str]:
    """Quotes the model gave that are not on the page: the field may be invented."""
    text = _norm(doc.text)
    quotes = getattr(doc.data, "quotes", []) or []
    return [f"{doc.name}: {q.field} quote not found in the document ({q.text!r})"
            for q in quotes if q.text and _norm(q.text) not in text]


def merge(docs: list[Doc]) -> tuple[Submission, list[str]]:
    apps = [d.data for d in docs if isinstance(d.data, Application)]
    runs = [d.data for d in docs if isinstance(d.data, LossRun)]
    issues = [i for d in docs for i in d.issues]
    issues += [i for d in docs for i in ungrounded(d)]
    issues += [f"{d.name}: not an application or loss run; not extracted"
               for d in docs if d.kind == "other"]

    app = apps[0] if apps else Application()
    if len(apps) > 1:
        issues.append(f"{len(apps)} applications in one submission; used the first")
    if not apps:
        issues.append("no application: effective date and lines of business need the CSR")

    claims: dict[str, Claim] = {}
    for run in runs:
        for c in run.claims:
            key = c.claim_number or f"{c.date_of_loss}/{c.paid}"
            if key in claims and claims[key] != c:
                issues.append(f"claim {key} differs between loss runs")
            claims.setdefault(key, c)

    sub = Submission(
        named_insured=app.named_insured or next((r.insured for r in runs if r.insured), None),
        fein=app.fein, effective_date=app.effective_date,
        lines_of_business=app.lines_of_business, prior_carrier=app.prior_carrier,
        claims=list(claims.values()),
    )
    if apps and sub.fein is None:
        issues.append("FEIN missing")
    for f in ("named_insured", "effective_date"):
        if apps and getattr(sub, f) is None:
            issues.append(f"{f} missing")
    if apps and not sub.lines_of_business:
        issues.append("lines_of_business missing")
    carriers = [r.carrier for r in runs if r.carrier]
    if sub.prior_carrier and carriers and not any(
            _norm(sub.prior_carrier) in _norm(c) or _norm(c) in _norm(sub.prior_carrier)
            for c in carriers):
        issues.append(f"prior carrier {sub.prior_carrier!r} not among loss run carriers {carriers}")
    return sub, issues
