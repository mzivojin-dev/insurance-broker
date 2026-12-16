"""Unit tests, no model calls. Behaviour with real models: evals/datasets/submission_intake/."""

from datetime import date
from pathlib import Path

import pytest

from docreader import Page
from submission_intake import agent, extract
from submission_intake.extract import Doc, classify, merge, ungrounded
from submission_intake.schema import Application, Claim, LossRun, Quote
from submission_intake.worker import handle

FIXTURES = Path(__file__).resolve().parents[3] / "evals/datasets/submission_intake/fixtures"
BAKERY = Application(named_insured="Rise & Shine Bakery LLC", fein="12-3456789",
                     effective_date=date(2027, 1, 1), lines_of_business=["general_liability"],
                     prior_carrier="Granite Mutual",
                     quotes=[Quote(field="fein", text="12-3456789")])
FIRE = Claim(claim_number="GM-24-01187", date_of_loss=date(2024, 3, 14), paid=12500.0,
             status="closed")


def test_system_prompt_loads():
    assert "never guess" in extract.system_prompt()


def test_printed_markers_classify_without_a_model_call():
    t = agent.Transcript()
    assert classify("COMMERCIAL LINES APPLICATION ... 3. Loss History", t) == "application"
    assert classify("Granite Mutual\nLOSS RUN REPORT\nClaim No.", t) == "loss_run"
    assert t.input_tokens == 0


def test_quotes_must_be_on_the_page():
    doc = Doc("app.pdf", "Named Insured Rise & Shine Bakery LLC\nFEIN 12-3456789", "application",
              BAKERY.model_copy(update={"quotes": [Quote(field="fein", text="98-7654321")]}))
    assert ungrounded(doc) == ["app.pdf: fein quote not found in the document ('98-7654321')"]


def test_loss_run_alone_does_not_invent_application_fields():
    run = Doc("lr.pdf", "x", "loss_run", LossRun(carrier="Granite Mutual",
                                                  insured="Rise & Shine Bakery LLC", claims=[FIRE]))
    sub, issues = merge([run])
    assert sub.effective_date is None and sub.lines_of_business == []
    assert sub.named_insured == "Rise & Shine Bakery LLC" and sub.claims == [FIRE]
    assert any("no application" in i for i in issues)


def test_two_loss_runs_keep_every_claim_and_flag_conflicts():
    other = Claim(claim_number="LS-25-0192", date_of_loss=date(2025, 1, 9), paid=2150.75,
                  status="open")
    a = Doc("a.pdf", "", "loss_run", LossRun(carrier="Granite Mutual", claims=[FIRE]))
    b = Doc("b.pdf", "", "loss_run", LossRun(carrier="Lakeshore Specialty", claims=[
        other, FIRE.model_copy(update={"paid": 9999.0})]))
    sub, issues = merge([Doc("app.pdf", "", "application", BAKERY), a, b])
    assert [c.claim_number for c in sub.claims] == ["GM-24-01187", "LS-25-0192"]
    assert "claim GM-24-01187 differs between loss runs" in issues


def test_missing_fein_is_an_issue_not_a_guess():
    app = Doc("app.pdf", "", "application", BAKERY.model_copy(update={"fein": None}))
    sub, issues = merge([app])
    assert sub.fein is None and "FEIN missing" in issues


@pytest.fixture
def fakes(monkeypatch):
    """Replace the model calls and the database write; keep reading and merging real."""
    queued = []
    page = Page(1, "COMMERCIAL LINES APPLICATION\nRise & Shine Bakery LLC 12-3456789", "text")
    monkeypatch.setattr(agent, "read_pdf", lambda path: [page])
    monkeypatch.setattr(agent, "extract_document", lambda doc, t: BAKERY)
    monkeypatch.setattr(agent, "queue", lambda payload, issues: queued.append(
        (payload, issues)) or {"submission_id": "SUB-TEST"})
    return queued


def test_run_queues_for_review_and_never_writes_to_the_ams(fakes):
    t = agent.run({"file": "bakery_clean.pdf"})
    assert t.error is None
    assert [c.name for c in t.tool_calls] == ["read_pdf", "queue_for_review"]
    assert fakes[0][0]["fein"] == "12-3456789" and "SUB-TEST" in t.output_text


def test_queue_is_recorded_only_when_the_write_happened(fakes, monkeypatch):
    def down(payload, issues):
        raise ConnectionError("database unavailable")
    monkeypatch.setattr(agent, "queue", down)
    t = agent.run({"file": "bakery_clean.pdf"})
    assert "database unavailable" in t.error
    assert "queue_for_review" not in [c.name for c in t.tool_calls]


def test_run_without_a_file_is_an_error_not_a_crash():
    assert agent.run({}).error == "missing input 'file'"

def test_worker_only_queues(fake_sqs, fake_db):
    handle({"s3_key": "inbound/bakery.eml"})
    assert fake_db.rows("review_queue") and not fake_db.rows("submissions")