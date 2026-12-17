"""One schema per document type, merged into a Submission in code.

Why not one Submission schema for every document: a loss run on its own has no effective date or
lines of business. A schema that requires them makes the model invent them.
"""

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

Line = Literal["general_liability", "commercial_property", "commercial_auto", "workers_comp",
               "umbrella"]
Kind = Literal["application", "loss_run", "other"]

class Quote(BaseModel):
    """Where one extracted value came from. Checked in code against the document text."""
    field: str = Field(description="The field name; claims as 'claims[0].paid'")
    text: str = Field(description="The exact text on the page, copied character for character")


def _quotes():
    return Field(default_factory=list, description="One quote for every field you filled")


class Application(BaseModel):
    """An ACORD 125 or similar commercial application."""
    named_insured: str | None = None
    fein: str | None = Field(None, description="As printed, NN-NNNNNNN. null if blank; no guess.")
    effective_date: date | None = None
    lines_of_business: list[Line] = []
    prior_carrier: str | None = None
    quotes: list[Quote] = _quotes()


class Claim(BaseModel):
    claim_number: str | None = None
    date_of_loss: date
    paid: float
    reserve: float | None = None
    status: Literal["open", "closed"]
    policy_year: str | None = None


class LossRun(BaseModel):
    """A carrier loss run: the claims history on one policy."""
    carrier: str | None = None
    insured: str | None = None
    policy_number: str | None = None
    claims: list[Claim] = []
    quotes: list[Quote] = _quotes()


class Submission(BaseModel):
    """What goes to the CSR review queue. Missing values stay null and become review issues."""
    named_insured: str | None = None
    fein: str | None = None
    effective_date: date | None = None
    lines_of_business: list[Line] = []
    prior_carrier: str | None = None
    claims: list[Claim] = []
