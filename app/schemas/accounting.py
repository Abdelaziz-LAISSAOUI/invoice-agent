"""Journal entry proposal, citations and audit events (CLAUDE.md section 6)."""

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.invoice import _reject_float


class EntryLine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    account: str
    label: str
    debit: Decimal = Decimal("0.00")
    credit: Decimal = Decimal("0.00")

    _no_float = field_validator("debit", "credit", mode="before")(_reject_float)


class VatTreatment(StrEnum):
    DOMESTIC = "domestic"  # French VAT charged by the supplier, deductible
    INTRA_EU_REVERSE_CHARGE = "intra_eu_reverse_charge"
    UNSUPPORTED = "unsupported"  # anything else: sent to review


class Citation(BaseModel):
    """A passage from an official source. Filled by RAG in milestone 3."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str
    document_id: str
    url: str
    publication_date: str
    quoted_passage: str


class ReviewReason(StrEnum):
    BLOCKING_CHECK = "blocking_check"
    NEW_SUPPLIER = "new_supplier"
    ACCOUNT_DIFFERS_FROM_HISTORY = "account_differs_from_history"
    UNSUPPORTED_VAT_WITHOUT_CITATION = "unsupported_vat_without_citation"
    OUT_OF_SCOPE = "out_of_scope"
    EXTRACTION_RETRY = "extraction_retry"
    MISSING_KEY_FIELDS = "missing_key_fields"
    ABOVE_THRESHOLD = "above_threshold"
    NO_VALID_ENTRY = "no_valid_entry"
    EXTRACTION_FAILED = "extraction_failed"
    SUSPICIOUS_CONTENT = "suspicious_content"


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_lines: list[EntryLine] = Field(default_factory=list)
    # Account chosen for each invoice line, in line order (the entry groups them).
    line_accounts: list[str] = Field(default_factory=list)
    vat_treatment: VatTreatment = VatTreatment.UNSUPPORTED
    justification: str = ""
    citations: list[Citation] = Field(default_factory=list)
    review_reasons: list[ReviewReason] = Field(default_factory=list)
    review_details: list[str] = Field(default_factory=list)


class InvoiceStatus(StrEnum):
    AUTO_APPROVED = "auto_approved"  # only a status: nothing is posted anywhere
    NEEDS_REVIEW = "needs_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class AuditEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timestamp: datetime
    invoice_id: str
    actor: str  # "system", "agent" or a reviewer name
    action: str
    before: dict[str, Any] | None = None
    after: dict[str, Any] | None = None
    model: str | None = None
    prompt_version: str | None = None
